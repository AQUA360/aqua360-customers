import json
from pathlib import Path

from django.test import TestCase

from coredata.aca_street_types import (
    ACA_CODES,
    ACA_STREET_TYPES,
    LEGACY_ALIASES,
    code_from_street_name,
    code_from_token,
)
from coredata.models import City, Country, Province, StreetType
from coredata.serializers import AddressSerializer, StreetSerializer, StreetTypeSerializer
from coredata.street_types import resolve_street_type


class AcaStreetTypeListTests(TestCase):
    """La llista de l'ACA és una constant: si algú la toca, aquests tests ho han de dir."""

    def test_te_71_codis_unics(self):
        self.assertEqual(len(ACA_STREET_TYPES), 71)
        self.assertEqual(len(ACA_CODES), 71)
        self.assertEqual(len({name for _pk, _c, name in ACA_STREET_TYPES}), 71)
        self.assertEqual([pk for pk, _c, _n in ACA_STREET_TYPES], list(range(1, 72)))

    def test_cap_alies_apunta_fora_de_la_llista(self):
        fora = sorted({code for code in LEGACY_ALIASES.values() if code not in ACA_CODES})
        self.assertEqual(fora, [])

    def test_codis_coneguts(self):
        self.assertEqual(code_from_token("CR"), "CR")       # carrer
        self.assertEqual(code_from_token("Ctra."), "CA")    # carretera
        self.assertEqual(code_from_token("PZ"), "PL")       # plaça, grafia castellana
        self.assertEqual(code_from_token("Carrer"), "CR")   # pel nom
        self.assertIsNone(code_from_token("VEI"))           # veïnat no és tipus de via de l'ACA
        self.assertIsNone(code_from_token(""))

    def test_prefix_del_nom(self):
        self.assertEqual(code_from_street_name("PLAÇA MAJOR, 12"), ("PL", "MAJOR, 12"))
        self.assertEqual(code_from_street_name("C/ MAJOR"), ("CR", "MAJOR"))
        self.assertEqual(code_from_street_name("Ctra. de Manresa"), ("CA", "de Manresa"))
        self.assertEqual(code_from_street_name("SERRA DE PUIGFRED"), (None, "SERRA DE PUIGFRED"))

    def test_prefix_mal_escrit(self):
        # grafies reals trobades en dades importades
        self.assertEqual(code_from_street_name("C: Torras i Bages"), ("CR", "Torras i Bages"))
        self.assertEqual(code_from_street_name("C, Montseny"), ("CR", "Montseny"))
        self.assertEqual(code_from_street_name("Pça C. St. C.Nicaragua"), ("PL", "C. St. C.Nicaragua"))
        self.assertEqual(code_from_street_name("G.V. Corts Catalanes, 1180"), ("GV", "Corts Catalanes, 1180"))
        self.assertEqual(code_from_street_name("P.I. Can Forns"), ("PO", "Can Forns"))

    def test_dos_prefixos_seguits(self):
        # Hi ha un carrer que l'ERP va escriure «CR CL AFORES»: mana el primer tipus i
        # el segon nomes s'ha de treure del nom.
        self.assertEqual(code_from_street_name("CR CL AFORES"), ("CR", "AFORES"))

    def test_descripcio_sencera_de_l_aca_al_davant(self):
        self.assertEqual(code_from_street_name("Apartat de Correus 341"), ("AP", "341"))
        self.assertEqual(code_from_street_name("Gran Via de les Corts"), ("GV", "de les Corts"))

    def test_el_nom_sencer_es_un_tipus(self):
        # Hi ha un carrer que es diu, literalment, «CARRETERA».
        self.assertEqual(code_from_street_name("CARRETERA"), ("CA", ""))
        self.assertEqual(code_from_street_name("Ctra."), ("CA", ""))

    def test_el_que_no_es_un_tipus_no_s_hi_forca(self):
        # «PI DE LES TRES BRANQUES» es un nom de carrer, no el tipus «PI».
        self.assertEqual(
            code_from_street_name("PI DE LES TRES BRANQUES"), (None, "PI DE LES TRES BRANQUES")
        )
        self.assertEqual(code_from_street_name("SORTIDOR 38264001"), (None, "SORTIDOR 38264001"))
        self.assertEqual(code_from_street_name("Jacint Verdaguer"), (None, "Jacint Verdaguer"))


