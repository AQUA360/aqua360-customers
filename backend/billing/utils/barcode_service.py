from io import BytesIO
import os
import re
import base64
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
import barcode
from barcode.writer import SVGWriter, ImageWriter
from coredata.models import ConfigProject
from coredata.utils.test_environment import is_test_env, TEST_BARCODE_TRANSMITTER
from service.utils.company_bank_service import get_company_bank, get_payment_company_bank

class BarcodeResponse(list):
    """
    Clase para mantener compatibilidad con llamadas que esperan una lista [rv, string]
    pero permitiendo acceder a los valores extraídos y al método getvalue() directamente.
    """
    def __init__(self, rv, barcode_string, barcode_values):
        super().__init__([rv, barcode_string])
        self.barcode_values = barcode_values
    
    def getvalue(self):
        return self[0].getvalue()

def get_reference_suffix(bank_account=None):
    """
    Sufix del compte bancari; si no en té, el global de la configuració (o '501').
    """
    suffix = str(bank_account.barcode_suffix).strip() if bank_account and bank_account.barcode_suffix else ''
    if not suffix:
        config = ConfigProject.objects.filter(token='reference_suffix_barcode_token').first()
        suffix = str(config.value) if config and config.value else '501'
    if not (len(suffix) == 3 and suffix.isascii() and suffix.isdigit()):
        suffix = '501'
    return suffix

def get_payments_company_bank(payments, company):
    """
    Compte de cobrament comú als pagaments d'un grup, resolt per a cada pagament
    amb el mateix criteri que el document individual (get_payment_company_bank).
    Si el grup barreja comptes, o és buit, es fa servir el compte per defecte de l'empresa.
    """
    banks = {get_payment_company_bank(company, payment) for payment in payments}
    return banks.pop() if len(banks) == 1 else get_company_bank(company)

def get_barcode_values(barcode_data):
    """
    Calcula y retorna los valores individuales que componen el código de barras.
    """
    company = barcode_data.get('company')
    if not company:
        raise Exception("Company not found")
    
    app_id = '90'
    format_type = '507'
    after_format = '00'
    
    vat = company.vat

    bank_account = (barcode_data['company_bank'] if 'company_bank' in barcode_data
                    else get_company_bank(company, barcode_data.get('invoice')))
    if bank_account and bank_account.barcode_cif:
        vat = bank_account.barcode_cif
    
    transmitter_numeric = re.sub(r'[^0-9]', '', vat or '')
    if not transmitter_numeric:
        raise Exception("Company VAT does not contain any digits")
    transmitter = str(int(transmitter_numeric)).zfill(8)
    if is_test_env():
        # A test, un emissor inexistent: el codi de barres no es pot pagar.
        transmitter = TEST_BARCODE_TRANSMITTER
    
    reference = barcode_data.get('reference')
    if not reference:
        raise Exception("Reference not found")
    
    reference = str(reference).zfill(11)
        
    ident = barcode_data.get('ident')
    if not ident:
        raise Exception("Ident not found")                   
    
    total_final = barcode_data.get('total_final')
    if total_final == None:
        raise Exception("Total final not found")
        
    total_decimals = str(total_final)[str(total_final).find('.'):].replace('.','')
    total_whole = int(total_final) 
    total_str = repeat_to_at_least_length('0', 8 - len(str(total_whole))) + str(total_whole) + str(total_decimals) + repeat_to_at_least_length('0', 2 - len(str(total_decimals))) 
    
    final_digit = '0'                   # to check
    reference_suffix = get_reference_suffix(bank_account)
    
    # Cálculo del dígito de control para la referencia
    sum_all = int(transmitter) + int(reference_suffix) + int(reference) + int(ident) + int(str(total_final).replace('.',''))
    divided = sum_all / 97
    decimal_part = str(divided).split('.')[-1]
    
    control_digit = 100 - int(decimal_part[:2])
    if control_digit == 100:
        control_digit = 0
    
    reference_with_control = f"{reference}{repeat_to_at_least_length('0', 2 - len(str(control_digit)))}{control_digit}"
    
    return {
        'app_id': app_id,
        'format_type': format_type,
        'transmitter': transmitter,
        'suffix': reference_suffix,
        'display_reference': reference_with_control,
        'reference': f"{reference_suffix}{reference_with_control}",
        'ident': ident,
        'total': f'{total_str}{final_digit}',
    }

def generate_barcode(barcode_data, show_string=True):
    """ 
    https://www.caixabank.es/deployedfiles/empresas/Estaticos/pdf/Transferenciasyficheros/Cuaderno64_Junio_2016.pdf
    """
    barcode_values = get_barcode_values(barcode_data)
    
    final_barcode_string = (
        f"{barcode_values['app_id']}"
        f"{barcode_values['format_type']}"
        f"{barcode_values['transmitter']}"
        f"{barcode_values['reference']}"
        f"{barcode_values['ident']}"
        f"{barcode_values['total']}"
    )
    
    code128 = barcode.get_barcode_class('code128')
    barcode_instance = code128(final_barcode_string, writer=ImageWriter())
        
    options = {
        'module_width': 0.3,  
        'module_height': 9.0,  
        'font_size': 9.0,
        'write_text': show_string,
    }
    
    rv = BytesIO()
    barcode_instance.write(rv, options)
    return rv
    
