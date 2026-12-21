"""Translate the default invoice warnings to the installation language.

The migrations that create the "pending termination" and "terminated contract" invoice
warnings seed them in Catalan, so installations in another language show them untranslated
in pre-invoices. Warnings are installation data (editable), so only the ones whose name and
description still match the Catalan default are translated.
"""
from django.conf import settings
from django.core.management.color import color_style

from billing.models import InvoiceWarning

style = color_style()

CATALAN = {
    "pending_termination": (
        "Contracte amb baixa pendent",
        "El contracte té una baixa iniciada i no finalitzada (p. ex. un canvi de titular): "
        "reviseu si la factura ha d'anar a la nova alta.",
    ),
    "terminated_contract": (
        "Contracte de baixa",
        "El contracte està de baixa i l'usuari l'ha triat per facturar en confirmar la facturació.",
    ),
}

TRANSLATIONS = {
    "es": {
        "pending_termination": (
            "Contrato con baja pendiente",
            "El contrato tiene una baja iniciada y no finalizada (p. ej. un cambio de titular): "
            "revisad si la factura debe ir a la nueva alta.",
        ),
        "terminated_contract": (
            "Contrato de baja",
            "El contrato está de baja y el usuario lo ha elegido para facturar al confirmar la facturación.",
        ),
    },
    "gl": {
        "pending_termination": (
            "Contrato con baixa pendente",
            "O contrato ten unha baixa iniciada e non finalizada (p. ex. un cambio de titular): "
            "revisade se a factura debe ir á nova alta.",
        ),
        "terminated_contract": (
            "Contrato de baixa",
            "O contrato está de baixa e o usuario elixiuno para facturar ao confirmar a facturación.",
        ),
    },
    "en": {
        "pending_termination": (
            "Contract with pending termination",
            "The contract has a termination that was started but not completed (e.g. a change "
            "of holder): check whether the invoice should go to the new contract.",
        ),
        "terminated_contract": (
            "Terminated contract",
            "The contract is terminated and the user chose it for billing when confirming the billing.",
        ),
    },
}


def run():
    translations = TRANSLATIONS.get(settings.LANGUAGE)
    if not translations:
        print(style.SUCCESS("Installation language needs no translation: nothing to do."))
        return

    for token, (name, description) in translations.items():
        warning = InvoiceWarning.objects.filter(token=token).first()
        if warning is None:
            continue
        if (warning.name, warning.description) != CATALAN[token]:
            print(f"Warning '{token}' was customised: left untouched.")
            continue
        warning.name = name
        warning.description = description
        warning.save(update_fields=["name", "description", "updated_at"])
        print(style.SUCCESS(f"Warning '{token}' translated to '{settings.LANGUAGE}'."))
