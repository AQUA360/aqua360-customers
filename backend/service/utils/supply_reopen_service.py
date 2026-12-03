"""Reobertura ràpida dels punts d'un tall de subministrament.

Fins ara, reobrir un punt tallat volia dir fer a mà, contracte per contracte, una
factura personalitzada amb els productes de reconnexió i l'ordre de reposar el
subministrament. Aquest servei ho fa per a diversos punts alhora:

- una factura confirmada per contracte amb les tarifes triades (per defecte, les
  marcades com a `PriceRate.is_supply_reopen_fee`), igual que la factura de
  despeses de la gestió d'impagats (`claimrequest.tasks`);
- una ordre de reposar el subministrament per punt, creada amb el mateix
  serialitzador que la pantalla, perquè tingui el mateix token, adreça, estat i
  enviament al GMAO (que només es publica en confirmar la transacció).

Treure els punts del tall ho fa la vista, amb la mateixa lògica que
`remove-supply-point`.
"""

import uuid

from django.utils import timezone
from django.utils.translation import gettext as _

from coredata.models import ConfigProject
from pricing.models import PriceRate

# Tipus d'ordre per reposar el subministrament. Es pot canviar per explotació
# amb el ConfigProject; si no hi és, el token estàndard de les dades inicials.
RESTORE_ORDER_TYPE_CONFIG_TOKEN = 'order_type_supply_restore_token'
RESTORE_ORDER_TYPE_DEFAULT_TOKEN = 'restore_supply'


def restore_order_type():
    from order.models import OrderType

    config = ConfigProject.objects.filter(token=RESTORE_ORDER_TYPE_CONFIG_TOKEN).first()
    token = config.value if config and config.value else RESTORE_ORDER_TYPE_DEFAULT_TOKEN
    return OrderType.objects.filter(token=token).first()


def default_reopen_price_rates():
    return PriceRate.objects.filter(is_supply_reopen_fee=True, is_active=True).select_related('product')


def active_contract(supply_point):
    """Contracte vigent del punt: el d'estat actiu i, si no n'hi ha, l'últim actiu."""
    contracts = supply_point.contracts.filter(is_active=True).select_related('holder', 'status', 'payment')
    config = ConfigProject.objects.filter(token='contract_active_token').first()
    if config and config.value:
        contract = contracts.filter(status__token=config.value).order_by('-id').first()
        if contract:
            return contract
    return contracts.order_by('-id').first()


def _payment_data(contract, payment_type_id):
    """Forma de pagament de la factura.

    Sense forma triada, o si és la mateixa que la del contracte, la del contracte
    sencera (compte del titular, compte de l'empresa i dades de facturació
    electrònica). Amb una altra (per exemple, efectiu a l'oficina), només el tipus.
    """
    general_payment = contract.payment
    if payment_type_id and (not general_payment or general_payment.type_id != int(payment_type_id)):
        return {'type_id': int(payment_type_id)}
    if not general_payment:
        return None
    return {
        'type_id': general_payment.type_id,
        'IBAN': general_payment.IBAN_id,
        'company_iban': general_payment.company_iban_id,
        'electronic_data': {
            'accounting_office': general_payment.accounting_office,
            'managing_body': general_payment.managing_body,
            'processing_unit': general_payment.processing_unit,
            'command': general_payment.command,
            'record': general_payment.record,
        },
    }


def _generate_invoice(contract, price_rates, payment_type_id):
    from billing.models import InvoiceStatus
    from billing.utils.confirm_invoice_service import confirm_invoice
    from billing.utils.invoice_service import generate_empty_invoice

    invoice = generate_empty_invoice(
        contract, None, contract.holder, _("Reobertura de subministrament"),
        _payment_data(contract, payment_type_id), None,
        price_rates=price_rates, is_budget=False,
    )
    if not invoice.line_items.exists():
        return None, (
            _("No s'ha pogut generar cap línia de factura per al contracte %(contract)s: "
              "comproveu que les tarifes triades tinguin un rang de facturació actiu.")
            % {'contract': contract.token}
        )
    invoice.status = InvoiceStatus.objects.get(
        token=ConfigProject.objects.get(token='invoice_status_confirmed_token').value
    )
    confirm_invoice(invoice)
    return invoice, None


