import unicodedata
from collections import defaultdict
from itertools import islice

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import F

from billing.models import Invoice, Payment
from coredata.models import Person

BATCH_SIZE = 200


def batched(items, size):
    iterator = iter(items)
    while batch := list(islice(iterator, size)):
        yield batch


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
            help='Limita el nombre de factures i de pagaments a revisar (per fer proves).',
        )

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        limit = options['limit']

        persons = {
            person.token: person
            for person in Person.objects.exclude(token__isnull=True).exclude(token='')
            .only('token', 'name', 'surname').order_by('-id')
        }
        checked, invoice_names = self.corrections(Invoice.objects.all(), persons, limit)
        _, payment_names = self.corrections(
            Payment.objects.filter(invoice__customer_token_final=F('customer_token_final')), persons, limit)

        for model, names in ((Invoice, invoice_names), (Payment, payment_names)):
            for pk, (_old, new_name) in names.items():
                self.stdout.write(f"{model.__name__} ID {pk}: -> '{new_name}'")
            if not dry_run:
                self.apply(model, names)

        verb = "es corregirien" if dry_run else "corregides"
        self.stdout.write(self.style.SUCCESS(f"Factures revisades: {checked}"))
        self.stdout.write(self.style.SUCCESS(f"Factures {verb}: {len(invoice_names)}"))
        self.stdout.write(self.style.SUCCESS(f"Pagaments {verb}: {len(payment_names)}"))

    def corrections(self, queryset, persons, limit):
        """Files revisades i {id: (nom actual, nom corregit)} de les que cal corregir."""
        rows = (
            queryset.exclude(customer_token_final__isnull=True).exclude(customer_token_final='')
            .exclude(customer_final__isnull=True).exclude(customer_final='')
            .order_by('id').values_list('id', 'customer_token_final', 'customer_final')
        )
        if limit:
            rows = rows[:limit]
        checked, names = 0, {}
        for pk, token, current in rows.iterator(chunk_size=5000):
            checked += 1
            person = persons.get(token)
            new_name = corrected_name(current, person) if person else None
            if new_name:
                names[pk] = (current, new_name)
        return checked, names

    def apply(self, model, names):
        """Desa per lots curts, per no bloquejar les factures mentre s'hi treballa.

        Amb update(), sense senyals: els de Payment recalculen l'estat de la factura i els
        compromisos, i aquí no s'han de tocar. Si el nom ha canviat mentrestant, es respecta.
        """
        by_change = defaultdict(list)
        for pk, change in names.items():
            by_change[change].append(pk)
        for changes in batched(by_change.items(), BATCH_SIZE):
            with transaction.atomic():
                for (old_name, new_name), pks in changes:
                    model.objects.filter(pk__in=pks, customer_final=old_name).update(customer_final=new_name)
