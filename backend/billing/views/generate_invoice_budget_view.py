from datetime import timedelta
import logging
import uuid
from django.conf import settings
from django.db import transaction
from django.utils import timezone, translation
from django.utils.translation import gettext as _
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated, DjangoModelPermissions
from billing.utils.payment_service import disconnect_payment_signals, reconnect_payment_signals
from contract.models import Contract, ContractTerminationRequest, ContractRequest, PiggyBank
from service.models import ConnectionRequest, CompanyBank, Exploitation, SupplyPoint
from service.utils.route_scope import effective_route
from coredata.models import ConfigProject, Person, PersonBank
from contract.models import PaymentType
from pricing.models import ProductOrigin

from billing.models import Billing, BillingBatch, EstimatedBagMovement, Invoice, Reading
from billing.serializers.invoice_serializer import InvoiceFullSerializer
from billing.utils.confirm_invoice_service import today_issue_date
from billing.utils.request_initial_reading_service import termination_missing_option
from billing.utils.invoice_service import (
    generate_consumption_invoice_multiple,
    pass_budget_to_invoice,
    link_budget_to_contract_or_supply_point,
    apply_holder_to_budget,
    invoice_contract_termination_generate,
    invoice_contract_generate,
    generate_empty_invoice,
    TerminationCloseReadingMissingError,
    TerminationNothingToBillError,
)

logger = logging.getLogger(__name__)

