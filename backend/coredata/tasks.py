from celery import shared_task
from django.core.files.storage import default_storage
import os
import shutil

@shared_task
def clean_tmp_dir():
    tmp_dir = 'tmp'
    if not default_storage.exists(tmp_dir):
        return

    def _delete_recursive(prefix: str) -> None:
        directories, files = default_storage.listdir(prefix)
        for file_name in files:
            default_storage.delete(f"{prefix}/{file_name}")
        for dir_name in directories:
            _delete_recursive(f"{prefix}/{dir_name}")

    _delete_recursive(tmp_dir)

    try:
        base_path = default_storage.path(tmp_dir) 
    except Exception:
        base_path = None

    if base_path and os.path.isdir(base_path):
        for entry in os.listdir(base_path):
            entry_path = os.path.join(base_path, entry)
            if os.path.isdir(entry_path):
                shutil.rmtree(entry_path, ignore_errors=True)
    

@shared_task
def purge_stale_login_accesses():
    """Esborra les parelles de dispositiu i adreça no usades (vegeu login_access_service.purge_stale)
    i les files del registre de logins més antigues que LOGIN_EVENT_RETENTION_DAYS."""
    from coredata.utils.login_access_service import purge_stale
    from coredata.utils.login_event_service import purge_old
    return {"deleted": purge_stale(), "events_deleted": purge_old()}


@shared_task
def cleanup_task_owners():
    """Esborra els propietaris de tasques antigues (vegeu task_owner_service.purge_task_owners)."""
    from coredata.utils.task_owner_service import purge_task_owners
    return {"deleted": purge_task_owners()}


@shared_task(bind=True, max_retries=3, default_retry_delay=300)
def send_login_access_pending_email(self, login_access_id):
    """Correu als superusuaris d'un accés pendent d'aprovació (dispositiu o adreça nova).

    Si l'enviament falla, es torna a provar fins a 3 vegades (cada 5 minuts)."""
    from django.conf import settings
    from django.utils import translation
    from django.utils.html import escape
    from django.utils.translation import gettext as _
    from coredata.models import LoginAccess
    from coredata.utils.login_access_service import pending_message, superusers
    from notification.utils.staff_email import send_staff_email

    row = LoginAccess.objects.select_related("user").filter(pk=login_access_id).first()
    if row is None or row.status != LoginAccess.STATUS_PENDING:
        return {"sent": 0}
    recipients = [user.email for user in superusers() if user.email]
    if not recipients:
        return {"sent": 0}
    with translation.override(settings.LANGUAGE_CODE):
        subject = _("Access pending approval")
        html = "<p>{message}</p><p>{user_agent}</p><p>{action}</p>".format(
            message=escape(pending_message(row)),
            user_agent=escape(row.user_agent or "-"),
            action=escape(_("Review it in Settings > Users > Access by device and IP to approve or block it.")),
        )
    try:
        send_staff_email(recipients, subject, html)
    except Exception as e:
        print(f"Error sending login access email for {login_access_id}: {e}")
        if self.request.retries < self.max_retries:
            raise self.retry(exc=e)
        return {"sent": 0}
    return {"sent": len(recipients)}
