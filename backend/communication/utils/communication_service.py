import base64
import ipaddress
import logging
import os
import socket
import json
import mimetypes
import re
import smtplib
import threading
from contextlib import contextmanager
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.template.loader import render_to_string
from django.http import JsonResponse
import fitz
from rest_framework import status
from rest_framework.response import Response
from django.core.files.base import ContentFile
from django.utils.html import conditional_escape, escape
from django.utils.safestring import mark_safe
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from io import BytesIO
from urllib.parse import urlparse, unquote
import numpy as np
from PIL import Image
from xhtml2pdf import pisa
from datetime import datetime
from reportlab.platypus import tables as reportlab_tables
from billing.templatetags.billing_filters import format_eu
from django.core.mail import send_mail, EmailMultiAlternatives
from django.core.mail.message import make_msgid
from email.utils import parseaddr
from coredata.utils.test_environment import is_test_env, test_email_recipient
import http.client
from communication.models import CANCELLED_STATUS_TOKEN, Communication, CommunicationFile, CommunicationStatus, MessageType
from contract.serializers.contract_serializer import ContractSerializer
from coredata.models import ConfigProject, Person
from coredata.serializers import AddressSerializer, PersonAddressSerializer, PersonContractMinimalSerializer, PersonSerializer
from coredata.utils.name_utils import generate_token
from communication.utils.email_text import html_to_plain_text
from communication.utils.send_errors import (
  EmailPreparationError, email_no_company_config_error, email_no_recipient_error, email_no_sender_error,
  email_preparation_error, email_rejection_reason, sms_rejection_reason,
)
from documentmanager.utils.sign_certificate_service import sign_pdf

from documentmanager.utils.main_utils import upload_document
from documentmanager.views import get_all_documents
from logger.models import LogCommunicationStatusChange
from service.models import Company, CompanyConfig, SupplyPoint
from service.serializers.company_serializer import CompanySerializer
from service.utils.exploitation_logo import exploitation_logo_source
from billing.utils.aca_company_service import use_multiple_companies
from service.utils.contract_company import build_logo_path, company_colors, contract_company_logo, get_contract_company

logger = logging.getLogger(__name__)

def get_uploaded_file_from_request(request, field_name='document'):
    """
    Funció helper per obtenir un fitxer pujat des d'una request de Django REST Framework.
    Intenta obtenir el fitxer de request.FILES primer (correcte), i si no existeix, de request.data (fallback).
    
    Args:
        request: Request object de Django REST Framework
        field_name: Nom del camp que conté el fitxer (default: 'document')
    
    Returns:
        UploadedFile o None: El fitxer pujat, o None si no existeix
    """
    uploaded_file = None
    if field_name in request.FILES:
        uploaded_file = request.FILES[field_name]
    elif field_name in request.data:
        file_data = request.data.get(field_name)
        # Handle both list and single file object
        if isinstance(file_data, list) and len(file_data) > 0:
            uploaded_file = file_data[0]
        elif hasattr(file_data, 'read'):  # It's a file-like object
            uploaded_file = file_data
    
    return uploaded_file


def upload_communication_document(uploaded_file, communication, is_letter=False):
    """
    Funció helper per pujar un document i crear un CommunicationFile vinculat a una comunicació.
    
    Args:
        uploaded_file: Fitxer pujat (des de request.FILES o request.data)
        communication: Instància de Communication
        is_letter: Boolean indicant si és una carta generada (default: False)
    
    Returns:
        CommunicationFile: Instància creada del CommunicationFile
    
    Raises:
        Exception: Si hi ha un error en pujar el document
    """
    service = settings.DOCUMENT_MANAGER_SERVICES.get("communication")
    document = upload_document(
        uploaded_file,
        'COMUNICACIO',
        'COMUNICACIO',
        communication.id,
        communication.token,
        '',
        service,
        uploaded_file.name if hasattr(uploaded_file, 'name') else 'document'
    )
    
    comm_file = CommunicationFile.objects.create(
        token=generate_token(CommunicationFile),
        communication=communication,
        file=document,
        is_active=True,
        is_letter=is_letter
    )
    
    return comm_file

def get_communication_logo(communication, company):
    """Logo de la comunicació. Amb `use_multiple_companies` és el de l'empresa del contracte
    (si en té logo); si no, el de l'empresa de la configuració."""
    if communication and use_multiple_companies():
        logo = contract_company_logo(communication.contracts.select_related('company').first())
        if logo:
            return logo
    return build_logo_path(company.get('logo'))

def serialize_company(company, company_cache=None):
    """Dades serialitzades d'una empresa. Amb `company_cache` (un dict que comparteixen les
    comunicacions d'un mateix lot) cada empresa només es serialitza una vegada: fer-ho per
    cada correu costava uns 0,3 s."""
    if company_cache is None:
        return CompanySerializer(company).data
    if company.pk not in company_cache:
        company_cache[company.pk] = CompanySerializer(company).data
    return company_cache[company.pk]

def get_communication_company(communication, company, company_cache=None):
    """Dades d'empresa de la comunicació. Amb `use_multiple_companies` són les de l'empresa del
    contracte (si en té); si no, les de l'empresa de la configuració."""
    if communication and use_multiple_companies():
        contract_company = get_contract_company(communication.contracts.select_related('company').first())
        if contract_company:
            return serialize_company(contract_company, company_cache)
    return company

def get_communication_company_instance(communication):
    """Empresa (model) de la comunicació: la del contracte amb `use_multiple_companies`; si no,
    la de la configuració d'enviament o, en últim terme, la per defecte."""
    contract_company = get_contract_company(communication.contracts.select_related('company').first())
    if contract_company:
        return contract_company
    if communication.company_config_id:
        config_company = communication.company_config.company_configs.first()
        if config_company:
            return config_company
    return Company.objects.filter(is_default=True).first()

def invoices_attached_to_email(communication, invoice_email_delivery=None):
    """Si les factures de la comunicació viatgen adjuntes al correu.

    `invoice_email_delivery` és el valor triat al procés; sense, mana el de l'empresa. Amb
    l'enllaç a l'oficina virtual el PDF es continua vinculant i arxivant, però no s'adjunta.
    """
    if not invoice_email_delivery:
        company = get_communication_company_instance(communication)
        invoice_email_delivery = company.invoice_email_delivery if company else None
    return invoice_email_delivery != Company.INVOICE_EMAIL_OV_LINK

def validate_letter_contract_companies(communication):
    if use_multiple_companies():
        company_ids = set(communication.contracts.values_list('company_id', flat=True))
        if len(company_ids) > 1:
            raise ValueError(_('Cannot generate a letter for contracts from different companies.'))

