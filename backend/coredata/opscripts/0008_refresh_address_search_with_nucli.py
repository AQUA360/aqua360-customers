"""Recalcula `Address.address_search` de les adreces amb nucli.

`address_search` es desa a partir de `str(Address)` a cada `save()`. Ara que el
nucli forma part de l'adreça completa, les adreces que el tinguin informat no el
mostren al cercador fins que es tornin a desar. Es fa amb `update()` per no
tocar `updated_at`. Si cap adreça té nucli, no fa res.
"""
from coredata.models import Address


def run():
    addresses = (
        Address.objects.exclude(nucli__isnull=True)
        .exclude(nucli='')
        .select_related('street__type', 'street_number__number_type', 'city', 'country')
    )
    max_length = Address._meta.get_field('address_search').max_length
    for address in addresses.iterator():
        address_search = str(address).strip()[:max_length]
        if address.address_search != address_search:
            Address.objects.filter(id=address.id).update(address_search=address_search)
