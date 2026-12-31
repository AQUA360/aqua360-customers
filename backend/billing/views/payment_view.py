from django.utils.translation import gettext
from decimal import Decimal
from django.conf import settings
from django.db import transaction
from django.db.models import OuterRef, Q, Subquery
from django.utils import timezone
from rest_framework.decorators import action
from rest_framework import viewsets, status
from django.utils.translation import gettext as _
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated, DjangoModelPermissions
from rest_framework.pagination import PageNumberPagination
from datetime import datetime
import json

from auth.permissions import PermissionManager
from billing.models import CommitmentDepositStatus, Invoice, InvoiceStatus, Payment, PaymentCommitment, PaymentCommitmentStatus, PaymentMovement, PaymentRemittanceReturn, PaymentStatus, RejectMotive
from billing.serializers.invoice_serializer import InvoiceMinimalSerializer
from billing.serializers.payment_serializer import PaymentListSerializer, PaymentSerializer, PaymentSaveSerializer
from billing.filter.payment_filter import PaymentFilter

from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import OrderingFilter

from billing.utils.commitment_return_service import (
    CommitmentCancelledError, PaymentAlreadyReturnedError, apply_commitment_return, lock_payment_for_return
)
from billing.utils.commitment_deposit_service import (
    get_configured_status, get_configured_token, lock_receipt_deposits, prepare_quota_release, release_quota)
from billing.utils.payment_remittance_lock_service import (
    already_sent_error_message, is_remittance_sent, open_joined_payment_receipt_message,
    quota_receipt_in_open_joined_payment, quota_receipt_in_unsent_remittance, sent_without_outcome,
    unsent_remittance_receipt_message)
from billing.utils.invoice_service import check_paid_invoice_cut_supply_point, invoice_return_charge
from billing.utils.late_payment_service import has_other_pending_payments, is_late_payment_amount, split_late_payment_surcharge
from billing.utils.payment_return_warnings import is_rectified_invoice
from billing.utils.remittance_mark_service import payment_in_pending_remittance
from billing.utils.sepa_accumulated_returns_service import add_return_candidate, apply_accumulated_returns
from billing.utils.sepa_invalid_account_service import get_invalid_account_reject_tokens, handle_invalid_account_return, invalid_account_return_has_changes, is_invalid_account_reject_token
from billing.utils.late_payment_service import has_other_pending_payments, is_late_payment_amount, split_late_payment_surcharge
from billing.utils.payment_service import check_claim_payments_for_paid_invoice, check_paid_claim_requests_for_payments, generate_method_change_rejection_movements, generate_payment_movement, get_sii_invoices, is_paid_by_direct_debit_with_other_method, log_invoice_status, log_payment_status, muted_payment_signals, settle_negative_payment_to_piggy
from coredata.utils.name_utils import generate_token
from documentmanager.utils.main_utils import upload_document
from claimrequest.models import ClaimRequest, ClaimRequestPayment, ClaimRequestStatus, ClaimRequestStep, ClaimRequestTemplate
from contract.models import Contract, PaymentType, PiggyBankMovement
from coredata.models import ConfigProject, PersonPiggyBankMovement
from logger.models import LogCommitmentDepositMovement
import logging
from billing.permissions import PaymentModelPermission
from billing.utils.commitment_piggy_service import get_deposit_balance

logger = logging.getLogger(__name__)

def get_available_balance(payment, contract):
    """Saldo del moneder que cobreix el pagament: el del contracte i, sense
    ell, el de la persona de la sol·licitud de la factura. En un compromís de pagament,
    el del compromís (contracte o persona)."""
    if payment.commitment_deposit_id:
        return get_deposit_balance(payment.commitment_deposit)
    if contract and contract.piggy_bank:
        return Decimal(str(contract.piggy_bank.amount))
    invoice = payment.invoice
    if invoice and (invoice.connection_request or invoice.contract_request):
        request_obj = invoice.connection_request or invoice.contract_request
        person = request_obj.person
        if person and person.piggy_bank:
            return Decimal(str(person.piggy_bank.amount))
    return Decimal('0')


class PaymentOrderingFilter(OrderingFilter):
    def filter_queryset(self, request, queryset, view):
        ordering = self.get_ordering(request, queryset, view)
        if ordering:
            new_ordering = []
            has_status_ordering = False
            for field in ordering:
                if field == 'status':
                    has_status_ordering = True
                    new_ordering.extend(['is_not_pending', 'status__position', 'status_id'])
                elif field == '-status':
                    has_status_ordering = True
                    new_ordering.extend(['-is_not_pending', '-status__position', '-status_id'])
                else:
                    new_ordering.append(field)

            if has_status_ordering:
                from django.db.models import Case, When, Value, IntegerField
                try:
                    pending_token = ConfigProject.objects.get(token='payment_status_pending_token').value
                except Exception:
                    pending_token = '1'
                
                queryset = queryset.annotate(
                    is_not_pending=Case(
                        When(status__token=pending_token, then=Value(0)),
                        default=Value(1),
                        output_field=IntegerField()
                    )
                )
            return queryset.order_by(*new_ordering)
        return queryset


