from django.db.models import Q

from contract.models import Contract
from coredata.utils.muted_receivers import muted_receivers
from watchdog.aca_config import is_aca_org


def get_active_contracts_queryset():
    return Contract.objects.filter(is_active=True)


def get_pending_use_aca_queryset():
    return get_active_contracts_queryset().filter(
        Q(use_aca__isnull=True) | Q(use_aca='')
    )


def get_use_aca_stats():
    active_contracts = get_active_contracts_queryset()
    pending_contracts = get_pending_use_aca_queryset()

    return {
        'aca_enabled': is_aca_org(),
        'active_contracts': active_contracts.count(),
        'pending_use_aca': pending_contracts.count(),
        'filled_use_aca': active_contracts.exclude(
            Q(use_aca__isnull=True) | Q(use_aca='')
        ).count(),
    }


def run_fill_contract_use_aca(update_all_contracts=False, dry_run=False):
    from contract.management.commands.fill_contract_use_aca import fill_contract_use_aca

    with muted_receivers('terminate_contract_update_bail', 'contract_pre_save'):
        return fill_contract_use_aca(
            update_all_contracts=update_all_contracts,
            dry_run=dry_run,
        )