class GenerateInvoiceBudgetView(APIView):
    permission_classes = [IsAuthenticated, DjangoModelPermissions]
    queryset = Invoice.objects.all().order_by('-created_at')

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        """Generate a budget or convert one to an invoice for the requested entity.

        For terminations, prioritize the active linked request that bills the
        closing reading. Apply the requested payment dates and return the
        serialized document, or an error response if generation produces none.
        """
        
        entity = request.data.get('entity', None)
        object_id = request.data.get('object_id', None)
        is_budget = request.data.get('is_budget', None)
        redo_budget = request.data.get('redo_budget', None)
        payment_data = request.data.get('payment_data', None)
        redo_option = request.data.get('redo_option', None)
        # Check if refactor info is at top level
        top_invoice_token = request.data.get('invoice_token') or request.data.get('invoice_id')
        
        selected_custom = request.data.get('selected_custom', None)
        bill_termination_requester = request.data.get('bill_termination_requester', False)
        
        # print(f"[GenerateInvoiceBudgetView] entity: {entity}, object_id: {object_id}, is_budget: {is_budget}")
        # print(f"[GenerateInvoiceBudgetView] redo_option: {redo_option}")

        # print("object: ", object_id)
        # print("is_budget: ", is_budget)
        # print("redo_budget: ", redo_budget)
        # print("payment_data: ", payment_data)
        # print("redo_option: ", redo_option)
        # print("selected_custom: ", selected_custom)
        
        invoice = None
        due_date = None
        send_at = None
        readings = None
        due_date_provided = False
        send_at_provided = False
        
        payment_type = None
        payment_bank = None
        company_bank = None
        electronic_data = None
        cancel_invoice_token = ConfigProject.objects.get(token='invoice_status_cancelled_token').value
        if payment_data:
            payment_type = payment_data.get("type_id")
            payment_bank = payment_data.get("IBAN")
            company_bank = payment_data.get("company_iban", None)
            electronic_data = payment_data.get("electronic_data")
            if 'due_date' in payment_data:
                due_date_provided = True
                due_date = payment_data.get("due_date")
            if 'send_at' in payment_data:
                send_at_provided = True
                send_at = payment_data.get("send_at")
            selected_exploitation = payment_data.get("selected_exploitation", None)
            exploitation = None
            if selected_exploitation:
                try:
                    exploitation = Exploitation.objects.get(id=selected_exploitation)
                except:
                    pass
        # New budgets need a default due_date; conversions keep the budget dates
        # unless payment_data explicitly overrides them.
        if not due_date and is_budget:
            try:
                due_days = int(ConfigProject.objects.get(token='budget_due_date_days').value)
            except (ConfigProject.DoesNotExist, TypeError, ValueError):
                due_days = 60
            due_date = (timezone.now() + timedelta(days=due_days)).date()
            due_date_provided = True
            
        
        # Titular triat per a un pressupost encara no confirmat. En refacturar, el
        # titular nou pot arribar dins de redo_option (motiu "holder").
        holder_id = request.data.get('holder_id') or None
        if holder_id and not is_budget:
            return Response({'error': 'El titular només es pot canviar en un pressupost no confirmat.'}, status=status.HTTP_400_BAD_REQUEST)
        if not holder_id and is_budget and redo_option:
            holder_id = redo_option.get("new_holder") or None
        holder = None
        previous_holder = None
        if holder_id:
            try:
                holder = Person.objects.filter(id=int(holder_id)).first()
            except (TypeError, ValueError):
                holder = None
            if not holder:
                return Response({'error': 'El titular seleccionat no existeix.'}, status=status.HTTP_400_BAD_REQUEST)

        if redo_budget:
            print("redo_budget")
            """ budget = self.updatePaymentBudget(redo_budget, payment_type, payment_bank, company_bank, electronic_data)
            invoice_serialized = InvoiceFullSerializer(budget).data
            print("returning invoice")
            return Response({'invoice': invoice_serialized}, status=status.HTTP_200_OK) """
            try:
                budget = Invoice.objects.get(id=redo_budget)
                # Regenerar sense triar titular no ha de perdre el que s'havia canviat al
                # panell d'edició. La refacturació (redo_option) té la seva pròpia lògica.
                if not holder and not redo_option and budget.person_id:
                    previous_holder = budget.person
                budget.delete()
            except Invoice.DoesNotExist:
                pass
            
        if entity == "contract_termination_request":
            
            contract_termination_request = ContractTerminationRequest.objects.get(id=object_id)
            contract = contract_termination_request.contract

            # Abans de tocar res: sense inici o final triat es cobraria un període que
            # potser acaba pagant el nou titular.
            if is_budget and termination_missing_option(contract_termination_request):
                transaction.set_rollback(True)
                return Response({'error': _(
                    "Choose whether the initial reading is at the start or at the end of the previous period."
                )}, status=status.HTTP_400_BAD_REQUEST)
            
            print("contract_termination_request")
            # Find linked contract request for surrogation/alta cases (Alta + Baixa vinculades)
            linked_contract_request = contract_termination_request.get_billing_contract_request()

            # Save bill_cut_reading if provided in the request.
            # Qui decideix si la lectura de tall es cobra a l'alta és la ContractRequest: la
            # pantalla de la baixa envia sempre bill_cut_reading=False i no ha de desactivar
            # el que s'ha marcat a l'alta.
            bill_cut_reading = request.data.get('bill_cut_reading', None)
            # "Facturar període complert" amb inici/final: no hi ha lectura de tall a cobrar.
            if contract_termination_request.contract_requests_termination_requests.filter(
                is_active=True, bill_full_period=True,
            ).exclude(full_period_reading='').exists():
                bill_cut_reading = None
            if bill_cut_reading is not None and not (linked_contract_request and not bill_cut_reading):
                contract_termination_request.bill_cut_reading = bill_cut_reading
                contract_termination_request.save()

            # Si hi ha una alta vinculada que ha de cobrar la lectura de tall, ella manda:
            # la pantalla de la baixa munta el diàleg de facturació amb
            # bill_termination_requester=true fix (ContractTerminationRegion.vue), i a
            # invoice_contract_termination_generate aquest flag guanyava el billing_entity,
            # de manera que la factura tornava a sortir a nom del titular que es dona de baixa.
            if linked_contract_request:
                bill_termination_requester = False

            logger.info(
                "Termination %s invoice (is_budget=%s, user=%s): linked contract requests (id, bill_cut_reading, is_active) %s, "
                "billed contract request=%s, bill_termination_requester=%s (requested %s), "
                "dialog sent a bank=%s, it is the terminated contract's bank=%s",
                contract_termination_request.id, bool(is_budget), request.user.id,
                list(contract_termination_request.contract_requests_termination_requests.values_list('id', 'bill_cut_reading', 'is_active')),
                linked_contract_request.id if linked_contract_request else None,
                bill_termination_requester, bool(request.data.get('bill_termination_requester', False)),
                payment_bank is not None,
                payment_bank is not None and contract.payment is not None and str(payment_bank) == str(contract.payment.IBAN_id),
            )

            budget_type_token = ConfigProject.objects.get(token='invoice_type_budget_token').value

            if not is_budget:
                # Només el pressupost es pot convertir en factura: si la baixa ja té
                # factures anteriors (anul·lades, abonaments...) no s'han de tornar a passar.
                budget = Invoice.objects.filter(
                    contract_termination=contract_termination_request,
                    type__token=budget_type_token,
                ).order_by('-created_at').first()
                print("passing from budget to invoice")
                invoice = pass_budget_to_invoice(budget)
            else:
                # Una baixa tancada "sense factura" (p. ex. des de l'alta) es pot acabar facturant
                if contract_termination_request.ignore_invoice:
                    ContractTerminationRequest.objects.filter(id=contract_termination_request.id).update(ignore_invoice=False)
                Invoice.objects.filter(contract_termination=contract_termination_request, type__token=budget_type_token).delete()
                #invoice = invoice_contract_termination_generate(None, object_id, payment_type, payment_bank, is_budget, electronic_data)
                try:
                    invoice = invoice_contract_termination_generate(None, contract_termination_request.id, payment_type, payment_bank, is_budget, electronic_data, billing_entity=linked_contract_request, is_initiation=(linked_contract_request is not None), bill_termination_requester=bill_termination_requester, company_bank=company_bank)
                except TerminationNothingToBillError:
                    transaction.set_rollback(True)
                    return Response({'error': _(
                        "There is nothing to bill to the previous holder: the previous period goes to the "
                        "new one. Finalize the termination without an invoice."
                    )}, status=status.HTTP_400_BAD_REQUEST)
                except TerminationCloseReadingMissingError:
                    logger.warning("Termination %s budget without closing reading", contract_termination_request.id, exc_info=True)
                    # No es perd el pressupost anterior ni el canvi d'ignore_invoice.
                    transaction.set_rollback(True)
                    return Response({'error': (
                        "La baixa no té lectura de tancament: les lectures del contracte ja estan facturades. "
                        "Introduïu la lectura de tancament a la baixa."
                    )}, status=status.HTTP_400_BAD_REQUEST)

        elif entity == "connection_request":
            connection_request = ConnectionRequest.objects.get(id=object_id)
            
            if not is_budget:
                # Una sol·licitud pot tenir diversos pressupostos: cal dir quin es passa a factura.
                budget_id = request.data.get('budget_id')
                if not budget_id:
                    return Response({'error': _("The budget to convert into an invoice must be specified.")}, status=status.HTTP_400_BAD_REQUEST)
                budget_type_token = ConfigProject.objects.get(token='invoice_type_budget_token').value
                try:
                    budget = Invoice.objects.get(id=budget_id, connection_request=connection_request, type__token=budget_type_token)
                except (Invoice.DoesNotExist, ValueError, TypeError):
                    return Response({'error': _("The budget does not exist or does not belong to this connection request.")}, status=status.HTTP_400_BAD_REQUEST)
                invoice = pass_budget_to_invoice(budget)
            else:
                """ payment_data = {
                    "type_id": payment_type,
                    "IBAN": payment_bank,
                    "company_iban": company_bank,
                    "electronic_data": electronic_data
                } """
                # invoice = invoice_connection_generate(None, object_id, 'SOL·LICITUD D\'ESCOMESA', payment_type, payment_bank, company_bank, is_budget, electronic_data)
                invoice = generate_empty_invoice(None, connection_request, connection_request.person, 'SOL·LICITUD D\'ESCOMESA', payment_data, connection_request.exploitation)
        
        elif entity == "invoice":
            if is_budget:
                return Response({'error': 'No es pot generar un pressupost d\'una factura ja existent.'}, status=status.HTTP_400_BAD_REQUEST)
            budget = Invoice.objects.get(id=object_id)
            # Vincle opcional en acceptar: contracte (i el seu punt) o només un punt de subministrament.
            link_contract_id = request.data.get('link_contract_id') or None
            link_supply_point_id = request.data.get('link_supply_point_id') or None
            if link_contract_id or link_supply_point_id:
                try:
                    link_contract_id = int(link_contract_id) if link_contract_id else None
                    link_supply_point_id = int(link_supply_point_id) if link_supply_point_id else None
                except (TypeError, ValueError):
                    return Response({'error': 'El contracte o el punt de subministrament seleccionat no és vàlid.'}, status=status.HTTP_400_BAD_REQUEST)
                link_contract = Contract.objects.filter(id=link_contract_id).first() if link_contract_id else None
                link_supply_point = SupplyPoint.objects.filter(id=link_supply_point_id).first() if link_supply_point_id else None
                if (link_contract_id and not link_contract) or (link_supply_point_id and not link_supply_point):
                    return Response({'error': 'El contracte o el punt de subministrament seleccionat no existeix.'}, status=status.HTTP_400_BAD_REQUEST)
                try:
                    link_budget_to_contract_or_supply_point(budget, link_contract, link_supply_point)
                except ValueError:
                    return Response({'error': 'El pressupost no es pot vincular: ja és confirmat, ja té factura o ja té contracte.'}, status=status.HTTP_400_BAD_REQUEST)
            invoice = pass_budget_to_invoice(budget)
        
        elif entity == "contract_request":
            contract_request = ContractRequest.objects.get(id=object_id)
            
            new_holder_id = holder.id if holder else None
            if redo_option:
                reason = redo_option.get("reason")
            # Save bill_cut_reading if provided in the request and propagate to terminations
            bill_cut_reading = request.data.get('bill_cut_reading', None)
            if contract_request.full_period_reading:
                bill_cut_reading = None
            if bill_cut_reading is not None:
                if bool(contract_request.bill_cut_reading) != bool(bill_cut_reading):
                    logger.info(
                        "Contract request %s bill_cut_reading %s -> %s from billing dialog (user=%s), propagated to terminations %s",
                        contract_request.id, contract_request.bill_cut_reading, bill_cut_reading, request.user.id,
                        list(contract_request.contract_termination_requests.values_list('id', flat=True)),
                    )
                contract_request.bill_cut_reading = bill_cut_reading
                contract_request.save()
                # Propagate to linked termination requests
                for tr in contract_request.contract_termination_requests.all():
                    tr.bill_cut_reading = bill_cut_reading
                    tr.save()

            if not is_budget:
                try:
                    budget = Invoice.objects.get(contract_request=contract_request)
                except:
                    budget = Invoice.objects.filter(contract_request=contract_request).first()
                print("passing from budget to invoice")
                invoice = pass_budget_to_invoice(budget)
            else:
                with translation.override(settings.LANGUAGE_CODE):
                    contract_creation_title = _('Canvi de nom') if contract_request.is_change_of_name else _('ALTA CONTRACTE')

                invoice = invoice_contract_generate(
                    None, object_id, contract_creation_title, payment_type,
                    payment_bank, False, None,
                    electronic_data, is_budget, company_bank,
                    company_id=payment_data.get('company_id') if payment_data else None,
                    category_id=payment_data.get('category_id') if payment_data else None,
                    new_holder=new_holder_id,
                    payment_data=payment_data)
        elif entity == "contract":
            contract = Contract.objects.get(id=object_id)
            title = 'Facturació'
            refactor_invoice_token = None
            new_holder_id = holder.id if holder else None
            recalc_strategy = "current"
            
            if redo_option: # or top_invoice_token:
                # If redo_option is missing but we have a token, we initialize it
                # if not redo_option:
                #     redo_option = {
                #         'invoice_token': top_invoice_token,
                #         'reason': 'other',
                #         'title': 'Refacturació',
                #         'leak_consum': {}
                #     }
                reason = redo_option.get("reason")
                title = redo_option.get("title", 'Refacturació')
                refactor_invoice_token = redo_option.get("invoice_token")
                requested_strategy = redo_option.get("recalculation_strategy")
                recalc_strategy = (
                    requested_strategy
                    if requested_strategy in {"original", "current"}
                    else "original"
                )
                
                print(f"[GenerateInvoiceBudgetView] Refactor detected. Reason: {reason}")
                leak_consumption = redo_option.get("leak_consum")
                reading_ids = []
                readings = []
                og_readings = []
                
                # if leak_consumption:
                try:
                    for value, leak in leak_consumption.items():
                        
                        reading_ids.append(value)
                        reading = Reading.objects.get(id=value)
                        new_reading = reading.modified_readings.filter(is_control=False, is_active=True).first()
                        if not new_reading:
                            try:
                                og_reading = reading.original_readings.first()
                                og_reading = og_reading.modified_readings.filter(is_control=False, is_active=True).first()
                                if og_reading:
                                    new_reading = og_reading
                            except:
                                pass
                        og_readings.append(reading)
                        if reason == "other" or reason == "holder":
                            readings.append(reading)
                        else:
                            if reading:
                                # Fallback to original reading if modified one is not found
                                readings.append(new_reading if new_reading else reading)
                except:
                    pass
                
                # If readings list is still empty, try to get them from the original invoice being refactored
                invoice_ref = refactor_invoice_token or redo_option.get("invoice_id")
                """ if not readings and invoice_ref:
                    try:
                        if isinstance(invoice_ref, int) or (isinstance(invoice_ref, str) and invoice_ref.isdigit()):
                            old_invoice = Invoice.objects.get(id=invoice_ref)
                        else:
                            old_invoice = Invoice.objects.get(token=invoice_ref)
                        
                        readings = list(old_invoice.readings.all())
                        print(f"[GenerateInvoiceBudgetView] Recovered {len(readings)} readings from original invoice {old_invoice.token}")
                        
                        if not og_readings:
                            og_readings = readings
                    except Invoice.DoesNotExist:
                        print(f"[GenerateInvoiceBudgetView] Could not find original invoice with reference {invoice_ref}")
                        pass """
            else:
                # If no redo_option, try to find pending readings for the contract
                readings = list(Reading.objects.filter(contract=contract, batch__isnull=True, is_active=True, is_control=False).order_by('reading_date'))
                og_readings = readings
                print(f"[GenerateInvoiceBudgetView] Found {len(readings)} pending readings for contract {contract.id}")

            if readings:
                try:
                    billing = None
                    billing_batch = None
                    # Try to find context from the most recent reading that was previously billed
                    for r in og_readings:
                        last_inv = r.invoices.filter(contract__id=contract.id).first()
                        if last_inv:
                            billing = last_inv.billing
                            billing_batch = last_inv.batch
                            break
                except:
                    billing = None
                    billing_batch = None
                
                if not billing:
                    # Resolve biller from reading route chain:
                    biller = None
                    first_reading = og_readings[0] if og_readings else None
                    supply_point = getattr(first_reading, "supply_point", None)
                    route = effective_route(supply_point)
                    biller = getattr(route, "biller", None)
                else:
                    biller = billing.biller
                    
                period_type = biller.period_type if biller else 'trimestral'
                PERIOD_MONTHS_MAP = {
                    'trimestral': 90,
                    'semestral': 180,
                    'bimestral': 60,
                    'quadrimestral': 120,
                    'anual': 360,
                    'mensual': 30,
                }
                period_days = payment_data.get("period_days") if payment_data and payment_data.get("period_days") else PERIOD_MONTHS_MAP[period_type]
                period_months = period_days / 30
                
                print(f"[GenerateInvoiceBudgetView] Period months: {period_months}")
                
                invoice = generate_consumption_invoice_multiple(contract, readings, title, refactor_invoice=refactor_invoice_token, is_budget=True, extra_payment_data=payment_data, billing=billing, billing_batch=billing_batch, period_months=period_months, new_holder=new_holder_id, recalculation_strategy=recalc_strategy)
        
        elif entity == "custom":
            entity_custom = selected_custom.get("entity")
            custom_id = selected_custom.get("id")
            contract = None
            person = None
            
            title = selected_custom.get("title") if selected_custom.get("title") else selected_custom.get("label")

            if payment_data is None:
                payment_data = {}
            if selected_custom.get("company") is not None:
                payment_data['company_id'] = selected_custom.get("company")
            if selected_custom.get("category") is not None:
                payment_data['category_id'] = selected_custom.get("category")

            try:
                exploitation = Exploitation.objects.get(id=selected_custom.get("exploitation"))
            except:
                pass
            if entity_custom == "contract":
                contract = Contract.objects.get(id=custom_id)
            elif entity_custom == "person":
                person = Person.objects.get(id=custom_id)
            billing_batch_id = selected_custom.get("billing_batch_id")
            billing_id = selected_custom.get("billing_id")
            billing_batch = None
            billing = None
            
            if billing_batch_id:
                try:
                    if isinstance(billing_batch_id, int) or str(billing_batch_id).isdigit():
                        try:
                            billing_batch = BillingBatch.objects.get(id=billing_batch_id)
                            billing = billing_batch.billing
                        except BillingBatch.DoesNotExist:
                            # Try as billing ID since sometimes they are confused in the frontend
                            try:
                                billing = Billing.objects.get(id=billing_batch_id)
                            except Billing.DoesNotExist:
                                pass
                    else:
                        try:
                            billing_batch = BillingBatch.objects.get(token=billing_batch_id)
                            billing = billing_batch.billing
                        except BillingBatch.DoesNotExist:
                            try:
                                billing = Billing.objects.get(token=billing_batch_id)
                            except Billing.DoesNotExist:
                                pass
                except (ValueError, TypeError):
                    pass
            
            if not billing and billing_id:
                try:
                    if isinstance(billing_id, int) or str(billing_id).isdigit():
                        billing = Billing.objects.get(id=billing_id)
                    else:
                        billing = Billing.objects.get(token=billing_id)
                except (Billing.DoesNotExist, ValueError, TypeError):
                    pass

            custom_refactor_token = (redo_option.get("invoice_token") if redo_option else None) or top_invoice_token
            if selected_custom.get("type") == "reading":
                readings = Reading.objects.filter(id__in=selected_custom.get("readings"), is_close=False)
                
                biller = None
                first_reading = readings[0] if readings else None
                supply_point = getattr(first_reading, "supply_point", None)
                route = effective_route(supply_point)
                biller = getattr(route, "biller", None)
                    
                period_type = biller.period_type if biller else 'trimestral'
                PERIOD_MONTHS_MAP = {
                    'trimestral': 90,
                    'semestral': 180,
                    'bimestral': 60,
                    'quadrimestral': 120,
                    'anual': 360,
                    'mensual': 30,
                }
                period_days = PERIOD_MONTHS_MAP[period_type]
                period_months = period_days / 30
                
                invoice = generate_consumption_invoice_multiple(contract, readings, title, custom_refactor_token, is_budget=True, extra_payment_data=payment_data, period_months=period_months, billing=billing, billing_batch=billing_batch)
            else:
                origin = None
                origin_id = selected_custom.get("origin")
                if origin_id is not None:
                    # Un 400 no desfà la transacció: sense el rollback, el pressupost
                    # que s'està regenerant (redo_budget) ja s'hauria esborrat.
                    try:
                        origin = ProductOrigin.objects.get(id=origin_id)
                    except (ProductOrigin.DoesNotExist, ValueError, TypeError):
                        transaction.set_rollback(True)
                        return Response({'error': 'L\'origen seleccionat no existeix.'}, status=status.HTTP_400_BAD_REQUEST)
                    if origin.token == ConfigProject.objects.get(token='origin_reading_token').value:
                        transaction.set_rollback(True)
                        return Response({'error': 'L\'origen d\'aigua només es pot fer servir en la facturació per lectures.'}, status=status.HTTP_400_BAD_REQUEST)
                invoice = generate_empty_invoice(contract, None, person, title, payment_data, exploitation, billing=billing, billing_batch=billing_batch, origin=origin, refactor_invoice=custom_refactor_token)

        if not invoice:
            if readings is not None and len(readings) > 0 and readings[0] and readings[0].consumption_days < 0:
                return Response({'error': 'No se ha podido generar el documento. La lectura anterior es posterior a la lectura actual (comparar la lectura con la creación del contrato)'}, status=status.HTTP_400_BAD_REQUEST)
            
            error_msg = 'No se ha podido generar el documento.'
            if not readings or len(readings) == 0:
                error_msg += ' No s\'han proporcionat lectures per facturar.'
            else:
                error_msg += ' És possible que no s\'hagin generat línies de factura (comprovi els preus del contracte).'
                
            return Response({'error': error_msg}, status=status.HTTP_400_BAD_REQUEST)

        if not holder and previous_holder and is_budget and invoice.person_id != previous_holder.id:
            holder = previous_holder
        if holder and is_budget:
            try:
                apply_holder_to_budget(invoice, holder)
            except ValueError:
                transaction.set_rollback(True)
                return Response({'error': 'El titular només es pot canviar en un pressupost no confirmat.'}, status=status.HTTP_400_BAD_REQUEST)

        disconnect_payment_signals()
        # La data d'emissió no és personalitzable: sempre avui.
        invoice.issue_date = today_issue_date()
        if due_date_provided:
            invoice.due_date = due_date
        if send_at_provided:
            invoice.send_at = send_at

        invoice.save()
        reconnect_payment_signals()
        invoice_serialized = InvoiceFullSerializer(invoice).data
        
        return Response({'invoice': invoice_serialized}, status=status.HTTP_200_OK)

    def updatePaymentBudget(self, redo_budget, payment_type, payment_bank, company_bank, electronic_data):
        try:
            payment_type_instance = PaymentType.objects.get(id = payment_type)
            payment_bank_instance = PersonBank.objects.get(id = payment_bank) if payment_bank else None
            payment_comp_bank_instance = CompanyBank.objects.get(id = company_bank) if company_bank else None
            iban = None
            swift = None
            if payment_bank_instance:
                iban = payment_bank_instance.iban if payment_bank_instance.iban else None
                swift = payment_bank_instance.swift if payment_bank_instance.swift else None
            if payment_comp_bank_instance:
                iban = payment_comp_bank_instance.iban if payment_comp_bank_instance.iban else None
                swift = payment_comp_bank_instance.swift if payment_comp_bank_instance.swift else None
            budget = Invoice.objects.get(id=redo_budget)
            budget.payment_type = payment_type_instance
            budget.payment_type_final = payment_type_instance.name if payment_type_instance else "Sense pagament configurat"
            budget.payment_type_token_final = payment_type_instance.token if payment_type_instance else "Sense pagament configurat"
            budget.payment_company_bank = payment_comp_bank_instance
            budget.payment_bank = payment_bank_instance
            budget.payment_bank_final = iban
            budget.payment_swift_final = swift
            budget.accounting_office_final = electronic_data.get('accounting_office') if electronic_data and 'accounting_office' in electronic_data else None
            budget.managing_body_final = electronic_data.get('managing_body') if electronic_data and 'managing_body' in electronic_data else None
            budget.processing_unit_final = electronic_data.get('processing_unit') if electronic_data and 'processing_unit' in electronic_data else None
            budget.save()
            return budget
        except:
            raise Exception("Failed to redo_budget")