class PaymentViewSet(viewsets.ModelViewSet):
    queryset = Payment.objects.filter(is_active=True)
    serializer_class = PaymentSerializer
    permission_classes = [IsAuthenticated, PaymentModelPermission]
    filterset_class = PaymentFilter
    filter_backends = [DjangoFilterBackend, PaymentOrderingFilter]

    ordering = ['-is_excluded', 'status', '-created_at', 'due_date']

    
    ordering_fields = [
            'id', 'token', 'amount', 'due_date', 'payment_date',
            'reject__name', 'reject__token',
            'status__name', 'status__token', 'status',
            'created_at', 'updated_at',
            'payment_type', 'payment_type_token', 'payment_origin'
        ]

    search_fields = '__all__'

    def get_queryset(self):
        movements = PaymentMovement.objects.filter(
            payment=OuterRef('pk'),
            payment_origin__isnull=False
        ).order_by('-timestamp')
        return super().get_queryset().annotate(
            payment_origin=Subquery(movements.values('payment_origin')[:1])
        )

    def get_serializer_class(self):
        if self.request.method in ['GET']:
            if self.action == 'list':
                return PaymentListSerializer
            return PaymentSerializer
        return PaymentSaveSerializer
    
    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        instance = serializer.instance
        read_serializer = PaymentSerializer(instance)
        headers = self.get_success_headers(read_serializer.data)
        return Response(read_serializer.data, status=status.HTTP_201_CREATED, headers=headers)
    
    def update(self, request, *args, **kwargs):
        partial = kwargs.pop('partial', False)
        instance = self.get_object()
        # "Marcar per remesar": no es pot marcar un pagament que ja és en una remesa pendent d'enviar.
        if (str(request.data.get('is_marked_for_remittance')).upper() == 'TRUE'
                and not instance.is_marked_for_remittance
                and payment_in_pending_remittance(instance)):
            return Response(
                {"error": _("The payment is already in a remittance pending to be sent.")},
                status=status.HTTP_400_BAD_REQUEST,
            )
        # Només es poden marcar per remesar els pagaments amb domiciliació bancària (SEPA).
        if (str(request.data.get('is_marked_for_remittance')).upper() == 'TRUE'
                and not instance.is_marked_for_remittance
                and instance.payment_type_token != 'DIRECT_DEBIT'):
            return Response(
                {"error": _("Only payments with direct debit (SEPA) as payment method can be marked for remittance.")},
                status=status.HTTP_400_BAD_REQUEST,
            )
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        # El valor ja convertit: DRF també llegeix com a cert 1, "yes" o "on"
        if (serializer.validated_data.get('is_marked_for_remittance')
                and not instance.is_marked_for_remittance
                and sent_without_outcome(Payment.objects.filter(pk=instance.pk)).exists()):
            return Response({"error": already_sent_error_message()}, status=status.HTTP_400_BAD_REQUEST)
        self.perform_update(serializer)
        instance = serializer.instance
        read_serializer = PaymentSerializer(instance, context=self.get_serializer_context())
        return Response(read_serializer.data, status=status.HTTP_200_OK, content_type='application/json')
    
    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        with transaction.atomic():
            # Compromís abans que rebut, com els cobraments i els retorns
            lock_receipt_deposits([instance.pk])
            payment = Payment.objects.select_for_update().get(pk=instance.pk)
            blocker = self._delete_blocker(payment)
            if blocker:
                return Response({"detail": blocker}, status=status.HTTP_409_CONFLICT)
            release = (prepare_quota_release(payment)
                       if payment.commitment_deposit_id and not payment.invoice_id else None)
            self.perform_destroy(payment)
            release_quota(release)
        return Response(status=status.HTTP_204_NO_CONTENT)

    def _delete_blocker(self, payment):
        """Motiu pel qual el rebut no es pot esborrar, o None."""
        config = dict(ConfigProject.objects.filter(token__in=[
            'payment_status_paid_token', 'payment_status_piggy_token', 'payment_status_payoff_token',
            'payment_status_returned_token',
        ]).values_list('token', 'value'))
        returned_token = config.pop('payment_status_returned_token', None)
        status_token = payment.status.token if payment.status else None
        # També els moviments: esborrar el rebut se'ls enduria, encara que ara estigui anul·lat o pendent
        moved_to = set(payment.movements.filter(is_active=True).values_list('current_status__token', flat=True))
        was_returned = returned_token and returned_token in {status_token, *moved_to}
        if was_returned or payment.remittances_returns.exists():
            return _("A returned receipt cannot be deleted.")
        if set(config.values()) & {status_token, *moved_to}:
            return _("A collected or settled receipt cannot be deleted.")
        if any(is_remittance_sent(remittance) for remittance in payment.remittances.all()):
            return _("A receipt included in a remittance sent to the bank cannot be deleted.")
        if quota_receipt_in_unsent_remittance(payment):
            return unsent_remittance_receipt_message()
        if quota_receipt_in_open_joined_payment(payment):
            return open_joined_payment_receipt_message()
        # Un rebut nou heretaria el número, i un retorn del banc podria anar al rebut equivocat. El paper d'un
        # agrupat, encara que estigui anul·lat, es pot pagar més tard: cal que el rebut hi continuï constant
        if (payment.commitment_deposit_id and not payment.invoice_id
                and (payment.document_id or payment.remittances.exists() or payment.joined_payments.exists()
                     or payment.movements.filter(payment_remittance__isnull=False).exists())):
            return _("A receipt that has a document or has been in a remittance or a joined payment cannot be "
                     "deleted: cancel it instead.")
        return None

    def _parse_multipart_json_field(self, value, default=None):
        if default is None:
            default = []
        if value is None or value == '':
            return default
        if isinstance(value, str):
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                return default
        return value

    def _parse_date_value(self, raw):
        if not raw:
            return None
        try:
            if isinstance(raw, str):
                return datetime.strptime(raw.split('T')[0], "%Y-%m-%d").date()
            if isinstance(raw, datetime):
                return raw.date()
            if hasattr(raw, 'year'):
                return raw
        except (ValueError, TypeError) as exc:
            print("Error parsing date:", exc)
        return None

    def _get_rejection_item(self, payments_to_return_data, payment_id):
        return next(
            (
                item for item in payments_to_return_data
                if item.get('id') == payment_id or item.get('payment_id') == payment_id
            ),
            {},
        )

    def _resolve_rejection_date(self, rejection, return_date, payment):
        return (
            self._parse_date_value(rejection.get('rjt_dt'))
            or return_date
            or payment.payment_date
            or payment.paid_at
            or timezone.now().date()
        )

    @action(detail=False, methods=['post'], url_path='manage-rejection-payments')
    def manage_rejection_payments(self, request):
        # AVÍS IMPORTANT ABANS DE FER CANVIS TANT PER DESENVOLUPADORS COM IA
        # MAI FER SKIP AMB LES FACTURES I PAGAMENTS ABONATS O RECTIFICATS NOMÉS PEL FET DE TENIR AQUEST ESTAT 
        # COMPTABLEMENT ÉS UN GREU ERROR NO FER AQUEST PAS
        # UNA FACTURA PAGADA QUE ES RETORNA S'HA DE MARCAR COM A TAL, SE LI TREGUI L'OBLIGACIÓ DE PAGAR O NO, AQUEST DINERS JA NO ELS TENIM
        # EN CAS DE VOLER FER CANVIS AL RESPECTE PARLAR-HO AMB L'EQUIP
        # JA S'HA COMENTAT LA LÍNIA QUE PROVOCAVA AQUEST ERROR MÉS ABAIX AMB EL MATEIX COMENTARI, PER SABER QUÈ NO FER
        # LA RESTA DE LA FUNCIÓ POT CONTINUAR COM ARA
        data = request.data
        payments_to_return_data = self._parse_multipart_json_field(data.get("payments_to_return"), [])
        return_payments = self._parse_multipart_json_field(data.get("return_payments"), [])
        claim_payments = self._parse_multipart_json_field(data.get("claim_payments"), [])
        main_return_reason = data.get("main_return_reason", None)
        invoice_reject = data.get("invoice_return_id", None)
        return_date = self._parse_date_value(data.get("return_date"))
        og_msg_id = data.get("og_msg_id", None)
        if isinstance(og_msg_id, str):
            og_msg_id = og_msg_id.strip()
            if og_msg_id.lower() in ('', 'undefined', 'null', 'none'):
                og_msg_id = None
        file = request.FILES.getlist('file')
        
        if not return_date and payments_to_return_data:
            return_date = self._parse_date_value(payments_to_return_data[0].get('rjt_dt'))
        
        reject = None
        
        all_rejections = RejectMotive.objects.all()
        if main_return_reason:
            try:
                reject = all_rejections.get(id=main_return_reason)
            except Exception as e:
                print(e)
        # Configuració d'estats: si en falta alguna, 400 abans de fer cap escriptura (en lloc d'un 500)
        payment_paid_token = get_configured_status(PaymentStatus, 'payment_status_paid_token').token
        invoice_paid_token = get_configured_status(InvoiceStatus, 'invoice_status_paid_token').token
        payment_returned_status = get_configured_status(PaymentStatus, 'payment_status_returned_token')
        payment_cancelled_token = get_configured_status(PaymentStatus, 'payment_status_cancelled_token').token
        # Tokens que llegeixen log_payment_status i generate_payment_movement (ConfigProject.get): han d'existir i ser únics
        get_configured_token('payment_status_piggy_token')
        get_configured_token('payment_status_payoff_token')
        invoice_cancelled_token = ConfigProject.objects.filter(token='invoice_status_cancelled_token').values_list('value', flat=True).first()
        invoice_confirmed_status = get_configured_status(InvoiceStatus, 'invoice_status_confirmed_token')
        invoice_expired_status = get_configured_status(InvoiceStatus, 'invoice_status_expired_token')
        
        payments_to_return_ids = [
            pid
            for p in payments_to_return_data
            for pid in [p.get('id'), p.get('payment_id')]
            if pid is not None
        ]
        payments_to_return = Payment.objects.filter(id__in=payments_to_return_ids)
        invoices_to_update_rejection = []
        returned_payment_ids = set()
        # Retorns per compte invàlid: resultat per pagament (applied / not_applied) i canvis fets
        invalid_account_tokens = get_invalid_account_reject_tokens()
        invalid_account_status = {}
        invalid_account_changes = []
        # Parells (contracte, IBAN) amb retorns nous, per mirar els acumulats un cop aplicats tots
        accumulated_candidates = {}
        # Pagaments retornats dels quals no s'ha tocat el compromís perquè està cancel·lat
        commitment_return_skipped = set()
        
        try:
            remittance_return = None
            # if og_msg_id:
            #     remittance_return = PaymentRemittanceReturn.objects.filter(token=og_msg_id).first()
            if not remittance_return:
                remittance_return = PaymentRemittanceReturn.objects.create(
                    token=og_msg_id if og_msg_id else generate_token(PaymentRemittanceReturn),
                    return_date=return_date,
                    returned_by=request.user,
                )
        except Exception as e:
            print(e)
            remittance_return = None
        
        document = None
        
        if file and remittance_return:
            try:
                service = settings.DOCUMENT_MANAGER_SERVICES.get("billing")
                document = upload_document(file[0], 'REBUTS', 'RETORNS', remittance_return.id, remittance_return.token, '', service, file[0].name.replace(' ', '_').replace('/', '_'), remittance_return.created_at)
            except Exception as e:
                print(e)
        
        if remittance_return:
            remittance_return.payments.set(payments_to_return)
            remittance_return.document = document
            remittance_return.save()
        
        for payment in payments_to_return:
            
            
            rejection = self._get_rejection_item(payments_to_return_data, payment.id)
            # rjt_date mai és None (cau a payment_date / paid_at / avui): és la data contra la qual
            # es miren els moviments, per no tenir en compte moviments posteriors al retorn
            rjt_date = self._resolve_rejection_date(rejection, return_date, payment)
            movements_until_return = payment.movements.filter(movement_date__lte=rjt_date)
            last_movement = movements_until_return.order_by('-movement_date', '-timestamp').first()
            # El cobrament que es retorna és l'últim moviment de domiciliació cobrat; el payment_type
            # actual del pagament no serveix, perquè canvia si després es cobra per una altra via
            direct_debit_movement = movements_until_return.filter(
                payment_type__token='DIRECT_DEBIT',
                current_status__token=payment_paid_token,
            ).order_by('-movement_date', '-timestamp').first()
            if last_movement:
                is_direct_debit_return = direct_debit_movement is not None
            else:
                # Pagaments històrics sense moviments: només es pot mirar el tipus del pagament
                is_direct_debit_return = payment.payment_type_token == 'DIRECT_DEBIT'

            if is_direct_debit_return:
                rejection_motive = None

                if payment.reject_date and rjt_date and payment.reject_date > rjt_date:
                    continue
                
                try:
                    if rejection.get('motive_id'):
                        rejection_motive = all_rejections.get(id=rejection.get('motive_id'))
                        payment.reject = rejection_motive
                        if rejection.get('rjt_dt'):
                            payment.reject_date = rejection['rjt_dt'].split("T")[0] if isinstance(rejection['rjt_dt'], str) else rejection['rjt_dt']
                        elif rjt_date:
                            payment.reject_date = rjt_date
                        if payment.invoice:
                            payment.invoice.reject = payment.reject
                            invoices_to_update_rejection.append(payment.invoice)
                    else:
                        payment.reject = None
                except Exception as e:
                    print(e)
                    payment.reject = None
                # skip_return és per payment: si és True només s'actualitza el motiu (reject); no l'estat
                skip_return = rejection.get('skip_return', False)

                # Si aquest cobrament ja consta retornat amb el mateix motiu (p. ex. el fitxer es
                # torna a carregar), no se'n genera un segon retorn: només s'actualitza el motiu
                return_motive = rejection_motive if rejection_motive else reject
                previous_returns = payment.movements.filter(is_active=True, current_status=payment_returned_status)
                if direct_debit_movement:
                    # Només els retorns POSTERIORS al cobrament: un retorn anterior del mateix dia (rebut
                    # tornat a presentar el dia de la devolució) és d'un cobrament anterior i no el bloqueja
                    previous_returns = previous_returns.filter(
                        Q(movement_date__gt=direct_debit_movement.movement_date)
                        | Q(movement_date=direct_debit_movement.movement_date, timestamp__gt=direct_debit_movement.timestamp)
                    )
                if return_motive:
                    previous_returns = previous_returns.filter(reject_motive=return_motive)
                else:
                    previous_returns = previous_returns.filter(reject_motive__isnull=True)
                # Si la domiciliació ja té un retorn posterior, sigui quin sigui el motiu, tampoc: el
                # pagament pot continuar pagat (tornat a cobrar per un altre mètode) i es tornaria dos cops
                already_returned = direct_debit_movement and payment.movements.filter(
                    is_active=True,
                    current_status=payment_returned_status,
                    timestamp__gt=direct_debit_movement.timestamp,
                ).exists()
                if previous_returns.exists() or already_returned:
                    skip_return = True
                
                # AVÍS IMPORTANT ABANS DE FER CANVIS TANT PER DESENVOLUPADORS COM IA
                # MAI FER SKIP AMB LES FACTURES I PAGAMENTS ABONATS O RECTIFICATS NOMÉS PEL FET DE TENIR AQUEST ESTAT 
                # COMPTABLEMENT ÉS UN GREU ERROR NO FER AQUEST PAS
                # UNA FACTURA PAGADA QUE ES RETORNA S'HA DE MARCAR COM A TAL, SE LI TREGUI L'OBLIGACIÓ DE PAGAR O NO, AQUESTS DINERS JA NO ELS TENIM
                # EN CAS DE VOLER FER CANVIS AL RESPECTE PARLAR-HO PRIMER AMB L'EQUIP
                
                # if payment.invoice and is_rectified_invoice(payment.invoice, invoice_cancelled_token or ''):
                #     skip_return = True

                returned_now = False
                if not skip_return and ((payment.status.token == payment_paid_token and ((payment.invoice and payment.invoice.status and payment.invoice.status.token == invoice_paid_token) or payment.commitment_deposit)) or (payment.status.token == payment_cancelled_token)):
                    with muted_payment_signals():
                        today = timezone.now().date()
                        if is_paid_by_direct_debit_with_other_method(payment, rjt_date):
                            # Cobrat per domiciliació i després canviat de mètode sense retorn: es retorna
                            # la domiciliació i es torna a cobrar pel mètode actual; la factura queda pagada
                            generate_method_change_rejection_movements(
                                payment, payment_returned_status,
                                rjt_date,
                                direct_debit_movement.payment_bank if direct_debit_movement and direct_debit_movement.payment_bank else payment.payment_bank, request.user,
                                return_motive,
                                payment.remittances.filter(sent_at__isnull=False).order_by('-sent_at').first())
                            payment.reject_date = rjt_date
                            returned_now = True
                        elif not last_movement or last_movement.current_status.token == payment_paid_token:
                            try:
                                with transaction.atomic():
                                    commitment_deposit = None
                                    commitment_statuses = None
                                    if payment.commitment_deposit_id:
                                        # Bloqueja pagament i compromís i en rellegeix l'estat: un retorn manual
                                        # concurrent o un compromís cancel·lat s'aturen aquí, sense escriure res
                                        try:
                                            commitment_deposit, commitment_statuses = lock_payment_for_return(payment)
                                        except CommitmentCancelledError:
                                            # Compromís cancel·lat: el pagament es retorna igualment, però el
                                            # compromís (quotes, saldo, estat) no es modifica; s'avisa a la resposta
                                            commitment_return_skipped.add(payment.id)
                                    movement_date = rjt_date
                                    log_payment_status(payment, payment_returned_status, request.user, movement_date)
                                    generate_payment_movement(
                                        payment, payment_returned_status,
                                        movement_date, 'DIRECT_DEBIT',
                                        direct_debit_movement.payment_bank if direct_debit_movement and direct_debit_movement.payment_bank else payment.payment_bank, request.user,
                                        return_motive,
                                        payment.remittances.filter(sent_at__isnull=False).order_by('-sent_at').first())
                                    if payment.invoice:
                                        log_invoice_status(payment.invoice, invoice_confirmed_status, request.user)
                                    payment.status = payment_returned_status
                                    if rejection.get('rjt_dt'):
                                        payment.reject_date = rejection['rjt_dt'].split("T")[0] if isinstance(rejection['rjt_dt'], str) else rejection['rjt_dt']
                                    payment.save()
                                    returned_payment_ids.add(payment.id)
                                    returned_now = True
                                    if payment.invoice:
                                        payment.invoice.status = invoice_confirmed_status if payment.invoice.due_date > today else invoice_expired_status
                                        payment.invoice.save()
                                    if commitment_deposit:
                                        apply_commitment_return(payment, commitment_deposit, commitment_statuses)
                            except PaymentAlreadyReturnedError:
                                # Un retorn manual concurrent ja l'ha retornat: no es torna a aplicar
                                returned_payment_ids.discard(payment.id)
                                returned_now = False

                returned_iban = (
                    direct_debit_movement.payment_bank
                    if direct_debit_movement and direct_debit_movement.payment_bank else payment.payment_bank
                )
                if returned_now:
                    try:
                        add_return_candidate(accumulated_candidates, payment, returned_iban, return_motive)
                    except Exception:
                        logger.exception("Error en recollir un retorn per als retorns acumulats")

                if return_motive and is_invalid_account_reject_token(return_motive.token, invalid_account_tokens):
                    change = None
                    if returned_now:
                        # Sense deduplicar per IBAN: l'abast és el titular i el contracte de cada pagament, i
                        # tornar-ho a aplicar per al mateix titular no canvia res
                        try:
                            change = handle_invalid_account_return(
                                payment, return_motive, returned_iban, request.user, invalid_account_tokens)
                        except Exception:
                            # El retorn ja s'ha aplicat: si falla la cascada, es deixa constància i es continua
                            logger.exception("Error en treure la domiciliació d'un retorn per compte invàlid")
                            change = None
                    invalid_account_status[payment.id] = 'applied' if change is not None else 'not_applied'
                    if change and invalid_account_return_has_changes(change):
                        invalid_account_changes.append(change)
                
        Payment.objects.bulk_update(payments_to_return, ['reject', 'reject_date'], batch_size=100)
        Invoice.objects.bulk_update(invoices_to_update_rejection, ['reject'], batch_size=100)

        # Després de tots els rebuts del fitxer (cap save() posterior no pot desfer el canvi) i abans
        # de crear les factures de despeses
        accumulated_returns_changes = apply_accumulated_returns(accumulated_candidates, request.user)
        
        return_instances = Payment.objects.filter(id__in=return_payments)
        # La gestio d'impagats es crea amb els pagaments que marca el frontal, pero
        # nomes poden ser-hi els d'aquesta devolucio i els que no estiguin ja en una
        # gestio oberta: si es carreguen diversos fitxers seguits sense recarregar la
        # pagina, la seleccio del fitxer anterior hi pot arribar arrossegada i la
        # gestio nova sortia acumulada (veure SEPAReturnSetup.vue::getRejections).
        claim_instances = Payment.objects.filter(id__in=claim_payments)
        if payments_to_return_ids:
            claim_instances = claim_instances.filter(id__in=payments_to_return_ids)
        # Un pagament que continua pagat (p. ex. tornat a cobrar pel mètode actual) no té res a reclamar
        claim_instances = claim_instances.exclude(status__token=payment_paid_token)
        # Ni els de factures anul·lades i refetes: es reclamaria una factura que ja no és deute
        rectified_invoice_q = Q(invoice__return_token__gt='')
        if invoice_cancelled_token:
            rectified_invoice_q |= Q(invoice__status__token=invoice_cancelled_token)
        claim_instances = claim_instances.exclude(rectified_invoice_q)
        claim_request_open_tokens = list(ConfigProject.objects.filter(
            token__in=['claim_request_status_pending_token', 'claim_request_status_accepted_token']
        ).values_list('value', flat=True))
        if claim_request_open_tokens:
            claim_instances = claim_instances.exclude(
                claim_requests__claim_request__status__token__in=claim_request_open_tokens
            ).distinct()
        invoice_reject_instance = Invoice.objects.filter(id=invoice_reject)
        if invoice_reject_instance.exists():
            invoice_reject_instance.update(reject=reject)
            return_instances = invoice_reject_instance.first().payments.all()
        return_instances = return_instances.filter(id__in=returned_payment_ids)
        processed_invoice_ids = set()
        for return_instance in return_instances:
            try:
                invoice = return_instance.invoice
                if not invoice:
                    continue
                if invoice.parent_invoice:
                    while invoice.parent_invoice:
                        invoice = invoice.parent_invoice
                # El retorn queda registrat, però una factura bloquejada per a impagats no genera despeses
                if invoice.is_unpaid_blocked or return_instance.invoice.is_unpaid_blocked:
                    continue
                if invoice.id in processed_invoice_ids:
                    continue
                processed_invoice_ids.add(invoice.id)
                new_invoice = invoice_return_charge(invoice, 'RECLAMACIÓ DE SERVEI', reject)
                new_invoice.refresh_from_db()
            except Exception as e:
                import traceback
                print(f"Error in manage_rejection_payments for invoice {invoice.id}: {e}")
                traceback.print_exc()
                raise Exception(f"Error while creating return invoices: {e}")
        
        #TODO: CLAIMS
        
        # Les factures bloquejades per a impagats no obren cap gestió
        claim_instances = claim_instances.exclude(invoice__is_unpaid_blocked=True)
        if claim_instances.exists():
            from claimrequest.serializers.claim_request_save_serializer import generate_claim_id
            
            default_template = ClaimRequestTemplate.objects.get(is_default=True)
            
            claim_request = ClaimRequest.objects.create(
                token=generate_claim_id(),
                status=ClaimRequestStatus.objects.get(is_default=True),
                template=default_template,
                user=request.user,
            )
            
            for payment in claim_instances:
                contract = None
                if payment.invoice:
                    contract = payment.invoice.contract
                elif payment.commitment_deposit:
                    contract = payment.commitment_deposit.contract
                ClaimRequestPayment.objects.create(
                    claim_request=claim_request,
                    payment=payment,
                    contract=contract,
                )
        
        
        payments_data = []
        for payment in payments_to_return:
            contract = None
            if payment.contract:
                contract = payment.contract
            if payment.invoice:
                if payment.invoice.contract:
                    contract = payment.invoice.contract
                elif payment.invoice.contract_request:
                    try:
                        contract = Contract.objects.get(contract_request=payment.invoice.contract_request)
                    except Exception as e:
                        print("Error getting contract from contract_request: ", e)
                        contract = None
                elif payment.invoice.contract_termination:
                    contract = payment.invoice.contract_termination.contract
            if payment.commitment_deposit:
                contract = payment.commitment_deposit.contract
            payments_data.append({
                "not_found": False,
                "skip_return": True,
                "holder_name": payment.customer_final,
                "holder_iban": payment.customer_token_final,
                "client_id": None,
                "payment_date": payment.payment_date,
                "amount": payment.amount,
                "motive_id": payment.reject.id if payment.reject else None,
                "motive": payment.reject.name if payment.reject else None,
                "rjt_dt": payment.reject_date,
                "contract": contract.token if contract else None,
                "contract_id": contract.id if contract else None,
                "payment_id": payment.id,
                "payment_token": payment.token,
                "invoice": payment.invoice.serie_final if payment.invoice else None,
                "commitment_deposit": payment.commitment_deposit.token if payment.commitment_deposit else None,
                "holder": None,
                "prev_status": payment.status.name,
                "prev_status_color": payment.status.color,
                "invalid_account_status": invalid_account_status.get(payment.id),
                "commitment_return_skipped": payment.id in commitment_return_skipped,
                "commitment_return_message": (
                    gettext("The payment has not been returned to the commitment because the payment commitment is cancelled; the commitment is not modified.")
                    if payment.id in commitment_return_skipped else None),
            })
        
        
        return Response(
            {"rejections": payments_data, "invalid_account_changes": invalid_account_changes,
             "accumulated_returns_changes": accumulated_returns_changes},
            status=status.HTTP_200_OK)
    
    @action(detail=False, methods=['post'], url_path='manual-payment')
    @transaction.atomic
    def manual_payment(self, request):
        user = request.user
        data = request.data
        payment_id = data.get('id')
        payment_date = data.get('payment_date')
        payment_method = data.get('payment_method', None)
        is_piggy_contract = data.get('is_piggy_contract', False)
        amount = data.get('amount', None)
        
        print("is_piggy_contract: ", is_piggy_contract)
        
        # Es bloqueja el pagament: si l'OV (o una altra pantalla) l'ha cobrat
        # mentrestant, no es torna a registrar el cobrament ni a descomptar el saldo.
        # En un rebut de quota, primer el compromís (mateix ordre que Payment.save)
        locked_deposit_ids = lock_receipt_deposits([payment_id])
        payment = Payment.objects.select_for_update().get(id=payment_id)
        # Si mentrestant ha canviat de compromís, cobrar-lo bloquejaria el nou després del rebut
        # (interbloqueig): es rebutja abans d'escriure res
        if (payment.commitment_deposit_id and not payment.invoice_id
                and payment.commitment_deposit_id not in locked_deposit_ids):
            return Response(
                {"error": "Payment has changed, try again.", "code": "payment_changed"},
                status=status.HTTP_409_CONFLICT,
            )
        try:
            pay_method = PaymentType.objects.get(id=payment_method)
        except:
            pay_method = PaymentType.objects.get(token=payment.payment_type_token)
        # Estats configurats: si en falta algun, 400 abans de fer cap escriptura (l'acció és atòmica)
        paid_status = get_configured_status(PaymentStatus, 'payment_status_paid_token')
        cancelled_status = get_configured_status(PaymentStatus, 'payment_status_cancelled_token')
        paid_status_token = paid_status.token
        status_cancelled_token = cancelled_status.token
        settled_status_tokens = {paid_status_token, status_cancelled_token}
        piggy_status = ConfigProject.objects.filter(token='payment_status_piggy_token').first()
        if piggy_status:
            settled_status_tokens.add(piggy_status.value)
        if payment.status and payment.status.token in settled_status_tokens:
            return Response(
                {"error": "Payment already settled.", "code": "payment_already_settled"},
                status=status.HTTP_409_CONFLICT,
            )
        # Un rebut de quota no es pot cobrar sense data: es rebutja abans de tocar cap moneder
        if payment.commitment_deposit_id and not payment.invoice_id and not payment_date:
            return Response({"error": "Payment date is required."}, status=status.HTTP_400_BAD_REQUEST)
        used_token = status_cancelled_token if payment.invoice and payment.invoice.return_token else paid_status_token
        used_status = cancelled_status if used_token == status_cancelled_token else paid_status
        # Rebut de quota d'un compromís (sense factura): el saldo el descompta Payment.save, no la vista
        is_quota_receipt = bool(payment.commitment_deposit_id and not payment.invoice_id)
        
        # Amb saldo, d'un rebut de quota sempre es cobra l'import del rebut, no el que envia el client
        if amount == None or (is_quota_receipt and pay_method.token == 'BALANCE'):
            amount = payment.amount
        elif (used_token == paid_status_token and pay_method.token != 'BALANCE'
              and is_late_payment_amount(payment, amount) and has_other_pending_payments(payment)):
            # Cobrament amb recàrrec: només es pot dividir si aquest és l'únic rebut per cobrar
            return Response(
                {"error": "Late payment amount requires a single pending payment.", "code": "late_payment_multiple_payments"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        
        invoice = payment.invoice
        if invoice:
            payoff_token = get_configured_token('invoice_status_payoff_token')
            is_negative_non_payoff_invoice = (
                invoice.total_final is not None
                and invoice.total_final < 0
                and (not invoice.status or invoice.status.token != payoff_token)
            )
            if is_negative_non_payoff_invoice and pay_method.token != 'BALANCE':
                return Response(
                    {"error": "Negative invoices must be saved to the piggy bank."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        if payment.amount is not None and payment.amount < 0 and pay_method.token == 'BALANCE':
            # Factura negativa: en comptes de retornar-la per transferència,
            # l'import s'afegeix al saldo del client amb estat payment_status_piggy_token
            # (com el retorn de fiança). Es decideix pel signe del pagament.
            if not payment_date:
                return Response({"error": "Payment date is required."}, status=status.HTTP_400_BAD_REQUEST)
            payment = Payment.objects.select_for_update().get(id=payment.id)
            # Tot el que fa servir settle_negative_payment_to_piggy es resol abans d'escriure res: si en falta
            # alguna cosa, 400 en lloc d'un 500. La config de factura pagada la llegeix sempre el helper;
            # l'estat només quan el pagament té factura.
            piggy_status_token = get_configured_status(PaymentStatus, 'payment_status_piggy_token').token
            if payment.invoice_id:
                get_configured_status(InvoiceStatus, 'invoice_status_paid_token')
            else:
                get_configured_token('invoice_status_paid_token')
            if payment.status and payment.status.token in (paid_status_token, status_cancelled_token, piggy_status_token):
                return Response({"error": "Payment already settled."}, status=status.HTTP_400_BAD_REQUEST)
            if payment.remittances.filter(sent_at__isnull=True).exists():
                return Response({"error": "Payment belongs to a pending remittance."}, status=status.HTTP_400_BAD_REQUEST)
            try:
                settle_negative_payment_to_piggy(payment, user, payment_date)
            except ValueError as e:
                logger.warning("Failed to add negative payment to balance for payment %s: %s", payment.id, str(e))
                return Response({"error": "Unable to process payment."}, status=status.HTTP_400_BAD_REQUEST)
            if payment.invoice:
                # Reforcem factura pagada: abonar l'import negatiu al saldo liquida la factura.
                with muted_payment_signals():
                    invoice = Invoice.objects.select_for_update().get(pk=payment.invoice_id)
                    paid_invoice_status = get_configured_status(InvoiceStatus, 'invoice_status_paid_token')
                    paid_invoice_token = paid_invoice_status.token
                    update_fields = ['payment_type_final', 'payment_type_token_final']
                    if not invoice.status or invoice.status.token != paid_invoice_token:
                        log_invoice_status(invoice, paid_invoice_status, user)
                        invoice.status = paid_invoice_status
                        update_fields.append('status')
                    invoice.payment_type_final = pay_method.name
                    invoice.payment_type_token_final = pay_method.token
                    invoice.save(update_fields=update_fields)
            serialized_invoices = PaymentSerializer(payment)
            return Response({"payment": serialized_invoices.data}, status=status.HTTP_200_OK)
        elif amount and float(amount) > 0:
            if payment.invoice or payment.commitment_deposit:
                contract = None
                if payment.invoice:
                    if payment.invoice.contract:
                        contract = payment.invoice.contract
                    elif payment.invoice.contract_termination:
                        contract = payment.invoice.contract_termination.contract
                    """ elif payment.invoice.contract_request:
                        try:
                            contract = Contract.objects.get(contract_request=payment.invoice.contract_request)
                        except Exception as e:
                            print(e)
                            contract = None """
                    # CONTRACT REQUEST NOW WORKS WITH PERSON PIGGY BANK
                elif payment.commitment_deposit:
                    contract = payment.commitment_deposit.contract
                
                # El saldo ha de cobrir tot l'import: si no, el pagament quedaria
                # pagat sencer encara que el moneder es quedés a 0.
                if pay_method.token == 'BALANCE' and Decimal(str(amount)) > get_available_balance(payment, contract):
                    return Response({"error": "Insufficient balance."}, status=status.HTTP_400_BAD_REQUEST)

                if pay_method.token == 'BALANCE' and is_quota_receipt:
                    # El moneder (del contracte o de la persona) el descompta Payment.save
                    # (via PaymentCommitmentSaveSerializer). Aquí no, o es descomptaria dues vegades.
                    pass
                elif contract and contract.piggy_bank and pay_method.token == 'BALANCE':
                    try:
                        piggy_bank = contract.piggy_bank
                        piggy_bank.amount = float(piggy_bank.amount) - float(amount)
                        if piggy_bank.amount < 0:
                            piggy_bank.amount = 0
                        piggy_bank.save()
                        PiggyBankMovement.objects.create(
                            token=generate_token(PiggyBankMovement),
                            piggy_bank=piggy_bank,
                            amount=float(amount),
                            is_positive=False,
                            movement_date=payment_date,
                            payment=payment,
                        )
                    except Exception as e:
                        print(e)
                elif payment.invoice and (payment.invoice.connection_request or payment.invoice.contract_request) and pay_method.token == 'BALANCE':
                    person = payment.invoice.connection_request.person if payment.invoice.connection_request else payment.invoice.contract_request.person if payment.invoice.contract_request else None
                    if person and person.piggy_bank:
                        try:
                            piggy_bank = person.piggy_bank
                            piggy_bank.amount = float(piggy_bank.amount) - float(amount)
                            if piggy_bank.amount < 0:
                                piggy_bank.amount = 0
                            piggy_bank.save()
                            PersonPiggyBankMovement.objects.create(
                                token=generate_token(PersonPiggyBankMovement),
                                person_piggy_bank=piggy_bank,
                                amount=float(amount),
                                is_positive=False,
                                movement_date=payment_date,
                                payment=payment,
                            )
                        except Exception as e:
                            print(e)
            else:
                raise Exception("Piggy bank not found for manual payment")
        
        og_status = payment.status
        payment.status = used_status
        payment.payment_type = pay_method.name
        payment.payment_type_token = pay_method.token
        payment.payment_date = payment_date
        payment.paid_at = payment_date
        payment.save()
        payment.refresh_from_db()
        if payment.movements.count() == 0 or payment.movements.order_by('-movement_date').first().movement_date != payment.payment_date:
            new_status = paid_status
            payment.status = og_status
            log_payment_status(payment, new_status, user, payment.payment_date, payment.payment_type_token)
            generate_payment_movement(
                payment, new_status, 
                payment.payment_date, payment.payment_type_token, 
                payment.payment_bank, user,
                None, 
                payment.remittances.filter(sent_at__isnull=False).order_by('-sent_at').first()
                )
        # Cobrament amb el segon codi de barres (import amb recàrrec): el recàrrec va a un segon rebut
        if used_token == paid_status_token and pay_method.token != 'BALANCE':
            split_late_payment_surcharge(
                payment, request.data.get('amount', None), payment.payment_date,
                pay_method.name, pay_method.token, user)
        if payment.invoice:
            with muted_payment_signals():
                payment.invoice.payment_type_final = pay_method.name
                payment.invoice.payment_type_token_final = pay_method.token
                payment.invoice.save()
                payment.invoice.refresh_from_db()
                if used_token == paid_status_token:
                    check_claim_payments_for_paid_invoice(payment.invoice, user)
                    check_paid_invoice_cut_supply_point(payment.invoice, user)
        if used_token == paid_status_token:
            check_paid_claim_requests_for_payments([payment])
        serialized_invoices = PaymentSerializer(payment)
        return Response({"payment": serialized_invoices.data}, status=status.HTTP_200_OK)
    
    @action(detail=False, methods=['post'], url_path='sii-invoices')
    def manage_claim_payments(self, request):
        data = request.data
        sii_invoices = get_sii_invoices(data)
        serialized_invoices = InvoiceMinimalSerializer(sii_invoices, many=True)
        return Response({"invoices": serialized_invoices.data}, status=status.HTTP_200_OK)
        
    @action(detail=False, methods=['get'], url_path='permissions')
    def permissions(self, request):
        pk = request.query_params.get('id')
        if pk:
            from django.contrib.auth.models import Group
            user_permissions = PermissionManager.get_model_permissions(request.user, 'group', 'auth')
            if not user_permissions['can_view'] or not user_permissions['can_change'] or not request.user.is_superuser:
                return Response( None, status=status.HTTP_403_FORBIDDEN )
            group = Group.objects.filter(id=pk).first()
            if not group:
                return Response( None, status=status.HTTP_404_NOT_FOUND )
            group_permissions = PermissionManager.get_model_group_permissions(group, 'payment')
            return Response(group_permissions, status=status.HTTP_200_OK)
        permissions = PermissionManager.get_model_permissions(request.user, 'payment', 'billing')
        return Response(permissions, status=status.HTTP_200_OK)
        
    @action(detail=True, methods=['post'], url_path='regenerate-pdf')
    def regenerate_pdf(self, request, pk=None):
        from billing.utils.payment_pdf_service import generate_report_payment_pdf
        from django.core.files.storage import default_storage
        from django.core.files.base import ContentFile
        import threading
        import uuid
        import traceback

        payment = self.get_object()
        
        # Actualitzem la data si es rep pel paràmetre 'date'
        date_param = request.query_params.get('date')
        if date_param:
            try:
                # S'espera format YYYY-MM-DD
                new_date = datetime.strptime(date_param, '%Y-%m-%d').date()
                payment.due_date = new_date
                payment.payment_date = new_date
                payment.save()
            except (ValueError, TypeError):
                pass

        try:
            document, signed_pdf_buffer = generate_report_payment_pdf(payment, request)
            payment.document = document
            payment._skip_signal = True
            payment.save()
            
            # Save a temporary copy for the frontend to download (pattern that works for the user due to CORS)
            now_date = timezone.now().date()
            # Simplifiquem el nom del fitxer per evitar caràcters estranys del token
            safe_token = payment.token.replace('/', '').replace(' ', '_')
            temp_filename = f"{now_date.strftime('%m%d')}_{safe_token}_{uuid.uuid4().hex[:6]}.pdf"
            temp_rel_path = f"tmp/payment_docs/{temp_filename}"
            
            signed_pdf_buffer.seek(0)
            saved_path = default_storage.save(temp_rel_path, ContentFile(signed_pdf_buffer.getvalue()))
            file_url = request.build_absolute_uri(default_storage.url(saved_path))

            # Helper to delete file after some time
            def _delete_later(path: str, delay_seconds: int = 60) -> None:
                def _run():
                    try:
                        default_storage.delete(path)
                    except Exception:
                        pass
                t = threading.Timer(delay_seconds, _run)
                t.daemon = True
                t.start()

            _delete_later(saved_path)

            return Response({"pdf_url": file_url}, status=status.HTTP_200_OK)
        except Exception as e:
            logger.exception("Error inesperat")
            traceback.print_exc()
            return Response({"error": gettext("An unexpected error has occurred.")}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    @action(detail=True, methods=['get'], url_path='commitment-payment-method-options')
    def commitment_payment_method_options(self, request, pk=None):
        """Formes de pagament i comptes que es poden triar per canviar la forma de pagament
        d'un rebut pendent d'un compromís, i si ara es pot canviar."""
        from billing.utils.commitment_payment_method_service import (
            CommitmentPaymentMethodError, check_commitment_payment_changeable, error_message,
            get_available_payment_types, get_contract_company_banks, get_contract_person_banks,
            get_deposit_company_banks, get_deposit_person_banks,
        )
        payment = self.get_object()
        error = None
        try:
            check_commitment_payment_changeable(payment)
        except CommitmentPaymentMethodError as e:
            error = error_message(e.code)
        contract = payment.commitment_deposit.contract if payment.commitment_deposit_id else None
        default_person_bank = contract.payment.IBAN_id if contract and contract.payment else None
        return Response({
            'can_change': error is None,
            'error': error,
            'current_payment_type_token': payment.payment_type_token,
            'payment_types': [
                {'id': pt.id, 'name': pt.name, 'token': pt.token}
                for pt in get_available_payment_types()
            ],
            'company_banks': [
                {'id': b.id, 'iban': b.iban, 'swift': b.swift, 'name': b.bank.name if b.bank_id else None}
                for b in (get_deposit_company_banks(payment.commitment_deposit) if payment.commitment_deposit_id else get_contract_company_banks(contract)).select_related('bank')
            ],
            'person_banks': [
                {'id': b.id, 'iban': b.iban, 'swift': b.swift,
                 'person': f"{b.person.name or ''} {b.person.surname or ''}".strip() if b.person_id else None,
                 'is_default': b.id == default_person_bank}
                for b in (get_deposit_person_banks(payment.commitment_deposit) if payment.commitment_deposit_id else get_contract_person_banks(contract)).select_related('person')
            ],
        }, status=status.HTTP_200_OK)

    @action(detail=True, methods=['put'], url_path='change-commitment-payment-method')
    def change_commitment_payment_method(self, request, pk=None):
        """Canvia la forma de pagament d'un rebut pendent d'un compromís i del seu termini,
        sense generar moviments ni canviar-ne l'estat."""
        from billing.utils.commitment_payment_method_service import (
            CommitmentPaymentMethodError, change_commitment_payment_method, error_message,
        )
        payment = self.get_object()
        try:
            payment = change_commitment_payment_method(
                payment.id,
                request.data.get('payment_type_id'),
                request.user,
                person_bank_id=request.data.get('person_bank_id'),
                company_bank_id=request.data.get('company_bank_id'),
            )
        except CommitmentPaymentMethodError as e:
            return Response({'error': error_message(e.code)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({
            'id': payment.id,
            'payment_type': payment.payment_type,
            'payment_type_token': payment.payment_type_token,
            'payment_bank': payment.payment_bank,
            'commitment_term_updated': payment.commitment_term_updated,
        }, status=status.HTTP_200_OK)

    def get_permissions(self):
        if self.action == 'permissions':
            return [IsAuthenticated()]
        return super().get_permissions()