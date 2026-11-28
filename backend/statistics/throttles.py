from rest_framework.throttling import UserRateThrottle


class HeavyProcessThrottle(UserRateThrottle):
    """Els processos que recalculen tots els consums no s'han de llançar en ràfega."""

    scope = "statistics_heavy_process"
    rate = "6/hour"
