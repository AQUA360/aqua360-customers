"""Avisos de la LecturApp: quins ha de rebre una app segons la data i la seva versió."""
import re

from django.db.models import Q
from django.utils import timezone

from lecturapp.models import AppAnnouncement


def parse_version(value):
    """'1.10.2' → (1, 10, 2). None si no és una versió (buida o amb altres caràcters)."""
    value = str(value or '').strip()
    if not re.fullmatch(r'\d+(?:\.\d+)*', value):
        return None
    try:
        return tuple(int(n) for n in value.split('.'))
    except ValueError:
        # Una part massa llarga per convertir-la (límit de dígits de Python)
        return None


def version_below(app_version, limit):
    """Si la versió de l'app és inferior al límit. Si no se sap la versió de
    l'app, es considera inferior (més val avisar de més que de menys)."""
    limit_tuple = parse_version(limit)
    if limit_tuple is None:
        return True
    app_tuple = parse_version(app_version)
    if app_tuple is None:
        return True
    width = max(len(app_tuple), len(limit_tuple))
    pad = lambda t: t + (0,) * (width - len(t))
    return pad(app_tuple) < pad(limit_tuple)


def current_announcements():
    """Avisos actius i dins de les seves dates."""
    now = timezone.now()
    return AppAnnouncement.objects.filter(is_active=True, starts_at__lte=now).filter(
        Q(expires_at__isnull=True) | Q(expires_at__gt=now)
    ).order_by('starts_at', 'id')


def announcements_for_app(app_version):
    """Avisos que ha de veure una app amb aquesta versió."""
    return [
        announcement for announcement in current_announcements()
        if not announcement.below_version or version_below(app_version, announcement.below_version)
    ]


def announcement_app_data(announcement):
    return {
        'id': announcement.id,
        'title': announcement.title,
        'message': announcement.message,
        'kind': announcement.kind,
        'link_url': announcement.link_url or None,
        'starts_at': announcement.starts_at.isoformat(),
    }