def get_communication_file(id):
    letter_token = ConfigProject.objects.get(token='message_type_letter_token').value
    communication_file = CommunicationFile.objects.get(id=id)
    communication = communication_file.communication

    validate_letter_contract_companies(communication)
    
    config_company = communication.company_config
    companies = config_company.company_configs.all()
    company_ins = companies.first() if len(companies) > 0 else None
    company = CompanySerializer(company_ins).data if company_ins else None
    contract = communication.contracts.first()
    contract_company = get_contract_company(contract)
    letter_company = CompanySerializer(contract_company).data if contract_company else company
    # try:
    #   person = PersonSerializer(communication.person, context=None).data if communication.person else None
    # except:
    person = PersonContractMinimalSerializer(communication.person, context=None).data if communication.person else None
    
    now_date = datetime.now().date()
    com_values = get_com_values(person, communication, letter_company)
    letter_msg = None
    try:
      letter_msg = communication.messages.get(type__token=letter_token)
    except:
      pass
      #process = communication.process
      #letter_msg = process.messages.get(type__token=letter_token)
    if not letter_msg:
      try:
        process = communication.process
        letter_msg = process.messages.get(type__token=letter_token)
      except:
        pass
    subject = letter_msg.subject if letter_msg else ""
    body = letter_msg.body if letter_msg else ""
    
    # El títol de la signatura és text pla; a la carta, les dades de la persona van escapades
    plain_subject = refactor_text(subject, com_values)
    subject = mark_safe(refactor_text(subject, com_values, escape_values=True))
    body = refactor_text(body, com_values, escape_values=True)
    
    body = format_letter_body(body)
    
    logo = get_communication_logo(communication, company)
    full_name_upper = person.get('full_name', '').upper() if person else ''
    contract_address = None
    exploitation_image = None
    
    main_color = "#074df0"
    secondary_color = "#ffffff"
    try:
        main_color = company_ins.invoice_main_color if company_ins.invoice_main_color else ConfigProject.objects.get(token='invoice_main_color').value
        secondary_color = company_ins.invoice_secondary_color if company_ins.invoice_secondary_color else ConfigProject.objects.get(token='invoice_secondary_color').value
    except:
        pass
    # Amb `use_multiple_companies` les dades, els colors i la signatura són els de l'empresa del contracte
    if contract_company:
        main_color, secondary_color = company_colors(contract_company, company_ins)
    
    if contract:
      contract_address = str(contract.supply_point_default.address)
      
      if contract.supply_point_default.connection and contract.supply_point_default.connection.exploitation:
        exploitation_image = exploitation_logo_source(contract.supply_point_default.connection.exploitation)
    
    
    
    html_content = render_to_string(
      'basic_letter.html', 
      {
        'company': letter_company,
        'exploitation_image': exploitation_image,
        'main_color': main_color,
        'secondary_color': secondary_color,
        'logo': logo,
        'person': person,
        'full_name_upper': full_name_upper,
        'address': communication.used_address,
        'subject': subject, 
        'body': body,
        'contract': contract,
        'contract_address': contract_address,
        'now_date': now_date,
        'readings': communication.readings.all(),
        })
    pdf_buffer = BytesIO()

    # Generate PDF from HTML
    pisa_status = pisa.CreatePDF(html_content, dest=pdf_buffer, link_callback=pdf_link_callback)
    if pisa_status.err:
        return JsonResponse({"error": "PDF generation failed"}, status=500)

    #SIGNATURE
    signed_pdf_buffer = sign_pdf(pdf_buffer, letter_company, plain_subject, 'COMMUNICATION')

    # Save PDF to `contract_file` field in ContractRequest instance
    pdf_filename = f"{communication_file.token}.pdf"
    
    service = settings.DOCUMENT_MANAGER_SERVICES.get("communication")
    document_file = upload_document(
      ContentFile(signed_pdf_buffer.getvalue(), name=pdf_filename), 
      'COMUNICACIO', 
      'COMUNICACIO', 
      communication.id, 
      communication.token, 
      '', 
      service, 
      pdf_filename)
    
    return document_file

def create_email_template(communication, company_cache=None):
  try:
      email_token = ConfigProject.objects.get(token='message_type_email_token').value
      subject = communication.messages.filter(type__token=email_token).first().subject
      body = communication.messages.filter(type__token=email_token).first().body
      
      config_company = communication.company_config
      companies = config_company.company_configs.all()
      company_ins = companies.first() if len(companies) > 0 else None
      company = serialize_company(company_ins, company_cache) if company_ins else None
      letter_company = get_communication_company(communication, company, company_cache)

      # Si l'empresa del contracte no té logo, es fa servir el de la configuració
      logo = get_communication_logo(communication, company)

      # Del destinatari només calen l'id, el codi i el nom complet: PersonSerializer feia
      # centenars de consultes (deutes, dipòsits, contactes...) per cada correu.
      person = _person_values(communication.person)
      now_date = datetime.now().date()

      com_values = get_com_values(person, communication, letter_company, company_cache)
      
      subject = mark_safe(refactor_text(subject, com_values, escape_values=True))
      # Al cos del correu l'adreça de l'oficina virtual va com a enllaç clicable
      ov_url = com_values.get('company.ov_url')
      if ov_url:
        com_values = {**com_values, 'company.ov_url': mark_safe(f'<a href="{escape(ov_url)}">{escape(ov_url)}</a>')}
      body = refactor_text(body, com_values, escape_values=True)
      body = mark_safe(body.replace('\n', '<br>'))
      
      html_content = render_to_string(
          'basic_email.html',
          {
              'company': letter_company,
              'person': communication.person,
              'address': communication.used_address,
              'subject': subject,
              'body': body,
              'now_date': now_date,
              'logo': logo,
          }
      )
      
      communication.email_html_content = html_content
      communication.save()
  except Exception as e:
    print(f"Error creating email template: {str(e)}")
    raise Exception(str(e))

