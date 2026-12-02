from django.db.models import Sum

from billing.models import Reading


def get_displayed_reading_value(reading):
    """Valor de comptador que es mostra d'una lectura.

    Una lectura estimada desa com a `reading_value` el valor de la darrera
    lectura real i el consum estimat a `calculated_value`. Per mostrar on
    seria el comptador se suma el consum de la lectura i el de les estimades
    anteriors seguides (des de la darrera lectura real del mateix comptador
    i contracte), que parteixen del mateix valor real.
    """
    if reading is None:
        return None
    if not reading.is_estimated or reading.reading_value is None:
        return reading.reading_value
    own_value = reading.reading_value + (reading.calculated_value or 0)
    if reading.reading_date is None:
        return own_value

    chain = Reading.objects.filter(
        meter_id=reading.meter_id,
        contract_id=reading.contract_id,
        is_active=True,
        is_control=False,
        reading_date__lt=reading.reading_date,
    ).exclude(pk=reading.pk)

    previous_estimates = chain.filter(
        is_estimated=True, reading_value=reading.reading_value
    )
    last_real = (
        chain.filter(is_estimated=False)
        .order_by("-reading_date", "-created_at")
        .first()
    )
    if last_real and last_real.reading_date:
        previous_estimates = previous_estimates.filter(
            reading_date__gt=last_real.reading_date
        )

    previous_total = (
        previous_estimates.aggregate(total=Sum("calculated_value"))["total"] or 0
    )
    return own_value + previous_total