class ResolveStreetTypeTests(TestCase):
    """El catàleg ja no l'omple cap migració: el porta el fixture de `initial_data/ca/`.
    Aquí es munta des de la mateixa llista de l'ACA, i `StreetTypeCatalogFixtureTests`
    comprova a part que el fixture que es distribueix hi coincideix codi a codi."""

    @classmethod
    def setUpTestData(cls):
        StreetType.objects.bulk_create([
            StreetType(id=pk, abbreviation=code, aca_abbreviation=code, name=name)
            for pk, code, name in ACA_STREET_TYPES
        ])

    def test_resol_contra_el_cataleg_i_no_crea_res(self):
        abans = StreetType.objects.count()
        self.assertEqual(resolve_street_type("PZ").aca_abbreviation, "PL")
        self.assertEqual(resolve_street_type(None, "Carretera").aca_abbreviation, "CA")
        self.assertEqual(resolve_street_type(None, "C/ MAJOR").aca_abbreviation, "CR")
        self.assertIsNone(resolve_street_type("VEI", "Veïnat"))
        self.assertIsNone(resolve_street_type(None, None))
        self.assertEqual(StreetType.objects.count(), abans)


class StreetTypeSerializerTests(ResolveStreetTypeTests):
    """Un tipus que no es reconeix ha de quedar en None, no en un 500.

    DRF afirma que Serializer.validate() no retorni None. `to_internal_value` sí que
    pot tornar None (catàleg tancat): run_validation ho ha de tractar abans d'aquesta
    afirmació, que és el que petava a POST /service/meter/.
    """

    def test_tipus_reconegut(self):
        serializer = StreetTypeSerializer(data={"abbreviation": "PZ", "name": "Plaça"})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data.aca_abbreviation, "PL")

    def test_tipus_no_reconegut_al_recurs_arrel_es_un_400(self):
        serializer = StreetTypeSerializer(data={"abbreviation": "VEI", "name": "Veïnat"})
        self.assertFalse(serializer.is_valid())

    def test_tipus_no_reconegut_anidat_no_peta(self):
        abans = StreetType.objects.count()
        serializer = StreetSerializer(data={
            "name": "Major",
            "type": {"abbreviation": "VEI", "name": "Veïnat"},
        })
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertIsNone(serializer.validated_data["type"])
        self.assertEqual(StreetType.objects.count(), abans)

    def test_reenvia_la_fila_per_id_si_l_abreviacio_no_resol(self):
        carrer = StreetType.objects.get(aca_abbreviation="CR")
        serializer = StreetSerializer(data={
            "name": "Major",
            "type": {"id": carrer.id, "abbreviation": "VEI", "name": "Veïnat"},
        })
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data["type"].id, carrer.id)


