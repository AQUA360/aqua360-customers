"""Protecció de l'entorn de test: les dades generades allà no han de poder fer cobrar ni enviar res real.

L'entorn de test es detecta només pel valor d'`ENV` del `.env` (`ENV=test`).
"""

import copy

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

TEST_ENV_VALUE = "test"

# Valors que no corresponen a cap compte, entitat ni emissor real.
TEST_IBAN = "ES0000000000000000000000"  # Dígits de control 00: cap banc no l'accepta.
TEST_BIC = "TESTESMMXXX"
TEST_CREDITOR_ID = "TEST"
TEST_BARCODE_TRANSMITTER = "00000000"


def test_email_recipient():
    """Adreça que rep tots els correus a test (`TEST_EMAIL_RECIPIENT`), o None si no n'hi ha cap de vàlida."""
    address = (getattr(settings, "TEST_EMAIL_RECIPIENT", "") or "").strip()
    try:
        validate_email(address)
    except ValidationError:
        return None
    return address


def is_test_env():
    """True si el `.env` marca aquesta instal·lació com a test (`ENV=test`)."""
    return (getattr(settings, "ENV", "") or "").strip().lower() == TEST_ENV_VALUE


def neutralize_sepa_tree(root):
    """Substitueix, a l'arbre XML d'una remesa, els comptes i identificadors reals per valors de prova.

    Només fa res a l'entorn de test. Els valors mantenen el format de l'esquema, de manera que el fitxer
    continua validant, però el banc el rebutja. Retorna l'arrel (modificada al lloc).
    """
    if not is_test_env():
        return root
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag == "IBAN":
            element.text = TEST_IBAN
        elif tag in ("BIC", "BICFI"):
            element.text = TEST_BIC
    return root


def masked_bank(bank):
    """Compte bancari de l'empresa per mostrar-lo en un document: a test, sense el número real.

    Accepta un compte (model) o les seves dades serialitzades (dict). Retorna una còpia amb l'IBAN i el
    BIC de prova, mai l'original (que no es pot desar per error). Fora de test, el mateix compte.
    """
    if bank is None or not is_test_env():
        return bank
    if isinstance(bank, dict):
        return {**bank, "iban": TEST_IBAN, "swift": TEST_BIC}
    clone = copy.copy(bank)
    clone.iban = TEST_IBAN
    clone.swift = TEST_BIC
    return clone


def masked_account(value):
    """IBAN solt per mostrar en un document: a test, l'IBAN de prova (si en té)."""
    if not value or not is_test_env():
        return value
    return TEST_IBAN


def masked_swift(value):
    """BIC/SWIFT solt per mostrar en un document: a test, el BIC de prova (si en té)."""
    if not value or not is_test_env():
        return value
    return TEST_BIC
