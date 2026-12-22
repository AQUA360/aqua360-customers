from django.db import transaction
from django.db.models import Q
from django.utils.translation import gettext as _

from billing.models import Invoice, Reading
from billing.utils.reading_filters import BILLED_READING_FILTER, PENDING_READING_FILTER
from contract.models import ContractRequest
from coredata.models import ConfigProject


# "Facturar període complert": quan el punt de subministrament té un contracte anterior (el
# que es dóna de baixa amb la sol·licitud), la lectura inicial del nou titular no s'entra a
# mà: es tria l'inici o el final del darrer període d'aquell contracte.
#
#   R0 ───────── R1
#   inici        final
#
# - "final": la inicial és una còpia de R1. El consum R0→R1 es queda a l'antic titular.
# - "start": la inicial és una còpia de R0. En finalitzar l'alta, R1 passa al contracte nou
#   (move_newer_readings_to_contract). Només si R1 no està facturada.
#
# La inicial sempre és una còpia (contracte buit, com les de `request-reading/`): les
# lectures del contracte anterior no es toquen fins a finalitzar l'alta.

START = ContractRequest.FULL_PERIOD_START
END = ContractRequest.FULL_PERIOD_END


class FullPeriodError(Exception):
    """L'opció triada no es pot aplicar. `errors` són missatges per a l'usuari."""

    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__(" ".join(self.errors))


def _reason_message(reason):
    return {
        'no_reading': _("The previous contract has no reading on this supply point."),
        'no_previous_reading': _("There is no reading at the start of the previous period."),
        'meter_changed': _("The meter has changed since the previous period."),
        'estimated': _("The reading of the previous period is estimated."),
        'already_billed': _("The previous period is already billed to the previous holder."),
        'cut_reading': _("The termination has a cut reading. Uncheck full period billing to use it."),
        'in_termination_invoice': _("The reading of the previous period is in a termination invoice or budget."),
    }[reason]


def _cancelled_invoice_token():
    return ConfigProject.objects.filter(token='invoice_status_cancelled_token').values_list('value', flat=True).first()


def termination_reading_limit(termination, supply_point):
    """Amb l'opció "inici", data fins on el contracte de sortida encara pot facturar (o None).

    El consum posterior és del nou titular, encara que la lectura no s'hagi mogut fins a
    finalitzar l'alta.
    """
    # Si diverses altes comparteixen la baixa, mana la finalitzada; sense cap, la més recent.
    linked = termination.contract_requests_termination_requests.filter(is_active=True).order_by('-id')
    contract_request = linked.filter(contract__isnull=False).first() or linked.first()
    if not contract_request or contract_request.full_period_reading != START:
        return None
    return Reading.objects.filter(
        contract_request=contract_request,
        supply_point=supply_point,
        is_initial=True,
    ).order_by('reading_date').values_list('reading_date', flat=True).first()


def has_termination_documents(contract_request):
    """Hi ha factura o pressupost de baixa sense anul·lar, fet amb l'opció actual."""
    return Invoice.objects.filter(
        contract_termination__in=contract_request.contract_termination_requests.filter(is_active=True),
    ).exclude(status__token=_cancelled_invoice_token()).exists()


def termination_missing_option(termination):
    """Alguna alta pendent d'aquesta baixa factura el període complert i encara no ha triat."""
    pending = termination.contract_requests_termination_requests.filter(
        is_active=True, bill_full_period=True, full_period_reading='', contract__isnull=True,
    )
    return any(previous_contract_supply_points(contract_request) for contract_request in pending)


def _request_supply_points(contract_request):
    supply_points = {sp.id: sp for sp in contract_request.supply_points.select_related('meter')}
    if contract_request.supply_point_default:
        supply_points.setdefault(contract_request.supply_point_default.id, contract_request.supply_point_default)
    return [supply_points[key] for key in sorted(supply_points)]


def previous_contract_supply_points(contract_request):
    """[(punt, {ids dels contractes anteriors})] dels punts que tenen contracte anterior."""
    terminations = list(
        contract_request.contract_termination_requests.filter(is_active=True, contract__isnull=False)
        .select_related('contract')
    )
    result = []
    for supply_point in _request_supply_points(contract_request):
        contract_ids = {
            termination.contract_id for termination in terminations
            if termination.contract.supply_point_default_id == supply_point.id
            or termination.contract.supply_points.filter(id=supply_point.id).exists()
        }
        if contract_ids:
            result.append((supply_point, contract_ids))
    return result


