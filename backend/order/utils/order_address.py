from django.utils.translation import gettext_lazy as _


ORDER_WITHOUT_ADDRESS_ERROR = _(
    "The order has no address and cannot be sent to the GMAO. Choose an "
    "address, a supply point, a connection or a contract with an address."
)


def order_has_address(order):
    """
    Indica si l'ordre té alguna adreça per enviar al GMAO: la seva, la del punt
    de subministrament o el carrer de l'escomesa o de la sol·licitud d'escomesa.
    Són les mateixes fonts que porta publish_order_created; el GMAO no accepta
    ordres sense adreça (les coordenades soles no hi valen).
    """
    # Una Address pot existir amb tots els camps buits: es mira el text que
    # se n'enviaria, no només que n'hi hagi una.
    if order.address_id and str(order.address).strip():
        return True
    if (
        order.supply_point_id
        and order.supply_point.address_id
        and str(order.supply_point.address).strip()
    ):
        return True
    if order.connection_id and order.connection.address_street_id:
        return True
    if order.connection_request_id and order.connection_request.address_street_id:
        return True
    return False