def refactor_text(text, com_values, escape_values=False):
  """Substitueix les variables (`%person.name`...) i les marques de format.

  Amb `escape_values` (text que acabarà com a HTML: correus i cartes) els valors s'escapen,
  perquè molts els pot escriure l'abonat (nom, adreça...). El text de la plantilla no
  s'escapa: l'escriu l'empresa i pot portar HTML.
  """
  for key, value in com_values.items():
    value = conditional_escape(value) if escape_values else str(value)
    text = text.replace(f'%{key}', value)
  # replace format tag markers like **BOLD** something **BOLD** to <b>something</b> or **ITALIC** smt **ITALIC** to <i>smt</i>
  text = re.sub(r'\*\*BOLD\*\*(.*?)\*\*BOLD\*\*', r'<b>\1</b>', text, flags=re.DOTALL)
  text = re.sub(r'\*\*ITALIC\*\*(.*?)\*\*ITALIC\*\*', r'<i>\1</i>', text, flags=re.DOTALL)
  text = re.sub(r'\*\*UNDERLINE\*\*(.*?)\*\*UNDERLINE\*\*', r'<u>\1</u>', text, flags=re.DOTALL)
  text = re.sub(r'\*\*ALIGN-RIGHT\*\*(.*?)\*\*ALIGN-RIGHT\*\*', r'<div style="text-align: right;">\1</div>', text, flags=re.DOTALL)
  text = re.sub(r'\*\*ALIGN-CENTER\*\*(.*?)\*\*ALIGN-CENTER\*\*', r'<div style="text-align: center;">\1</div>', text, flags=re.DOTALL)
  text = re.sub(r'\*\*ALIGN-LEFT\*\*(.*?)\*\*ALIGN-LEFT\*\*', r'<div style="text-align: left;">\1</div>', text, flags=re.DOTALL)
  text = re.sub(
    r'(\n*)\*\*OL\*\*[ \t]*\n?(.*?)\n?[ \t]*\*\*OL\*\*[ \t]*\n?',
    lambda match: _replace_marked_list(match, ordered=True),
    text,
    flags=re.DOTALL,
  )
  text = re.sub(
    r'(\n*)\*\*UL\*\*[ \t]*\n?(.*?)\n?[ \t]*\*\*UL\*\*[ \t]*\n?',
    lambda match: _replace_marked_list(match, ordered=False),
    text,
    flags=re.DOTALL,
  )
  return text

_LI_MARKER_RE = re.compile(r'\*\*LI\*\*(.*?)\*\*LI\*\*', re.DOTALL)
_TD = 'padding:0;margin:0;border:0;vertical-align:top;line-height:1.3;'


def _extract_list_items(content):
  marked_items = [item.strip() for item in _LI_MARKER_RE.findall(content or '') if item.strip()]
  if marked_items:
    return marked_items

  normalized = (content or '').replace('\r\n', '\n').replace('\r', '\n').strip('\n')
  items = []
  for line in normalized.split('\n'):
    stripped = line.strip()
    if not stripped:
      if items and items[-1] is not None:
        items.append(None)
      continue
    stripped = re.sub(r'^\d+\s*[\.\)\-]\s+', '', stripped)
    stripped = re.sub(r'^[-*•]\s+', '', stripped)
    items.append(stripped)
  return items


def _render_marked_list(content, ordered=True):
  items = _extract_list_items(content)
  if not items:
    return ''
  rows = []
  number = 0
  for item in items:
    if item is None:
      rows.append(f'<tr><td colspan="3" style="{_TD}height:8pt;font-size:1pt;">&nbsp;</td></tr>')
      continue
    number += 1
    marker = f'{number}.' if ordered else '•'
    rows.append(
      '<tr>'
      f'<td width="20" style="width:20pt;{_TD}">&nbsp;</td>'
      f'<td width="18" style="width:18pt;{_TD}">{marker}</td>'
      f'<td style="{_TD}text-align:left;">{item}</td>'
      '</tr>'
    )
  return (
    '<table class="letter-list" width="100%" cellpadding="0" cellspacing="0" border="0" '
    f'style="width:100%;border-collapse:collapse;margin:0;padding:0;">{"".join(rows)}</table>'
  )


def _replace_marked_list(match, ordered):
  list_html = _render_marked_list(match.group(2), ordered)
  if not list_html:
    return match.group(1) or ''
  preceding = match.group(1) or ''
  # Un sol return és la línia del marcador: la taula ja salta de línia, sense forat extra.
  # Si hi ha un return de més (línia en blanc), es conserva l'espai davant de la llista.
  extra_newlines = max(0, preceding.count('\n') - 1)
  if extra_newlines:
    return '\n\n&nbsp;\n\n' + list_html
  return list_html


def format_letter_body(body):
  if not body:
    return mark_safe('')

  normalized = body.replace('\r\n', '\n').replace('\r', '\n').strip()
  if not normalized:
    return mark_safe('')

  paragraphs = [p.strip() for p in re.split(r'\n\s*\n+', normalized) if p.strip()]
  html_paragraphs = []
  for paragraph in paragraphs:
    paragraph = paragraph.replace('\n', '<br>')
    html_paragraphs.append(f'<p>{paragraph}</p>')

  return mark_safe(''.join(html_paragraphs))

def _supply_cut_values(person, communication):
    """Values for the `%supplycut.*` variables of a communication.

    A process usually links exactly one cut, but the relation is M2M, so every
    value is joined across the linked cuts instead of silently picking one.
    `SEP` degrades to a bare value when there is a single cut and to a
    newline-separated bullet list when there are several.

    GDPR: `affected_addresses` only lists the supply points the recipient is the
    holder, owner or tenant of — never a neighbour's. With no person the list is
    empty (fail-safe) rather than over-disclosing.
    """
    SEP = '\n- '
    cuts = list(
        # `order_by('id')` keeps the join deterministic (creation order).
        communication.process.supply_cuts.select_related('cause', 'status').order_by('id')
        if communication.process_id else []
    )
    person_id = person.get('id') if person else None
    if person_id is None:
        addresses = []
    else:
        # `.distinct()` is required: a person can be both the holder and the
        # owner of the same contract, which would otherwise duplicate the id.
        owned_ids = (
            SupplyPoint.objects.filter(
                Q(contracts__holder_id=person_id)
                | Q(contracts__owner_id=person_id)
                | Q(contracts__tenant_id=person_id)
                | Q(default_contracts__holder_id=person_id)
                | Q(default_contracts__owner_id=person_id)
                | Q(default_contracts__tenant_id=person_id)
            )
            .distinct()
            .values_list('id', flat=True)
        )
        # Ordered by id so a legal notice lists the same addresses in the same
        # order on every re-send.
        addresses = []
        for cut in cuts:
            for address in cut.supply_points.filter(id__in=owned_ids).select_related('address').order_by('id'):
                if address.address:
                    addresses.append(str(address.address))

    def joined(getter):
        return SEP.join(str(value) for value in (getter(cut) for cut in cuts) if value)

    def local(value):
        # Les dates del tall són datetime amb zona (UTC a la BD): es mostren en
        # hora local, o un tall a les 00:30 sortiria amb la data del dia abans.
        return timezone.localtime(value) if timezone.is_aware(value) else value

    def date(value):
        return local(value).strftime('%d/%m/%Y') if value else ''

    def hour(value):
        return local(value).strftime('%H:%M') if value else ''

    return {
        'supplycut.token': joined(lambda cut: cut.token),
        'supplycut.cause_name': joined(lambda cut: cut.cause.name if cut.cause else ''),
        'supplycut.status': joined(lambda cut: cut.status.name if cut.status else ''),
        'supplycut.date_start': joined(lambda cut: date(cut.date_start)),
        'supplycut.date_end': joined(lambda cut: date(cut.date_end)),
        # Hora prevista d'inici i fi. Noms sense prefix comú amb date_start/date_end:
        # refactor_text substitueix per ordre i '%supplycut.date_start' trencaria
        # una variable '%supplycut.date_start_time'.
        'supplycut.time_start': joined(lambda cut: hour(cut.date_start)),
        'supplycut.time_end': joined(lambda cut: hour(cut.date_end)),
        'supplycut.exec_start': joined(lambda cut: date(cut.exec_start)),
        'supplycut.exec_end': joined(lambda cut: date(cut.exec_end)),
        # Full address per affected supply point: for a non-payment cut the exact
        # street, number and door are what make the notice legally actionable.
        'supplycut.affected_addresses': SEP.join(addresses),
    }


