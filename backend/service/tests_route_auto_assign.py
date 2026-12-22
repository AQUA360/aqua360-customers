import threading

from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase

from coredata.models import City, Street, StreetNumber, StreetNumberType
from service.models import Route, RoutePosition
from service.serializers.route_serializer import RoutePositionSerializer
from service.utils.property_route_service import _find_route_insertion, auto_assign_route_to_supply_points
from service.utils.route_bulk_service import assign_supply_points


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

    def _order_after(self, numbers, new_number):
        """Ordre de números de la ruta un cop donada d'alta la parada nova."""
        from service.models import SupplyPoint
        for position, number in enumerate(numbers, 1):
            self._stop(self.route, position, number)
        sp = SupplyPoint.objects.create(token=f'SP{new_number}')
        auto_assign_route_to_supply_points([sp], self._values(new_number))
        return list(self.route.positions.order_by('position').values_list(
            'address_street_number__number', flat=True))

    def test_round_trip_route_uses_the_neighbouring_stops(self):
        self.assertEqual(self._order_after([2, 10, 30, 24, 6], 26), [2, 10, 30, 26, 24, 6])

    def test_route_that_ends_where_it_starts(self):
        self.assertEqual(self._order_after([2, 20, 2], 18), [2, 20, 18, 2])

    def test_goes_to_its_own_side_of_the_street(self):
        self.assertEqual(self._order_after([1, 3, 5, 7, 8, 6, 2], 4), [1, 3, 5, 7, 8, 6, 4, 2])

    def test_beyond_the_highest_number_of_the_return_side(self):
        self.assertEqual(self._order_after([1, 3, 5, 6, 4, 2], 8), [1, 3, 5, 8, 6, 4, 2])

    def test_uses_the_other_side_when_there_is_no_other(self):
        self.assertEqual(self._order_after([1, 3, 7], 4), [1, 3, 4, 7])

    def test_single_stop_of_its_side_in_descending_route(self):
        self.assertEqual(self._order_after([20, 11, 2], 13), [20, 13, 11, 2])

    def test_unplaced_stops_do_not_attract_new_ones(self):
        self._stop(self.route, 0, 12)
        self.assertEqual(self._order_after([2, 10, 20], 14), [12, 2, 10, 14, 20])

    def test_street_with_only_unplaced_stops_keeps_its_route(self):
        for unplaced in (None, 0):
            with self.subTest(position=unplaced):
                street = Street.objects.create(name=f'Zeta {unplaced}', city=self.city)
                route = Route.objects.create(token=f'R-{unplaced}')
                other_street = Street.objects.create(name=f'Omega {unplaced}', city=self.city)
                self._stop(route, 1, 5, other_street)
                old = self._stop(route, unplaced, 2, street)
                found, position = _find_route_insertion(self._values(4, street))
                self.assertEqual((found.id, position), (route.id, 2))
                old.refresh_from_db()
                self.assertEqual(old.position, unplaced)

    def test_point_assigned_meanwhile_does_not_create_an_empty_stop(self):
        from service.models import SupplyPoint
        stop = self._stop(self.route, 1, 2)
        sp = SupplyPoint.objects.create(token='SP1')
        SupplyPoint.objects.filter(id=sp.id).update(route_position=stop)
        self.assertIsNone(auto_assign_route_to_supply_points([sp], self._values(4)))
        self.assertEqual(self.route.positions.count(), 1)


class RouteAutoAssignConcurrencyTests(TransactionTestCase):
    """Dues altes alhora a la mateixa ruta no comparteixen posició."""

    def test_simultaneous_creations_get_different_positions(self):
        from service.models import SupplyPoint
        city = City.objects.create(token='CITY2', name='Ciutat')
        street = Street.objects.create(name='Carrer de prova', city=city)
        type_n, _ = StreetNumberType.objects.get_or_create(type='N', defaults={'description': 'Número'})
        route = Route.objects.create(token='R9')
        numbers = {n: StreetNumber.objects.create(street=street, number_type=type_n, number=n)
                   for n in (2, 12, 14, 16, 18)}
        RoutePosition.objects.create(
            route=route, position=1, token='R9_1', address_street=street, address_city=city,
            address_street_number=numbers[2])
        points = {n: SupplyPoint.objects.create(token=f'SP{n}') for n in (12, 14, 16, 18)}
        barrier, errors = threading.Barrier(len(points)), []

        def create(number):
            try:
                barrier.wait(timeout=10)
                auto_assign_route_to_supply_points([points[number]], {
                    'address_street_id': street.id, 'address_city_id': city.id,
                    'address_street_number_id': numbers[number].id})
            except Exception as exc:  # noqa: BLE001 - es comprova al fil principal
                errors.append(exc)
            finally:
                connection.close()

        threads = [threading.Thread(target=create, args=(n,)) for n in points]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(errors, [])
        stops = list(route.positions.order_by('position'))
        self.assertEqual([rp.position for rp in stops], [1, 2, 3, 4, 5])
        self.assertEqual([rp.token for rp in stops], [f'R9_{n}' for n in range(1, 6)])
        self.assertEqual([rp.address_street_number.number for rp in stops], [2, 12, 14, 16, 18])


class ManualStopConcurrencyTests(TransactionTestCase):
    """Les altes manuals esperen la ruta abans de calcular el número."""

    def setUp(self):
        self.route = Route.objects.create(token='R7')
        RoutePosition.objects.create(route=self.route, position=1, token='R7_1')

    def _positions_after_concurrent_stop(self, create):
        """Executa `create` mentre una altra alta té la ruta bloquejada i ocupa el número 2."""
        errors = []

        def run():
            try:
                create()
            except Exception as exc:  # noqa: BLE001 - es comprova al fil principal
                errors.append(exc)
            finally:
                connection.close()

        thread = threading.Thread(target=run)
        with transaction.atomic():
            Route.objects.select_for_update().get(id=self.route.id)
            thread.start()
            thread.join(timeout=1)
            RoutePosition.objects.create(route=self.route, position=2, token='R7_2')
        thread.join(timeout=30)
        self.assertEqual(errors, [])
        return sorted(self.route.positions.values_list('position', flat=True))

    def test_manual_stop_with_number(self):
        def create():
            serializer = RoutePositionSerializer(data={'route_id': self.route.id, 'position': 2})
            serializer.is_valid(raise_exception=True)
            serializer.save()

        self.assertEqual(self._positions_after_concurrent_stop(create), [1, 2, 3])

    def test_route_assigned_from_a_supply_point(self):
        from service.models import SupplyPoint
        sp = SupplyPoint.objects.create(token='SP7')
        positions = self._positions_after_concurrent_stop(
            lambda: assign_supply_points([sp], route=self.route))
        self.assertEqual(positions, [1, 2, 3])
