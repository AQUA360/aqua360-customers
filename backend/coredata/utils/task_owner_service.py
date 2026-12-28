"""
Qui pot llegir el resultat d'una tasca de Celery.

En encuar una tasca des d'una petició se'n desa l'usuari (`TaskOwner`, omplert pel signal
de `customers/celery.py`): les vistes que llancen tasques no han de fer res.

El resultat el pot llegir:
- un superusuari;
- qui ha llançat la tasca;
- qui pot veure el registre que la porta (facturació, lot de lectures, remesa...): són
  processos compartits, que se segueixen des de pantalles que veuen diversos usuaris.

La resta només en pot saber l'estat i el progrés.
"""
import logging
from datetime import timedelta

from django.apps import apps
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

logger = logging.getLogger(__name__)

# Dies que es conserva el propietari. Ha de ser més que el que Celery conserva els resultats
# (`result_expires`, 1 dia): sense propietari, el resultat queda tancat.
TASK_OWNER_RETENTION_DAYS = 30

# (model, camps amb el task_id, permisos): n'hi ha prou amb un dels permisos, que són els que
# demana la vista de cada registre per consultar-lo.
SHARED_TASK_RECORDS = (
    ('billing.Billing', ('task_id',), ('billing.view_billing',)),
    ('billing.BillingQueue', ('task_id',), ('billing.view_billing',)),
    ('billing.ReadingBatch', ('task_id', 'assign_readings_task_id', 'estimating_task_id'), ('billing.view_reading',)),
    ('billing.ReadingDocument', ('task_id',), ('billing.view_reading',)),
    ('billing.PaymentRemittance', ('task_id',), ('billing.view_payment',)),
    ('billing.UnpaidFeeRun', ('task_id',), ('billing.view_invoice',)),
    (
        'communication.CommunicationProcess',
        ('task_id', 'updating_messages_task_id', 'download_letters_task_id', 'download_einvoices_task_id'),
        ('communication.view_communication',),
    ),
    ('claimrequest.ClaimRequestStep', ('task_id',), ('claimrequest.view_claimrequest',)),
    (
        'statistics.ReportQueue', ('task_id',),
        ('order.view_order', 'billing.view_payment', 'billing.view_billing'),
    ),
)


def register_task_owner(task_id, user):
    """Desa qui llança la tasca. Un error aquí no ha d'impedir que la tasca s'encuï."""
    if not task_id or user is None or not getattr(user, 'pk', None):
        return
    from coredata.models import TaskOwner

    try:
        # Savepoint: si falla dins la transacció de la vista, no la deixa inservible.
        with transaction.atomic():
            TaskOwner.objects.bulk_create([TaskOwner(task_id=task_id, user_id=user.pk)], ignore_conflicts=True)
    except Exception:
        logger.exception("No s'ha pogut desar el propietari de la tasca %s", task_id)


def can_read_task_result(user, task_id):
    """Si l'usuari pot llegir el resultat (o el detall de l'error) de la tasca."""
    if not task_id or user is None or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True

    from coredata.models import TaskOwner

    if TaskOwner.objects.filter(task_id=task_id, user_id=user.pk).exists():
        return True

    for model_label, fields, required in SHARED_TASK_RECORDS:
        if not any(user.has_perm(permission) for permission in required):
            continue
        condition = Q()
        for field in fields:
            condition |= Q(**{field: task_id})
        if apps.get_model(model_label).objects.filter(condition).exists():
            return True
    return False


def purge_task_owners(now=None):
    """Esborra els propietaris de més de TASK_OWNER_RETENTION_DAYS dies."""
    limit = (now or timezone.now()) - timedelta(days=TASK_OWNER_RETENTION_DAYS)
    deleted, _detail = apps.get_model('coredata.TaskOwner').objects.filter(created_at__lt=limit).delete()
    return deleted
