from django.core.management.base import BaseCommand, CommandError

from billing.models import Invoice
from billing.utils.barcode_service import set_late_payment_fields
from coredata.models import ConfigProject


class Command(BaseCommand):
    help = (
        "Omple el recàrrec de pagament fora del període voluntari (late_payment_*) de les factures "
        "emeses i pendents que encara no el tenen. Per defecte només ho mostra; amb --apply ho desa."
    )

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help="Desa els canvis (sense això, només es mostra).")

    def handle(self, *args, **options):
        status_token = ConfigProject.objects.filter(token='invoice_status_confirmed_token').values_list('value', flat=True).first()
        if not status_token:
            raise CommandError("Falta el ConfigProject invoice_status_confirmed_token")
        invoices = Invoice.objects.filter(
            status__token=status_token, left_to_pay__gt=0, due_date__isnull=False, late_payment_amount__isnull=True,
        ).exclude(payment_type_token_final__in=['DIRECT_DEBIT', 'BANK_TRANSFER'])

        seen = filled = 0
        for invoice in invoices.iterator():
            seen += 1
            if set_late_payment_fields(invoice):
                filled += 1
                if options['apply']:
                    invoice.save(update_fields=['late_payment_percent', 'late_payment_amount', 'late_payment_due_date'])
        mode = 'desades' if options['apply'] else 'sense desar (afegeix --apply)'
        self.stdout.write(f"Factures revisades: {seen}. Amb recàrrec: {filled} ({mode}).")