class ManualCityAddressTests(ResolveStreetTypeTests):
    """Amb la ciutat escrita a mà (país estranger o províncies 98/99) el carrer nou
    arriba amb `city` en text: abans era un 400 niat ({street: {city: [...]}})
    i, sense aquest camp, un ValueError en crear el carrer amb una FK de text."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.spain = Country.objects.create(name="Espanya", iso_code="ES")
        cls.france = Country.objects.create(name="França", iso_code="FR")
        province = Province.objects.create(name="Girona", country=cls.spain)
        cls.city = City.objects.create(name="Girona", token="tests-girona", province=province)

    def _address(self, **extra):
        return {
            "postal_code": "00000",
            "street_number": {"number_type": {"type": "N"}, "number_type_type": "N", "number": 7},
            **extra,
        }

    def test_ciutat_manual_crea_el_carrer_sense_ciutat(self):
        serializer = AddressSerializer(data=self._address(
            country=self.france.id, city="Ciutat Estrangera",
            street={"type_abbreviation": "CR", "name": "Rue Exemple", "city": "Ciutat Estrangera"},
        ))
        self.assertTrue(serializer.is_valid(), serializer.errors)
        address = serializer.save()
        self.assertEqual(address.city_name, "Ciutat Estrangera")
        self.assertIsNone(address.city)
        self.assertEqual(address.street.name, "Rue Exemple")
        self.assertIsNone(address.street.city)

    def test_ciutat_del_cataleg_es_desa_al_carrer(self):
        serializer = AddressSerializer(data=self._address(
            country=self.spain.id, province=self.city.province_id, city=self.city.id,
            street={"type_abbreviation": "CR", "name": "Major", "city": self.city.id},
        ))
        self.assertTrue(serializer.is_valid(), serializer.errors)
        address = serializer.save()
        self.assertEqual(address.city, self.city)
        self.assertEqual(address.street.city, self.city)


class StreetTypeCatalogFixtureTests(TestCase):
    """El catàleg que es distribueix ha de ser EXACTAMENT la llista de l'ACA.

    La taula no està bloquejada a la base de dades (decisió de Raul, 14/09/2026): el que la
    manté neta és que cap camí del codi hi escriu i que el fixture que es carrega a cada
    instal·lació porta els 71 codis i cap més. Si el fixture i la llista es separen, aquest
    test salta.
    """

    FIXTURE = Path(__file__).resolve().parent.parent / "initial_data" / "ca" / "coredata.StreetType.json"

    def _fixture(self):
        return json.loads(self.FIXTURE.read_text(encoding="utf-8"))

    def test_el_fixture_porta_els_71_codis(self):
        rows = self._fixture()
        self.assertEqual(len(rows), len(ACA_STREET_TYPES))
        self.assertEqual(
            {r["fields"]["aca_abbreviation"] for r in rows}, set(ACA_CODES)
        )

    def test_el_fixture_coincideix_codi_a_codi(self):
        rows = {r["pk"]: r["fields"] for r in self._fixture()}
        for pk, code, name in ACA_STREET_TYPES:
            self.assertIn(pk, rows, "falta el pk {} ({})".format(pk, code))
            self.assertEqual(rows[pk]["aca_abbreviation"], code)
            self.assertEqual(rows[pk]["name"], name)

    def test_cap_pk_repetida_al_fixture(self):
        pks = [r["pk"] for r in self._fixture()]
        self.assertEqual(len(pks), len(set(pks)))


class SpanishBicTests(TestCase):
    """El catàleg `Bank.bic` només porta el codi de 4 lletres: el BIC bo surt del registre de schwifty."""

    def test_bic_complet_amb_o_sense_zeros(self):
        from coredata.utils.iban_validator_utils import get_spanish_bic
        self.assertEqual(get_spanish_bic('0081'), 'BSABESBB')
        self.assertEqual(get_spanish_bic('81'), 'BSABESBB')

    def test_codi_desconegut_o_invalid(self):
        from coredata.utils.iban_validator_utils import get_spanish_bic
        self.assertIsNone(get_spanish_bic('9999'))
        self.assertIsNone(get_spanish_bic('ABCD'))
        self.assertIsNone(get_spanish_bic(''))

    def test_bic_del_compte_per_documents(self):
        from coredata.utils.iban_validator_utils import resolve_account_bic
        iban = 'ES97 0081 0000 0000 0000 0000'
        # El SWIFT propi del compte mana i es completa a 11 caràcters
        self.assertEqual(resolve_account_bic(iban, 'caixesbb', 'BSAB'), 'CAIXESBBXXX')
        # El codi de 4 lletres del catàleg no és un BIC: es passa al registre oficial
        self.assertEqual(resolve_account_bic(iban, '', 'BSAB'), 'BSABESBBXXX')
        self.assertEqual(resolve_account_bic(iban, None, 'BSABESBB'), 'BSABESBBXXX')
        # IBAN estranger sense SWIFT: no s'endevina res
        self.assertIsNone(resolve_account_bic('DE89370400440532013000', None, None))
        self.assertEqual(resolve_account_bic('DE89370400440532013000', 'COBADEFFXXX'), 'COBADEFFXXX')


class PersonDetailWithoutDepositStatusTests(TestCase):
    """Fitxa i llistat de persones: no peten si falta la configuració o l'estat de dipòsit pagat."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        from rest_framework.test import APIClient
        from coredata.models import Person

        user = get_user_model().objects.create_superuser('deposit-status', 'deposit-status@example.com', 'x')
        self.client = APIClient()
        self.client.force_authenticate(user)
        self.person = Person.objects.create(token='P-DEPOSIT', name='Titular')

    def _detail(self):
        return self.client.get(f'/coredata/person/{self.person.id}/')

    def test_fitxa_sense_config_ni_estat(self):
        response = self._detail()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['commitment_deposits'], 0)

    def test_fitxa_amb_config_apuntant_a_estat_inexistent(self):
        from coredata.models import ConfigProject

        ConfigProject.objects.create(token='commitment_deposit_status_paid_token', value='NO-EXISTEIX')
        response = self._detail()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['commitment_deposits'], 0)

    def test_sense_estat_pagat_compta_tots_els_diposits(self):
        from billing.models import CommitmentDeposit

        CommitmentDeposit.objects.create(token='CD-1', customer_token_final=self.person.token)
        response = self._detail()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['commitment_deposits'], 1)

    def test_amb_estat_pagat_nomes_compta_els_pendents(self):
        from billing.models import CommitmentDeposit, CommitmentDepositStatus
        from coredata.models import ConfigProject

        paid = CommitmentDepositStatus.objects.create(token='PAID')
        pending = CommitmentDepositStatus.objects.create(token='PENDING')
        ConfigProject.objects.create(token='commitment_deposit_status_paid_token', value='PAID')
        CommitmentDeposit.objects.create(token='CD-PAID', customer_token_final=self.person.token, status=paid)
        CommitmentDeposit.objects.create(token='CD-PENDING', customer_token_final=self.person.token, status=pending)
        response = self._detail()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['commitment_deposits'], 1)

    def test_serialitzadors_minims_sense_estat(self):
        from coredata.serializers import PersonContractMinimalSerializer, PersonMinimalSerializer

        for serializer in (PersonMinimalSerializer, PersonContractMinimalSerializer):
            self.assertEqual(serializer(self.person).data['commitment_deposits'], 0)

    def test_llistat_sense_estat(self):
        response = self.client.get('/coredata/person/')
        self.assertEqual(response.status_code, 200)