def _person_values(person):
    """Dades de la persona que fan servir les variables del missatge (`%person.*`)."""
    if not person:
        return None
    return {
        'id': person.id,
        'token': person.token,
        'full_name': f"{person.name} {person.surname}" if not person.is_juridic else person.name,
    }

def get_com_values(person, communication, company, company_cache=None):
    # Amb `use_multiple_companies` les dades d'empresa són les del contracte, com el logo i la signatura
    contract_company = get_contract_company(communication.contracts.select_related('company').first())
    if contract_company:
        company = serialize_company(contract_company, company_cache)
    # Cada relació es consulta una sola vegada (abans cada variable tornava a consultar-la)
    contracts = list(communication.contracts.select_related(
        'supply_point_default__address__street__type',
        'supply_point_default__address__street_number__number_type',
        'supply_point_default__address__city',
        'supply_point_default__address__country',
    ).order_by('pk'))
    invoices = list(communication.invoices.order_by('pk'))
    readings = list(communication.readings.select_related('meter', 'previous_reading').order_by('pk'))
    first_invoice = invoices[0] if invoices else None
    first_reading = readings[0] if readings else None
    previous_stat = previous_period_stat = None
    if contracts:
        now = datetime.now()
        stats = contracts[0].consumption_stats
        previous_stat = stats.order_by('-year', '-period').first()
        previous_period_stat = stats.filter(
            year=now.year - 1, period__range=(now.month - 1, now.month + 1)
        ).order_by('-year', '-period').first()
    return {
        'person.token': person.get('token') if person else '',
        'person.name': person.get('full_name') if person else '',
        'person.address_complete': communication.used_address if communication.used_address else '',
        
        'company.name': company.get('name') if company else '',
        'company.phone': company.get('phone') if company else '',
        'company.email': communication.company_config_email.mail_send_user if communication.company_config_email and communication.company_config_email.mail_send_user else company.get('contact_email') if company and company.get('contact_email') else '',
        'company.address_complete': company.get('address_complete') if company else '',
        'company.ov_url': company.get('virtual_office_url') or '' if company else '',
        
        'contract.token': '\n'.join([contract.token for contract in contracts]) if contracts else [],
        'contract.supply_address': '\n'.join([str(contract.supply_point_default.address) for contract in contracts]) if contracts else [],
        'contract.persons': str(sum([contract.total_persons for contract in contracts])) if contracts else '',
        'contract.previous_daily_consumption': previous_stat.daily_consumption if previous_stat else '',
        'contract.previous_period_consumption': previous_period_stat.daily_consumption if previous_period_stat else '',
        
        'date.today': datetime.now().strftime('%d/%m/%y'),
        'communication.due_date': communication.due_date.strftime('%d/%m/%y') if communication.due_date else '',
        
        'invoice.issue_date': first_invoice.issue_date.strftime('%d/%m/%y') if first_invoice and first_invoice.issue_date else '',
        'invoice.due_date': first_invoice.due_date.strftime('%d/%m/%y') if first_invoice and first_invoice.due_date else '',
        'invoice.send_at': first_invoice.send_at.strftime('%d/%m/%y') if first_invoice and first_invoice.send_at else '',
        'invoice.serie_final': '\n'.join([invoice.serie_final for invoice in invoices]) if invoices else [],
        'invoice.consumption': f"{format_eu((int(sum(invoice.consumption or 0 for invoice in invoices))),0)} m3" if invoices else '',
        'invoice.total': f"{format_eu(sum(invoice.left_to_pay or 0 for invoice in invoices))} €" if invoices else '',
        
        'reading.data': '\n'.join([
            (
                f"{_('Meter')} {reading.meter.code} - "
                f"{_('Reading')} {reading.reading_value} "
                f"{_('Reading date')}: {reading.reading_date.strftime('%d/%m/%y')} . "
                f"{_('Consumption')}: {reading.calculated_value} m3"
                f"{' - ' + _('Leak value') + ': ' + str(reading.leak_value) + ' m3' if reading.leak_value else ''}"
            )
            for reading in readings
        ]) if readings else '',
   
        'reading.meter_code': first_reading.meter.code if first_reading and first_reading.meter else '',
        'reading.reading_value': str(int(first_reading.reading_value)) if first_reading and first_reading.reading_value else '',
        'reading.reading_date': first_reading.reading_date.strftime('%d/%m/%Y') if first_reading and first_reading.reading_date else '',
        'reading.calculated_value': str(int(first_reading.calculated_value)) if first_reading and first_reading.calculated_value else '',
        'reading.leak_value': str(int(first_reading.leak_value)) if first_reading and first_reading.leak_value else '',
        'reading.previous_reading_value': str(int(first_reading.previous_reading.reading_value)) if first_reading and first_reading.previous_reading and first_reading.previous_reading.reading_value else '',
        'reading.previous_reading_date': first_reading.previous_reading.reading_date.strftime('%d/%m/%Y') if first_reading and first_reading.previous_reading and first_reading.previous_reading.reading_date else '',

        **_supply_cut_values(person, communication),
    }

def handle_communication(comm, comm_types):
  print("inside handle communication")
  # L'SMS va abans que el correu: el correu canvia l'estat de la comunicació, i
  # amb tots dos canals l'estat final depèn de tots dos.
  sms_error = send_sms(comm) if 'sms' in comm_types else None
  if 'email' in comm_types:
    send_electronic_mail(comm)
    if 'sms' in comm_types and not sms_error:
      comm_db = Communication.objects.get(id=comm.id)
      if comm_db.sent_at:
        _set_communication_sent(comm_db)
  elif 'sms' in comm_types and not sms_error:
    _set_communication_sent(Communication.objects.get(id=comm.id))
  if sms_error:
    _set_sms_rejected(comm, sms_error)
  if 'letter' in comm_types:
    pass
  if 'electronic_invoice' in comm_types:
    pass
  else:
    pass

_FORMAT_MARKER_RE = re.compile(r'\*\*(BOLD|ITALIC|UNDERLINE|ALIGN-RIGHT|ALIGN-CENTER|ALIGN-LEFT|OL|UL|LI)\*\*')


