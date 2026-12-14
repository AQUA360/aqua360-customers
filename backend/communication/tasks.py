import time
import uuid
from celery import shared_task, group, current_task
from celery_progress.backend import ProgressRecorder
from datetime import timedelta
from django.conf import settings
from django.utils import timezone, translation
from django.utils.translation import gettext as _, gettext_lazy
from celery import states
from billing.models import Invoice, PaymentRemittance
from billing.utils.payment_pdf_service import generate_report_payment_pdf
from claimrequest.models import ClaimRequest
from communication.models import CANCELLED_STATUS_TOKEN, Communication, CommunicationProcessStatus, CommunicationProcess, CommunicationFile, CommunicationStatus, Message, MessageType
from communication.utils.communication_location import resolve_communication_location
from communication.utils.communication_process_service import finish_process_if_done
from communication.utils.communication_service import create_email_template, handle_communication, reuse_smtp_connections, get_communication_file, validate_letter_contract_companies, invoices_attached_to_email
from coredata.models import ConfigProject
from coredata.utils.name_utils import generate_token
from claimrequest.tasks import generate_claim_document_pdf
from documentmanager.utils.main_utils import upload_document
from notification.models import Notification
from django.core.files.base import ContentFile

from service.models import CompanyConfigEmail

SEND_BATCH_SIZE_TOKEN = 'communication_send_batch_size'
SEND_BATCH_PAUSE_TOKEN = 'communication_send_batch_pause_seconds'
DEFAULT_SEND_BATCH_SIZE = 12
DEFAULT_SEND_BATCH_PAUSE_SECONDS = 30


def _positive_int_config(token, default):
    """Enter positiu de `ConfigProject`; si falta, és buit o no és un enter >= 1, el valor per defecte."""
    config = ConfigProject.objects.filter(token=token).first()
    try:
        value = int(str(config.value).strip()) if config is not None and config.value is not None else None
    except ValueError:
        return default
    return value if value is not None and value >= 1 else default


def get_send_pace():
    """`(comunicacions per tanda, segons d'espera entre tandes)` de l'enviament de comunicacions."""
    return (
        _positive_int_config(SEND_BATCH_SIZE_TOKEN, DEFAULT_SEND_BATCH_SIZE),
        _positive_int_config(SEND_BATCH_PAUSE_TOKEN, DEFAULT_SEND_BATCH_PAUSE_SECONDS),
    )


@shared_task
def send_communications_task(process_id=None, communication_ids=None, batch_size=None, only_returned=False):
    # Sense `batch_size` explícit, el ritme es llegeix de la configuració a cada tanda: un canvi
    # (p. ex. per ajustar-se als límits del proveïdor) s'aplica també als processos en curs.
    default_batch_size, pause_seconds = get_send_pace()
    current_batch_size = batch_size or default_batch_size
    try:
        try:
            pending_status = CommunicationStatus.objects.get(is_default=True)
        except CommunicationStatus.DoesNotExist:
            print("Error: No default CommunicationStatus found. Cannot process communications.")
            return {"status": "error", "message": "No default CommunicationStatus found"}
        
        try:
            rejected_token = ConfigProject.objects.get(token='communication_status_rejected_token').value
        except Exception as e:
            rejected_token = '-2'
        
        try:
            comm_sent_token = ConfigProject.objects.get(token='communication_status_sent_token').value
        except Exception as e:
            comm_sent_token = '2'
        status_rejected = CommunicationStatus.objects.get(token=rejected_token)
        
        if process_id:
            try:
                process = CommunicationProcess.objects.get(id=process_id)
            except CommunicationProcess.DoesNotExist:
                print(f"Error: Process with id {process_id} not found.")
                return {"status": "error", "message": f"Process with id {process_id} not found"}
            communications = process.communications.all().exclude(type_tokens="letter")
            # If we received a restricted list of IDs, only work on that subset
            if communication_ids is not None:
                communications = communications.filter(id__in=communication_ids)
            if only_returned:
                communications = communications.filter(status=status_rejected).distinct()
            else:
                communications = communications.filter(status=pending_status).distinct()
        else:
            if communication_ids is None:
                communications = Communication.objects.none()
            else:
                communications = Communication.objects.filter(id__in=communication_ids).exclude(type_tokens="letter")
                if only_returned:
                    communications = communications.filter(status=status_rejected).distinct()
                else:
                    communications = communications.filter(status=pending_status).distinct()

        if (not communications.exists() or len(communications) == 0) and communication_ids is not None:
            communications = Communication.objects.filter(id__in=communication_ids).exclude(type_tokens="letter").exclude(status__token=comm_sent_token).distinct()
            if only_returned:
                communications = communications.filter(rejection_reason__isnull=False)

        # Get a batch of communications
        batch = communications[:current_batch_size]

        # Process each communication in the batch
        with reuse_smtp_connections():
            for comm in batch:
                try:
                    comm_types = comm.type_tokens.split(',') if comm.type_tokens else []
                    if comm_types:
                        handle_communication(comm, comm_types)
                except Exception as e:
                    print(f"Error sending communication: {str(e)}")
                    continue

        # Determine remaining communications:
        # - If we were given an explicit list of IDs, walk that list.
        # - Otherwise (first process-based run), derive IDs from the current queryset.
        # if communication_ids is not None:
        #     ids_list = list(communication_ids)
        # else:
        ids_list = list(communications.values_list("id", flat=True))

        processed_ids = [comm.id for comm in batch]
        remaining_ids = [cid for cid in ids_list if cid not in processed_ids]
        remaining_count = len(remaining_ids)

        # Schedule next batch if there are more communications
        if remaining_count > 0:
            try:
                if process_id:
                    # Pass the remaining IDs so subsequent runs only see not-yet-processed communications
                    send_communications_task.apply_async(
                        args=[process_id, remaining_ids, batch_size],
                        kwargs={"only_returned": only_returned},
                        countdown=pause_seconds,
                    )
                else:
                    send_communications_task.apply_async(
                        args=[None, remaining_ids, batch_size],
                        kwargs={"only_returned": only_returned},
                        countdown=pause_seconds,
                    )
            except Exception as e:
                print(f"Error scheduling next batch: {str(e)}")
        else:
            if process_id:
                try:
                    notification_save = {
                        "token": uuid.uuid4(),
                        "name": "Comunicacions enviades",
                        "description": "Totes les comunicacions s'han enviat correctament",
                        "module": "communication",
                        "entity": "process-communications",
                        "object_id": process_id,
                        "is_active": True,
                    }
                    Notification.objects.create(**notification_save)
                    try:
                        # Si s'ha anul·lat mentre s'enviava, es queda anul·lat
                        if not finish_process_if_done(process) and process.status.token != CANCELLED_STATUS_TOKEN:
                            status_current_token = ConfigProject.objects.get(
                                token="communication_process_status_current_token"
                            ).value
                            process.status = CommunicationProcessStatus.objects.get(token=status_current_token)
                            process.save()
                    except (ConfigProject.DoesNotExist, CommunicationProcessStatus.DoesNotExist) as e:
                        print(f"Error updating process status: {str(e)}")
                except Exception as e:
                    print(f"Error creating notification or updating process: {str(e)}")

        return {
            "status": "success",
            "processed": len(batch),
            "total": len(communications),
            "remaining": remaining_count,
        }
        
    except Exception as e:
        return {"status": "error", "message": str(e)} 

