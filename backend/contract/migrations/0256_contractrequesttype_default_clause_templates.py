from django.db import migrations, models


def mark_existing_as_default(apps, schema_editor):
    # Until now every clause of a type was added automatically: keep that behaviour
    ContractRequestType = apps.get_model('contract', 'ContractRequestType')
    for request_type in ContractRequestType.objects.all():
        request_type.default_clause_templates.set(request_type.clause_templates.all())


class Migration(migrations.Migration):

    dependencies = [
        ('contract', '0255_contractrequesttype_meter_calibers'),
    ]

    operations = [
        migrations.AddField(
            model_name='contractrequesttype',
            name='default_clause_templates',
            field=models.ManyToManyField(blank=True, related_name='default_in_request_types', to='contract.clausetemplate', verbose_name='Default Clause Template'),
        ),
        migrations.RunPython(mark_existing_as_default, migrations.RunPython.noop),
    ]