def get_sms_text(text, com_values):
  """Text de l'SMS: les variables resoltes i sense les marques de format, que són per a HTML."""
  for key, value in com_values.items():
    text = text.replace(f'%{key}', str(value))
  text = _FORMAT_MARKER_RE.sub('', text)
  return re.sub(r'[ \t]+', ' ', text).strip()


def get_sms_phones(used_phones):
  return [phone.strip() for phone in re.split(r'[,;]', used_phones or '') if phone.strip()]


def _set_communication_sent(comm):
  status_sent = CommunicationStatus.objects.get(
      token=ConfigProject.objects.get(token='communication_status_sent_token').value
  )
  # Ni una comunicació ja enviada ni una de cancel·lada canvien d'estat.
  if comm.status == status_sent or (comm.status and comm.status.token == CANCELLED_STATUS_TOKEN):
    return
  try:
    LogCommunicationStatusChange.objects.create(
      object=comm,
      previous_status=comm.status,
      current_status=status_sent,
      user=comm.user
    )
  except Exception as e:
    print(f"Error logging communication status change: {str(e)}")
  comm.sent_at = timezone.now()
  comm.status = status_sent
  comm.save()


def _set_sms_rejected(comm, sms_error):
  """Rebutja la comunicació per l'SMS, mantenint el motiu del correu si també ha fallat."""
  try:
    rejected_token = ConfigProject.objects.get(token='communication_status_rejected_token').value
  except Exception:
    rejected_token = '-2'
  status_rejected = CommunicationStatus.objects.get(token=rejected_token)
  comm = Communication.objects.get(id=comm.id)
  if comm.status == status_rejected and comm.rejection_reason and 'email' in (comm.type_tokens or '').split(','):
    comm.rejection_reason = f"{comm.rejection_reason}\n{sms_error}"
  else:
    comm.rejection_reason = sms_error
  comm.status = status_rejected
  comm.save()


@transaction.atomic
def send_sms(comm):
  """
  Envia l'SMS de la comunicació via Broadcaster. Retorna el motiu si no s'ha pogut enviar.

  No canvia l'estat de la comunicació (ho fa handle_communication, que també té en compte
  el correu). `sms_sent_at` evita reenviar l'SMS quan es reintenta una comunicació
  rebutjada pel correu.
  """
  from integrations.outbound.broadcaster.client import BroadcasterClient
  from integrations.outbound.broadcaster.exceptions import BroadcasterError

  pending_status = CommunicationStatus.objects.get(is_default=True)
  try:
    rejected_token = ConfigProject.objects.get(token='communication_status_rejected_token').value
  except Exception:
    rejected_token = '-2'
  status_rejected = CommunicationStatus.objects.get(token=rejected_token)

  # Bloqueja la comunicació fins que es desa sms_sent_at: si dues tasques l'envien
  # alhora, la segona espera i veu que l'SMS ja ha sortit.
  comm = Communication.objects.select_for_update().get(id=comm.id)
  if comm.status not in (pending_status, status_rejected) or comm.sms_sent_at:
    return None

  try:
    sms_token = ConfigProject.objects.get(token='message_type_sms_token').value
    message = comm.messages.filter(type__token=sms_token).first()
    if not message and comm.process:
      message = comm.process.messages.filter(type__token=sms_token).first()
    if not message or not message.body:
      raise BroadcasterError(
        "No SMS message found",
        user_message=_("The SMS could not be sent: the communication has no SMS message."),
      )

    companies = comm.company_config.company_configs.all() if comm.company_config else []
    company_ins = companies.first() if companies else None
    company = CompanySerializer(company_ins).data if company_ins else None
    person = PersonSerializer(comm.person).data if comm.person else None
    text = get_sms_text(message.body, get_com_values(person, comm, company))

    # Sense telèfons ni text: són dades personals dels destinataris.
    logger.info("Enviant la comunicació %s per SMS", comm.pk)
    BroadcasterClient().send_sms(
      recipient_name=person.get('full_name') if person else '',
      phones=get_sms_phones(comm.used_phones),
      text=text,
      object_type='communication',
      object_id=str(comm.pk),
    )
  except Exception as e:
    # Al motiu, un missatge llegible; el detall de l'error només al log.
    return sms_rejection_reason(e, comm.pk)

  comm.sms_sent_at = timezone.now()
  comm.save(update_fields=['sms_sent_at'])
  logger.info("Comunicació %s enviada per SMS", comm.pk)
  return None


