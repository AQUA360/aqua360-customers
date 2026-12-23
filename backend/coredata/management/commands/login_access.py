from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from coredata.authentication import revoke_user_tokens
from coredata.models import AuthSessionToken, LoginAccess, LoginEvent
from coredata.utils import login_access_service, login_event_service


class Command(BaseCommand):
    help = (
        "Control d'accés per dispositiu i adreça IP (coredata.LoginAccess). "
        "list: llista les files; approve/block <id>: aprova o bloqueja un dispositiu o una adreça; "
        "add-network <usuari> <rang>: restringeix l'usuari a aquest rang (CIDR) i en tanca les sessions; "
        "remove-network <id>: treu un rang. Els rangs (network) només es poden gestionar amb aquesta "
        "ordre o a mà a la base de dades: l'API no els pot canviar."
    )

    def add_arguments(self, parser):
        sub = parser.add_subparsers(dest="action", required=True)

        list_parser = sub.add_parser("list", help="Llista les files")
        list_parser.add_argument("--user", help="Nom d'usuari")
        list_parser.add_argument("--status", choices=[c[0] for c in LoginAccess.STATUS_CHOICES])
        list_parser.add_argument("--kind", choices=[c[0] for c in LoginAccess.KIND_CHOICES])

        for name in ("approve", "block"):
            decide_parser = sub.add_parser(name, help=f"{name.capitalize()} un dispositiu o una adreça")
            decide_parser.add_argument("id", type=int)

        add_parser = sub.add_parser("add-network", help="Afegeix un rang permès a un usuari")
        add_parser.add_argument("username")
        add_parser.add_argument("network", help="Rang CIDR o adreça, p. ex. 192.0.2.0/24")

        remove_parser = sub.add_parser("remove-network", help="Treu un rang permès")
        remove_parser.add_argument("id", type=int)

    def handle(self, *args, **options):
        handler = getattr(self, "_" + options["action"].replace("-", "_"))
        handler(options)

    def _row(self, pk):
        row = LoginAccess.objects.select_related("user").filter(pk=pk).first()
        if row is None:
            raise CommandError(f"No login access with id {pk}")
        return row

    def _list(self, options):
        rows = LoginAccess.objects.select_related("user").order_by("user__username", "kind", "-last_seen")
        if options.get("user"):
            rows = rows.filter(user__username=options["user"])
        if options.get("status"):
            rows = rows.filter(status=options["status"])
        if options.get("kind"):
            rows = rows.filter(kind=options["kind"])
        for row in rows:
            device = row.device_hash[:8] if row.device_hash else "-"
            self.stdout.write(
                f"{row.pk}\t{row.user.username}\t{row.kind}\t{row.status}\t{row.ip}\t{device}\t"
                f"{row.last_seen:%Y-%m-%d %H:%M}"
            )

    def _approve(self, options):
        self._decide(options["id"], LoginAccess.STATUS_TRUSTED)

    def _block(self, options):
        self._decide(options["id"], LoginAccess.STATUS_BLOCKED)

    def _decide(self, pk, status):
        row = self._row(pk)
        try:
            login_access_service.decide(row, status)
        except ValueError as e:
            raise CommandError(str(e))
        self.stdout.write(self.style.SUCCESS(f"{row.kind} {pk} of {row.user.username}: {status}"))

    def _add_network(self, options):
        user = User.objects.filter(username=options["username"]).first()
        if user is None:
            raise CommandError(f"User {options['username']} does not exist")
        try:
            network = login_access_service.parse_network(options["network"])
        except ValueError:
            raise CommandError(f"Invalid network: {options['network']}")
        # El rang i el tancament de sessions van junts: si la revocació falla, el rang no es desa
        # i un reintent la torna a fer. (Igualment, una sessió no lligada a cap rang d'un usuari
        # amb rangs es rebutja a cada petició.)
        with transaction.atomic():
            first = not LoginAccess.objects.filter(user=user, kind=LoginAccess.KIND_NETWORK).exists()
            row, created = LoginAccess.objects.get_or_create(
                user=user, kind=LoginAccess.KIND_NETWORK, device_hash="", ip=network,
                defaults={"status": LoginAccess.STATUS_TRUSTED},
            )
            if not created and row.status != LoginAccess.STATUS_TRUSTED:
                LoginAccess.objects.filter(pk=row.pk).update(status=LoginAccess.STATUS_TRUSTED)
            if first:
                # Les sessions obertes abans de la restricció no hi estan lligades: es tanquen
                revoke_user_tokens(user)
        if first:
            self.stdout.write(f"Sessions of {user.username} closed")
        self.stdout.write(self.style.SUCCESS(f"Network {network} allowed for {user.username} (id {row.pk})"))

    def _remove_network(self, options):
        row = self._row(options["id"])
        if row.kind != LoginAccess.KIND_NETWORK:
            raise CommandError(f"Login access {row.pk} is not a network")
        username = row.user.username
        with transaction.atomic():
            # Les sessions obertes des d'aquest rang s'esborren amb ell: queden al registre
            sessions = AuthSessionToken.objects.filter(login_access=row).select_related("user", "login_access")
            login_event_service.record_sessions_closed(sessions, LoginEvent.OUTCOME_REVOKED)
            row.delete()
        remaining = LoginAccess.objects.filter(user__username=username, kind=LoginAccess.KIND_NETWORK).count()
        self.stdout.write(self.style.SUCCESS(f"Network removed; {username} has {remaining} left"))
        if not remaining:
            self.stdout.write(self.style.WARNING(f"{username} is no longer restricted to any network"))
