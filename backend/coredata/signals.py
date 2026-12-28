from django.db.models.signals import post_save, pre_save
from django.contrib.auth.models import User
from django.dispatch import receiver

from coredata.models import ConfigProject, Street, Address
from coredata.utils.iban_validator_utils import get_spanish_bank_code_candidates
from .models import PersonBank, Bank
import time

import uuid
from contract.middleware import get_current_user
from coredata.models import Person, PersonLog

# Informes que només tenen sentit per als projectes de l'ACA.
ACA_REPORT_FUNCTION_NAMES = ('aca_summary_report', 'factdeta_report')

@receiver(pre_save, sender=Street)
def street_pre_save(sender, instance, **kwargs):
    if instance.pk:
        try:
            instance._old_street_data = Street.objects.get(pk=instance.pk)
        except Street.DoesNotExist:
            instance._old_street_data = None
    else:
        instance._old_street_data = None

@receiver(post_save, sender=Street)
def street_post_save(sender, instance, created, **kwargs):
    if not created and hasattr(instance, '_old_street_data') and instance._old_street_data:
        old = instance._old_street_data
        if old.name != instance.name or old.name_2 != instance.name_2 or old.type != instance.type:
            # Update all related addresses
            addresses = Address.objects.filter(street=instance)
            for address in addresses:
                address.save()

@receiver(post_save, sender=PersonBank)
def assign_bank(sender, instance, **kwargs):
    if hasattr(instance, '_skip_signal'):
        return  
    elif instance.id:
        try:
            if instance.iban:
                country_code = instance.iban[0:2]
                if country_code.upper() == 'ES':
                    bank_code = instance.iban[4:8]
                    bank = Bank.objects.filter(token__in=get_spanish_bank_code_candidates(bank_code)).first()
                    if bank:
                        instance.bank = bank
                        instance._skip_signal = True
                        instance.save()
            
        except Exception as exception:
            return

@receiver(pre_save, sender=Person)
def person_pre_save(sender, instance, **kwargs):
    if instance.pk:  # This is an update
        try:
            old_instance = Person.objects.get(pk=instance.pk)
            # Sense usuari (procés automàtic) el canvi queda sense usuari, no a nom del primer de la BD
            current_user = get_current_user()

            operation_token = str(uuid.uuid4())

            # Excloem updated_at: canvia a cada save i no aporta informació útil
            fields = [f.name for f in Person._meta.fields if f.name != 'updated_at']

            for field in fields:
                old_value = getattr(old_instance, field)
                new_value = getattr(instance, field)

                if old_value != new_value:
                    old_value_str = str(old_value) if old_value is not None else None
                    new_value_str = str(new_value) if new_value is not None else None

                    PersonLog.objects.create(
                        person=instance,
                        field_name=field,
                        old_value=old_value_str,
                        new_value=new_value_str,
                        operation_token=operation_token,
                        user=current_user
                    )
        except Person.DoesNotExist:
            pass


@receiver(post_save, sender=ConfigProject)
def invalidate_use_exploitation_token_for_payment_cache(sender, instance, **kwargs):
    if instance.token != 'use_exploitation_token_for_payment':
        return
    try:
        from billing.utils.invoice_service import clear_use_exploitation_token_for_payment_cache
        clear_use_exploitation_token_for_payment_cache()
    except Exception:
        pass
 


@receiver(post_save, sender=ConfigProject)
def sync_aca_reports_with_public_org_type(sender, instance, **kwargs):
    """Els informes de l'ACA només es mostren als projectes de l'ACA
    (`public_org_type == 'aca'`). També s'executa amb `loaddata`, que carrega
    `public_org_type` després de les migracions en una instal·lació nova."""
    if instance.token != 'public_org_type':
        return
    from statistics.models import AvailableReport
    is_aca_org = str(instance.value or '').strip().lower() == 'aca'
    AvailableReport.objects.filter(
        function_name__in=ACA_REPORT_FUNCTION_NAMES
    ).update(is_active=is_aca_org)


@receiver(pre_save, sender=User)
def user_password_change_pre_save(sender, instance, **kwargs):
    """Marca si la contrasenya ha canviat, per revocar els tokens després de desar."""
    instance._password_changed = bool(instance.pk) and User.objects.filter(
        pk=instance.pk
    ).exclude(password=instance.password).exists()


@receiver(post_save, sender=User)
def user_password_change_revoke_tokens(sender, instance, created, **kwargs):
    """En canviar la contrasenya, es tanquen totes les sessions i el token de l'usuari.

    Si l'usuari canvia la seva pròpia contrasenya, `_keep_token_key` conserva la sessió
    des d'on ho fa (les altres es tanquen igualment)."""
    if getattr(instance, "_password_changed", False):
        instance._password_changed = False
        keep_key = getattr(instance, "_keep_token_key", None)
        instance._keep_token_key = None
        from coredata.authentication import revoke_user_tokens
        revoke_user_tokens(instance, except_key=keep_key)


# Registre de logins de l'admin de Django (els de l'API es registren a la vista de login)
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed  # noqa: E402
from coredata.utils import login_event_service  # noqa: E402

user_logged_in.connect(login_event_service.on_admin_login, dispatch_uid="login_event_admin_login")
user_login_failed.connect(login_event_service.on_admin_login_failed, dispatch_uid="login_event_admin_failed")
user_logged_out.connect(login_event_service.on_admin_logout, dispatch_uid="login_event_admin_logout")
