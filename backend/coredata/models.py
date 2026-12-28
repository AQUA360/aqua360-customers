# coredata/models.py
import secrets
from datetime import timedelta

from django.db import models
from django.utils import timezone
from django.contrib.auth.models import User
from documentmanager.models import Document
from coredata.utils.validators_utils import is_valid_dni

class ConfigProject(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    value = models.TextField(null=True, blank=True)
    file = models.CharField(max_length=255, null=True, blank=True)
    
    def __str__(self):
        return self.token if self.token else "ConfigProject ID {}".format(self.id)


class MainPermission(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    name = models.CharField(max_length=255)
    view_key = models.CharField(max_length=255)
    change_key = models.CharField(max_length=255)
    affected_models = models.TextField(blank=True, null=True)
    all_recommended = models.BooleanField(default=False)
    is_default = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    # Si True, el change_key només el té el superusuari (no es pot donar a grups).
    change_requires_superuser = models.BooleanField(default=False)

    def __str__(self):
        return self.name

class Country(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    name = models.CharField(max_length=100)
    in_europe = models.BooleanField(default=False)
    is_sepa = models.BooleanField(default=False)
    has_iban = models.BooleanField(default=False)
    iso_code = models.CharField(max_length=3, unique=False)
    is_default = models.BooleanField(default=False)

    def __str__(self):
        return self.name
    

class StreetType(models.Model):
    """Catàleg dels 71 tipus de via oficials de l'ACA.

    La llista viu a `coredata/aca_street_types.py`, el fixture
    `initial_data/ca/coredata.StreetType.json` la carrega i `manage.py sync_street_types` la
    torna a posar al dia. La taula NO està bloquejada: el que impedeix que torni a créixer
    sola és que ningú hi fa `get_or_create`. Per resoldre un tipus de via, passeu sempre per
    `coredata/street_types.py` — un tipus que no és a la llista no es crea.
    """

    abbreviation = models.CharField(max_length=120, blank=True, null=True)
    aca_abbreviation = models.CharField(max_length=120, blank=True, null=True)
    name = models.CharField(max_length=50)

    def __str__(self):
        return f"{self.name} ({self.aca_abbreviation})"

class IdentificationType(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    position = models.IntegerField(default=0)
    is_default = models.BooleanField(default=False)
    
    def __str__(self):
        return self.name

class Province(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=100)
    country = models.ForeignKey(Country, on_delete=models.SET_NULL, null=True)
    is_default = models.BooleanField(default=False)
    def __str__(self):
        return self.name
    
class City(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    token = models.CharField(max_length=100, unique=True)
    name = models.CharField(max_length=100)
    province = models.ForeignKey(Province, on_delete=models.SET_NULL, null=True)
    is_default = models.BooleanField(default=False)

    def __str__(self):
        return self.name

class PostalCode(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    code = models.CharField(max_length=120, unique=True)
    province = models.ForeignKey(Province, on_delete=models.SET_NULL, null=True)
    country = models.ForeignKey(Country, on_delete=models.SET_NULL, null=True)
    cities = models.ManyToManyField(City, related_name='postal_codes')

    def __str__(self):
        return self.code



class Street(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    type = models.ForeignKey(StreetType, on_delete=models.SET_NULL, null=True, blank=True)
    name = models.CharField(max_length=100)
    name_2 = models.CharField(max_length=100, null=True, blank=True)  # Per a noms addicionals o segments
    city = models.ForeignKey(City, on_delete=models.SET_NULL, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)

    def __str__(self):
        secondary = f" / {self.name_2}" if self.name_2 else ""
        if self.type and self.type.abbreviation:
            return f"{self.type.abbreviation + '. ' if self.type else ''}{self.name}{secondary}"
        else:
            return f"{self.name}{secondary}"

    
class StreetNumberType(models.Model):
    TYPE_CHOICES = [
        ('N', 'Number'),
        ('SN', 'S/N'),
        ('R', 'Range'),
        ('S', 'Suffix'),
    ]
    type = models.CharField(max_length=2, choices=TYPE_CHOICES, unique=True)
    description = models.CharField(max_length=50)

    def __str__(self):
        return self.description

class StreetNumber(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    street = models.ForeignKey(Street, on_delete=models.CASCADE)
    number_type = models.ForeignKey(StreetNumberType, on_delete=models.SET_NULL, null=True)
    number = models.IntegerField(null=True, blank=True)
    number_end = models.IntegerField(null=True, blank=True)
    number_suffix = models.CharField(max_length=120, null=True, blank=True)
    number_end_suffix = models.CharField(max_length=120, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True) 
    
    def __str__(self):
        number_display = ""
        if not self.number_type:
            number_display = str(self.number) if self.number is not None else ""
        else:
            if self.number_type.type == 'N':
                number_display = str(self.number) if self.number is not None else ''
            elif self.number_type.type == 'SN':
                number_display = "S/N"
            elif self.number_type.type == 'R':
                number_display = f"{self.number if self.number is not None else ''}{self.number_suffix if self.number_suffix else ''}{f'-{self.number_end}' if self.number_end is not None else ''}{self.number_end_suffix if self.number_end_suffix else ''}"
            elif self.number_type.type == 'S':
                if self.number is not None: 
                    number_display = f"{self.number}{f'-{self.number_suffix}' if self.number_suffix else ''}"
                else:
                    number_display = f"{self.number_suffix if self.number_suffix else ''}"
            else:
                # Fallback per a tipus desconeguts
                number_display = str(self.number) if self.number is not None else ""

        return f"{number_display}".strip()


class Address(models.Model):    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    postal_code = models.CharField(max_length=120, null=True, blank=True)
    street = models.ForeignKey(Street, on_delete=models.SET_NULL, null=True)
    street_number = models.ForeignKey(StreetNumber, on_delete=models.SET_NULL, null=True)
    city = models.ForeignKey(City, on_delete=models.SET_NULL, null=True)
    province = models.ForeignKey(Province, on_delete=models.SET_NULL, null=True)
    country = models.ForeignKey(Country, on_delete=models.SET_NULL, null=True)

    city_name = models.CharField(max_length=255, null=True, blank=True)
    province_name = models.CharField(max_length=255, null=True, blank=True)

    floor = models.CharField(max_length=120, null=True, blank=True)
    door = models.CharField(max_length=120, null=True, blank=True)
    stair = models.CharField(max_length=120, null=True, blank=True)
    building = models.CharField(max_length=50, null=True, blank=True)
    address_extra = models.TextField(null=True, blank=True)
    # Nucli (població, pedania o entitat menor del municipi), text lliure opcional
    nucli = models.CharField(max_length=255, null=True, blank=True)

    is_manual = models.BooleanField(default=False) # Indica si l'adreça ha estat introduïda manualment (lliure)

    token = models.CharField(max_length=255, null=True, blank=True)
    address_search = models.CharField(max_length=255, null=True, blank=True)
    
    def __str__(self):
        street_display = str(self.street) if self.street else ""
        number_display = str(self.street_number) if self.street_number else ""
        if number_display == "None":
            number_display = ""
        
        floor_door = []
        if self.floor:
            floor_door.append(str(self.floor))
        if self.door:
            floor_door.append(str(self.door))
        
        floor_door_display = '-'.join(floor_door)
        
        # País i localitat
        city_display = str(self.city) if self.city else (self.city_name or "")
        
        parts = []
        if street_display:
            parts.append(street_display)
        if number_display:
            # Afegim coma després del carrer si hi ha número
            if parts:
                parts[-1] = parts[-1] + ","
            parts.append(number_display)
        
        if self.stair:
            parts.append(f"Esc. {self.stair}")
        if self.building:
            parts.append(self.building)
        if floor_door_display:
            parts.append(floor_door_display)
            
        address_line = " ".join(parts).replace(", ", ", ")

        # L'ampliació (bar, local...) va al final i separada, sense substituir l'edifici
        address_extra = (self.address_extra or "").strip()
        if address_extra:
            address_line = f"{address_line}, {address_extra}" if address_line else address_extra

        # El nucli va entre l'adreça (amb l'ampliació) i la localitat
        nucli = (self.nucli or "").strip()

        if (self.country and self.country.iso_code == 'ES'):
            line_with_nucli = f"{address_line}, {nucli}" if (nucli and address_line) else (nucli or address_line)
            return f"{line_with_nucli}, {city_display}".strip(", ")
        else:
            postal_code = self.postal_code or ""
            country_display = self.country.name if self.country else ""
            
            non_empty = [address_line, nucli, postal_code, city_display, country_display]
            return " - ".join([p for p in non_empty if p]).strip()

    def is_shared(self):
        count = 0
        for relation in self._meta.related_objects:
            accessor = relation.get_accessor_name()
            if accessor:
                try:
                    count += getattr(self, accessor).count()
                except Exception:
                    pass
            if count > 1:
                return True
        return False

    def save(self, *args, **kwargs):
        try:
            # Truncat: amb l'ampliació l'adreça pot superar la mida del camp
            self.address_search = str(self).strip()[:self._meta.get_field('address_search').max_length]
        except Exception:
            pass
        super().save(*args, **kwargs)


class Bank(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    bic = models.CharField(max_length=255, null=True, blank=True)
    #Bool from char in CSV
    active = models.CharField(max_length=1, null=True, blank=True)
    taken_by = models.CharField(max_length=255, null=True, blank=True)
    
    def __str__(self):
        return self.name if self.name else "Bank ID {}".format(self.token)
    

class CNAE(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    description = models.CharField(max_length=255, null=True, blank=True)
    
    def __str__(self):
        return self.description

class PersonDeliquency(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    is_debtor = models.BooleanField(default=False)  
    debt_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    last_debt_data = models.DateField(null=True, blank=True)
    
    def __str__(self):
        return f"{self.person.name} {self.person.surname} - debt of {self.debt_amount}"

class PersonPiggyBank(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    is_active = models.BooleanField(default=True)
    
    def __str__(self):
        return f'PiggyBank {self.token}'
    
class PersonPiggyBankMovement(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    movement_date = models.DateField(null=True, blank=True)
    
    person_piggy_bank = models.ForeignKey(PersonPiggyBank, on_delete=models.CASCADE, related_name='person_movements')
    payment = models.ForeignKey('billing.Payment', null=True, blank=True, on_delete=models.CASCADE, related_name='person_movements')
    commitment_deposit = models.ForeignKey('billing.CommitmentDeposit', null=True, blank=True, on_delete=models.CASCADE, related_name='person_piggy_bank_movements')
    
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='person_movements') # USER WHEN REMOVING OR ADDING MANUAL MOVEMENTS
    
    is_positive = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)

class Person(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    surname = models.CharField(max_length=255, null=True, blank=True)
    is_juridic = models.BooleanField(default=False)
    
    identification_type = models.ForeignKey(IdentificationType, on_delete=models.SET_NULL, null=True, blank=True, related_name='person')
    dni_validated = models.BooleanField(default=False)
    vulnerability_level = models.IntegerField(default=0) # 0: No vulnerable, 1: En Risc, 2: Vulnerable
    deliquency = models.ForeignKey(PersonDeliquency, on_delete=models.SET_NULL, null=True, blank=True, related_name='person')
    #commitment_deposit = models.ForeignKey('billing.CommitmentDeposit', on_delete=models.SET_NULL, null=True, blank=True, related_name='person')
    
    piggy_bank = models.ForeignKey(PersonPiggyBank, on_delete=models.SET_NULL, null=True, blank=True, related_name='person')
    # e_record = models.CharField(max_length=255, null=True, blank=True)
    
    class Meta:
        verbose_name = "Person"
        verbose_name_plural = "Persons"

    def __str__(self):
        return f"{self.name} {self.surname if self.surname else ''}"

    def save(self, *args, **kwargs):
        # Nota: accedir a self.identification_type fa una query extra si la FK
        # no està prefetched. Assumible per save() individuals; si en algun
        # moment fem bulk-save de Person, considerar cachejar el token abans.
        if self.identification_type_id and self.identification_type.token == 'dni':
            self.dni_validated = is_valid_dni(self.token)
        else:
            self.dni_validated = False

        super().save(*args, **kwargs)

class PersonLog(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name='person_logs')
    field_name = models.TextField(null=True, blank=True)
    old_value = models.TextField(null=True, blank=True)
    new_value = models.TextField(null=True, blank=True)
    operation_token = models.CharField(max_length=255, null=True, blank=True)
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)

    def __str__(self):
        return f'PersonLog {self.id}'

class PersonRecord(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    person = models.ForeignKey(Person, on_delete=models.CASCADE, null=True, blank=True, related_name='records')
    year = models.IntegerField(null=True, blank=True)
    e_record = models.TextField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    
    def __str__(self):
        return f"{self.person.name} {self.person.surname if self.person.surname else ''} - {self.record}"


class PersonObservation(models.Model):
    person = models.ForeignKey(Person, on_delete=models.CASCADE, null=True, blank=True, related_name='observations')
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    observation = models.TextField(null=True, blank=True)
    is_important = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, null=True, blank=True)
    
    def __str__(self):
        if self.observation:
            return self.observation
        else:
            return "PersonObservation {}".format(self.id)
    

class PersonAnomalyType(models.Model):
    """Catàleg de tipus d'anomalia d'una persona (DNI/CIF incorrecte, IBAN incorrecte, difunt, insolvent...)."""
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    token = models.CharField(max_length=50, unique=True)
    name = models.CharField(max_length=255)
    # Marca els tipus que obren un procés de gestió (p. ex. insolvència)
    opens_process = models.BooleanField(default=False)
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['position', 'id']

    def __str__(self):
        return self.name


class PersonAnomaly(models.Model):
    """Anomalia d'una persona. És vigent mentre està activa i sense data de fi (o amb data de fi futura)."""
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name='anomalies')
    anomaly_type = models.ForeignKey(PersonAnomalyType, on_delete=models.PROTECT, related_name='anomalies')
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    observation = models.TextField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        ordering = ['-start_date', '-id']

    def __str__(self):
        return f"{self.person_id} - {self.anomaly_type}"

    @property
    def is_current(self):
        return self.is_active and (self.end_date is None or self.end_date > timezone.now().date())

    @classmethod
    def current_q(cls, prefix=''):
        """Condició de vigència per filtrar (prefix p. ex. 'anomalies__')."""
        today = timezone.now().date()
        return (
            models.Q(**{f'{prefix}is_active': True})
            & (models.Q(**{f'{prefix}end_date__isnull': True}) | models.Q(**{f'{prefix}end_date__gt': today}))
        )


class PersonAddress(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    person = models.ForeignKey(Person, on_delete=models.SET_NULL, null=True, blank=True, related_name='addresses')
    address = models.ForeignKey(Address, on_delete=models.SET_NULL, null=True, blank=True)
    attention_to = models.CharField(max_length=255, null=True, blank=True)
    is_billing = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)
    token = models.CharField(max_length=255, null=True, blank=True)

    def __str__(self):
        if self.person:
            return f"{self.person.token} - {'Billing' if self.is_billing else 'Contact'} address" 
        return f"Address {self.id}"


class PersonContact(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    person = models.ForeignKey(Person, on_delete=models.SET_NULL, null=True, blank=True, related_name='contacts')
    phone = models.CharField(max_length=20, null=True, blank=True)
    role = models.CharField(max_length=255, null=True, blank=True)
    email = models.CharField(max_length=255, null=True, blank=True)
    is_default = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.person.name if self.person else None} {self.role} ({'Default' if self.is_default else 'Secondary'})"
    
    def save(self, *args, **kwargs):
        if self.person and not PersonContact.objects.filter(person=self.person).exists():
            self.is_default = True
            
        email_removed = False
        if self.pk:
            try:
                old_instance = PersonContact.objects.get(pk=self.pk)
                had_email = bool(old_instance.email and old_instance.email.strip())
                has_email_now = bool(self.email and self.email.strip())
                if had_email:
                    if not has_email_now or (old_instance.is_active and not self.is_active) or (old_instance.person_id and not self.person_id):
                        email_removed = True
            except PersonContact.DoesNotExist:
                pass
                
        super().save(*args, **kwargs)
        
        if email_removed:
            from contract.models import Contract
            contracts = Contract.objects.filter(person_contact_email=self)
            for contract in contracts:
                contract.person_contact_email = None
                if contract.communication_type != 'NONE':
                    contract.communication_type = 'PAPER'
                contract.save()

    def delete(self, *args, **kwargs):
        if self.email and self.email.strip():
            from contract.models import Contract
            contracts = Contract.objects.filter(person_contact_email=self)
            for contract in contracts:
                contract.person_contact_email = None
                if contract.communication_type != 'NONE':
                    contract.communication_type = 'PAPER'
                contract.save()
        super().delete(*args, **kwargs)

def sepa_documentation_upload_to(instance, filename):
    return f'uploads/person-bank-sepa/documentation/{instance.id}/{filename}'
def sepa_template_documentation_upload_to(instance, filename):
    return f'uploads/person-bank-sepa/documentation/template/{instance.id}/{filename}'

class CallRegister(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    
    person_contact = models.ForeignKey(PersonContact, on_delete=models.CASCADE, null=True, blank=True, related_name='call_registers')
    contract = models.ForeignKey('contract.Contract', on_delete=models.CASCADE, null=True, blank=True, related_name='call_registers')
    # Si es purga la incidència, les trucades es conserven a l'historial de trucades
    incident = models.ForeignKey('notification.Incident', on_delete=models.SET_NULL, null=True, blank=True, related_name='call_registers')
    phone = models.CharField(max_length=255, null=True, blank=True)
    email = models.CharField(max_length=255, null=True, blank=True)
    
    time_call = models.DateTimeField(null=True, blank=True)
    call_start = models.DateTimeField(null=True, blank=True)
    call_end = models.DateTimeField(null=True, blank=True)
    wait_time = models.IntegerField(null=True, blank=True) # in minutes
    
    consent_given = models.BooleanField(default=False)
    answered = models.BooleanField(default=False)
    contacted_by_client = models.BooleanField(default=False)
    abandoned_call = models.BooleanField(default=False)
    channel = models.CharField(max_length=255, null=True, blank=True, default='PHONE') # 'PHONE' OR 'EMAIL'
    
    transfered_to = models.ForeignKey(User, on_delete=models.CASCADE, null=True, blank=True, related_name='call_registers_transfered_to') #transfered to
    transfered_to_name = models.CharField(max_length=255, null=True, blank=True) # in case user is not registered or is an outsider
    transfered_from = models.ForeignKey(User, on_delete=models.CASCADE, null=True, blank=True, related_name='call_registers_transfered_from') #transfered from
    transfered_from_name = models.CharField(max_length=255, null=True, blank=True) # in case user is not registered or is an outsider
    
    comment = models.TextField(null=True, blank=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, null=True, blank=True, related_name='call_registers')

    # Dades que pot informar la centraleta (integració) o l'agent
    DIRECTION_INBOUND = 'inbound'
    DIRECTION_OUTBOUND = 'outbound'
    DIRECTION_CHOICES = [
        (DIRECTION_INBOUND, 'Entrant'),
        (DIRECTION_OUTBOUND, 'Sortint'),
    ]
    direction = models.CharField(max_length=10, choices=DIRECTION_CHOICES, default=DIRECTION_OUTBOUND)
    external_id = models.CharField(max_length=255, null=True, blank=True, db_index=True)
    incoming_at = models.DateTimeField(null=True, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    abandoned = models.BooleanField(default=False)
    transferred_to = models.CharField(max_length=255, null=True, blank=True)
    supervisor_requested = models.BooleanField(default=False)
    # Si el client demana que el truquin, es crea una tasca per al mateix dia laborable
    callback_requested = models.BooleanField(default=False)
    callback_task = models.ForeignKey('notification.CalendarTask', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    recording_url = models.TextField(null=True, blank=True)
    recording_consent = models.BooleanField(default=False)
    
    def __str__(self):
        return f"{self.person_contact.person.name if self.person_contact.person else 'Person'} - {self.contract.token if self.contract else 'No Contract'} - {self.time_call if self.time_call else 'Time call'}"

class Holiday(models.Model):
    """Dia festiu per al càlcul de dies hàbils. Sense explotació, s'aplica a totes."""
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    date = models.DateField()
    name = models.CharField(max_length=255, null=True, blank=True)
    exploitation = models.ForeignKey('service.Exploitation', on_delete=models.CASCADE, null=True, blank=True, related_name='holidays')

    class Meta:
        ordering = ['date']

    def __str__(self):
        return f"{self.date} {self.name or ''}".strip()

class PersonBank(models.Model):
    ORIGIN_OV = 'OV'
    ORIGIN_MANUAL = 'MANUAL'
    ORIGIN_HIST = 'HIST'
    ORIGIN_CHOICES = (
        (ORIGIN_OV, 'Oficina Virtual'),
        (ORIGIN_MANUAL, 'Manual'),
        (ORIGIN_HIST, 'Històric'),
    )
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    person = models.ForeignKey(Person, on_delete=models.CASCADE, null=True, blank=True, related_name='banks')
    bank = models.ForeignKey(Bank, on_delete=models.CASCADE, null=True, blank=True, related_name='person_banks')
    country = models.ForeignKey(Country, on_delete=models.SET_NULL, null=True, blank=True, related_name='banks')
    name = models.CharField(max_length=255, null=True, blank=True)
    role = models.CharField(max_length=255, null=True, blank=True)
    dni = models.CharField(max_length=255, null=True, blank=True)
    account_number = models.CharField(max_length=255, null=True, blank=True)
    swift = models.CharField(max_length=255, null=True, blank=True)
    iban = models.CharField(max_length=255, null=True, blank=True)
    origin = models.CharField(max_length=10, choices=ORIGIN_CHOICES, default=ORIGIN_HIST)
    is_default = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    deactivated_at = models.DateTimeField(null=True, blank=True)
    
    def __str__(self):
        return "Payment ID {}".format(self.token)
  
    
class PersonCNAE(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    person = models.ForeignKey(Person, on_delete=models.SET_NULL, null=True, blank=True, related_name="cnaes")
    cnae = models.ForeignKey(CNAE, on_delete=models.SET_NULL, null=True, blank=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.person.name if self.person else 'Person'} - {self.cnae.description if self.cnae else 'CNAE'}"
    
class ReturnReason(models.Model):
    code = models.CharField(max_length=10, unique=True)
    label = models.CharField(max_length=255)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["position"]

    def __str__(self):
        return f"{self.code} - {self.label}"


class ExecutedScript(models.Model):
    """Tracks one-off ops scripts (coredata/management/commands/run_pending_scripts.py)
    already run on this environment, mirroring how django_migrations tracks migrations."""
    app_label = models.CharField(max_length=100)
    name = models.CharField(max_length=255)
    executed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("app_label", "name")
        ordering = ["app_label", "name"]

    def __str__(self):
        return f"{self.app_label}.{self.name}"

class DeployRecord(models.Model):
    """Historial dels desplegaments d'aquesta instal·lació.

    Cada vegada que el backend o el frontend s'executa amb una versió diferent
    de l'anterior se'n desa un registre: la data del registre és la del
    desplegament al client (la de la imatge és la del build, que pot ser d'uns
    dies abans). Ho escriu `customers.deploy_info.record_deploy`.
    """
    COMPONENT_CHOICES = (
        ("backend", "Backend"),
        ("frontend", "Frontend"),
    )

    component = models.CharField(max_length=20, choices=COMPONENT_CHOICES)
    release = models.CharField(max_length=100, blank=True, default="")
    commit = models.CharField(max_length=40, blank=True, default="")
    branch = models.CharField(max_length=100, blank=True, default="")
    built_at = models.DateTimeField(null=True, blank=True)
    deployed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-deployed_at", "-id"]
        indexes = [models.Index(fields=["component", "-deployed_at"])]

    def __str__(self):
        return f"{self.component} {self.release or self.commit} ({self.deployed_at:%Y-%m-%d %H:%M})"


class IntegrationAccessToken(models.Model):
    """Clau d'accés d'un usuari d'integració del grup `ov`: se'n crea una de nova a cada login.

    La clau anterior no es talla: en fer login queda «substituïda» (`superseded_at`) i continua
    valent fins a AUTH_INTEGRATION_TOKEN_GRACE_MINUTES minuts (sense superar mai la seva caducitat original:
    `valid_until` és el mínim d'ambdues), perquè les peticions en vol no fallin.
    Totes caduquen AUTH_INTEGRATION_TOKEN_MAX_AGE_DAYS dies després de crear-se.
    """

    key = models.CharField(max_length=40, unique=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="integration_access_tokens")
    # default (no auto_now_add) perquè en migrar un Token de DRF es conserva la seva data de creació
    created = models.DateTimeField(default=timezone.now)
    superseded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Integration access token"
        verbose_name_plural = "Integration access tokens"

    def __str__(self):
        return f"Integration token for {self.user}"

    def expires_at(self):
        from django.conf import settings
        return self.created + timedelta(days=settings.AUTH_INTEGRATION_TOKEN_MAX_AGE_DAYS)

    def valid_until(self):
        """Límit de validesa: la caducitat per antiguitat o, si és substituïda, la fi del temps de gràcia."""
        from django.conf import settings
        limit = self.expires_at()
        if self.superseded_at is not None:
            limit = min(limit, self.superseded_at + timedelta(minutes=settings.AUTH_INTEGRATION_TOKEN_GRACE_MINUTES))
        return limit

    def is_valid(self, now=None):
        return (now or timezone.now()) < self.valid_until()


class AuthSessionToken(models.Model):
    """Token d'accés d'una sessió: se'n crea un a cada login d'una persona.

    Caduca per inactivitat (AUTH_TOKEN_IDLE_HOURS) o per antiguitat
    (AUTH_TOKEN_MAX_AGE_DAYS). Els usuaris d'integració no en fan servir:
    conserven el token permanent de DRF.
    """

    key = models.CharField(max_length=40, unique=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="auth_session_tokens")
    created = models.DateTimeField(auto_now_add=True)
    last_used = models.DateTimeField(default=timezone.now)
    # Parella dispositiu-adreça amb què s'ha obert la sessió (control d'accés, LoginAccess).
    # Buida en les sessions d'abans del control o si està desactivat.
    login_access = models.ForeignKey(
        "LoginAccess", on_delete=models.CASCADE, null=True, blank=True, related_name="sessions"
    )

    class Meta:
        verbose_name = "Auth session token"
        verbose_name_plural = "Auth session tokens"

    def __str__(self):
        return f"Session token for {self.user}"

    @staticmethod
    def generate_key():
        return secrets.token_hex(20)

    @classmethod
    def create_for(cls, user, login_access=None):
        return cls.objects.create(user=user, key=cls.generate_key(), login_access=login_access)

    @staticmethod
    def expiration_limits(now=None):
        """Retorna (límit d'inactivitat, límit d'antiguitat): abans d'aquestes dates, caducat."""
        from django.conf import settings
        now = now or timezone.now()
        return (
            now - timedelta(hours=settings.AUTH_TOKEN_IDLE_HOURS),
            now - timedelta(days=settings.AUTH_TOKEN_MAX_AGE_DAYS),
        )

    def expires_at(self):
        """Moment en què caduca el token si no s'usa més: el més proper entre la inactivitat i l'antiguitat.

        La inactivitat s'allarga amb cada ús (`last_used`); l'antiguitat, no."""
        from django.conf import settings
        return min(
            self.last_used + timedelta(hours=settings.AUTH_TOKEN_IDLE_HOURS),
            self.created + timedelta(days=settings.AUTH_TOKEN_MAX_AGE_DAYS),
        )

    def is_expired(self, now=None):
        return (now or timezone.now()) > self.expires_at()

    @classmethod
    def expired(cls, user=None):
        """Tokens caducats (d'un usuari o de tots)."""
        idle_limit, age_limit = cls.expiration_limits()
        queryset = cls.objects.filter(models.Q(last_used__lt=idle_limit) | models.Q(created__lt=age_limit))
        if user is not None:
            queryset = queryset.filter(user=user)
        return queryset

    @classmethod
    def purge_expired(cls, user=None):
        """Esborra els tokens caducats (d'un usuari o de tots)."""
        return cls.expired(user).delete()


class LoginAccess(models.Model):
    """Control d'accés per dispositiu i adreça IP (vegeu coredata/utils/login_access_service.py).

    Tres tipus de fila:
    - `device`: persones. Una fila per parella dispositiu + adreça. Un dispositiu desconegut queda
      pendent d'aprovació; un dispositiu de confiança que entra des d'una adreça nova crea una
      parella nova ja de confiança.
    - `address`: usuaris d'integració (servidors). Una fila per adreça; una adreça nova queda pendent.
    - `network`: rangs permesos d'un usuari restringit (p. ex. el compte tècnic). Si un usuari en té,
      només pot entrar des d'aquests rangs, sense aprovació possible. Només es creen a mà a la base de
      dades o amb l'ordre `login_access`: l'API no les crea, ni les modifica, ni les aprova.
    """

    KIND_DEVICE = "device"
    KIND_ADDRESS = "address"
    KIND_NETWORK = "network"
    KIND_CHOICES = [
        (KIND_DEVICE, "Device"),
        (KIND_ADDRESS, "Address"),
        (KIND_NETWORK, "Network"),
    ]

    STATUS_TRUSTED = "trusted"
    STATUS_PENDING = "pending"
    STATUS_BLOCKED = "blocked"
    STATUS_CHOICES = [
        (STATUS_TRUSTED, "Trusted"),
        (STATUS_PENDING, "Pending"),
        (STATUS_BLOCKED, "Blocked"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="login_accesses")
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    # Resum SHA-256 del secret del dispositiu (mai el secret): només a les files `device`
    device_hash = models.CharField(max_length=64, blank=True, default="", db_index=True)
    # Adreça vista (device, address) o rang en notació CIDR (network)
    ip = models.CharField(max_length=64)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES)
    user_agent = models.CharField(max_length=512, blank=True, default="")
    first_seen = models.DateTimeField(default=timezone.now)
    last_seen = models.DateTimeField(default=timezone.now)
    decided_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="login_access_decisions"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    # Ja s'ha avisat els superusuaris d'aquesta fila pendent (un sol avís)
    notified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Login access"
        verbose_name_plural = "Login accesses"
        constraints = [
            models.UniqueConstraint(fields=["user", "kind", "device_hash", "ip"], name="unique_login_access"),
        ]
        indexes = [
            models.Index(fields=["user", "kind", "status"]),
            models.Index(fields=["status", "last_seen"]),
        ]

    def __str__(self):
        return f"{self.kind} {self.status} for {self.user}"


class LoginEvent(models.Model):
    """Registre de logins, intents, logouts i finals de sessió (vegeu coredata/utils/login_event_service.py).

    Només s'hi afegeixen files: no es modifiquen. Es conserven LOGIN_EVENT_RETENTION_DAYS dies.
    Mai s'hi desa cap contrasenya ni cap secret de dispositiu sencer (només el resum)."""

    EVENT_LOGIN = "login"
    EVENT_REQUEST = "request"
    EVENT_LOGOUT = "logout"
    EVENT_SESSION_END = "session_end"
    EVENT_CHOICES = [
        (EVENT_LOGIN, "Login"),
        (EVENT_REQUEST, "Request"),
        (EVENT_LOGOUT, "Logout"),
        (EVENT_SESSION_END, "Session end"),
    ]

    OUTCOME_SUCCESS = "success"
    OUTCOME_BAD_CREDENTIALS = "bad_credentials"
    OUTCOME_LOCKED_OUT = "locked_out"
    OUTCOME_THROTTLED = "throttled"
    OUTCOME_WRONG_GROUP = "wrong_group"
    OUTCOME_PENDING = "pending"
    OUTCOME_BLOCKED = "blocked"
    OUTCOME_NETWORK_DENIED = "network_denied"
    OUTCOME_EXPIRED = "expired"
    OUTCOME_REVOKED = "revoked"
    OUTCOME_CHOICES = [
        (OUTCOME_SUCCESS, "Success"),
        (OUTCOME_BAD_CREDENTIALS, "Bad credentials"),
        (OUTCOME_LOCKED_OUT, "Locked out"),
        (OUTCOME_THROTTLED, "Throttled"),
        (OUTCOME_WRONG_GROUP, "Wrong group"),
        (OUTCOME_PENDING, "Pending approval"),
        (OUTCOME_BLOCKED, "Blocked"),
        (OUTCOME_NETWORK_DENIED, "Network denied"),
        (OUTCOME_EXPIRED, "Expired"),
        (OUTCOME_REVOKED, "Revoked"),
    ]

    CHANNEL_WEB = "web"
    CHANNEL_INTEGRATION = "integration"
    CHANNEL_ADMIN = "admin"
    CHANNEL_CHOICES = [
        (CHANNEL_WEB, "Web"),
        (CHANNEL_INTEGRATION, "Integration"),
        (CHANNEL_ADMIN, "Django admin"),
    ]

    created_at = models.DateTimeField(default=timezone.now)
    # Nom d'usuari tal com s'ha escrit (també si l'usuari no existeix)
    username = models.CharField(max_length=150, blank=True, default="")
    user = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="login_events"
    )
    event = models.CharField(max_length=12, choices=EVENT_CHOICES)
    outcome = models.CharField(max_length=20, choices=OUTCOME_CHOICES)
    channel = models.CharField(max_length=12, choices=CHANNEL_CHOICES, default=CHANNEL_WEB)
    ip = models.CharField(max_length=64, blank=True, default="")
    user_agent = models.CharField(max_length=512, blank=True, default="")
    device_hash = models.CharField(max_length=64, blank=True, default="")
    # Parella o rang amb què s'ha relacionat; la fila es manté si la parella s'esborra
    login_access = models.ForeignKey(
        "LoginAccess", on_delete=models.SET_NULL, null=True, blank=True, related_name="events"
    )

    class Meta:
        verbose_name = "Login event"
        verbose_name_plural = "Login events"
        indexes = [
            models.Index(fields=["created_at"]),
            models.Index(fields=["user", "created_at"]),
            models.Index(fields=["ip", "created_at"]),
            models.Index(fields=["outcome", "created_at"]),
        ]

    def __str__(self):
        return f"{self.event} {self.outcome} {self.username}"


class TaskOwner(models.Model):
    """Usuari que ha llançat una tasca de Celery (vegeu coredata/utils/task_owner_service.py)."""

    task_id = models.CharField(max_length=255, unique=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        verbose_name = "Task owner"
        verbose_name_plural = "Task owners"
        # Taula interna: no es consulta ni es dona permís des de cap pantalla
        default_permissions = ()

    def __str__(self):
        return f"{self.task_id} ({self.user_id})"