class PersonBankResolveTests(TestCase):
    """`resolve`: amb el mateix IBAN es desen totes les dades al compte; amb un IBAN nou se'n crea un altre."""

    IBAN = 'ES9121000418450200051332'
    OTHER_IBAN = 'ES7921000813610123456789'

    def setUp(self):
        from django.contrib.auth import get_user_model
        from rest_framework.test import APIClient
        from billing.models import CommitmentDepositStatus
        from coredata.models import ConfigProject, Person, PersonBank

        # La resposta serialitza la persona, que compta els dipòsits pendents
        CommitmentDepositStatus.objects.create(token='PAID')
        ConfigProject.objects.create(token='commitment_deposit_status_paid_token', value='PAID')

        user = get_user_model().objects.create_superuser('resolve', 'resolve@example.com', 'x')
        self.client = APIClient()
        self.client.force_authenticate(user)
        self.person = Person.objects.create(token='P-RESOLVE', name='Titular')
        self.account = PersonBank.objects.create(
            person=self.person, iban=self.IBAN, swift='CAIX', name='Titular', dni='P-RESOLVE', is_active=True
        )

    def _resolve(self, **extra):
        payload = {'person': self.person.id, 'iban': self.IBAN, 'current_id': self.account.id, **extra}
        return self.client.post('/coredata/person-bank/resolve/', payload, format='json')

    def test_mateix_iban_desa_totes_les_dades(self):
        response = self._resolve(
            swift='caixesbbxxx', name='Un altre nom', dni='12345678Z', role='AUTORITZAT', account_number='123'
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['reused'])
        self.assertTrue(response.data['updated'])
        self.account.refresh_from_db()
        self.assertEqual(self.account.swift, 'CAIXESBBXXX')
        self.assertEqual(self.account.name, 'Un altre nom')
        self.assertEqual(self.account.dni, '12345678Z')
        self.assertEqual(self.account.role, 'AUTORITZAT')
        self.assertEqual(self.account.account_number, '123')
        self.assertEqual(self.person.banks.count(), 1)

    def test_sense_canvis_no_marca_updated(self):
        response = self._resolve(name='Titular', dni='P-RESOLVE', swift='')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data['updated'])

    def test_swift_i_pais_buits_no_esborren_el_desat(self):
        from coredata.models import Country

        country = Country.objects.create(name='Espanya', iso_code='ES')
        self.account.country = country
        self.account.save()
        response = self._resolve(swift='', country=None)
        self.assertFalse(response.data['updated'])
        self.account.refresh_from_db()
        self.assertEqual(self.account.swift, 'CAIX')
        self.assertEqual(self.account.country, country)

    def test_titular_diferent_sense_dni_posa_el_generic(self):
        from coredata.utils.person_bank_utils import DEFAULT_HOLDER_DNI

        self._resolve(name='Un altre titular', dni='')
        self.account.refresh_from_db()
        self.assertEqual(self.account.dni, DEFAULT_HOLDER_DNI)

    def test_iban_nou_crea_compte_i_deixa_l_original(self):
        from coredata.utils.person_bank_utils import DEFAULT_HOLDER_DNI

        response = self._resolve(iban=self.OTHER_IBAN, name='Un altre titular', dni='')
        self.assertEqual(response.status_code, 201)
        self.assertFalse(response.data['reused'])
        self.assertEqual(response.data['dni'], DEFAULT_HOLDER_DNI)
        self.account.refresh_from_db()
        self.assertEqual(self.account.iban, self.IBAN)
        self.assertEqual(self.account.name, 'Titular')
        self.assertEqual(self.person.banks.count(), 2)