def _period_readings(contract_request, supply_point, contract_ids):
    """(R0, R1, hi_ha_lectura_de_tall) del darrer període del contracte anterior."""
    readings = Reading.objects.filter(
        supply_point=supply_point,
        contract_id__in=contract_ids,
        is_control=False,
        reading_date__isnull=False,
        reading_value__isnull=False,
    # Inclou la lectura que una sol·licitud antiga tingui traspassada (inactiva) com a inicial.
    ).filter(Q(is_active=True) | Q(contract_request=contract_request, is_initial=True))
    cut_ids = set(
        Reading.objects.filter(
            contract_termination_requests__in=contract_request.contract_termination_requests.filter(is_active=True),
            supply_point=supply_point,
            is_active=True,
            is_control=False,
        ).values_list('id', flat=True)
    )
    period = readings.exclude(id__in=cut_ids).exclude(is_close=True)
    end = period.order_by('-reading_date', '-id').first()
    if not end:
        return None, None, bool(cut_ids)

    start = end.previous_reading
    if not (start and start.supply_point_id == supply_point.id and start.contract_id in contract_ids
            and start.reading_date and start.reading_value is not None and not start.is_control):
        start = period.filter(reading_date__lt=end.reading_date).order_by('-reading_date', '-id').first()
    return start, end, bool(cut_ids)


def _option(option, supply_point, start, end, has_cut_reading):
    reading = start if option == START else end
    reason = None
    if has_cut_reading:
        reason = 'cut_reading'
    elif not end:
        reason = 'no_reading'
    elif not reading:
        reason = 'no_previous_reading'
    elif reading.meter_id != supply_point.meter_id or end.meter_id != supply_point.meter_id:
        reason = 'meter_changed'
    elif reading.is_estimated or (option == START and end.is_estimated):
        reason = 'estimated'
    elif option == START and Reading.objects.filter(id=end.id).filter(BILLED_READING_FILTER).exists():
        reason = 'already_billed'
    elif option == START and end.invoices.filter(contract_termination__isnull=False).exclude(
        status__token=_cancelled_invoice_token(),
    ).exists():
        reason = 'in_termination_invoice'
    return {
        'available': reason is None,
        'reason': reason,
        'message': _reason_message(reason) if reason else None,
        'reading': reading if reason is None else None,
    }


def get_full_period_options(contract_request):
    """Opcions "inici" i "final" de cada punt amb contracte anterior."""
    result = []
    for supply_point, contract_ids in previous_contract_supply_points(contract_request):
        start, end, has_cut_reading = _period_readings(contract_request, supply_point, contract_ids)
        result.append({
            'supply_point': supply_point,
            'start_reading': start,
            'end_reading': end,
            'end_is_billed': bool(end) and Reading.objects.filter(id=end.id).filter(BILLED_READING_FILTER).exists(),
            'options': {
                option: _option(option, supply_point, start, end, has_cut_reading)
                for option in (START, END)
            },
        })
    return result


def _option_errors(items, option):
    return [
        f"{item['supply_point'].token}: {item['options'][option]['message']}"
        for item in items if not item['options'][option]['available']
    ]


def restore_transferred_readings(contract_request, supply_point=None):
    """Retorna al seu contracte les lectures traspassades a la sol·licitud com a inicials.

    Les sol·licituds començades abans de l'opció inici/final podien tenir com a inicial una
    lectura del contracte anterior (amb `contract` informat) en lloc d'una còpia.
    """
    readings = Reading.objects.filter(contract_request=contract_request, is_initial=True, contract__isnull=False)
    if supply_point:
        readings = readings.filter(supply_point=supply_point)
    readings.update(contract_request=None, is_initial=False, is_active=True)


def clear_initial_readings(contract_request, supply_point=None):
    """Treu les lectures inicials d'una sol·licitud que encara no té contracte."""
    restore_transferred_readings(contract_request, supply_point)
    readings = Reading.objects.filter(contract_request=contract_request, is_initial=True, contract__isnull=True)
    if supply_point:
        readings = readings.filter(supply_point=supply_point)
    # Les lectures de tancament creades des de la sol·licitud no són lectures inicials noves.
    readings.exclude(is_close=True).delete()


