"""Les factures d'una mateixa liquidació porten totes el consum d'aigua. En sumar m³ de
diverses factures s'ha de comptar un sol cop: les separades van marcades amb
`is_consumption_copy`. Si el conjunt només té còpies (p. ex. filtrat per l'empresa a part),
sí que compten."""


def count_consumption_once(invoices):
    """El queryset sense les factures que repeteixen consum."""
    if invoices.filter(is_consumption_copy=False).exists():
        return invoices.exclude(is_consumption_copy=True)
    return invoices


def repeated_consumption_ids(invoices):
    """Ids de les factures (queryset o llista) el consum de les quals no s'ha de sumar."""
    invoices = list(invoices)
    copies = {invoice.id for invoice in invoices if invoice.is_consumption_copy is True}
    return copies if len(copies) < len(invoices) else set()
