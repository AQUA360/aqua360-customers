import datetime

from django.db.models import Count, Q
from django.utils import timezone

from billing.models import Reading, ReadingBatch
from billing.utils.reading_batch_progress_service import reading_batch_meter_counts

from .base import DashboardCard, config_value, register

ITEMS_LIMIT = 5
# El mapa mostra els lots pendents, pendents de processar, processant o pendents de facturació dels últims 3 mesos
MAP_BATCHES_MAX_AGE_DAYS = 90


@register
class ReadingBatchesInProgressCard(DashboardCard):
    """Lots de lectures no facturats ni cancel·lats, amb l'estat de les seves lectures i el mapa dels pendents."""
    key = 'reading_batches_in_progress'
    permission = 'view_reading'
    default_size = 'lg'

    def get_data(self, user, config):
        """Return active reading batches with reading counts, alerts and progress."""
        tokens = [
            config_value('reading_batch_pending_token', '1'),
            config_value('reading_batch_pending_processing_token', '4'),
            config_value('reading_batch_processing_token', '5'),
            config_value('reading_batch_billing_pending_token', '2'),
        ]
        qs = ReadingBatch.objects.filter(is_active=True, is_excluded=False, status__token__in=tokens)
        batches = list(qs.select_related('status').order_by('-created_at')[:ITEMS_LIMIT])

        stats = {
            row['batch_id']: row
            for row in Reading.objects.filter(batch_id__in=[b.id for b in batches])
            .values('batch_id')
            .annotate(
                total=Count('id', filter=Q(is_control=False)),
                read=Count('id', filter=Q(is_control=False, reading_value__isnull=False)),
                alerts=Count('id', filter=Q(alert__isnull=False)),
            )
        }

        items = []
        for batch in batches:
            row = stats.get(batch.id, {})
            # Comptadors per llegir (rutes o comptadors fixats) i llegits; si el
            # lot no en té, les files de lectura del lot (llegides i buides)
            counts = reading_batch_meter_counts(batch)
            total, read = counts if counts is not None else (row.get('total', 0), row.get('read', 0))
            items.append({
                'id': batch.id,
                'name': batch.name or batch.token,
                'created_at': batch.created_at,
                'status': {
                    'token': batch.status.token,
                    'name': batch.status.name,
                    'color': batch.status.color,
                } if batch.status else None,
                'last_task_status': batch.last_task_status,
                'readings_total': total,
                'readings_read': read,
                'readings_alerts': row.get('alerts', 0),
                'progress': round(100 * read / total) if total else 0,
            })

        map_tokens = [
            config_value('reading_batch_pending_token', '1'),
            config_value('reading_batch_pending_processing_token', '4'),
            config_value('reading_batch_processing_token', '5'),
            config_value('reading_batch_billing_pending_token', '2'),
        ]
        since = timezone.now() - datetime.timedelta(days=MAP_BATCHES_MAX_AGE_DAYS)
        map_batches = ReadingBatch.objects.filter(
            is_active=True, is_excluded=False, status__token__in=map_tokens, created_at__gte=since,
        ).order_by('-created_at')
        return {
            'count': qs.count(),
            'items': items,
            'map_batches': [{'id': batch.id, 'name': batch.name or batch.token} for batch in map_batches],
        }