def send_electronic_mail(comm):
  document_files = []
  status_sent = CommunicationStatus.objects.get(
      token=ConfigProject.objects.get(token='communication_status_sent_token').value
  )
  pending_status = CommunicationStatus.objects.get(is_default=True)
  try:
    rejected_token = ConfigProject.objects.get(token='communication_status_rejected_token').value
  except Exception as e:
    rejected_token = '-2'
  status_rejected = CommunicationStatus.objects.get(token=rejected_token)

  # Re-check status from DB to avoid double sending in concurrent task chains
  comm_db = Communication.objects.get(id=comm.id)
  if comm_db.status not in (pending_status, status_rejected) or comm_db.sent_at:
    print(f"Skipping send for communication {comm_db.id}: status is not pending/rejected or email is already sent.")
    return
  comm = comm_db

  # `attach_to_email=False` exclou el fitxer del correu sense desvincular-lo de la
  # comunicació: el document es continua generant i arxivant al documentmanager.
  files = []
  if comm.always_attach:
    files = comm.files.all().filter(is_active=True, file__is_active=True, attach_to_email=True)
  else:
    files = comm.files.all().filter(is_active=True, file__is_active=True, is_letter=False, attach_to_email=True)

  file_ids = [file.file.id for file in files]
  document_files = get_all_documents(file_ids)

  comm_email = comm.used_email
  comm_config = comm.company_config
  type_instance = MessageType.objects.get(token=ConfigProject.objects.get(token='message_type_email_token').value)
  body = ''
  subject = ''
  try:
    # Preparant subjecte/cos i comprovant les dades mínimes per poder enviar. Qualsevol
    # error aquí (comm/process sense Message del tipus email, falta company config, etc.)
    # ha d'acabar marcant la comunicació com a rebutjada amb un motiu clar -- si no,
    # l'excepció es propaga sense capturar fins al bucle de send_communications_task,
    # que la ignora silenciosament i la comunicació es queda "Pendent" per sempre.
    try:
      subject = comm.messages.get(type=type_instance).subject
      body = comm.messages.get(type=type_instance).body
    except Exception:
      if comm.process:
        subject = comm.process.messages.get(type=type_instance).subject
        body = comm.process.messages.get(type=type_instance).body
      else:
        subject = ''
        body = ''

    companies = comm_config.company_configs.all() if comm_config else []
    company_ins = companies.first() if companies and len(companies) > 0 else None
    company = CompanySerializer(company_ins).data if company_ins else None
    person = PersonSerializer(comm.person).data if comm.person else None
    subject = refactor_text(subject, get_com_values(person, comm, company))

    if not comm_config:
      raise EmailPreparationError(email_no_company_config_error())

    if comm.company_config_email and comm.company_config_email.mail_send_user:
      from_email = comm.company_config_email.mail_send_user
    else:
      default_email = comm_config.company_config_emails.filter(is_default=True).first()
      from_email = default_email.mail_send_user if default_email else None
      if not from_email:
        first_email = comm_config.company_config_emails.first()
        from_email = first_email.mail_send_user if first_email else None

    if not from_email:
      try:
          from_email = comm.company_config_email.mail_send_mail if comm.company_config_email and comm.company_config_email.mail_send_mail else comm_config.company_config_emails.filter(is_default=True).first().mail_send_mail
      except Exception as e:
        print(f"Error getting from email: {str(e)}")

    if not comm_email:
      raise EmailPreparationError(email_no_recipient_error())
    if not from_email:
      raise EmailPreparationError(email_no_sender_error())
  except Exception as e:
    if isinstance(e, EmailPreparationError):
      logger.warning("No s'ha pogut preparar el correu de la comunicació %s: %s", comm.pk, e)
      comm.rejection_reason = str(e)
    else:
      # El detall de l'error només al log: pot portar dades internes.
      logger.exception("Error preparant el correu de la comunicació %s", comm.pk)
      comm.rejection_reason = email_preparation_error()
    comm.status = status_rejected
    comm.save()
    return

  # Sense adreces ni assumpte: són dades personals dels destinataris.
  logger.info("Enviant la comunicació %s per correu", comm.pk)

  try:
    parts = [e.strip() for e in str(comm_email).split(';')]
    comm_emails = [e for e in parts if e]
  except Exception as e:
    print(f"Error splitting emails: {str(e)}")
    comm_emails = [comm_email]

  try:
    email_backend = getattr(settings, "EMAIL_BACKEND", "")

    if email_backend == "msgraphbackend.MSGraphBackend":
      _send_via_msgraph(comm_emails, subject, comm.email_html_content, from_email, document_files, comm_config)
    else:
      _send_via_smtp(comm_emails, subject, comm.email_html_content, from_email, document_files, comm_config, comm.company_config_email)

    try:
      LogCommunicationStatusChange.objects.create(
        object=comm,
        previous_status=comm.status,
        current_status=status_sent,
        user=comm.user
      )
    except Exception as e:
      print(f"Error logging communication status change: {str(e)}")

    comm.sent_at = timezone.now()
    comm.status = status_sent
    comm.save()
    logger.info("Comunicació %s enviada per correu", comm.pk)

  except Exception as e:
    # Al motiu, un missatge llegible; el detall de l'error (codi SMTP, resposta de Graph...) només al log.
    comm.rejection_reason = email_rejection_reason(
      e, comm.pk, f"{len(comm_emails)} destinataris, {len(document_files or [])} adjunts",
    )
    comm.status = status_rejected
    comm.save()
    
    

SMTP_PASSWORD_ENV_PREFIX = 'EMAIL_PASSWORD_'


def get_smtp_password(*tokens):
  """
  Contrasenya SMTP del primer token que en tingui, en ordre de prioritat (correu, configuració);
  si cap en té, EMAIL_HOST_PASSWORD.

  Un token és el nom d'una variable d'entorn EMAIL_PASSWORD_*. Només es llegeixen aquestes perquè el
  token es configura des de la pantalla i no ha de poder apuntar a altres secrets (SECRET_KEY, etc.).
  """
  from decouple import config as env_config

  for token in tokens:
    if token and token.startswith(SMTP_PASSWORD_ENV_PREFIX):
      password = env_config(token, default=None)
      if password:
        return password
  return getattr(settings, "EMAIL_HOST_PASSWORD", "")


def resolve_smtp_password(comm_config, smtp_config_email):
  """
  Contrasenya SMTP, per ordre: la desada (xifrada) del correu, el token del correu, el token de la
  configuració i EMAIL_HOST_PASSWORD.
  """
  if smtp_config_email:
    stored_password = smtp_config_email.get_password()
    if stored_password:
      return stored_password
  return get_smtp_password(smtp_config_email.token if smtp_config_email else None, comm_config.token)


def get_smtp_config_email(comm_config, comm_config_email=None):
  """Correu amb què s'autentica l'SMTP: el de la comunicació o, si no en té, el per defecte o el primer."""
  if comm_config_email and comm_config_email.mail_send_mail:
    return comm_config_email
  config_emails = comm_config.company_config_emails
  return config_emails.filter(is_default=True).first() or config_emails.first()


def _recipients_for_env(recipients):
  """
  Destinataris reals de l'enviament. A l'entorn de test (ENV=test al .env) se substitueixen tots per
  TEST_EMAIL_RECIPIENT; si no està definit o no és vàlid, retorna [] i no s'ha d'enviar res.
  """
  if not is_test_env():
    return recipients
  redirect_to = test_email_recipient()
  if not redirect_to:
    logger.warning("Entorn de test sense TEST_EMAIL_RECIPIENT vàlid: correu NO enviat.")
    return []
  logger.warning("Entorn de test: correu redirigit a TEST_EMAIL_RECIPIENT.")
  return [redirect_to]


_smtp_scope = threading.local()


@contextmanager
def reuse_smtp_connections():
  """
  Reaprofita les connexions SMTP dins del bloc: els correus d'una tanda amb el mateix servidor i compte
  comparteixen una sola connexió (un sol TLS i una sola autenticació) i es tanquen en sortir.
  Fora del bloc, cada correu obre la seva. No s'aniuen: dins d'un altre bloc es fa servir el de fora.
  """
  if getattr(_smtp_scope, 'connections', None) is not None:
    yield
    return
  _smtp_scope.connections = {}
  try:
    yield
  finally:
    connections, _smtp_scope.connections = _smtp_scope.connections, None
    for backend in connections.values():
      try:
        backend.close()
      except Exception:
        logger.warning("No s'ha pogut tancar una connexió SMTP", exc_info=True)


# Tipus que es declaren sempre igual, sense dependre de la taula de tipus del sistema operatiu.
_ATTACHMENT_MIMETYPES = {'.pdf': 'application/pdf', '.xml': 'application/xml'}


def attachment_mimetype(filename):
  """
  Tipus MIME d'un adjunt segons l'extensió del nom (PDF, XML de factura electrònica, fitxers pujats a mà...).
  Si no es reconeix, `application/octet-stream`: millor que declarar-lo PDF quan no ho és.
  """
  extension = os.path.splitext(filename or '')[1].lower()
  if extension in _ATTACHMENT_MIMETYPES:
    return _ATTACHMENT_MIMETYPES[extension]
  return mimetypes.guess_type(f'file{extension}')[0] or 'application/octet-stream'