@shared_task
def generate_single_file_task(comm_file_id, parent_task_id=None):
    try:
        comm_file = CommunicationFile.objects.get(id=comm_file_id)
        n_file = get_communication_file(comm_file_id)
        if n_file:
            comm_file.file = n_file
            comm_file.save()
            
            if parent_task_id:
                parent_result = generate_files_task.AsyncResult(parent_task_id)
                if parent_result.ready():
                    all_subtasks = [generate_single_file_task.AsyncResult(task_id) for task_id in parent_result.children]
                    if all(task.state == states.SUCCESS for task in all_subtasks):
                        # Create notification when all files are generated
                        notification_save = {
                            'token': uuid.uuid4(),
                            'name': "Documents generats",
                            'description': f"Tots els documents ({len(all_subtasks)}) s'han generat correctament",
                            'module': 'communication',
                            'entity': 'communications',
                            'object_id': comm_file.communication.id,
                            'is_active': True
                        }
                        Notification.objects.create(**notification_save)
            
            return {
                "status": "success",
                "communication_file_id": comm_file_id,
                "communication_id": comm_file.communication.id,
            }
        else:
            return {
                "status": "error",
                "communication_file_id": comm_file_id,
                "message": "Communication file not found"
            }
    except Exception as e:
        return {
            "status": "error",
            "communication_file_id": comm_file_id,
            "message": str(e)
        }

@shared_task
def generate_files_task(communication_ids):
    print(f"[generate_files_task] Generating files for communications {communication_ids}")
    try:
        communications = Communication.objects.filter(id__in=communication_ids)
        print(f"[generate_files_task] Communications found: {communications.count()}")

        for communication in communications:
            validate_letter_contract_companies(communication)
        
        # CHECK IF COMMS ALREADY HAD LETTER FILES
        # Nomes les cartes de les comunicacions que s'estan regenerant: sense el filtre
        # per comunicacio es desactivaven totes les cartes de la base de dades.
        existing_comm_files = CommunicationFile.objects.filter(
            is_letter=True, communication__in=communications
        )
        existing_comm_files.update(is_active=False)
        
        com_files = [
            CommunicationFile(
                token=generate_token(CommunicationFile, offset=counter),
                communication=comm,
                file=None,
                is_letter=True,
            ) for counter, comm in enumerate(communications)
        ]
        print(f"[generate_files_task] Communication files created: {com_files}")
        created_files = CommunicationFile.objects.bulk_create(com_files)
        
        task_id = current_task.request.id if current_task else None
        print(f"[generate_files_task] Task id: {task_id}")
        
        file_tasks = []
        print(f"[generate_files_task] File tasks created: {file_tasks}")

        for comm_file in created_files:
            print(f"Generating file for communication {comm_file.communication.id}")
            subtask = generate_single_file_task.s(comm_file.id, task_id)
            file_tasks.append(subtask)
        if len(created_files) == len(communications):
            status_default = CommunicationStatus.objects.get(is_default=True)
            status_files_created = CommunicationStatus.objects.get(token=ConfigProject.objects.get(token='communication_process_status_files_created_token').value)
            communication_processes = CommunicationProcess.objects.filter(communications__in=communications)
            communication_processes.update(status=status_files_created)
            
        # Execute tasks as a group
        group(file_tasks).apply_async()
        
        return {
            "status": "success",
            "total_files": len(created_files),
            "message": "File generation tasks started"
        }
        
    except Exception as e:
        return {"status": "error", "message": str(e)}