@transaction.atomic
def apply_full_period_option(contract_request, option, reading_ids=None):
    """Desa l'opció i crea les lectures inicials. Tots els punts o cap."""
    if option not in (START, END):
        raise FullPeriodError([_("Invalid option.")])
    contract_request = ContractRequest.objects.select_for_update().get(id=contract_request.id)
    if not contract_request.bill_full_period:
        raise FullPeriodError([_("The contract request does not bill the full period")])
    if contract_request.contract.exists():
        raise FullPeriodError([_("The contract request already has a contract.")])

    previous_option = contract_request.full_period_reading
    if previous_option and previous_option != option and has_termination_documents(contract_request):
        raise FullPeriodError([_(
            "There is a termination invoice or budget made with the current option. Cancel it first."
        )])

    # Abans de calcular: una lectura traspassada ha de tornar a ser del contracte anterior.
    restore_transferred_readings(contract_request)
    items = get_full_period_options(contract_request)
    if not items:
        raise FullPeriodError([_("The supply point has no previous contract with a termination.")])
    errors = _option_errors(items, option)
    if errors:
        raise FullPeriodError(errors)
    # La pantalla envia les lectures que ha mostrat: si el període ha canviat, cal tornar a mirar-lo.
    if reading_ids is not None and {str(i) for i in reading_ids} != {
        str(item['options'][option]['reading'].id) for item in items
    }:
        raise FullPeriodError([_("The readings of the previous period have changed: choose the option again.")])

    created = []
    for item in items:
        source = item['options'][option]['reading']
        clear_initial_readings(contract_request, item['supply_point'])
        created.append(Reading.objects.create(
            contract_request=contract_request,
            meter=item['supply_point'].meter,
            supply_point=item['supply_point'],
            reading_value=source.reading_value,
            reading_date=source.reading_date,
            leak_value=None,
            is_initial=True,
            is_active=False,
            consumption_days=0,
        ))

    contract_request.full_period_reading = option
    contract_request.bill_cut_reading = False
    contract_request.save(update_fields=['full_period_reading', 'bill_cut_reading', 'updated_at'])
    contract_ids = set().union(*(ids for _sp, ids in previous_contract_supply_points(contract_request)))
    contract_request.contract_termination_requests.filter(contract_id__in=contract_ids).update(bill_cut_reading=False)
    return created


def full_period_errors(contract_request):
    """Motius pels quals no es pot crear el contracte amb "Facturar període complert".

    Es torna a calcular en finalitzar: entremig es pot haver facturat la lectura o entrat una
    lectura de tall. Sense contracte anterior no hi ha res a triar.
    """
    # Amb el contracte ja creat no hi ha res a validar: les inicials ja són seves.
    if not contract_request.bill_full_period or contract_request.contract.exists():
        return []
    items = get_full_period_options(contract_request)
    if not items:
        return []
    option = contract_request.full_period_reading
    if not option:
        return [_("Choose whether the initial reading is at the start or at the end of the previous period.")]
    errors = [f"{_('Initial reading')} - {error}" for error in _option_errors(items, option)]
    if errors:
        return errors
    for item in items:
        source = item['options'][option]['reading']
        matches = Reading.objects.filter(
            contract_request=contract_request,
            supply_point=item['supply_point'],
            is_initial=True,
            contract__isnull=True,
            reading_date=source.reading_date,
            reading_value=source.reading_value,
        ).exists()
        if not matches:
            errors.append(
                f"{_('Initial reading')} - {item['supply_point'].token}: "
                + _("The readings of the previous period have changed: choose the option again.")
            )
    return errors


def move_newer_readings_to_contract(contract_request, contract, initial_reading):
    """Passa al contracte nou les lectures posteriors a la lectura inicial.

    Si en l'alta es tria com a inicial una lectura antiga del comptador, totes les lectures
    posteriors (del mateix punt i comptador) corresponen ja al nou titular. Es fa en finalitzar
    l'alta (`contract_create()`), de manera que si la sol·licitud no s'acaba no es mou res.

    Només es mouen lectures dels contractes donats de baixa per aquesta sol·licitud (no les
    còpies d'altres contractes que comparteixen el comptador), ni de tancament ni inicials, i
    només les pendents de facturar: les que ja tenen factura definitiva es queden al contracte
    anterior. Retorna la llista de lectures mogudes.
    """
    if not initial_reading.meter_id or not initial_reading.reading_date:
        return []
    old_contract_ids = list(
        contract_request.contract_termination_requests.exclude(contract_id=contract.id)
        .values_list('contract_id', flat=True)
    )
    if not old_contract_ids:
        return []

    newer_readings = Reading.objects.filter(
        meter_id=initial_reading.meter_id,
        contract_id__in=old_contract_ids,
        reading_date__gt=initial_reading.reading_date,
        is_initial=False,
        is_close=False,
    ).filter(PENDING_READING_FILTER).exclude(id=initial_reading.id)
    if initial_reading.supply_point_id:
        newer_readings = newer_readings.filter(supply_point_id=initial_reading.supply_point_id)
    newer_readings = list(newer_readings.distinct().order_by('reading_date', 'id'))

    for reading in newer_readings:
        # Una prefactura del contracte anterior que inclogui la lectura quedaria incoherent;
        # es desvincula (mateix criteri que en revertir un lot de lectures).
        for invoice in reading.invoices.filter(type_final='P'):
            invoice.readings.remove(reading)

    first_real = next((reading for reading in newer_readings if not reading.is_control), None)
    if first_real:
        # El consum no canvia (la inicial és una còpia de la lectura triada, amb el mateix
        # valor i data), però l'anterior ha de ser la inicial del contracte nou.
        first_real.previous_reading = initial_reading
        first_real.save(update_fields=['previous_reading', 'updated_at'])

    Reading.objects.filter(id__in=[reading.id for reading in newer_readings]).update(contract=contract)
    return newer_readings
