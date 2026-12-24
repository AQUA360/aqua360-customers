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
        tokens = ['invoice_status_confirmed_token', 'invoice_status_sent_token', 'invoice_status_expired_token']
        status_tokens = list(ConfigProject.objects.filter(token__in=tokens).values_list('value', flat=True))
        if not status_tokens:
            raise CommandError("Falten els ConfigProject d'estat de factura (confirmada, enviada, vençuda)")
        invoices = Invoice.objects.filter(
            status__token__in=status_tokens, left_to_pay__gt=0, due_date__isnull=False, late_payment_amount__isnull=True,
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