@shared_task(bind=True)
def regenerate_communication_documents_task(self, communication_ids):
    """Regenera la carta i les factures de les comunicacions; els antics queden com a històric."""
    from communication.utils.regenerate_documents_service import regenerate_communication_documents

    def on_progress(current, total):
        self.update_state(state='PROGRESS', meta={'current': current, 'total': total})

    return regenerate_communication_documents(communication_ids, on_progress=on_progress)

@shared_task
def check_send_date():
    try:
        pending_status = CommunicationStatus.objects.get(is_default=True)
        communications = Communication.objects.filter(due_date__lte=timezone.now(), is_active=True, status=pending_status)
        #send communications task
        communication_ids = list(communications.values_list('id', flat=True))
        send_communications_task.delay(None, communication_ids)
        
        notification_save = {
        'token': uuid.uuid4(),
        'name': f"Comunicacions enviades",
        'description': f"{len(communications)} comunicacions enviades al {timezone.now().strftime('%d/%m/%Y')}",
        'module': 'communication',
        'entity': 'communication',
        'object_id': None,
        'is_active': True
        }
        notification = Notification.objects.create(**notification_save)
        
        return {
            "status": "success",
            "total_communications": len(communications)
        }
    except Exception as e:
        return {"status": "error", "message": str(e)} 

CLAIM_ATTACHED_DOCUMENTS_TOKEN = 'claim_attached_documents'
CLAIM_ATTACH_INVOICES = 'invoices'
CLAIM_ATTACH_PAYMENT_SLIPS = 'payment_slips'


def get_claim_attached_documents():
    """Documents que s'adjunten a les comunicacions d'impagats, a més del document del pas
    (que es tria a la plantilla de missatge): `invoices`, `payment_slips`, tots dos separats
    per comes o cap (valor buit). Sense configuració, tots dos."""
    config = ConfigProject.objects.filter(token=CLAIM_ATTACHED_DOCUMENTS_TOKEN).first()
    if config is None or config.value is None:
        return {CLAIM_ATTACH_INVOICES, CLAIM_ATTACH_PAYMENT_SLIPS}
    return {value.strip().lower() for value in config.value.split(',') if value.strip()}


def _create_claim_step_communication_file(
    claim_request,
    contract,
    comm,
    service,
    counter,
    attach_claim_documents,
    joined_payment_id=None,
):
    """Generate the claim-step PDF, archive it on the communication, and
    optionally send it with the communication, by email or by letter. The unpaid
    invoice and payment slip (created separately) are unaffected by
    `attach_claim_documents`.
    """
    if not claim_request.current_step.document_type_id:
        # Pas sense tipus de document (p. ex. només genera ordre): no hi ha document de pas a adjuntar
        return None
    pdf_args = [claim_request.id, contract.id, claim_request.current_step.id]
    if joined_payment_id is not None:
        pdf_args.append(joined_payment_id)
    result = generate_claim_document_pdf(*pdf_args)
    token = generate_token(CommunicationFile, offset=counter)
    document = upload_document(
        ContentFile(result["pdf_content"]),
        'COMUNICACIO',
        'COMUNICACIO',
        comm.id,
        comm.token,
        '',
        service,
        f"{token}.pdf",
    )
    return CommunicationFile(
        token=token,
        communication=comm,
        file=document,
        attach_to_email=attach_claim_documents,
        attach_to_letter=attach_claim_documents,
    )

def render_pending_letter_files(communication_ids, on_progress=None):
    """Renderitza les cartes creades sense document.

    A impagats i devolucions SEPA la carta no es pot renderitzar a
    `create_comm_from_persons`: el cos resol `%invoice.*` i les factures no s'adjunten
    fins al pas seguent.
    """
    pending = CommunicationFile.objects.filter(
        communication_id__in=communication_ids, is_letter=True, file__isnull=True, is_active=True
    )
    total = pending.count() if on_progress else 0
    last_report = 0.0
    for current, comm_file in enumerate(pending, start=1):
        try:
            comm_file.file = get_communication_file(comm_file.id)
            comm_file.save()
        except Exception as e:
            print(f"Error rendering letter for communication file {comm_file.id}: {str(e)}")
        # Com a molt una escriptura de progrés per segon.
        if on_progress and (time.monotonic() - last_report >= 1.0 or current == total):
            last_report = time.monotonic()
            on_progress(current, total)

