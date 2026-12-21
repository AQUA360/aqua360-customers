"""Saldo (moneder) d'un compromís de pagament.

Un compromís amb contracte fa servir el moneder del contracte (PiggyBank). Un compromís sense contracte
(per persona) fa servir el moneder de la persona (PersonPiggyBank). Només n'hi ha un d'aplicable."""
from decimal import Decimal

from django.db import transaction
from django.db.models import F

from contract.models import PiggyBankMovement
from coredata.models import PersonPiggyBank, PersonPiggyBankMovement
from coredata.utils.name_utils import generate_token


def get_deposit_piggy_bank(deposit):
    """Moneder aplicable al compromís: el del contracte o, sense contracte, el de la persona. None si no n'hi ha."""
    if not deposit:
        return None
    if deposit.contract_id:
        return deposit.contract.piggy_bank
    person = deposit.person
    return person.piggy_bank if person else None


def get_deposit_balance(deposit):
    piggy_bank = get_deposit_piggy_bank(deposit)
    return Decimal(str(piggy_bank.amount)) if piggy_bank else Decimal('0')


def _create_movement(piggy_bank, deposit, amount, is_positive, movement_date, payment=None):
    if isinstance(piggy_bank, PersonPiggyBank):
        return PersonPiggyBankMovement.objects.create(
            token=generate_token(PersonPiggyBankMovement), person_piggy_bank=piggy_bank, amount=amount,
            is_positive=is_positive, movement_date=movement_date, payment=payment, commitment_deposit=deposit)
    return PiggyBankMovement.objects.create(
        token=generate_token(PiggyBankMovement), piggy_bank=piggy_bank, amount=amount,
        is_positive=is_positive, movement_date=movement_date, payment=payment, commitment_deposit=deposit)


def debit_deposit_balance(deposit, amount, movement_date, payment=None):
    """Descompta `amount` del moneder del compromís (sense baixar de 0) i registra el moviment.

    El moneder és compartit (el del contracte o el de la persona, amb diversos compromisos), així
    que es bloqueja i es rellegeix dins la transacció abans de calcular el saldo.

    Torna el moviment, o None si el compromís no té moneder."""
    piggy_bank = get_deposit_piggy_bank(deposit)
    if not piggy_bank:
        return None
    with transaction.atomic():
        piggy_bank = type(piggy_bank).objects.select_for_update().get(id=piggy_bank.id)
        piggy_bank.amount = max(Decimal(str(piggy_bank.amount)) - Decimal(str(amount)), Decimal('0'))
        piggy_bank.save(update_fields=['amount'])
        return _create_movement(piggy_bank, deposit, amount, False, movement_date, payment)


def credit_deposit_balance(deposit, amount, movement_date):
    """Abona `amount` al moneder del compromís i registra el moviment, tot en una transacció
    (si falla el moviment, no queda cap abonament). None si no té moneder."""
    piggy_bank = get_deposit_piggy_bank(deposit)
    if not piggy_bank:
        return None
    with transaction.atomic():
        type(piggy_bank).objects.filter(id=piggy_bank.id).update(amount=F('amount') + amount)
        piggy_bank.refresh_from_db(fields=['amount'])
        return _create_movement(piggy_bank, deposit, amount, True, movement_date)
