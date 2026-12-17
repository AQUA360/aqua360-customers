from django.db import transaction
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from billing.models import InvoiceSerieRule, InvoiceSerieRuleLog
from billing.permissions import CustomersAccountWritePermission, InvoicePermission
from billing.serializers.value_objects_serializer import InvoiceSerieRuleLogSerializer, InvoiceSerieRuleSerializer
from billing.utils.invoice_serie_origin import is_serie_by_origin_disabled
from billing.utils.invoice_serie_rule_audit import (
    CONFIRMATION_REQUIRED_CODE, affects_numbering, confirmation_message, describe_rule,
    diff_snapshots, is_confirmed, log_change, rule_snapshot,
)

DISABLED_MESSAGE = 'Les regles de sèrie estan desactivades en aquesta instal·lació.'


def _confirmation_required(summary):
    return Response(
        {'code': CONFIRMATION_REQUIRED_CODE, 'detail': confirmation_message(summary)},
        status=status.HTTP_409_CONFLICT,
    )


class InvoiceSerieRuleViewSet(viewsets.ModelViewSet):
    """Regles que trien la sèrie de numeració. Amb numeració pròpia de la instal·lació
    (`invoice_serie_by_origin_disabled`) només es poden consultar.

    Qualsevol canvi que pugui afectar la numeració de les factures noves (crear, canviar
    criteris o sèrie, activar o desactivar, esborrar, reordenar) només es fa amb
    `?confirm=1`; sense això respon 409 amb l'avís. Tots els canvis queden registrats a
    `InvoiceSerieRuleLog`."""
    queryset = InvoiceSerieRule.objects.select_related(
        'serie', 'origin', 'invoice_type', 'product'
    ).order_by('position', 'id')
    serializer_class = InvoiceSerieRuleSerializer
    permission_classes = [IsAuthenticated, InvoicePermission, CustomersAccountWritePermission]

    def _ensure_enabled(self):
        if is_serie_by_origin_disabled():
            raise serializers.ValidationError({'detail': DISABLED_MESSAGE})

    def _reload(self, pk):
        return InvoiceSerieRule.objects.select_related('serie', 'origin', 'invoice_type', 'product').get(pk=pk)

    def create(self, request, *args, **kwargs):
        self._ensure_enabled()
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        is_active = serializer.validated_data.get('is_active', True)
        if is_active and not is_confirmed(request):
            preview = InvoiceSerieRule(**serializer.validated_data)
            return _confirmation_required(f"Es crearà la regla: {describe_rule(rule_snapshot(preview))}.")
        with transaction.atomic():
            instance = serializer.save()
            instance = self._reload(instance.pk)
            snapshot = rule_snapshot(instance)
            log_change(request.user, 'rule_created', f"Regla creada: {describe_rule(snapshot)}",
                       changes=diff_snapshots({}, snapshot), rule=instance, serie=instance.serie,
                       affects=affects_numbering(None, snapshot))
        return Response(self.get_serializer(instance).data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        self._ensure_enabled()
        partial = kwargs.pop('partial', False)
        instance = self.get_object()
        before = rule_snapshot(instance)
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            # Es desa dins la transacció i es desfà si falta la confirmació: així l'avís
            # descriu exactament el que quedaria desat.
            instance = serializer.save()
            instance = self._reload(instance.pk)
            after = rule_snapshot(instance)
            affects = affects_numbering(before, after)
            if affects and not is_confirmed(request):
                transaction.set_rollback(True)
                return _confirmation_required(
                    f"La regla «{describe_rule(before)}» passarà a «{describe_rule(after)}».")
            changes = diff_snapshots(before, after)
            if changes:
                log_change(request.user, 'rule_updated', f"Regla modificada: {describe_rule(after)}",
                           changes=changes, rule=instance, serie=instance.serie, affects=affects)
        return Response(self.get_serializer(instance).data)

    def destroy(self, request, *args, **kwargs):
        self._ensure_enabled()
        instance = self.get_object()
        snapshot = rule_snapshot(instance)
        affects = affects_numbering(snapshot, None)
        if affects and not is_confirmed(request):
            return _confirmation_required(f"S'esborrarà la regla: {describe_rule(snapshot)}.")
        with transaction.atomic():
            serie = instance.serie
            instance.delete()
            log_change(request.user, 'rule_deleted', f"Regla esborrada: {describe_rule(snapshot)}",
                       changes=diff_snapshots(snapshot, {}), serie=serie, affects=affects)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=False, methods=['post'], url_path='update-positions')
    def update_positions(self, request):
        self._ensure_enabled()
        ids = request.data
        if not isinstance(ids, list):
            return Response({'detail': 'Cal una llista d\'ids.'}, status=status.HTTP_400_BAD_REQUEST)
        current = list(InvoiceSerieRule.objects.order_by('position', 'id').values_list('id', flat=True))
        requested = [rule_id for rule_id in ids if rule_id in set(current)]
        new_order = requested + [rule_id for rule_id in current if rule_id not in set(requested)]
        if new_order == current:
            return Response({'status': 'positions updated'}, status=status.HTTP_200_OK)
        if not is_confirmed(request):
            return _confirmation_required("Es canviarà l'ordre en què s'avaluen les regles: guanya la primera que coincideix.")
        with transaction.atomic():
            # Es desa l'ordre sencer (també les regles que no s'han enviat), el mateix que es registra.
            for position, rule_id in enumerate(new_order, start=1):
                InvoiceSerieRule.objects.filter(id=rule_id).update(position=position)
            rules = {rule.id: rule for rule in self.get_queryset().filter(id__in=new_order)}
            order_text = ' | '.join(describe_rule(rule_snapshot(rules[rule_id])) for rule_id in new_order if rule_id in rules)
            log_change(request.user, 'rules_reordered', f"Regles reordenades: {order_text}",
                       changes=[{'field': 'order', 'label': 'Ordre', 'old': str(current), 'new': str(new_order)}],
                       affects=True)
        return Response({'status': 'positions updated'}, status=status.HTTP_200_OK)


class InvoiceSerieRuleLogViewSet(viewsets.ReadOnlyModelViewSet):
    """Historial de canvis de regles i sèries (només lectura)."""
    queryset = InvoiceSerieRuleLog.objects.select_related('user', 'rule', 'serie').order_by('-created_at', '-id')
    serializer_class = InvoiceSerieRuleLogSerializer
    permission_classes = [IsAuthenticated, InvoicePermission]