@shared_task
def generate_claim_document_pdf_task(communication_ids, process_id, progress_recorder=None, progress_start=70, progress_end=90, claim_id = None, attach_claim_documents=True):
    try:
        service = settings.DOCUMENT_MANAGER_SERVICES.get("communication")
        attached_documents = get_claim_attached_documents()
        claim_com_files = []
        counter = 0
        communications = Communication.objects.filter(id__in=communication_ids)
        process = CommunicationProcess.objects.get(id=process_id)
        
        claim_request = ClaimRequest.objects.get(id=claim_id) if claim_id else ClaimRequest.objects.get(current_step__communication_process=process, current_step__is_completed=False)
        if not claim_request.current_step.document_type_id:
            # Pas sense document (p. ex. només genera ordre): no s'hi adjunta res
            attached_documents = set()
        
        # Count total contracts to process
        total_contracts = sum(comm.contracts.count() for comm in communications)
        processed_contracts = 0
        print(f"Total contracts: {total_contracts}")
        # make limit here 2 months forward from today
        limit_date = timezone.now() + timedelta(days=60)
        email_token = ConfigProject.objects.get(token='message_type_email_token').value
        for comm in communications:
            print(f"Communication: {comm.id}")
            invoice_attached_to_comm = False
            for contract in comm.contracts.all():
                # Collect all invoices for this claim_request/contract pair
                claim_payments = claim_request.payments.filter(contract=contract, is_excluded=False).select_related("payment__invoice")
                joined_payments = claim_request.joined_payments.filter(contract=contract).values_list('id', flat=True)
                add_joined_payments = bool(
                    joined_payments.exists()
                    and claim_request.current_step.step_template.group_payments
                )

                if not claim_payments.exists():
                    print(f"No ClaimRequestPayment found for contract {contract.id}")
                # Les factures es vinculen sempre: el cos del missatge resol %invoice.*
                invoices = Invoice.objects.filter(payments__in=claim_payments.values('payment')).distinct()
                if invoices.exists():
                    comm.invoices.add(*invoices)
                    invoice_attached_to_comm = True
                for cr_payment in claim_payments:
                    payment = getattr(cr_payment, "payment", None)
                    invoice = getattr(payment, "invoice", None)
                    if CLAIM_ATTACH_INVOICES in attached_documents:
                        if invoice and getattr(invoice, "invoice_file", None):
                            claim_com_files.append(
                                CommunicationFile(
                                    token=generate_token(CommunicationFile, offset=counter),
                                    communication=comm,
                                    file=invoice.invoice_file,
                                )
                            )
                            counter += 1
                        else:
                            print(f"NO INVOICE FILE FOUND for ClaimRequestPayment {cr_payment.id}")
                    # Amb pagaments agrupats el full de pagament és el document agrupat del pas
                    if (
                        CLAIM_ATTACH_PAYMENT_SLIPS in attached_documents
                        and payment
                        and not cr_payment.claim_step
                        and not add_joined_payments
                    ):
                        try:
                            payment_file, _unused = generate_report_payment_pdf(payment, None, limit_date = limit_date)
                            claim_com_files.append(
                                CommunicationFile(
                                    token=generate_token(CommunicationFile, offset=counter),
                                    communication=comm,
                                    file=payment_file,
                                )
                            )
                            counter += 1
                        except Exception as e:
                            print(f"Error generating payment PDF: {str(e)}")

                joined_payment_ids = joined_payments if add_joined_payments else [None]
                for joined_payment_id in joined_payment_ids:
                    # Un error en un contracte no ha d'impedir desar els documents de la resta
                    try:
                        claim_file = _create_claim_step_communication_file(
                            claim_request,
                            contract,
                            comm,
                            service,
                            counter,
                            attach_claim_documents,
                            joined_payment_id,
                        )
                    except Exception as e:
                        print(f"Error generating claim step document for contract {contract.id}: {str(e)}")
                        claim_file = None
                    if claim_file:
                        claim_com_files.append(claim_file)
                    counter += 1
                processed_contracts += 1
                
                # Update progress
                if progress_recorder and total_contracts > 0:
                    percent = progress_start + int((processed_contracts / total_contracts) * (progress_end - progress_start))
                    progress_recorder.set_progress(
                        percent, 
                        100, 
                        description=f"Generant documents de reclamació ({processed_contracts}/{total_contracts})"
                    )

            if invoice_attached_to_comm and email_token in comm.type_tokens.split(',') and comm.messages.filter(type__token=email_token).exists():
                create_email_template(comm)

        print(f"Claim com files: {claim_com_files}")
        created_claim_files = CommunicationFile.objects.bulk_create(claim_com_files)
        print(f"Created claim files: {created_claim_files}")
        return {
            "status": "success",
            "total_files": len(created_claim_files),
            "message": "Claim document PDF generation tasks started"
        }
    except Exception as e:
        print(f"Error generating claim document PDF: {str(e)}")
        return {"status": "error", "message": str(e)} 

def _create_sepa_payment_files(communications, payment_ids, include_payment_slip, progress_recorder=None, progress_start=70, progress_end=90):
    """Adjunta a cada comunicació les factures dels rebuts SEPA dels seus contractes
    i, amb `include_payment_slip`, el full de pagament amb codi de barres de cada rebut.
    """
    from billing.utils.joined_payment_service import get_contract_payments

    email_token = ConfigProject.objects.get(token='message_type_email_token').value
    # Mateix termini que el full de pagament de les gestions d'impagats
    limit_date = timezone.now() + timedelta(days=60)
    com_files = []
    counter = 0
    total_contracts = sum(comm.contracts.count() for comm in communications)
    processed_contracts = 0
    for comm in communications:
        attached_invoice_ids = set()
        for contract in comm.contracts.all():
            contract_payments = get_contract_payments(contract.id).filter(
                id__in=payment_ids
            ).select_related('invoice').distinct()
            if not contract_payments.exists():
                print(f"No SEPA payments found for contract {contract.id}")
            for payment in contract_payments:
                invoice = payment.invoice
                if invoice and invoice.id not in attached_invoice_ids:
                    # Vinculada encara que no tingui PDF: el missatge en fa servir les dades
                    comm.invoices.add(invoice)
                    attached_invoice_ids.add(invoice.id)
                    if invoice.invoice_file:
                        com_files.append(CommunicationFile(
                            token=generate_token(CommunicationFile, offset=counter),
                            communication=comm,
                            file=invoice.invoice_file,
                        ))
                        counter += 1
                if include_payment_slip:
                    try:
                        payment_file, _unused = generate_report_payment_pdf(payment, None, limit_date=limit_date)
                        com_files.append(CommunicationFile(
                            token=generate_token(CommunicationFile, offset=counter),
                            communication=comm,
                            file=payment_file,
                        ))
                        counter += 1
                    except Exception as e:
                        print(f"Error generating payment PDF for payment {payment.id}: {str(e)}")
            processed_contracts += 1
            if progress_recorder and total_contracts > 0:
                percent = progress_start + int((processed_contracts / total_contracts) * (progress_end - progress_start))
                progress_recorder.set_progress(
                    percent,
                    100,
                    description=f"Generant documents de devolució ({processed_contracts}/{total_contracts})"
                )
        # El correu es va generar abans d'adjuntar les factures: cal refer-lo perquè resolgui `%invoice.*`
        if attached_invoice_ids and email_token in (comm.type_tokens or '').split(',') and comm.messages.filter(type__token=email_token).exists():
            create_email_template(comm)
    return CommunicationFile.objects.bulk_create(com_files)