def build_email_headers(from_email, comm_config):
  """
  Capçaleres que els filtres d'spam esperen en un correu legítim, com a kwargs d'`EmailMultiAlternatives`.

  - `Message-ID` amb el domini del remitent: Django, si no n'hi ha, fa servir el nom de la màquina
    (p. ex. l'identificador del contenidor), que no coincideix amb el domini d'enviament.
  - `Reply-To`, només si la configuració té l'adreça de contacte (`mail_send_contact_footer`).
    No s'afegeix `List-Unsubscribe`: són comunicacions del servei (factures, avisos de tall...), no llistes
    de distribució. `Date` ja l'afegeix Django en enviar.
  """
  headers = {}
  sender_address = parseaddr(from_email or '')[1]
  domain = sender_address.rpartition('@')[2] if '@' in sender_address else None
  if domain:
    headers['Message-ID'] = make_msgid(domain=domain)
  contact = (getattr(comm_config, 'mail_send_contact_footer', None) or '').strip()
  if not contact:
    return {'headers': headers}
  return {'headers': headers, 'reply_to': [contact]}


def _send_via_smtp(comm_emails, subject, html_content, from_email, document_files, comm_config, comm_config_email):
  comm_emails = _recipients_for_env(comm_emails)
  if not comm_emails:
    return
  smtp_server = comm_config.mail_send_smtp_server
  smtp_port = comm_config.mail_send_smtp_port
  # Cada correu pot tenir la seva contrasenya (desada o token del correu); si no, la de la configuració.
  smtp_config_email = get_smtp_config_email(comm_config, comm_config_email)
  smtp_user = smtp_config_email.mail_send_mail if smtp_config_email else None
  smtp_password = resolve_smtp_password(comm_config, smtp_config_email)
  use_tls = comm_config.use_TLS if comm_config.use_TLS is not None else getattr(settings, "EMAIL_USE_TLS", True)
  use_ssl = comm_config.use_SSL if comm_config.use_SSL is not None else getattr(settings, "EMAIL_USE_SSL", False)

  from django.core.mail.backends.smtp import EmailBackend
  # Dins d'`reuse_smtp_connections` (una tanda d'enviament) es reaprofita la connexió oberta amb el
  # mateix servidor i compte; fora, cada correu en fa una de nova, com abans.
  connections = getattr(_smtp_scope, 'connections', None)
  connection_key = (smtp_server, smtp_port, smtp_user, smtp_password, use_tls, use_ssl)
  backend = connections.get(connection_key) if connections is not None else None
  reused = backend is not None
  if backend is None:
    backend = EmailBackend(
      host=smtp_server,
      port=smtp_port,
      username=smtp_user,
      password=smtp_password,
      use_tls=use_tls,
      use_ssl=use_ssl,
      fail_silently=False
    )
    if connections is not None:
      connections[connection_key] = backend
  if reused and not _smtp_connection_alive(backend):
    # El servidor ha tancat la connexió reaprofitada (temps d'inactivitat): es descarta abans
    # d'enviar i se n'obre una de nova.
    _drop_smtp_connection(backend)
  if connections is not None:
    # Django tanca la connexió després de cada enviament si no l'ha trobada oberta: cal obrir-la
    # explícitament perquè els correus de la tanda la comparteixin.
    backend.open()

  msg = EmailMultiAlternatives(
      subject=subject,
      body=html_to_plain_text(html_content),
      from_email=from_email,
      to=comm_emails,
      connection=backend,
      **build_email_headers(from_email, comm_config),
  )

  if html_content:
      msg.attach_alternative(html_content, "text/html")

  if document_files:
    for file in document_files:
      msg.attach(file[0], file[1], attachment_mimetype(file[0]))

  # Sense reintent: si la connexió cau durant l'enviament no es pot saber si el servidor ja ha
  # acceptat el missatge, i repetir-lo podria enviar-lo dues vegades. L'error es propaga.
  try:
    msg.send()
  except Exception:
    if connections is not None:
      # La sessió compartida pot haver quedat a mitges: el correu següent n'obrirà una de neta.
      _drop_smtp_connection(backend)
    raise


def _smtp_connection_alive(backend):
  """Si la connexió SMTP oberta del backend encara respon (NOOP)."""
  if backend.connection is None:
    return False
  try:
    return backend.connection.noop()[0] == 250
  except (smtplib.SMTPException, OSError):
    return False


def _drop_smtp_connection(backend):
  """Descarta una connexió SMTP morta o a mitges sense fer QUIT perquè `open()` en creï una de nova."""
  if backend.connection is not None:
    try:
      backend.connection.close()
    except Exception:
      pass
  backend.connection = None


def _send_via_msgraph(comm_emails, subject, html_content, from_email, document_files, comm_config=None):
  comm_emails = _recipients_for_env(comm_emails)
  if not comm_emails:
    return
  msg = EmailMultiAlternatives(
      subject=subject,
      body=html_to_plain_text(html_content),
      from_email=from_email,
      to=comm_emails,
      **build_email_headers(from_email, comm_config),
  )

  if html_content:
      msg.attach_alternative(html_content, "text/html")

  if document_files:
    for file in document_files:
      msg.attach(file[0], file[1], attachment_mimetype(file[0]))

  msg.send(fail_silently=False)

def _get_page_content_rect(page, padding=4):
  rect = None

  for block in page.get_text("blocks"):
    block_rect = fitz.Rect(block[:4])
    if block_rect.is_empty:
      continue
    rect = block_rect if rect is None else rect | block_rect

  for info in page.get_image_info():
    block_rect = fitz.Rect(info["bbox"])
    if not block_rect.is_empty:
      rect = block_rect if rect is None else rect | block_rect

  for drawing in page.get_drawings():
    block_rect = fitz.Rect(drawing["rect"])
    if not block_rect.is_empty:
      rect = block_rect if rect is None else rect | block_rect

  if rect is None or rect.is_empty:
    return page.rect

  rect = rect + (-padding, -padding, padding, padding)
  return rect & page.rect


def _trim_whitespace(image, threshold=252, padding=4):
  arr = np.asarray(image.convert("RGB"))
  mask = np.any(arr < threshold, axis=2)
  if not mask.any():
    return image

  rows = np.where(mask.any(axis=1))[0]
  cols = np.where(mask.any(axis=0))[0]
  top = max(0, int(rows[0]) - padding)
  bottom = min(image.height, int(rows[-1]) + 1 + padding)
  left = max(0, int(cols[0]) - padding)
  right = min(image.width, int(cols[-1]) + 1 + padding)
  return image.crop((left, top, right, bottom))


def _render_page_to_image(page, matrix):
  clip = _get_page_content_rect(page)
  pixmap = page.get_pixmap(matrix=matrix, clip=clip)
  image = Image.frombytes("RGB", [pixmap.width, pixmap.height], pixmap.samples)
  return _trim_whitespace(image)


