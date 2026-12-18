from django.db import migrations

CONFIGS = [
    (
        'DNI_MASKING_ENABLED',
        "Emmascara el DNI en les imatges i PDFs (d'1 o 2 pàgines) que es pugen al programa: "
        "tapa el número de suport del davant i tot el revers. Activat per defecte ('true'); "
        "'false' o buit: desactivat. Cal Tesseract (tesseract-ocr i l'idioma spa) a la imatge",
        'true',
    ),
]


def add_configs(apps, schema_editor):
    ConfigProject = apps.get_model('coredata', 'ConfigProject')
    for token, name, value in CONFIGS:
        if not ConfigProject.objects.filter(token=token).exists():
            ConfigProject.objects.create(token=token, name=name, value=value)


def remove_configs(apps, schema_editor):
    ConfigProject = apps.get_model('coredata', 'ConfigProject')
    ConfigProject.objects.filter(token__in=[token for token, _, _ in CONFIGS]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('coredata', '0168_merge_20261211_1400'),
    ]

    operations = [
        migrations.RunPython(add_configs, remove_configs),
    ]
