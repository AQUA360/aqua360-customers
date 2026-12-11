from django.db import migrations

import secrets

REFERENCE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'


def forwards(apps, schema_editor):
    """
    Fins ara tots els tipus tenien la lògica SAC: es conserva marcant-los. A les incidències
    existents se'ls dona referència de verificació i, si són tancades, data de resolució.
    """
    Incident = apps.get_model('notification', 'Incident')
    IncidentType = apps.get_model('notification', 'IncidentType')
    IncidentType.objects.update(is_customer_service=True)
    used = set()
    for incident in Incident.objects.filter(reference__isnull=True).only('id').iterator():
        while True:
            reference = ''.join(secrets.choice(REFERENCE_ALPHABET) for _ in range(10))
            if reference not in used:
                used.add(reference)
                break
        Incident.objects.filter(id=incident.id).update(reference=reference)
    for incident in Incident.objects.filter(closed_at__isnull=False, resolved_at__isnull=True).only('closed_at').iterator():
        Incident.objects.filter(id=incident.id).update(resolved_at=incident.closed_at)



class Migration(migrations.Migration):

    dependencies = [
        ('notification', '0029_incident_sac_law_changes'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