@shared_task
def generate_sepa_payments_document_pdf_task(communication_ids, process_id, progress_recorder=None, progress_start=70, progress_end=90, sepa_remittance_id = None):
    try:
        communications = Communication.objects.filter(id__in=communication_ids)
        sepa_remittance = PaymentRemittance.objects.get(id=sepa_remittance_id)
        payment_ids = list(sepa_remittance.payments.values_list('id', flat=True))
        created_sepa_files = _create_sepa_payment_files(
            communications, payment_ids, False, progress_recorder, progress_start, progress_end
        )
        return {
            "status": "success",
            "total_files": len(created_sepa_files),
            "message": "Sepa document PDF generation tasks started"
        }
    except Exception as e:
        print(f"Error generating sepa document PDF: {str(e)}")
        return {"status": "error", "message": str(e)} 

@shared_task
def generate_sepa_return_documents_task(communication_ids, progress_recorder=None, progress_start=70, progress_end=90, sepa_return_id=None):
    """Factura i full de pagament de cada rebut pendent de les devolucions SEPA.

    sepa_return_id pot ser un id o diversos separats per comes.
    """
    from communication.utils.sepa_return_service import get_sepa_return_pending_payments
    try:
        communications = Communication.objects.filter(id__in=communication_ids)
        payment_ids = list(get_sepa_return_pending_payments(sepa_return_id).values_list('id', flat=True))
        created_files = _create_sepa_payment_files(
            communications, payment_ids, True, progress_recorder, progress_start, progress_end
        )
        return {
            "status": "success",
            "total_files": len(created_files),
            "message": "Sepa return documents generated"
        }
    except Exception as e:
        print(f"Error generating sepa return documents: {str(e)}")
        return {"status": "error", "message": str(e)}

@shared_task
def generate_communication_invoice_documents_task(communication_ids):
    try:
        communications = Communication.objects.filter(id__in=communication_ids)
        counter = 0
        files_to_create = []
        for comm in communications:
            has_electronic_inv = True if 'electronic_inv' in comm.type_tokens.split(',') else False
            attach_to_email = invoices_attached_to_email(comm)
            for invoice in comm.invoices.all():
                if not invoice.invoice_file:
                    from billing.views.invoice_pdf_view import generate_report_invoice_pdf
                    generate_report_invoice_pdf(invoice)
                    
                files_to_create.append(CommunicationFile(
                    token=generate_token(CommunicationFile, offset=counter),
                    communication=comm,
                    file=invoice.invoice_file,
                    attach_to_email=attach_to_email,
                ))
                counter += 1
                if has_electronic_inv:
                    xml_file_name = f"{invoice.serie_final.replace('/', '_')}_{invoice.id}.xml"
                    try:
                        from documentmanager.models import Document
                        document_file = Document.objects.filter(
                            entity='REBUTS',
                            field='EFACTURA',
                            entity_id=invoice.id,
                            document_name=xml_file_name
                        ).first()
                    except Exception as e:
                        print(f"Error getting existing document for invoice {invoice.serie_final}: {e}")
                        document_file = None
                    if not document_file:
                        from billing.views.epayment_document_generate_view import generate_xml
                        try:
                            xml_data = generate_xml(None, invoice)  
                        except Exception as e:
                            raise Exception(f"Error generating XML for invoice {invoice.serie_final}: {e}")
                        xml_file = ContentFile(xml_data.encode("utf-8"), name=xml_file_name)
                        document_file = upload_document(xml_file, 'REBUTS', 'EFACTURA', invoice.id, invoice.customer_token_final, '', settings.DOCUMENT_MANAGER_SERVICES.get("billing"), xml_file_name)
                    files_to_create.append(CommunicationFile(
                        token=generate_token(CommunicationFile, offset=counter),
                        communication=comm,
                        file=document_file,
                    ))
                    counter += 1
                    
        created_files = CommunicationFile.objects.bulk_create(files_to_create)
        return {
            "status": "success",
            "total_files": len(created_files),
            "message": "Communication invoice documents generation tasks started"
        }
    except Exception as e:
        return {"status": "error", "message": str(e)} 

@shared_task
def generate_communication_files(communication_ids):
    try:
        communications = Communication.objects.filter(id__in=communication_ids)
        com_files = [
            CommunicationFile(
                token=generate_token(CommunicationFile, offset=counter),
                communication=comm,
                file=None,
            ) for counter, comm in enumerate(communications)
        ]
        created_files = CommunicationFile.objects.bulk_create(com_files)
        for comm_file in created_files:
            generate_single_file_task.delay(comm_file.id)
        return {
            "status": "success",
            "total_files": len(created_files),
            "message": "Communication files generation tasks started"
        }
    except Exception as e:
        return {"status": "error", "message": str(e)}