def _is_row_heights_mismatch_error(error):
  match = re.search(r"data error - (\d+) rows in data but (\d+) row heights", str(error))
  if not match:
    return False
  return int(match.group(1)) > int(match.group(2))


# Recurs buit: xhtml2pdf el tracta com si no existís
_BLOCKED_PDF_RESOURCE = 'data:text/plain;base64,'


def _is_public_host(hostname):
  """Cert si totes les adreces del host són públiques (ni locals ni de la xarxa interna)."""
  try:
    addresses = {info[4][0] for info in socket.getaddrinfo(hostname, None)}
  except (socket.gaierror, UnicodeError):
    return False
  for address in addresses:
    ip = ipaddress.ip_address(address.split('%')[0])
    if not ip.is_global or ip.is_multicast:
      return False
  return bool(addresses)


def _is_allowed_local_path(path):
  """Només fitxers dins de l'aplicació (fonts, plantilles) o de MEDIA_ROOT (logos)."""
  real = os.path.realpath(path)
  roots = [os.path.realpath(settings.BASE_DIR), os.path.realpath(settings.MEDIA_ROOT)]
  return any(real == root or real.startswith(root + os.sep) for root in roots)


def pdf_link_callback(uri, rel):
  """`link_callback` de xhtml2pdf per als PDF de comunicacions.

  Bloqueja els recursos (imatges, fonts, CSS) que llegirien fitxers de fora de
  l'aplicació o farien peticions a la xarxa interna des del servidor (SSRF). Deixa
  passar les dades en línia, els fitxers de l'aplicació i de MEDIA_ROOT, el servidor de
  DOMAIN_MEDIA (logos) i les URL públiques.
  """
  if not uri:
    return uri
  uri = str(uri)
  if uri.startswith('data:'):
    return uri
  parsed = urlparse(uri)
  scheme = parsed.scheme.lower()
  if scheme in ('http', 'https'):
    media_host = urlparse(getattr(settings, 'DOMAIN_MEDIA', '') or '').hostname
    if parsed.hostname and (parsed.hostname == media_host or _is_public_host(parsed.hostname)):
      return uri
  elif scheme == 'file':
    path = unquote(parsed.path)
    if _is_allowed_local_path(path):
      return path
  elif not scheme:
    if _is_allowed_local_path(uri):
      return uri
  logger.warning('Recurs del PDF de comunicació bloquejat: %s', uri[:200])
  return _BLOCKED_PDF_RESOURCE


def _create_pdf_with_table_rowheight_retry(html_content, pdf_buffer):
  try:
    return pisa.CreatePDF(html_content, dest=pdf_buffer, link_callback=pdf_link_callback)
  except ValueError as error:
    if not _is_row_heights_mismatch_error(error):
      raise

    original_table_init = reportlab_tables.Table.__init__

    def patched_table_init(self, data, colWidths=None, rowHeights=None, *args, **kwargs):
      if rowHeights is not None and data is not None:
        row_count = len(data)
        if len(rowHeights) < row_count:
          rowHeights = list(rowHeights) + [None] * (row_count - len(rowHeights))
      return original_table_init(self, data, colWidths=colWidths, rowHeights=rowHeights, *args, **kwargs)

    reportlab_tables.Table.__init__ = patched_table_init
    try:
      pdf_buffer.seek(0)
      pdf_buffer.truncate(0)
      return pisa.CreatePDF(html_content, dest=pdf_buffer, link_callback=pdf_link_callback)
    finally:
      reportlab_tables.Table.__init__ = original_table_init


def html_to_png_base64(html_content, zoom=2):
  pdf_buffer = BytesIO()
  pisa_status = _create_pdf_with_table_rowheight_retry(html_content, pdf_buffer)
  if pisa_status.err:
    raise ValueError("PDF generation failed")

  pdf_document = fitz.open(stream=pdf_buffer.getvalue(), filetype="pdf")
  if pdf_document.page_count == 0:
    pdf_document.close()
    raise ValueError("PDF has no pages")

  matrix = fitz.Matrix(zoom, zoom)
  page_images = [_render_page_to_image(page, matrix) for page in pdf_document]
  pdf_document.close()

  if len(page_images) == 1:
    combined = page_images[0]
  else:
    total_height = sum(img.height for img in page_images)
    max_width = max(img.width for img in page_images)
    combined = Image.new("RGB", (max_width, total_height), "white")
    y_offset = 0
    for img in page_images:
      combined.paste(img, (0, y_offset))
      y_offset += img.height

  png_buffer = BytesIO()
  combined.save(png_buffer, format="PNG")
  return base64.b64encode(png_buffer.getvalue()).decode("utf-8")


def get_email_image_preview(message, comm_id=None):
  body = message.get('body')
  subject = message.get('subject')
  person_id = message.get('person_id')
  
  company_config_id = message.get('company_config_id')
  existing_html = None
  
  if comm_id:
    comm = Communication.objects.get(id=comm_id)
    if comm.email_html_content:
      existing_html = comm.email_html_content
    person = comm.person
    person = PersonSerializer(person).data if person else None
    config_company = comm.company_config.company_configs.first()
    config_company = CompanySerializer(config_company).data if config_company else None
    company = get_communication_company(comm, config_company)
    body = refactor_text(body, get_com_values(person, comm, company), escape_values=True)
    subject = refactor_text(subject, get_com_values(person, comm, company), escape_values=True)

  else:
    person = Person.objects.get(id=person_id)
    person = PersonSerializer(person).data if person else None
    company_config = CompanyConfig.objects.get(id=company_config_id)
    config_company = company_config.company_configs.first()
    config_company = CompanySerializer(config_company).data if config_company else None
    company = config_company

  # Si l'empresa del contracte no té logo, es fa servir el de la configuració
  logo = get_communication_logo(comm if comm_id else None, config_company)
  
  body = mark_safe(body.replace('\n', '<br>'))
  subject = mark_safe(subject.replace('\n', '<br>'))
  now_date = datetime.now().date()
  if existing_html:
    html_content = existing_html
  else:
    html_content = render_to_string(
        'basic_email.html',
        {
            'company': company,
            'person': person,
            'address': "",
            'subject': subject,
            'body': body,
            'now_date': now_date,
            'logo': logo,
        }
    )
  try:
    image_base64 = html_to_png_base64(html_content)
  except Exception as e:
    print(f"Error generating image: {e}")
    
    # Si falla és probable que sigui per la plantilla anterior a aquest canvi
    html_content = render_to_string(
        'basic_email.html',
        {
            'company': company,
            'person': person,
            'address': "",
            'subject': subject,
            'body': body,
            'now_date': now_date,
            'logo': logo,
        }
    )
    image_base64 = html_to_png_base64(html_content)
    

  return Response(
    {"image_base64": image_base64, "content_type": "image/png"},
    status=status.HTTP_200_OK,
  )