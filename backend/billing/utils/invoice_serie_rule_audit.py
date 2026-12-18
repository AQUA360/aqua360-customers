"""Avís i historial dels canvis a les regles de sèrie.

Un canvi que pot fer que les factures noves rebin una altra sèrie demana confirmació
explícita (el servidor ho exigeix, no només el front) i queda registrat a
`InvoiceSerieRuleLog`. Els canvis que no toquen la numeració (p. ex. el nom de la regla)
no demanen confirmació, però es registren igualment.
"""
from django.utils import timezone

from billing.models import InvoiceSerieRuleLog

# Camps que decideixen la sèrie d'una factura; es comparen pels identificadors, no per l'etiqueta
# (dos orígens poden dir-se igual). La posició també compta: la primera regla que coincideix guanya.
# Només el nom no la canvia.
BEHAVIOR_FIELDS = ('serie_id', 'origin_id', 'invoice_type_id', 'business_kind', 'product_id', 'is_active', 'position')
ID_KEYS = {'serie': 'serie_id', 'origin': 'origin_id', 'invoice_type': 'invoice_type_id', 'product': 'product_id'}
FIELD_LABELS = {
    'name': 'Nom', 'serie': 'Sèrie', 'origin': 'Origen', 'invoice_type': 'Tipus de factura',
    'business_kind': 'Tipus de negoci', 'product': 'Producte', 'is_active': 'Activa', 'position': 'Posició',
}
CONFIRMATION_REQUIRED_CODE = 'confirmation_required'


def _display(value):
    if value is None:
        return '—'
    if isinstance(value, bool):
        return 'Sí' if value else 'No'
    return str(value)


def rule_snapshot(rule):
    """Valors llegibles d'una regla (per mostrar-los i per comparar-los)."""
    kinds = dict(rule.BUSINESS_KIND_CHOICES)
    return {
        'name': rule.name or '',
        'serie_id': rule.serie_id, 'origin_id': rule.origin_id,
        'invoice_type_id': rule.invoice_type_id, 'product_id': rule.product_id,
        'serie': rule.serie.token if rule.serie_id else None,
        'origin': rule.origin.name if rule.origin_id else None,
        'invoice_type': rule.invoice_type.name if rule.invoice_type_id else None,
        'business_kind': kinds.get(rule.business_kind, rule.business_kind) if rule.business_kind else None,
        'product': rule.product.name if rule.product_id else None,
        'is_active': bool(rule.is_active),
        'position': rule.position,
    }


def describe_rule(snapshot):
    criteria = [
        f"{FIELD_LABELS[field]}: {snapshot[field]}"
        for field in ('origin', 'invoice_type', 'business_kind', 'product') if snapshot.get(field)
    ]
    text = f"{' + '.join(criteria) or 'sense criteris'} → sèrie {snapshot.get('serie') or '—'}"
    return text if snapshot.get('is_active') else f"{text} (inactiva)"


def _display_with_id(snapshot, field):
    text = _display(snapshot.get(field))
    key = ID_KEYS.get(field)
    return f"{text} (#{snapshot.get(key)})" if key and snapshot.get(key) is not None else text


def diff_snapshots(before, after):
    changes = []
    for field in FIELD_LABELS:
        key = ID_KEYS.get(field)
        if before.get(field) == after.get(field) and (not key or before.get(key) == after.get(key)):
            continue
        same_label = before.get(field) == after.get(field)
        show = _display_with_id if same_label else (lambda snapshot, name: _display(snapshot.get(name)))
        changes.append({'field': field, 'label': FIELD_LABELS[field],
                        'old': show(before, field), 'new': show(after, field)})
    return changes


def affects_numbering(before, after):
    """Si el canvi pot fer que una factura nova rebi una altra sèrie. Una regla inactiva
    abans i després no hi influeix."""
    if before is not None and after is not None and not before['is_active'] and not after['is_active']:
        return False
    if before is None:
        return bool(after and after['is_active'])
    if after is None:
        return bool(before['is_active'])
    return any(before.get(field) != after.get(field) for field in BEHAVIOR_FIELDS)


def confirmation_message(summary):
    when = timezone.localtime().strftime('%d/%m/%Y %H:%M')
    return (
        f"{summary}\n\n"
        f"Aquest canvi afecta la numeració: a partir d'ara ({when}) les factures noves que es confirmin "
        f"es numeraran amb les regles noves. Les factures ja confirmades no canvien i els comptadors "
        f"de cada sèrie no es reinicien. Es registrarà a l'historial. Vols continuar?"
    )


def is_confirmed(request):
    return str(request.query_params.get('confirm', '')).strip().lower() in ('1', 'true', 'yes')


def log_change(user, action, description, changes=None, rule=None, serie=None, affects=False):
    return InvoiceSerieRuleLog.objects.create(
        user=user if getattr(user, 'is_authenticated', False) else None,
        action=action, rule=rule, serie=serie, description=description,
        changes=changes or [], affects_numbering=affects,
    )