@shared_task(bind=True)
def process_communication_creation_task(self, process_id, user_id, persons, company_config_id, single_name, msg_tokens, fixed_data, attach_letter, fixed_data_id, message_template_id, attach_invoices, company_config_email_id, attach_claim_documents=True, attach_readings=False, attach_reading_invoices=False, invoice_email_delivery=None):
    """
    Task to handle the full communication creation process with granular progress tracking:
    1. Change status to processing (0-10%)
    2. Create communications from persons (10-40%)
    3. Get communication IDs (40-50%)
    4. Generate communication files and claim documents (50-90%)
    5. Update final status (90-100%)
    """
    progress_recorder = ProgressRecorder(self)
    
    try:
        from communication.models import CommunicationProcessStatus
        from communication.utils.message_service import create_comm_from_persons
        from logger.models import LogCommunicationProcessStatusChange
        from service.models import CompanyConfig
        from django.contrib.auth import get_user_model
        
        User = get_user_model()
        
        # Get instances
        instance = CommunicationProcess.objects.get(id=process_id)
        user = User.objects.get(id=user_id) if user_id else None
        company_config = CompanyConfig.objects.get(id=company_config_id) if company_config_id else None
        company_config_email = CompanyConfigEmail.objects.get(id=company_config_email_id) if company_config_email_id else None
        
        # Save task_id to process
        instance.task_id = self.request.id
        instance.save(update_fields=['task_id'])
        
        # Step 1: Change status to processing (0-10%)
        progress_recorder.set_progress(0, 100, description="Canviant estat a processant")
        
        status_processing = CommunicationProcessStatus.objects.get(
            token=ConfigProject.objects.get(token="communication_process_status_processing_token").value
        )
        LogCommunicationProcessStatusChange.objects.create(
            object=instance,
            previous_status=instance.status,
            current_status=status_processing,
            user=user,
        )
        instance.status = status_processing
        instance.save()
        
        progress_recorder.set_progress(10, 100, description="Estat canviat a processant")
        
        # Step 2: Create communications from persons (10-70%: es la part pesada)
        # Pass progress recorder to track each person being processed
        all_com_files_created = create_comm_from_persons(
            user, persons, instance, company_config, single_name, msg_tokens, fixed_data, attach_letter,
            progress_recorder=progress_recorder, progress_start=10, progress_end=70, 
            message_template_id=message_template_id, attach_invoices=attach_invoices,
            company_config_email=company_config_email, attach_readings=attach_readings,
            attach_reading_invoices=attach_reading_invoices,
            attach_claim_documents=attach_claim_documents,
            invoice_email_delivery=invoice_email_delivery,
        )
        
        # Step 3: Get communication IDs (40-50%)
        progress_recorder.set_progress(70, 100, description="Obtenint IDs de comunicació")
        
        communications = instance.communications.all()
        communication_ids = [comm.id for comm in communications]
        total_communications = len(communication_ids)
        
        progress_recorder.set_progress(70, 100, description=f"IDs obtinguts ({total_communications} comunicacions)")
        
        print(f"Communication IDs: {communication_ids}")
        # Step 4: Generate files and claim documents (50-90%)
        if communication_ids:
            try:
                # Generate communication files inline with progress tracking
                progress_recorder.set_progress(70, 100, description="Generant fitxers de comunicació")
                
                service = settings.DOCUMENT_MANAGER_SERVICES.get("communication")
                com_files = []
                print(f"Fixed data: {fixed_data}")
                """ for counter, comm_id in enumerate(communication_ids):
                    comm = Communication.objects.get(id=comm_id)
                    comm_file = CommunicationFile(
                        token=generate_token(CommunicationFile, offset=counter),
                        communication=comm,
                        file=None,
                        is_letter=True,
                    )
                    com_files.append(comm_file)
                
                created_files = CommunicationFile.objects.bulk_create(com_files) """
                
                # Generate each file with progress tracking (50-70%)
                files_progress_start = 50
                files_progress_end = 70
                files_progress_range = files_progress_end - files_progress_start

                
                
                if fixed_data and fixed_data == 'claimrequest':
                    print(f"Claim request found:")
                    # Generate claim documents (70-80%)
                    claim_result = generate_claim_document_pdf_task(
                        communication_ids,
                        instance.id,
                        progress_recorder=progress_recorder,
                        progress_start=70,
                        progress_end=80,
                        claim_id=fixed_data_id,
                        attach_claim_documents=attach_claim_documents
                    )
                elif fixed_data and fixed_data == 'sepa_return':
                    generate_sepa_return_documents_task(
                        communication_ids,
                        progress_recorder=progress_recorder,
                        progress_start=70,
                        progress_end=80,
                        sepa_return_id=fixed_data_id,
                    )
                elif fixed_data and fixed_data == 'sepa_payments':
                    print(f"sepa_payments found:")
                    # Generate sepa_payments documents (70-80%)
                    billing_result = generate_sepa_payments_document_pdf_task(
                        communication_ids, 
                        instance.id,
                        progress_recorder=progress_recorder,
                        progress_start=70,
                        progress_end=80,
                        sepa_remittance_id=fixed_data_id
                    )
                else:
                    print(f"No claim request found")
                
                    """ if attach_letter:
                        for i, comm_file in enumerate(created_files):
                            n_file = get_communication_file(comm_file.id)
                            if n_file:
                                comm_file.file = n_file
                                comm_file.save() """
                                
                
                # Les cartes pendents es renderitzen aqui, un cop els passos anteriors
                # ja han adjuntat les factures a les comunicacions. Documents 70-80 %, cartes
                # 80-90 %: trams separats perquè el progrés no retrocedeixi.
                def on_letter_progress(current, total):
                    progress_recorder.set_progress(
                        80 + int((current / max(total, 1)) * 10), 100,
                        description=f"Generant cartes ({current}/{total})",
                    )
                render_pending_letter_files(communication_ids, on_progress=on_letter_progress)
                    
            except Exception as e:
                print(f"Error generating files and claim documents: {str(e)}")
                progress_recorder.set_progress(90, 100, description=f"Error en generació de fitxers: {str(e)}")
        status_coms = CommunicationProcessStatus.objects.get(
            token=ConfigProject.objects.get(token='communication_process_status_files_created_token').value
        )
        default_status = CommunicationProcessStatus.objects.get(is_default=True)
        LogCommunicationProcessStatusChange.objects.create(
            object=instance,
            previous_status=instance.status,
            current_status=status_coms if all_com_files_created else default_status,
            user=user,
        )
        instance.status = status_coms if all_com_files_created else default_status
        instance.save()
        with translation.override(settings.LANGUAGE_CODE):
            progress_recorder.set_progress(90, 100, description=_("Finishing process"))
            notification_save = {
                'token': uuid.uuid4(),
                'name': _("Communication process completed"),
                'description': _("Communication process %(token)s completed successfully") % {"token": instance.token},
                'module': 'communication',
                'entity': 'process-communications',
                'object_id': None,
                'is_active': True
            }
            progress_finished_desc = _("Process finished")
        Notification.objects.create(**notification_save)
        progress_recorder.set_progress(100, 100, description=progress_finished_desc)
        
        return {
            "status": "success",
            "process_id": process_id,
            "all_files_created": all_com_files_created,
            "message": "Communication process completed successfully"
        }
        
    except Exception as e:
        # Update status to error or default on failure
        try:
            instance = CommunicationProcess.objects.get(id=process_id)
            status_default = CommunicationProcessStatus.objects.get(is_default=True)
            instance.status = status_default
            instance.save()
        except:
            pass
        return {"status": "error", "message": str(e)} 


