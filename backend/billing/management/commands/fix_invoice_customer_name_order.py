import unicodedata

from django.core.management.base import BaseCommand
from django.db import transaction

from billing.models import Invoice, Payment
from coredata.models import Person


def _normalize(value):
    """Majúscules, sense accents i amb els espais col·lapsats, per comparar noms."""
    value = unicodedata.normalize('NFKD', value or '')
    value = ''.join(c for c in value if not unicodedata.combining(c))
    return ' '.join(value.upper().split())


def corrected_name(current, person):
    """
    Retorna el nom amb l'ordre «nom cognoms» si `current` és exactament
    «cognoms nom» de la persona; si no, None (no cal tocar-lo).
    """
    name = (person.name or '').strip()
    surname = (person.surname or '').strip()
    if not name or not surname:
        return None
    normalized = _normalize(current)
    if normalized == _normalize(f"{name} {surname}"):
        return None
    if normalized != _normalize(f"{surname} {name}"):
        return None
    new_name = f"{name} {surname}"
    return new_name.upper() if current == current.upper() else new_name


class Command(BaseCommand):
    help = (
        "Unifica l'ordre del titular desat a les factures (`customer_final`) i als seus "
        "pagaments: les que el tenen com a «cognoms nom» (p. ex. factures migrades) "
        "passen a «nom cognoms», com les emeses des d'aquesta plataforma. Només toca "
        "els casos en què el text coincideix exactament amb el nom i cognoms de la "
        "persona de `customer_token_final`. Execució puntual."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run', action='store_true',
            help='Mostra què es corregiria sense fer canvis a la base de dades.',
        )
        parser.add_argument(
            '--limit', type=int, default=None,
            help='Limita el nombre de factures a revisar (per fer proves).',
        )

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        limit = options['limit']

        invoices = Invoice.objects.filter(
            customer_token_final__isnull=False,
            customer_final__isnull=False,
        ).exclude(customer_token_final='').exclude(customer_final='').order_by('id')
        if limit:
            invoices = invoices[:limit]

        persons = {}
        checked = fixed_invoices = fixed_payments = 0

        with transaction.atomic():
            for invoice in invoices.iterator(chunk_size=500):
                checked += 1
                token = invoice.customer_token_final
                if token not in persons:
                    persons[token] = Person.objects.filter(token=token).first()
                person = persons[token]
                if person is None:
                    continue

                new_name = corrected_name(invoice.customer_final, person)
                if new_name:
                    fixed_invoices += 1
                    self.stdout.write(f"Factura ID {invoice.id}: -> '{new_name}'")
                    if not dry_run:
                        # update(): sense senyals, només canvia el nom
                        Invoice.objects.filter(pk=invoice.pk).update(customer_final=new_name)

                payments = Payment.objects.filter(
                    invoice=invoice, customer_token_final=token,
                ).exclude(customer_final__isnull=True)
                for payment in payments:
                    new_payment_name = corrected_name(payment.customer_final, person)
                    if not new_payment_name:
                        continue
                    fixed_payments += 1
                    if not dry_run:
                        # update(): els senyals de Payment recalculen l'estat de la factura
                        # i els compromisos, i aquí no s'han de tocar
                        Payment.objects.filter(pk=payment.pk).update(customer_final=new_payment_name)

            if dry_run:
                transaction.set_rollback(True)

        verb = "es corregirien" if dry_run else "corregides"
        self.stdout.write(self.style.SUCCESS(f"Factures revisades: {checked}"))
        self.stdout.write(self.style.SUCCESS(f"Factures {verb}: {fixed_invoices}"))
        self.stdout.write(self.style.SUCCESS(f"Pagaments {verb}: {fixed_payments}"))
