from django.test import TestCase

from billing.models import Invoice
from billing.views.invoice_pdf_view import _generate_report_invoice_pdf
from contract.models import Contract
from coredata.models import Address, Country, PersonAddress
from service.models import Company


class InvoicePdfForeignAddressTest(TestCase):
    """El PDF de la factura no ha de fallar si l'adreça de contacte té la població escrita a mà."""

    def test_pdf_with_contact_address_without_linked_city(self):
        country = Country.objects.create(name='Andorra', iso_code='AD')
        address = Address.objects.create(
            postal_code='AD700', city_name='Escaldes-Engordany', country=country,
        )
        contact = PersonAddress.objects.create(address=address, is_billing=False)
        Contract.objects.bulk_create([Contract(token='C-FOREIGN', address_contact=contact)])
        contract = Contract.objects.get(token='C-FOREIGN')
        company = Company.objects.create(name='Empresa', vat='B12345678', is_default=True, is_active=True)
        Invoice.objects.bulk_create([
            Invoice(token='1001', serie_final='FC/1', contract=contract, company=company),
        ])
        invoice = Invoice.objects.get(token='1001')

        file_url, document_id, buffer = _generate_report_invoice_pdf(invoice, save_pdf=False)

        self.assertTrue(buffer.getvalue().startswith(b'%PDF'))
