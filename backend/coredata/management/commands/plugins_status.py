import importlib
import weakref
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import get_resolver


def _mounted_prefix(app):
    for pattern in get_resolver().url_patterns:
        module = getattr(pattern, "urlconf_name", None)
        if getattr(module, "__name__", "") == f"{app}.urls":
            return "/" + str(pattern.pattern)
    for pattern in get_resolver().url_patterns:  # API_URL_PREFIX: les rutes pengen d'un include
        for inner in getattr(pattern, "url_patterns", []) or []:
            module = getattr(inner, "urlconf_name", None)
            if getattr(module, "__name__", "") == f"{app}.urls":
                return f"/{pattern.pattern}{inner.pattern}"
    return None


def _signal_receivers(app):
    from pricing.utils.accounting_signals import accounting_lines_ready

    found = []
    for entry in accounting_lines_ready.receivers:
        ref = entry[1]
        receiver = ref() if isinstance(ref, weakref.ReferenceType) else ref
        if receiver is not None and getattr(receiver, "__module__", "").startswith(f"{app}."):
            found.append(f"accounting_lines_ready ({receiver.__name__})")
    return found


class Command(BaseCommand):
    help = (
        "Mostra els plugins de client (PLUGINS) i si estan actius en aquest entorn: carregats, rutes, "
        "senyals, migracions i l'estat propi del plugin (<app>.status.plugin_status)."
    )

    def handle(self, *args, **options):
        configured = list(settings.PLUGIN_APPS)
        root = Path(settings.BASE_DIR).parent / "plugins"
        present = sorted(p.name for p in root.iterdir() if (p / p.name / "__init__.py").is_file()) if root.is_dir() else []
        for name in present:
            if name not in configured:
                self.stdout.write(f"- {name}: al directori plugins/ però NO és a PLUGINS (inactiu)")
        if not configured:
            self.stdout.write("PLUGINS buit: cap plugin carregat.")
            return

        executor = MigrationExecutor(connection)
        pending = {m.app_label for m, _ in executor.migration_plan(executor.loader.graph.leaf_nodes())}
        failures = 0
        for app in configured:
            problems = []
            loaded = apps.is_installed(app)
            if not loaded:
                problems.append("no és a INSTALLED_APPS")
            prefix = _mounted_prefix(app)
            label = apps.get_app_config(app).label if loaded else app
            if label in pending:
                problems.append("té migracions pendents")
            try:
                status = importlib.import_module(f"{app}.status").plugin_status()
            except ModuleNotFoundError:
                status = None
            except Exception as exc:
                status = {"active": False, "detail": f"error consultant l'estat: {type(exc).__name__}: {exc}"}
            if status and not status["active"]:
                problems.append(status["detail"])
            self.stdout.write(f"- {app}: {'ACTIU' if not problems else 'PROBLEMA'}")
            self.stdout.write(f"    carregat: {'sí' if loaded else 'no'} · rutes: {prefix or 'cap'} · "
                              f"migracions: {'pendents' if label in pending else 'al dia'}")
            receivers = _signal_receivers(app)
            self.stdout.write(f"    senyals: {', '.join(receivers) or 'cap'}")
            if status:
                self.stdout.write(f"    estat del plugin: {'actiu' if status['active'] else 'inactiu'} — {status['detail']}")
            else:
                self.stdout.write("    estat del plugin: (no n'informa)")
            for problem in problems:
                self.stdout.write(f"    ! {problem}")
            failures += bool(problems)
        if failures:
            raise CommandError(f"{failures} plugin(s) amb problemes")
