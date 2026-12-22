from django.core.management.base import BaseCommand, CommandError

from watchdog.status_config import check_status_config


class Command(BaseCommand):
    help = "Comprova la configuració d'estats de pagaments i compromisos (només lectura)."

    def handle(self, *args, **options):
        issues = check_status_config()
        if not issues:
            self.stdout.write(self.style.SUCCESS("OK: configuració d'estats de pagaments i compromisos correcta."))
            return

        for issue in issues:
            self.stdout.write(f"  - {issue}")
        raise CommandError(
            f"Configuració d'estats de pagaments i compromisos incorrecta: {len(issues)} problema(es)."
        )