@shared_task(bind=True)
def update_communication_messages_task(self, message_id, process_id, type_id):
    progress_recorder = ProgressRecorder(self)
    
    try:
        process = CommunicationProcess.objects.get(id=process_id)
        message = Message.objects.get(id=message_id)
        type_instance = MessageType.objects.get(id=type_id)
        
        communications = message.communications.all()
        total_communications = communications.count()
        
        if total_communications == 0:
            progress_recorder.set_progress(0, 1, description="No communications to update")
            return {
                "status": "success",
                "message": "Message updated successfully",
                "task_id": self.request.id,
                "total_communications": 0
            }
        
        progress_recorder.set_progress(0, total_communications, description="Actualitzant comunicacions")
        
        i = 0
        for comm in communications:
            updated_msg = comm.messages.get(type=type_instance)
            comm.messages.remove(updated_msg)
            comm.messages.add(message)
            comm.save()
            if 'email' in comm.type_tokens.split(','):
                create_email_template(comm)
            
            i += 1
            progress_recorder.set_progress(
                i, 
                total_communications, 
                description=f"Actualitzant comunicacions ({i}/{total_communications})"
            )
        process.updating_messages_task_id = None
        process.save()
        process.refresh_from_db()
        return {
            "status": "success",
            "message": "Message updated successfully",
            "task_id": self.request.id,
            "total_communications": total_communications
        }
        
    except Exception as e:
        return {
            "status": "error",
            "message": str(e),
            "task_id": self.request.id
        } 


@shared_task
def get_communication_process_data(request_data):
    import time
    from communication.views.manage_communication_process_view import (
        filter_by_address,
        filter_by_billing,
        filter_by_claim_request,
        filter_by_communication,
        filter_by_contract,
        filter_by_contract_request,
        filter_by_draft,
        filter_by_fixed_billing,
        filter_by_person,
        filter_by_sepa_remittance,
        filter_by_sepa_return,
        filter_by_supply_cut,
        filter_by_supply_point,
    )

    filter_type = request_data.get('type', None)
    filter_data = request_data.get('filters', None)
    group_same = request_data.get('group_same', [])

    persons = []
    # Persones que queden fora del procés, amb el motiu: sense cap canal dels
    # triats, amb el contracte que no està d'alta, o excloses de la gestió
    # d'impagats. Només les informen els filtres basats en contractes.
    excluded = []
    time_start = time.time()

    if filter_type == 'CONTRACT':
        persons = filter_by_contract(filter_data, group_same, excluded=excluded)
    elif filter_type == 'BILLING':
        persons = filter_by_billing(filter_data, group_same)
    elif filter_type == 'CONTRACTREQUEST':
        persons = filter_by_contract_request(filter_data, group_same)
    elif filter_type == 'ADDRESS':
        persons = filter_by_address(filter_data, group_same)
    elif filter_type == 'PERSON':
        persons = filter_by_person(filter_data, group_same)
    elif filter_type == 'SUPPLYPOINT':
        persons = filter_by_supply_point(filter_data, group_same, excluded=excluded)
    elif filter_type == 'SUPPLYCUT':
        persons = filter_by_supply_cut(filter_data, group_same, excluded=excluded)
    elif filter_type == 'COMMUNICATION':
        persons = filter_by_communication(filter_data, group_same)
    elif filter_type == 'DRAFT':
        persons = filter_by_draft(filter_data, group_same)
    elif filter_type == 'FIXED':
        # Un objecte fixat sempre ha de resoldre's. Si l'entitat no es coneix, la
        # tasca falla en lloc de deixar `persons` buit: una llista buida era
        # indistingible de "no hi ha destinataris" al wizard.
        fixed_filters = {
            'billing': filter_by_fixed_billing,
            'claimrequest': filter_by_claim_request,
            'sepa_payments': filter_by_sepa_remittance,
            'sepa_return': filter_by_sepa_return,
            'supplycut': filter_by_supply_cut,
        }
        entity = (filter_data or {}).get('entity', None)
        fixed_filter = fixed_filters.get(entity, None)
        if fixed_filter is None:
            raise ValueError(f"Unknown fixed_data entity: {entity!r}")
        if fixed_filter in (filter_by_supply_cut, filter_by_claim_request, filter_by_sepa_remittance, filter_by_sepa_return):
            persons = fixed_filter(filter_data, group_same, excluded=excluded)
        else:
            persons = fixed_filter(filter_data, group_same)

    address_type = (filter_data or {}).get('address_type', 'default')
    if filter_type == 'SUPPLYPOINT':
        address_type = 'contract'
    elif filter_type == 'SUPPLYCUT':
        address_type = (filter_data or {}).get('address_type') or 'contract'
    elif filter_type == 'FIXED':
        if entity == 'billing':
            address_type = 'invoice'
        elif entity == 'supplycut':
            address_type = (filter_data or {}).get('address_type') or 'contract'
        else:
            address_type = 'contract'
    for person in persons:
        person['address_type'] = address_type

    time_end = time.time()
    print(f"Time taken: {time_end - time_start} seconds")
    return {"persons": persons, "excluded": excluded}


