from billing.models import Reading


def _sequence_values(meter_id, contract_id):
    """Valor mostrat de cada lectura activa (no de control) d'un comptador i
    contracte, recorrent-les per data un sol cop.

    Una lectura estimada desa com a `reading_value` el valor de la darrera
    lectura real en el moment de crear-la i el consum estimat a
    `calculated_value`. El valor mostrat parteix sempre de la darrera lectura
    real anterior (encara que s'hagi corregit després) i hi suma el consum de
    totes les estimades seguides fins a la lectura.
    """
    readings = (
        Reading.objects.filter(
            meter_id=meter_id,
            contract_id=contract_id,
            is_active=True,
            is_control=False,
            reading_date__isnull=False,
        )
        .order_by("reading_date", "created_at", "id")
        .only("id", "reading_value", "calculated_value", "is_estimated")
    )
    values = {}
    base = None
    accumulated = 0
    for reading in readings:
        if not reading.is_estimated:
            if reading.reading_value is not None:
                base = reading.reading_value
                accumulated = 0
            values[reading.id] = reading.reading_value
            continue
        accumulated += reading.calculated_value or 0
        start = base if base is not None else reading.reading_value
        values[reading.id] = start + accumulated if start is not None else None
    return values


def get_displayed_reading_value(reading, cache=None):
    """Valor de comptador que es mostra d'una lectura (vegeu `_sequence_values`).

    `cache` (opcional, un dict) guarda els valors per comptador i contracte
    perquè una llista de lectures només en llegeixi la seqüència un cop.
    """
    if reading is None:
        return None
    if not reading.is_estimated or reading.reading_value is None:
        return reading.reading_value

    key = (reading.meter_id, reading.contract_id)
    values = cache.get(key) if cache is not None else None
    if values is None:
        values = _sequence_values(*key)
        if cache is not None:
            cache[key] = values
    if reading.id in values:
        return values[reading.id]
    # Lectura fora de la seqüència (inactiva, de control o sense data).
    return reading.reading_value + (reading.calculated_value or 0)