class ResolveHolderDniTests(TestCase):
    """DNI per defecte del titular d'un compte quan arriba buit."""

    def setUp(self):
        from coredata.models import Person

        self.person = Person.objects.create(token='11111111H', name='Àngela', surname='Puig  Martí')

    def _resolve(self, dni, name, person=None):
        from coredata.utils.person_bank_utils import resolve_holder_dni

        return resolve_holder_dni(dni, name, person or self.person)

    def test_dni_informat_es_manté(self):
        self.assertEqual(self._resolve(' 12345678Z ', 'Una altra persona'), '12345678Z')

    def test_mateix_titular_fa_servir_el_document_de_la_persona(self):
        self.assertEqual(self._resolve('', 'angela puig marti'), '11111111H')
        self.assertEqual(self._resolve(None, ''), '11111111H')

    def test_titular_diferent_fa_servir_el_generic(self):
        from coredata.utils.person_bank_utils import DEFAULT_HOLDER_DNI

        self.assertEqual(self._resolve('', 'Una altra persona'), DEFAULT_HOLDER_DNI)

    def test_persona_sense_document_fa_servir_el_generic(self):
        from coredata.models import Person
        from coredata.utils.person_bank_utils import DEFAULT_HOLDER_DNI

        person = Person.objects.create(token='', name='Sense document')
        self.assertEqual(self._resolve('', 'Sense document', person), DEFAULT_HOLDER_DNI)


