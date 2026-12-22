from django.test import TestCase

from coredata.models import City, Street, StreetNumber, StreetNumberType
from service.models import Route, RoutePosition
from service.utils.property_route_service import _find_route_insertion, auto_assign_route_to_supply_points


class RouteAutoAssignTests(TestCase):
    """Les altes noves van a la ruta i posició de les adreces veïnes."""

    def setUp(self):
        self.city = City.objects.create(token='CITY1', name='Ciutat')
        self.street = Street.objects.create(name='Carrer de prova', city=self.city)
        self.type_n = StreetNumberType.objects.create(type='N', description='Número')
        self.route = Route.objects.create(token='R1')

    def _number(self, number, street=None):
        return StreetNumber.objects.create(
            street=street or self.street, number_type=self.type_n, number=number)

    def _stop(self, route, position, number, street=None):
        street = street or self.street
        return RoutePosition.objects.create(
            route=route, position=position, token=f'{route.token}_{position}',
            address_street=street, address_city=self.city,
            address_street_number=self._number(number, street))

    def _values(self, number, street=None):
        street = street or self.street
        return {
            'address_street_id': street.id,
            'address_city_id': self.city.id,
            'address_street_number_id': self._number(number, street).id,
        }

    def test_goes_after_lower_neighbour_in_ascending_route(self):
        self._stop(self.route, 1, 2)
        self._stop(self.route, 2, 10)
        self._stop(self.route, 3, 20)
        route, position = _find_route_insertion(self._values(11))
        self.assertEqual((route.id, position), (self.route.id, 3))

    def test_goes_before_higher_neighbour_in_ascending_route(self):
        self._stop(self.route, 1, 2)
        self._stop(self.route, 2, 10)
        self._stop(self.route, 3, 20)
        _, position = _find_route_insertion(self._values(9))
        self.assertEqual(position, 2)

    def test_descending_route_reverses_the_side(self):
        self._stop(self.route, 1, 20)
        self._stop(self.route, 2, 10)
        self._stop(self.route, 3, 2)
        _, position = _find_route_insertion(self._values(11))
        self.assertEqual(position, 2)

    def test_picks_route_of_the_closest_number(self):
        other = Route.objects.create(token='R2')
        self._stop(self.route, 1, 2)
        self._stop(other, 1, 40)
        route, _ = _find_route_insertion(self._values(38))
        self.assertEqual(route.id, other.id)

    def test_without_number_goes_after_last_stop_of_the_street(self):
        self._stop(self.route, 1, 2)
        self._stop(self.route, 2, 10)
        other_street = Street.objects.create(name='Altre carrer', city=self.city)
        self._stop(self.route, 3, 5, other_street)
        values = self._values(1)
        values['address_street_number_id'] = None
        _, position = _find_route_insertion(values)
        self.assertEqual(position, 3)

    def test_no_nearby_street_gives_none(self):
        other_street = Street.objects.create(name='Molt diferent', city=self.city)
        self.assertIsNone(_find_route_insertion(self._values(1, other_street)))

    def test_creation_shifts_following_stops_and_not_position_zero(self):
        first = self._stop(self.route, 1, 2)
        last = self._stop(self.route, 2, 20)
        new_rp = auto_assign_route_to_supply_points([], self._values(10))
        self.assertIsNone(new_rp)  # sense punts pendents no fa res
        from service.models import SupplyPoint
        sp = SupplyPoint.objects.create(token='SP1')
        new_rp = auto_assign_route_to_supply_points([sp], self._values(10))
        self.assertEqual(new_rp.position, 2)
        first.refresh_from_db(), last.refresh_from_db(), sp.refresh_from_db()
        self.assertEqual((first.position, last.position), (1, 3))
        # L'Ident. segueix l'ordre a la ruta, també el de les desplaçades
        self.assertEqual((first.token, new_rp.token, last.token), ('R1_1', 'R1_2', 'R1_3'))
        self.assertEqual(sp.route_position_id, new_rp.id)