def _export_communication_postal_code(communication):
    return resolve_communication_location(communication)[0] or ''


def _export_communication_city_name(communication):
    return resolve_communication_location(communication)[1] or ''


COMMUNICATION_EXPORT_COLUMNS = {
    "id": (gettext_lazy("ID"), lambda c: c.id),
    "token": (gettext_lazy("Token"), lambda c: c.token or ''),
    "process_token": (gettext_lazy("Process Token"), lambda c: c.process.token if c.process else ''),
    "person_name": (gettext_lazy("Person Name"), lambda c: f"{c.person.name} {c.person.surname or ''}".strip() if c.person else ''),
    "person_token": (gettext_lazy("Person Token"), lambda c: c.person.token if c.person else ''),
    "status": (gettext_lazy("Status"), lambda c: c.status.name if c.status else ''),
    "used_email": (gettext_lazy("Used Email"), lambda c: c.used_email or ''),
    "used_phones": (gettext_lazy("Used Phones"), lambda c: c.used_phones or ''),
    "used_address": (gettext_lazy("Used Address"), lambda c: c.used_address or ''),
    "postal_code": (gettext_lazy("Postal Code"), _export_communication_postal_code),
    "city_name": (gettext_lazy("City"), _export_communication_city_name),
    "created_at": (gettext_lazy("Created At"), lambda c: c.created_at.strftime('%Y-%m-%d %H:%M:%S') if c.created_at else ''),
    "sent_at": (gettext_lazy("Sent At"), lambda c: c.sent_at.strftime('%Y-%m-%d %H:%M:%S') if c.sent_at else ''),
    "type_names": (gettext_lazy("Type Names"), lambda c: c.type_names or ''),
    "use_type": (gettext_lazy("Use Type"), lambda c: c.use_type.name if c.use_type else ''),
}
COMMUNICATION_EXPORT_DEFAULT_COLUMNS = [
    "id", "token", "process_token", "person_name", "status",
    "used_email", "used_phones", "used_address", "postal_code", "city_name",
    "created_at", "sent_at", "type_names", "use_type",
]


@shared_task
def export_communications_csv_task(query_params):
    try:
        from communication.filters.communication_filter import CommunicationFilter
        from documentmanager.utils.generic_export_service import (
            build_export_csv_bytes, parse_columns_param, resolve_columns,
        )

        base_queryset = Communication.objects.filter(is_active=True).order_by('-created_at', '-status', '-sent_at')
        filterset = CommunicationFilter(data=query_params, queryset=base_queryset)
        queryset = filterset.qs.select_related(
            'person', 'status', 'process', 'use_type',
            'address', 'address__address', 'address__address__city',
        )

        ordering = (query_params or {}).get('ordering')
        if ordering:
            queryset = queryset.order_by(*[o.strip() for o in ordering.split(',') if o.strip()])

        columns = resolve_columns(
            COMMUNICATION_EXPORT_COLUMNS,
            COMMUNICATION_EXPORT_DEFAULT_COLUMNS,
            parse_columns_param(query_params),
        )
        csv_bytes = build_export_csv_bytes(queryset, columns)
        filename = f"communications_export_{timezone.now().strftime('%Y%m%d_%H%M%S')}.csv"
        service = settings.DOCUMENT_MANAGER_SERVICES.get("communication", "hdd")
        document = upload_document(
            file=ContentFile(csv_bytes, name=filename),
            entity="COMMUNICATION",
            field="EXPORT",
            entity_id=0,
            entity_token="COMMUNICATION_EXPORT",
            folder="",
            service=service,
            document_name=filename,
            date=timezone.now(),
        )

        return {
            "status": "success",
            "message": "Communications export generated successfully",
            "document_id": document.id,
            "document_name": filename,
        }
    except Exception as e:
        return {
            "status": "error",
            "message": f"Error generating communications export: {str(e)}",
        }