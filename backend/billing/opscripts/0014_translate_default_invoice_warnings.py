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
        "El contracte està de baixa: la factura s'ha exclòs de la facturació. "
        "Torneu-la a incloure només si s'ha de facturar.",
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
            "El contrato está de baja: la factura se ha excluido de la facturación. "
            "Volved a incluirla solo si se debe facturar.",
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
            "O contrato está de baixa: a factura excluíuse da facturación. "
            "Volvede incluíla só se se debe facturar.",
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
            "The contract is terminated: the invoice was excluded from billing. "
            "Include it again only if it must be billed.",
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