class ConfigProjectPermissionTests(TestCase):
    """Qualsevol usuari autenticat llegeix els ConfigProject; només `customers` els modifica."""

    def setUp(self):
        """Create the configuration, API client, and customers and admin accounts."""
        from django.contrib.auth import get_user_model
        from rest_framework.test import APIClient
        from coredata.models import ConfigProject

        User = get_user_model()
        self.customers = User.objects.create_user('customers', 'customers@example.com', 'x')
        self.admin = User.objects.create_superuser('admin', 'admin@example.com', 'x')
        self.config = ConfigProject.objects.create(token='some_token', name='Some token', value='old')
        self.client = APIClient()

    def _bulk_update(self, user):
        """Submit a configuration value update as the supplied user."""
        self.client.force_authenticate(user)
        return self.client.post(
            '/coredata/config-project/bulk-update-values/',
            [{'token': 'some_token', 'value': 'new'}],
            format='json',
        )

    def test_any_authenticated_user_can_read(self):
        """Verify an authenticated admin can list and read configuration values."""
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.get('/coredata/config-project/').status_code, 200)
        response = self.client.get('/coredata/config-project/some_token/value/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['value'], 'old')

    def test_anonymous_user_cannot_read(self):
        """Verify anonymous requests cannot list configuration values."""
        self.assertIn(self.client.get('/coredata/config-project/').status_code, (401, 403))

    def test_customers_can_bulk_update(self):
        """Verify the customers account can persist configuration value updates."""
        response = self._bulk_update(self.customers)
        self.assertEqual(response.status_code, 200)
        self.config.refresh_from_db()
        self.assertEqual(self.config.value, 'new')

    def test_other_users_cannot_bulk_update(self):
        """Verify an admin cannot bulk update configuration values."""
        response = self._bulk_update(self.admin)
        self.assertEqual(response.status_code, 403)
        self.config.refresh_from_db()
        self.assertEqual(self.config.value, 'old')

    def test_other_users_cannot_write_through_the_model_endpoints(self):
        """Verify an admin cannot create, update, or delete configuration entries."""
        self.client.force_authenticate(self.admin)
        url = '/coredata/config-project/some_token/'
        self.assertEqual(self.client.patch(url, {'value': 'new'}, format='json').status_code, 403)
        self.assertEqual(self.client.put(url, {'token': 'some_token', 'value': 'new'}, format='json').status_code, 403)
        self.assertEqual(self.client.delete(url).status_code, 403)
        self.assertEqual(
            self.client.post('/coredata/config-project/', {'token': 'other', 'value': 'x'}, format='json').status_code,
            403,
        )
        self.config.refresh_from_db()
        self.assertEqual(self.config.value, 'old')

    def test_my_permissions_exposes_the_flag(self):
        """Verify configuration edit permission is true only for the customers account."""
        self.client.force_authenticate(self.customers)
        self.assertTrue(self.client.get('/auth/permission/my-permissions/').data['can_edit_config_project'])
        self.client.force_authenticate(self.admin)
        self.assertFalse(self.client.get('/auth/permission/my-permissions/').data['can_edit_config_project'])


class AddressNucliTests(TestCase):
    """El nucli va entre l'adreça (amb l'ampliació) i la localitat."""

    def setUp(self):
        from coredata.models import Street, StreetNumber, StreetNumberType

        self.spain = Country.objects.create(name='Espanya', iso_code='ES')
        self.city = City.objects.create(token='T1', name='Ciutat')
        self.street = Street.objects.create(name='Carrer Major')
        number_type = StreetNumberType.objects.get_or_create(type='N', defaults={'description': 'N'})[0]
        self.street_number = StreetNumber.objects.create(street=self.street, number_type=number_type, number=5)

    def _address(self, **fields):
        from coredata.models import Address

        return Address.objects.create(street=self.street, street_number=self.street_number, city=self.city,
                                      country=self.spain, building='Edifici', floor='2', door='1', **fields)

    def test_str_i_address_search_inclouen_el_nucli_abans_de_la_ciutat(self):
        address = self._address(nucli=' Nucli Alt ')

        self.assertEqual(str(address), 'Carrer Major, 5 Edifici 2-1, Nucli Alt, Ciutat')
        self.assertEqual(address.address_search, 'Carrer Major, 5 Edifici 2-1, Nucli Alt, Ciutat')

    def test_str_amb_ampliacio_i_nucli(self):
        address = self._address(address_extra='Bar', nucli='Nucli Alt')

        self.assertEqual(str(address), 'Carrer Major, 5 Edifici 2-1, Bar, Nucli Alt, Ciutat')

    def test_str_sense_nucli_no_canvia(self):
        self.assertEqual(str(self._address()), 'Carrer Major, 5 Edifici 2-1, Ciutat')
        self.assertEqual(str(self._address(nucli='  ')), 'Carrer Major, 5 Edifici 2-1, Ciutat')

    def test_str_estranger_posa_el_nucli_abans_del_codi_postal(self):
        address = self._address(nucli='Nucli Alt', postal_code='75001')
        address.country = Country(name='França', iso_code='FR')

        self.assertEqual(str(address), 'Carrer Major, 5 Edifici 2-1 - Nucli Alt - 75001 - Ciutat - França')

    def test_adreca_postal_inclou_el_nucli(self):
        from coredata.utils.address_utils import get_address_complete_with_city, get_address_nucli

        address = self._address(nucli='Nucli Alt', address_extra='Bar')

        self.assertEqual(
            get_address_complete_with_city(address), 'Carrer Major, 5 Edifici  2-1, Bar, Nucli Alt, Ciutat'
        )
        self.assertEqual(get_address_nucli(address), 'Nucli Alt')
        self.assertIsNone(get_address_nucli(self._address(nucli=' ')))
        self.assertIsNone(get_address_nucli(None))

    def test_adreca_postal_estrangera_inclou_el_nucli(self):
        from coredata.utils.address_utils import get_address_complete_with_city

        address = self._address(nucli='Nucli Alt')
        address.country = Country(name='França', iso_code='FR')
        address.postal_code = '75001'

        self.assertEqual(
            get_address_complete_with_city(address), 'Carrer Major, 5  2-1 - Nucli Alt - 75001 - Ciutat - França'
        )

    def test_filtre_de_nucli_coincideix_amb_null_i_buit(self):
        from coredata.models import Address
        from coredata.utils.address_utils import normalize_nucli, nucli_filter

        empty = self._address(nucli='')
        blank = self._address(nucli=' \t')
        null = self._address()
        with_nucli = self._address(nucli=' Nucli.\n')
        self._address(nucli='Altre')

        self.assertEqual(normalize_nucli(' Nucli '), 'Nucli')
        self.assertIsNone(normalize_nucli('  '))
        self.assertEqual(
            set(Address.objects.filter(nucli_filter(None)).values_list('id', flat=True)),
            {empty.id, blank.id, null.id},
        )
        self.assertEqual(
            list(Address.objects.filter(nucli_filter('Nucli.')).values_list('id', flat=True)),
            [with_nucli.id],
        )

    def test_opscript_recalcula_address_search_nomes_amb_nucli(self):
        import importlib

        from coredata.models import Address

        address = self._address(nucli='Nucli Alt')
        untouched = self._address()
        Address.objects.filter(id__in=[address.id, untouched.id]).update(address_search='antiga')

        importlib.import_module('coredata.opscripts.0008_refresh_address_search_with_nucli').run()

        address.refresh_from_db()
        untouched.refresh_from_db()
        self.assertEqual(address.address_search, 'Carrer Major, 5 Edifici 2-1, Nucli Alt, Ciutat')
        self.assertEqual(untouched.address_search, 'antiga')

    def test_serializer_d_adreca_no_reutilitza_adreces_amb_un_altre_nucli(self):
        from coredata.models import Address
        from coredata.serializers import AddressSerializer

        def save(**extra):
            serializer = AddressSerializer(data={
                'street': self.street.id, 'street_number': self.street_number.id, 'city': self.city.id,
                'postal_code': '00000', **extra,
            })
            serializer.is_valid(raise_exception=True)
            return serializer.save()

        with_nucli = save(nucli=' Nucli Alt ')
        without = save()

        self.assertEqual(with_nucli.nucli, 'Nucli Alt')
        self.assertNotEqual(with_nucli.id, without.id)
        self.assertIsNone(without.nucli)
        self.assertEqual(save(nucli='Nucli Alt').id, with_nucli.id)
        self.assertEqual(save(nucli='  ').id, without.id)
        self.assertEqual(Address.objects.count(), 2)

    def test_update_d_adreca_normalitza_el_nucli(self):
        from coredata.serializers import AddressSerializer

        address = self._address()
        serializer = AddressSerializer(address, data={'nucli': '  Nucli Alt '}, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        address.refresh_from_db()
        self.assertEqual(address.nucli, 'Nucli Alt')

        serializer = AddressSerializer(address, data={'nucli': '   '}, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        address.refresh_from_db()
        self.assertIsNone(address.nucli)

    def test_serializer_reutilitza_l_adreca_amb_nucli_buit_o_amb_espais(self):
        from coredata.models import Address
        from coredata.serializers import AddressSerializer

        legacy = self._address(nucli='  ')
        serializer = AddressSerializer(data={
            'street': self.street.id, 'street_number': self.street_number.id, 'city': self.city.id,
            'country': self.spain.id, 'building': 'Edifici', 'floor': '2', 'door': '1',
        })
        serializer.is_valid(raise_exception=True)

        self.assertEqual(serializer.save().id, legacy.id)
        self.assertEqual(Address.objects.count(), 1)

    def test_serializer_d_adreca_rebutja_un_nucli_massa_llarg(self):
        from coredata.serializers import AddressSerializer

        serializer = AddressSerializer(data={
            'street': self.street.id, 'street_number': self.street_number.id, 'city': self.city.id,
            'nucli': 'x' * 256,
        })

        self.assertFalse(serializer.is_valid())
        self.assertIn('nucli', serializer.errors)

    def test_api_d_adreca_exposa_el_nucli(self):
        from coredata.serializers import AddressSerializer

        self.assertEqual(AddressSerializer(self._address(nucli='Nucli Alt')).data['nucli'], 'Nucli Alt')


class AddressExtraTests(TestCase):
    """L'ampliació surt a l'adreça completa i postal sense substituir l'edifici."""

    def setUp(self):
        from coredata.models import Street, StreetNumber, StreetNumberType

        self.spain = Country.objects.create(name='Espanya', iso_code='ES')
        self.city = City.objects.create(token='T1', name='Ciutat')
        self.street = Street.objects.create(name='Carrer Major')
        number_type = StreetNumberType.objects.get_or_create(type='N', defaults={'description': 'N'})[0]
        self.street_number = StreetNumber.objects.create(street=self.street, number_type=number_type, number=5)

    def _address(self, **fields):
        from coredata.models import Address

        return Address.objects.create(street=self.street, street_number=self.street_number, city=self.city,
                                      country=self.spain, building='Edifici', floor='2', door='1', **fields)

    def test_str_afegeix_l_ampliacio_despres_de_l_edifici(self):
        address = self._address(address_extra=' Bar ')

        self.assertEqual(str(address), 'Carrer Major, 5 Edifici 2-1, Bar, Ciutat')
        self.assertEqual(address.building, 'Edifici')
        self.assertEqual(address.address_search, 'Carrer Major, 5 Edifici 2-1, Bar, Ciutat')

    def test_str_sense_ampliacio_no_canvia(self):
        self.assertEqual(str(self._address()), 'Carrer Major, 5 Edifici 2-1, Ciutat')
        self.assertEqual(str(self._address(address_extra='  ')), 'Carrer Major, 5 Edifici 2-1, Ciutat')

    def test_ampliacio_llarga_no_fa_fallar_el_desat(self):
        address = self._address(address_extra='x' * 400)

        self.assertEqual(len(address.address_search), 255)

    def test_adreca_postal_inclou_l_ampliacio(self):
        from coredata.utils.address_utils import (
            get_address_complete_with_city, get_address_complete_without_city,
        )

        address = self._address(address_extra='Bar')

        self.assertEqual(get_address_complete_without_city(address), 'Carrer Major, 5 Edifici  2-1, Bar')
        self.assertEqual(get_address_complete_with_city(address), 'Carrer Major, 5 Edifici  2-1, Bar, Ciutat')

    def test_adreca_postal_pot_separar_l_ampliacio(self):
        from coredata.utils.address_utils import get_address_complete_without_city, get_address_extra

        address = self._address(address_extra=' Bar ')

        self.assertEqual(get_address_complete_without_city(address, include_extra=False), 'Carrer Major, 5 Edifici  2-1')
        self.assertEqual(get_address_extra(address), 'Bar')
        self.assertIsNone(get_address_extra(self._address(address_extra='  ')))
        self.assertIsNone(get_address_extra(None))

    def test_adreca_postal_sense_ampliacio_no_canvia(self):
        from coredata.utils.address_utils import (
            get_address_complete_with_city, get_address_complete_without_city,
        )

        address = self._address()

        self.assertEqual(get_address_complete_without_city(address), 'Carrer Major, 5 Edifici  2-1')
        self.assertEqual(get_address_complete_with_city(address), 'Carrer Major, 5 Edifici  2-1, Ciutat')

    def test_adreca_estrangera_inclou_l_ampliacio(self):
        from coredata.utils.address_utils import get_address_complete_with_city

        address = self._address(address_extra='Bar')
        address.country = Country(name='França', iso_code='FR')
        address.postal_code = '75001'

        self.assertEqual(get_address_complete_with_city(address), 'Carrer Major, 5  2-1, Bar - 75001 - Ciutat - França')

    def test_opscript_recalcula_address_search(self):
        import importlib

        from coredata.models import Address

        address = self._address(address_extra='Bar')
        untouched = self._address()
        Address.objects.filter(id__in=[address.id, untouched.id]).update(address_search='antiga')

        importlib.import_module('coredata.opscripts.0005_refresh_address_search_with_extra').run()

        address.refresh_from_db()
        untouched.refresh_from_db()
        self.assertEqual(address.address_search, 'Carrer Major, 5 Edifici 2-1, Bar, Ciutat')
        self.assertEqual(untouched.address_search, 'antiga')

    def test_cerca_sense_ampliacio_coincideix_amb_null_i_buida(self):
        from coredata.models import Address
        from coredata.utils.address_utils import address_extra_filter, normalize_address_extra

        empty = self._address(address_extra='')
        blank = self._address(address_extra=' \t')
        null = self._address()
        with_extra = self._address(address_extra=' Bar.\n')
        self._address(address_extra='Bar2')

        self.assertIsNone(normalize_address_extra('  '))
        self.assertEqual(normalize_address_extra(' Bar '), 'Bar')
        self.assertEqual(
            set(Address.objects.filter(address_extra_filter(normalize_address_extra(''))).values_list('id', flat=True)),
            {empty.id, blank.id, null.id},
        )
        self.assertEqual(
            list(Address.objects.filter(address_extra_filter('Bar.')).values_list('id', flat=True)),
            [with_extra.id],
        )