def repeat_to_at_least_length(s, wanted):
    if wanted >= 0:
        return s * (wanted//len(s))
    return ''

def _config_value(token):
    config = ConfigProject.objects.filter(token=token).first()
    return str(config.value).strip() if config and config.value else ''

def get_late_payment_extra_days():
    """Dies addicionals del termini tardà (`late_payment_extra_days`); 30 si no és un enter >= 1."""
    try:
        days = int(_config_value('late_payment_extra_days') or 30)
    except ValueError:
        return 30
    return days if days >= 1 else 30

def get_late_payment_percent():
    """Percentatge del recàrrec (`late_payment_surcharge_percent`); 0 si no està configurat o no és vàlid."""
    try:
        return Decimal(_config_value('late_payment_surcharge_percent').replace(',', '.') or '0')
    except Exception:
        return Decimal('0')

def refresh_late_payment_due_date(invoice):
    """
    Torna a calcular la data límit del termini tardà quan canvia el venciment, sense tocar
    l'import ja fixat. No desa la factura.
    """
    if not invoice.due_date:
        invoice.late_payment_amount = None
        invoice.late_payment_due_date = None
        return
    if invoice.late_payment_amount:
        try:
            invoice.late_payment_due_date = invoice.due_date + timedelta(days=get_late_payment_extra_days())
        except OverflowError:
            invoice.late_payment_amount = None
            invoice.late_payment_due_date = None

def refresh_late_payment_amount(invoice):
    """
    Torna a calcular l'import del recàrrec quan canvia el pendent (p. ex. en tornar pagaments).
    Sense pendent, deixa d'oferir l'import (la data límit es conserva: marca que la factura
    ha tingut recàrrec). No desa la factura. Si la factura mai no n'ha tingut, no fa res.
    """
    if invoice.late_payment_amount is None and invoice.late_payment_due_date is None:
        return
    terms = get_late_payment_terms(invoice.left_to_pay, invoice.due_date) if (invoice.left_to_pay or 0) > 0 else None
    invoice.late_payment_amount = terms['amount'] if terms else None
    if terms:
        invoice.late_payment_due_date = terms['limit_date']

def get_late_payment_terms(total_final, due_date):
    """
    Condicions de pagament fora del període voluntari (recàrrec). Font única del càlcul:
    la fan servir el codi de barres, el PDF i l'Oficina Virtual.
    Només si el ConfigProject `late_payment_surcharge_percent` és > 0 (si no, None).
    - Import: total + el percentatge (arrodonit al cèntim).
    - Vàlid des del dia següent a due_date i fins a due_date + `late_payment_extra_days`
      dies (per defecte 30).
    """
    if not due_date or total_final is None:
        return None
    percent = get_late_payment_percent()
    if percent <= 0:
        return None
    extra_days = get_late_payment_extra_days()

    base = Decimal(str(total_final))
    cent = Decimal('0.01')
    surcharge = (base * percent / Decimal(100)).quantize(cent, rounding=ROUND_HALF_UP)
    try:
        valid_from = due_date + timedelta(days=1)
        limit_date = due_date + timedelta(days=extra_days)
    except OverflowError:
        return None
    return {
        'amount': (base + surcharge).quantize(cent),
        'surcharge': surcharge,
        'percent': percent,
        'valid_from': valid_from,
        'limit_date': limit_date,
    }

def set_late_payment_fields(invoice):
    """
    Fixa a la factura el recàrrec del pagament fora del període voluntari (percentatge,
    import i data límit), segons la configuració d'ara. No desa la factura.
    Sense configuració, amb domiciliació o transferència, o sense import pendent, les deixa buides.
    """
    terms = None
    if (invoice.payment_type_token_final not in ('DIRECT_DEBIT', 'BANK_TRANSFER')
            and invoice.left_to_pay and invoice.left_to_pay > 0):
        terms = get_late_payment_terms(invoice.left_to_pay, invoice.due_date)
    invoice.late_payment_amount = terms['amount'] if terms else None
    invoice.late_payment_due_date = terms['limit_date'] if terms else None
    return terms

def get_late_payment_barcode(barcode_data, invoice):
    """
    Segon codi de barres per pagar fora del període voluntari, a partir del recàrrec
    guardat a la factura (late_payment_*). La data límit és la identificació del codi.
    Retorna les dades per a la plantilla (barcode en base64 inclòs), o None si la factura no en té.
    """
    if not invoice.late_payment_amount or not invoice.late_payment_due_date:
        return None
    late_data = dict(barcode_data, total_final=invoice.late_payment_amount,
                     ident=invoice.late_payment_due_date.strftime("%d%m%y"))
    image = generate_barcode(late_data)
    return {
        'barcode': base64.b64encode(image.getvalue()).decode('utf-8'),
        'barcode_values': get_barcode_values(late_data),
        'amount': invoice.late_payment_amount,
        'percent': get_late_payment_percent(),
        'valid_from': invoice.due_date + timedelta(days=1) if invoice.due_date else None,
        'limit_date': invoice.late_payment_due_date,
    }