def _supply_cut_order_reason():
    """Motiu de les ordres que es creen des de la pantalla del tall.

    La regió del tall només ensenya les ordres amb aquest motiu (o les de
    tallar): sense, l'ordre de reposar no s'hi veuria. El ConfigProject guarda
    el token del motiu (o el seu id), com llegeix el frontend.
    """
    from order.models import OrderReason

    config = ConfigProject.objects.filter(token='order_reason_customer_supply_cut').first()
    value = (config.value or '').strip() if config else ''
    if not value:
        return None
    reason = OrderReason.objects.filter(token=value).first()
    if not reason and value.isdigit():
        reason = OrderReason.objects.filter(id=int(value)).first()
    return reason


def _create_order(request, supply_cut, supply_point, contract, order_type, observation):
    from order.serializers.order_serializer import OrderSaveSerializer

    lines = [
        f"{_('Reobertura del tall')}: {supply_cut.token or supply_cut.id}",
        f"{_('Punt de subministrament')}: {supply_point.token or supply_point.id}",
    ]
    if contract:
        lines.append(f"{_('Contracte')}: {contract.token}")
    if observation:
        lines.append(observation)

    reason = _supply_cut_order_reason()
    serializer = OrderSaveSerializer(
        data={
            # El serialitzador el substitueix pel token definitiu en crear-la.
            'token': f"reopen-{uuid.uuid4().hex}",
            'supply_point': supply_point.id,
            'contract': contract.id if contract else None,
            'type': order_type.id,
            'reason': reason.id if reason else None,
            'description': "\n".join(lines),
            'dueDateAt': timezone.localdate().isoformat(),
        },
        context={'request': request},
    )
    if not serializer.is_valid():
        return None, (
            _("No s'ha pogut crear l'ordre del punt %(sp)s: %(errors)s")
            % {'sp': supply_point.token or supply_point.id, 'errors': serializer.errors}
        )
    return serializer.save(), None


def reopen_supply_points(request, supply_cut, supply_points, *, price_rate_ids=None,
                         payment_type_id=None, generate_invoice=True, create_orders=True,
                         observation=None):
    """Factura i ordre de reconnexió dels punts indicats d'un tall.

    S'ha de cridar dins una transacció: si un punt falla, no ha de quedar res fet.
    Retorna `(results, error)`: per punt, el contracte, la factura i l'ordre
    creats; o bé el missatge per a l'usuari, i llavors qui crida ha de desfer la
    transacció. Els errors previstos no van per excepcions perquè el missatge
    que arriba a la resposta no surti mai d'una excepció.
    """
    if not supply_points:
        return None, _("Cal triar almenys un punt del tall.")

    price_rates = []
    if generate_invoice:
        if price_rate_ids:
            price_rates = list(PriceRate.objects.filter(id__in=price_rate_ids, is_active=True))
        if not price_rates:
            return None, _("Cal triar almenys una tarifa per a la factura de reobertura.")

    order_type = None
    if create_orders:
        order_type = restore_order_type()
        if not order_type:
            return None, (
                _("No hi ha cap tipus d'ordre per reposar el subministrament (token «%(token)s»).")
                % {'token': RESTORE_ORDER_TYPE_DEFAULT_TOKEN}
            )

    results = []
    invoices_by_contract = {}
    for supply_point in supply_points:
        contract = active_contract(supply_point)
        invoice = None
        if generate_invoice:
            if not contract:
                return None, (
                    _("El punt %(sp)s no té cap contracte actiu per fer-li la factura.")
                    % {'sp': supply_point.token or supply_point.id}
                )
            # Un contracte amb més d'un punt al tall paga la reconnexió un sol cop.
            invoice = invoices_by_contract.get(contract.id)
            if invoice is None:
                invoice, error = _generate_invoice(contract, price_rates, payment_type_id)
                if error:
                    return None, error
                invoices_by_contract[contract.id] = invoice

        order = None
        if create_orders:
            order, error = _create_order(request, supply_cut, supply_point, contract, order_type, observation)
            if error:
                return None, error

        results.append({
            'supply_point': {'id': supply_point.id, 'token': supply_point.token},
            'contract': {'id': contract.id, 'token': contract.token} if contract else None,
            'invoice': {'id': invoice.id, 'serie_final': invoice.serie_final} if invoice else None,
            'order': {'id': order.id, 'token': order.token} if order else None,
        })
    return results, None
