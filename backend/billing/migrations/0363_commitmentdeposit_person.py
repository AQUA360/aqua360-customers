import django.db.models.deletion
from django.db import migrations, models


def backfill_person(apps, schema_editor):
    """Persona dels compromisos existents: el titular del contracte o, sense contracte, la persona
    amb el token del client (només si és única)."""
    CommitmentDeposit = apps.get_model('billing', 'CommitmentDeposit')
    Person = apps.get_model('coredata', 'Person')
    for deposit in CommitmentDeposit.objects.filter(person__isnull=True).select_related('contract'):
        person_id = deposit.contract.holder_id if deposit.contract_id else None
        if not person_id and deposit.customer_token_final:
            ids = list(Person.objects.filter(token=deposit.customer_token_final).values_list('id', flat=True)[:2])
            person_id = ids[0] if len(ids) == 1 else None
        if person_id:
            CommitmentDeposit.objects.filter(pk=deposit.pk).update(person_id=person_id)


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0362_invoice_serie_number_format'),
        ('coredata', '0096_personpiggybank_person_piggy_bank_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='commitmentdeposit',
            name='person',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='commitment_deposits', to='coredata.person'),
        ),
        migrations.RunPython(backfill_person, migrations.RunPython.noop),
    ]
