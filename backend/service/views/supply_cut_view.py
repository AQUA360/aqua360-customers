from rest_framework.decorators import action
from rest_framework import viewsets, status
from rest_framework.permissions import IsAuthenticated, DjangoModelPermissions
from django.db import transaction
from django.db.models import Case, IntegerField, Prefetch, Q, Value, When
from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import SearchFilter
from service.filters.supply_cut_filter import SupplyCutFilter, SupplyCutOrderingFilter
from rest_framework.response import Response
from rest_framework.pagination import PageNumberPagination

from auth.permissions import PermissionManager
from contract.models import Contract
from logger.models import LogSupplyCutStatus
from service.models import SupplyCut, SupplyCutCause, SupplyCutStatus, SupplyPoint
from service.serializers.supply_cut_serializer import SupplyCutSerializer, SupplyCutMinimalSerializer
from service.utils import supply_cut_service
from service.utils import supply_reopen_service
from service.utils import supply_cut_bulk_planner as bulk_planner
from service.permissions import SupplyCutModelPermission, CanBulkPlanSupplyCuts, CanAddSupplyCut

# Paraula que l'operador ha d'escriure per confirmar la creació d'un tall
# temporal que afecta persones vulnerables. Els talls permanents no tenen
# cap paraula de confirmació: es bloquegen sempre.
VULNERABLE_CONFIRMATION_WORD = 'CONFIRMAR'


class SupplyCutViewSet(viewsets.ModelViewSet):
    """
    API endpoint that allows SupplyCut to be viewed or edited.
    """
    queryset = SupplyCut.objects.all().prefetch_related(
        Prefetch(
            'supply_points__supply_cuts',
            queryset=SupplyCut.objects.select_related('status', 'cause').order_by('-id'),
            to_attr='_prefetched_supply_cuts',
        )
    ).order_by('status', 'date_start', '-id')
    serializer_class = SupplyCutSerializer
    permission_classes = [IsAuthenticated, SupplyCutModelPermission]
    filterset_class = SupplyCutFilter
    search_fields = [
        'token',
        'supply_points__token',
        'supply_points__address__street__name',
        'supply_points__contracts__token',
        'supply_points__contracts__holder__name',
        'supply_points__contracts__holder__surname',
        'supply_points__default_contracts__token',
        'supply_points__default_contracts__holder__name',
        'supply_points__default_contracts__holder__surname',
    ]
    filter_backends = [DjangoFilterBackend, SupplyCutOrderingFilter, SearchFilter]
    # This view is the only one that uses the dict form: the frontend list
    # sorts by the `status_name` column, which maps to the model field
    # `status__name`.
    ordering_fields = {
        'id': 'id',
        'token': 'token',
        'source': 'source',
        'date_start': 'date_start',
        'date_end': 'date_end',
        'exec_start': 'exec_start',
        'exec_end': 'exec_end',
        'status_name': 'status__name',
    }

    @action(detail=False, methods=['get'], url_path='list')
    def simple_list(self, request):
        qs = self.get_queryset().select_related('status', 'cause').prefetch_related(
            Prefetch(
                'supply_points',
                queryset=SupplyPoint.objects.select_related('address__street__type'),
                to_attr='_prefetched_supply_points',
            )
        )
        # filter_queryset already applies the `ordering` param. Only fall
        # back to the default when no explicit ordering is requested,
        # otherwise it would silently override the column the user asked
        # to sort by (e.g. the ID column).
        queryset = self.filter_queryset(qs)
        if 'ordering' not in request.query_params:
            queryset = self._order_open_first(queryset)
        paginator = PageNumberPagination()
        paginator.page_size = 50
        result_page = paginator.paginate_queryset(queryset, request)
        serializer = SupplyCutMinimalSerializer(result_page, many=True)
        return paginator.get_paginated_response(serializer.data)

    @staticmethod
    def _order_open_first(queryset):
        """Ordre per defecte: talls oberts (planificats, actius, en conflicte)
        primer i, dins de cada grup, l'identificador més nou primer."""
        closed_tokens = supply_cut_service.closed_status_tokens()
        return queryset.annotate(
            closed_order=Case(
                When(Q(is_active=False) | Q(status__token__in=closed_tokens), then=Value(1)),
                default=Value(0),
                output_field=IntegerField(),
            )
        ).order_by('closed_order', '-id')

    @staticmethod
    def _enforce_vulnerability_rules(data):
        """Protegeix les persones vulnerables a la creació manual d'un tall.

        Regles (holder, tenant o owner amb vulnerability_level > 0):
        - Motiu permanent (is_temporary=False): bloqueig estricte, 400 i cap
          via d'evitació.
        - Motiu temporal (is_temporary=True): cal que el payload porti
          vulnerable_confirmation igual a VULNERABLE_CONFIRMATION_WORD.

        S'aplica només al POST manual (create). L'acció bulk-plan i les
        actualitzacions (PUT) no passen per aquí i no es toquen.
        Retorna un Response 400 si cal bloquejar, o None si pot continuar.
        """
        cause_id = data.get('cause_id')
        if not cause_id:
            return None
        try:
            cause = SupplyCutCause.objects.filter(id=cause_id).first()
        except (TypeError, ValueError):
            cause = None
        if cause is None:
            return None

        contract_ids = data.get('contract_ids') or []
        supply_point_ids = data.get('supply_points') or []
        if not contract_ids and not supply_point_ids:
            return None

        vulnerable = bool(bulk_planner.detect_vulnerable(supply_point_ids))
        if not vulnerable and contract_ids:
            vulnerable = Contract.objects.filter(id__in=contract_ids, is_active=True).filter(
                Q(holder__vulnerability_level__gt=0)
                | Q(tenant__vulnerability_level__gt=0)
                | Q(owner__vulnerability_level__gt=0)
            ).exists()
        if not vulnerable:
            return None

        if not cause.is_temporary:
            return Response(
                {
                    'error': "Creació bloquejada: el tall és permanent i afecta persones vulnerables.",
                    'code': 'vulnerability_blocked',
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        confirmation = str(data.get('vulnerable_confirmation') or '').strip()
        if confirmation.upper() != VULNERABLE_CONFIRMATION_WORD:
            return Response(
                {
                    'error': "El tall temporal afecta persones vulnerables. Escriviu 'CONFIRMAR' per continuar.",
                    'code': 'vulnerability_confirm_required',
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        return None

    def create(self, request, *args, **kwargs):
        """Validate manual vulnerability rules, create the cut, and return its full representation."""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        blocked = self._enforce_vulnerability_rules({
            'cause_id': serializer.validated_data.get('cause_id'),
            'supply_points': serializer.validated_data.get('supply_points'),
            'contract_ids': serializer.validated_data.get('contract_ids'),
            'vulnerable_confirmation': request.data.get('vulnerable_confirmation'),
        })
        if blocked is not None:
            return blocked
        self.perform_create(serializer)
        instance = serializer.instance
        read_serializer = SupplyCutSerializer(instance, context=self.get_serializer_context())
        headers = self.get_success_headers(read_serializer.data)
        return Response(read_serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    def _get_object_for_update(self):
        """`get_object` (permisos i 404) i la fila bloquejada fins al final de la
        transacció, perquè la sincronització amb Giswater no la llegeixi a mitges
        (canvi desat però camps encara no protegits)."""
        supply_cut = self.get_object()
        return SupplyCut.objects.select_for_update().get(pk=supply_cut.pk)

    @transaction.atomic
    def update(self, request, *args, **kwargs):
        """Validate cause changes, update the cut, and return its full representation."""
        partial = kwargs.pop('partial', False)
        instance = self._get_object_for_update()
        blocked = self._enforce_cause_flip_rules(instance, request.data)
        if blocked is not None:
            return blocked
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)
        instance = serializer.instance
        read_serializer = SupplyCutSerializer(instance, context=self.get_serializer_context())
        return Response(read_serializer.data)

    def _enforce_cause_flip_rules(self, instance, data):
        """Return a blocking response for unsafe cause changes, or None when allowed."""
        cause_id = data.get('cause_id')
        if not cause_id:
            return None
        try:
            new_cause = SupplyCutCause.objects.filter(id=cause_id).first()
        except (TypeError, ValueError):
            new_cause = None
        if new_cause is None or instance.cause_id == new_cause.id:
            return None
        point_ids = list(instance.supply_points.values_list('id', flat=True))
        if not point_ids:
            return None
        if not bulk_planner.detect_vulnerable(point_ids):
            return None
        if new_cause.is_temporary:
            confirmation = str(data.get('vulnerable_confirmation') or '').strip()
            if confirmation.upper() != VULNERABLE_CONFIRMATION_WORD:
                return Response(
                    {
                        'error': "El canvi de motiu a temporal afecta persones vulnerables. Escriviu 'CONFIRMAR' per continuar.",
                        'code': 'vulnerability_confirm_required',
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            return None
        return Response(
            {
                'error': "Canvi de motiu bloquejat: el tall passa a permanent i afecta persones vulnerables.",
                'code': 'vulnerability_blocked',
            },
            status=status.HTTP_400_BAD_REQUEST,
        )
    
    @action(detail=True, methods=['post'], url_path='resolve-review')
    @transaction.atomic
    def resolve_review(self, request, pk=None):
        """Resol una quarantena (requires_review): assigna l'estat real
        (0..3, mai Conflicte) i esborra la marca, propagant-ho als PP amb la
        mateixa màquina d'estats (un tall que queda Actiu i és indefinit es
        talla; un que tanca restaura). `cause_raw`/`state_raw` es conserven
        com a traça de la revisió."""
        supply_cut = self._get_object_for_update()
        if not supply_cut.requires_review:
            return Response(
                {'status': 'error', 'message': 'El tall no requereix revisió.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        status_token = request.data.get('status')
        if status_token not in ('0', '1', '2', '3'):
            return Response(
                {'status': 'error', 'message': 'Estat de destí no vàlid.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        target_status = SupplyCutStatus.objects.get(token=status_token)
        previous_status = supply_cut.status
        observation = request.data.get('observation')
        date_fields = ('date_start', 'date_end', 'exec_start', 'exec_end')
        before = {field: getattr(supply_cut, field) for field in ('cause_id', *date_fields)}

        if 'cause' in request.data:
            try:
                supply_cut.cause = SupplyCutCause.objects.get(id=request.data['cause'])
            except SupplyCutCause.DoesNotExist:
                return Response(
                    {'status': 'error', 'message': 'Causa no vàlida.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        supply_cut.status = target_status
        supply_cut.requires_review = False
        for field in date_fields:
            if field in request.data:
                setattr(supply_cut, field, request.data[field])
        supply_cut.save()
        supply_cut.refresh_from_db()
        # L'estat és la decisió de la revisió: sempre queda protegit. El motiu i
        # les dates, només si la revisió els ha canviat.
        changed = [
            field.removesuffix('_id') for field, value in before.items()
            if getattr(supply_cut, field) != value
        ]
        supply_cut_service.lock_fields(supply_cut, 'status', *changed)

        supply_cut_service.sync_supply_points_status(
            supply_cut,
            previous_status=previous_status,
            user=request.user,
            observation=observation,
        )
        LogSupplyCutStatus.objects.create(
            object=supply_cut,
            previous_status=previous_status,
            current_status=target_status,
            user=request.user,
            observation=observation,
        )
        serializer = SupplyCutSerializer(supply_cut, context=self.get_serializer_context())
        return Response(
            {
                'check_response': {'status': 'success', 'message': 'Revisió resolta.'},
                **serializer.data,
            },
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=['post'], url_path='remove-supply-point')
    @transaction.atomic
    def remove_supply_point(self, request, pk=None):
        """Removes one or more supply points from the cut and restores them.

        This is how a cut stops affecting a specific contract without closing
        the whole cut. If the cut ends up with no points, it is closed.
        """
        supply_cut = self._get_object_for_update()

        supply_point_ids = request.data.get('supply_points')
        if not supply_point_ids:
            single = request.data.get('supply_point')
            supply_point_ids = [single] if single else []
        supply_point_ids = [spid for spid in supply_point_ids if spid]

        if not supply_point_ids:
            return Response(
                {'status': 'error', 'message': "Cal indicar 'supply_point' o 'supply_points'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        observation = request.data.get('observation')
        restored = self._remove_points_and_close_if_empty(supply_cut, supply_point_ids, request.user, observation)

        supply_cut.refresh_from_db()
        serializer = SupplyCutSerializer(supply_cut, context=self.get_serializer_context())
        return Response(
            {
                'check_response': {
                    'status': 'success',
                    'message': f"{len(supply_point_ids)} punt(s) tret(s) del tall, {restored} restablert(s).",
                },
                **serializer.data,
            },
            status=status.HTTP_200_OK,
        )

    @staticmethod
    def _remove_points_and_close_if_empty(supply_cut, supply_point_ids, user, observation):
        """Treu els punts del tall i els restableix; si el tall es queda buit, el tanca."""
        removes_points = supply_cut.supply_points.filter(id__in=supply_point_ids).exists()
        restored = supply_cut_service.remove_supply_points_from_cut(
            supply_cut, supply_point_ids, user=user, observation=observation
        )
        if removes_points:
            supply_cut_service.lock_fields(supply_cut, 'supply_points')

        # A cut with no points no longer affects anyone: it is closed so that it
        # does not stay open forever nor get reactivated by the scheduled tasks.
        if not supply_cut.supply_points.exists() and not supply_cut_service.is_supply_cut_closed(supply_cut):
            previous_status = supply_cut.status
            closed_status = SupplyCutStatus.objects.get(token=supply_cut_service.closed_status_token())
            supply_cut.status = closed_status
            supply_cut.save(update_fields=['status', 'updated_at'])
            # El tancament omple les dates de final buides: també queden protegides.
            filled_dates = [f for f in ('date_end', 'exec_end') if not getattr(supply_cut, f)]
            supply_cut_service.close_supply_cut(supply_cut, user=user, observation=observation)
            supply_cut_service.lock_fields(supply_cut, 'status', *filled_dates)
            LogSupplyCutStatus.objects.create(
                object=supply_cut,
                previous_status=previous_status,
                current_status=closed_status,
                user=user,
                observation=observation,
            )
        return restored

    @action(detail=True, methods=['get'], url_path='reopen-options')
    def reopen_options(self, request, pk=None):
        """Dades per a la finestra de reobertura ràpida: punts amb el seu
        contracte, tarifes (marcades les de reobertura), formes de pagament i el
        tipus d'ordre de reposar el subministrament."""
        from contract.models import PaymentType
        from pricing.models import PriceRate

        supply_cut = self.get_object()
        points = []
        for supply_point in supply_cut.supply_points.select_related('address').order_by('token'):
            contract = supply_reopen_service.active_contract(supply_point)
            holder = contract.holder if contract else None
            points.append({
                'id': supply_point.id,
                'token': supply_point.token,
                'address_complete': str(supply_point.address) if supply_point.address else '',
                'contract': {
                    'id': contract.id,
                    'token': contract.token,
                    'holder': f"{holder.name or ''} {holder.surname or ''}".strip() if holder else '',
                    'payment_type': contract.payment.type.name if contract.payment and contract.payment.type else None,
                } if contract else None,
            })

        price_rates = PriceRate.objects.filter(
            is_active=True, billing_range_active__isnull=False,
        ).select_related('product').order_by('-is_supply_reopen_fee', 'name')
        order_type = supply_reopen_service.restore_order_type()
        return Response({
            'supply_points': points,
            'price_rates': [
                {
                    'id': price_rate.id,
                    'name': price_rate.name or price_rate.token,
                    'product': price_rate.product.name if price_rate.product else None,
                    'is_supply_reopen_fee': price_rate.is_supply_reopen_fee,
                }
                for price_rate in price_rates
            ],
            'payment_types': [
                {'id': payment_type.id, 'name': payment_type.name or payment_type.token}
                for payment_type in PaymentType.objects.order_by('position', 'id')
            ],
            'order_type': {'id': order_type.id, 'name': order_type.name} if order_type else None,
            # Seguretat, manteniment o obres: la reconnexió no es cobra per defecte.
            'invoice_by_default': supply_cut.cause.charges_reconnection if supply_cut.cause else True,
            'cause': supply_cut.cause.name if supply_cut.cause else None,
            'can_add_invoice': request.user.has_perm('billing.add_invoice'),
            'can_add_order': request.user.has_perm('order.add_order'),
        })

    @action(detail=True, methods=['post'], url_path='reopen')
    @transaction.atomic
    def reopen(self, request, pk=None):
        """Reobertura ràpida de diversos punts del tall en un sol pas.

        Per a cada punt: factura de reconnexió al contracte actiu (una per
        contracte), ordre de reposar el subministrament i, si es demana, el treu
        del tall. O tot o res: si un punt falla, no es fa res de cap.
        """
        supply_cut = self._get_object_for_update()
        data = request.data

        generate_invoice = bool(data.get('generate_invoice', True))
        create_orders = bool(data.get('create_orders', True))
        restore_now = bool(data.get('restore_now', True))
        if not (generate_invoice or create_orders or restore_now):
            return Response({'status': 'error', 'message': "No s'ha triat cap acció."}, status=status.HTTP_400_BAD_REQUEST)
        if generate_invoice and not request.user.has_perm('billing.add_invoice'):
            return Response({'status': 'error', 'message': "No teniu permís per crear factures."}, status=status.HTTP_403_FORBIDDEN)
        if create_orders and not request.user.has_perm('order.add_order'):
            return Response({'status': 'error', 'message': "No teniu permís per crear ordres."}, status=status.HTTP_403_FORBIDDEN)

        supply_point_ids = [spid for spid in (data.get('supply_points') or []) if spid]
        supply_points = list(supply_cut.supply_points.filter(id__in=supply_point_ids).order_by('token'))
        observation = data.get('observation') or None

        results, error = supply_reopen_service.reopen_supply_points(
            request, supply_cut, supply_points,
            price_rate_ids=data.get('price_rates') or [],
            payment_type_id=data.get('payment_type') or None,
            generate_invoice=generate_invoice,
            create_orders=create_orders,
            observation=observation,
        )
        if error:
            # Tot o res: el que ja s'hagi creat per als punts anteriors es desfà.
            transaction.set_rollback(True)
            return Response({'status': 'error', 'message': error}, status=status.HTTP_400_BAD_REQUEST)

        restored = 0
        if restore_now:
            restored = self._remove_points_and_close_if_empty(
                supply_cut, [sp.id for sp in supply_points], request.user, observation
            )

        invoices = {r['invoice']['id'] for r in results if r['invoice']}
        orders = [r for r in results if r['order']]
        supply_cut.refresh_from_db()
        serializer = SupplyCutSerializer(supply_cut, context=self.get_serializer_context())
        return Response(
            {
                'check_response': {
                    'status': 'success',
                    'message': (
                        f"{len(supply_points)} punt(s) reoberts: {len(invoices)} factura(es), "
                        f"{len(orders)} ordre(s), {restored} punt(s) restablert(s)."
                    ),
                },
                'results': results,
                **serializer.data,
            },
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=['post'], url_path='start-cut')
    @transaction.atomic
    def start_cut(self, request, pk=None):
        """Inicia un tall PLANIFICAT: passa a Actiu, stampa exec_start i, si és
        indefinit, talla els punts. Un accident/previst temporal s'activa sense
        tocar els PP.

        Re-valida la vulnerabilitat en el moment de l'activació (el nivell
        d'una persona pot haver canviat des de la creació): un tall
        permanent sobre persones vulnerables és un bloqueig estricte 400
        sense via d'evitació; un temporal demana `override_vulnerable` (409
        mentres no es confirmi).
        """
        supply_cut = self._get_object_for_update()
        previous_status = supply_cut.status
        observation = request.data.get('observation')
        override_vulnerable = bool(request.data.get('override_vulnerable'))
        # exec_start només s'estampa si és buit: llavors també es protegeix.
        stamped = [] if supply_cut.exec_start else ['exec_start']
        try:
            started = supply_cut_service.start_cut(
                supply_cut, user=request.user, observation=observation,
                override_vulnerable=override_vulnerable,
            )
        except supply_cut_service.SupplyCutActivationError as exc:
            return Response(exc.detail, status=exc.status_code)
        except supply_cut_service.SupplyCutStateError as exc:
            return Response(
                {'status': 'error', 'message': str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        supply_cut_service.lock_fields(started, 'status', *stamped)
        LogSupplyCutStatus.objects.create(
            object=started,
            previous_status=previous_status,
            current_status=started.status,
            user=request.user,
            observation=observation,
        )
        serializer = SupplyCutSerializer(started, context=self.get_serializer_context())
        return Response(
            {
                'check_response': {'status': 'success', 'message': 'Tall iniciat.'},
                **serializer.data,
            },
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=['post'], url_path='finish-cut')
    @transaction.atomic
    def finish_cut(self, request, pk=None):
        """Finalitza un tall ACTIU: passa a Acabat, stampa exec_end i restaura
        els punts. Un tall mai Actiu no pot acabar: es cancel·la."""
        supply_cut = self._get_object_for_update()
        previous_status = supply_cut.status
        observation = request.data.get('observation')
        # El tancament només omple les dates de final buides: aquestes també
        # queden protegides.
        filled_dates = [f for f in ('date_end', 'exec_end') if not getattr(supply_cut, f)]
        try:
            finished = supply_cut_service.finish_cut(
                supply_cut, user=request.user, observation=observation
            )
        except supply_cut_service.SupplyCutStateError as exc:
            return Response(
                {'status': 'error', 'message': str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        supply_cut_service.lock_fields(finished, 'status', *filled_dates)
        LogSupplyCutStatus.objects.create(
            object=finished,
            previous_status=previous_status,
            current_status=finished.status,
            user=request.user,
            observation=observation,
        )
        serializer = SupplyCutSerializer(finished, context=self.get_serializer_context())
        return Response(
            {
                'check_response': {'status': 'success', 'message': 'Tall finalitzat.'},
                **serializer.data,
            },
            status=status.HTTP_200_OK,
        )

    @action(detail=False, methods=['post'], url_path='bulk-plan/preview')
    def bulk_plan_preview(self, request):
        """Resolve a bulk identifier list and report conflicts (read-only)."""
        try:
            preview = bulk_planner.build_preview(
                request.data.get('identifier_type'),
                request.data.get('identifiers'),
                manual_supply_point_ids=request.data.get('supply_points'),
                manual_contract_ids=request.data.get('contract_ids'),
            )
        except bulk_planner.BulkPlanError as exc:
            return Response({'error': exc.message, 'code': exc.code}, status=status.HTTP_400_BAD_REQUEST)
        return Response(preview, status=status.HTTP_200_OK)

    @action(detail=False, methods=['post'], url_path='bulk-plan')
    def bulk_plan(self, request):
        """Create ONE supply cut linking every resolved supply point.

        The server re-resolves the raw identifier list (a client-resolved
        id list is never accepted as-is; picker-selected `supply_points` /
        `contract_ids` are merged in, existence-checked and deduped),
        refuses to proceed over conflicts unless
        `override_conflicts` is set and enforces the same vulnerability
        rules as the manual creation flow: a permanent cause
        (`is_temporary=False`) over points linked to vulnerable persons
        (`Person.vulnerability_level != 0` on any holder/tenant/owner of
        their active contracts) is a hard 400 with no override, while a
        temporary cause returns 409 unless `override_vulnerable` is set.
        The cut is born PLANNED, `source=manual`, and its points are not
        cut until it activates on `date_start`.
        """
        identifier_type = request.data.get('identifier_type')
        identifiers = request.data.get('identifiers')
        cause_id = request.data.get('cause_id')
        date_start = request.data.get('date_start')
        date_end = request.data.get('date_end')
        override_conflicts = bool(request.data.get('override_conflicts'))
        override_vulnerable = bool(request.data.get('override_vulnerable'))

        if not date_start:
            return Response({'error': "El camp 'date_start' és obligatori."}, status=status.HTTP_400_BAD_REQUEST)
        if not cause_id:
            return Response({'error': "El camp 'cause_id' és obligatori."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            cause = SupplyCutCause.objects.filter(id=cause_id).first()
        except (TypeError, ValueError):
            cause = None
        if cause is None:
            return Response({'error': "Motiu de tall desconegut."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            preview = bulk_planner.build_preview(
                identifier_type,
                identifiers,
                manual_supply_point_ids=request.data.get('supply_points'),
                manual_contract_ids=request.data.get('contract_ids'),
            )
        except bulk_planner.BulkPlanError as exc:
            return Response({'error': exc.message, 'code': exc.code}, status=status.HTTP_400_BAD_REQUEST)

        if not preview['resolved']:
            return Response(
                {'error': "Cap identificador s'ha pogut resoldre a un punt de subministrament."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if preview['conflicts'] and not override_conflicts:
            return Response(
                {
                    'error': 'Hi ha punts de subministrament ja inclosos en un tall obert.',
                    'code': 'conflicts',
                    'conflicts': preview['conflicts'],
                },
                status=status.HTTP_409_CONFLICT,
            )

        if preview['vulnerable'] and not cause.is_temporary:
            return Response(
                {
                    'error': "Creació bloquejada: el tall és permanent i afecta persones vulnerables.",
                    'code': 'vulnerability_blocked',
                    'vulnerable': preview['vulnerable'],
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if preview['vulnerable'] and not override_vulnerable:
            return Response(
                {
                    'error': 'Hi ha punts de subministrament associats a persones vulnerables.',
                    'code': 'vulnerable',
                    'vulnerable': preview['vulnerable'],
                },
                status=status.HTTP_409_CONFLICT,
            )

        payload = {
            'token': request.data.get('token') or self._bulk_plan_token(date_start),
            'supply_points': [row['supply_point_id'] for row in preview['resolved']],
            'date_start': date_start,
            'date_end': date_end,
            'cause_id': cause_id,
        }
        serializer = SupplyCutSerializer(data=payload, context={'request': request})
        serializer.is_valid(raise_exception=True)
        cut = serializer.save()

        return Response(
            {
                'cut_id': cut.id,
                'cut_token': cut.token,
                'resolved_count': len(preview['resolved']),
                'conflict_count': len(preview['conflicts']),
                'vulnerable_count': len(preview['vulnerable']),
            },
            status=status.HTTP_201_CREATED,
        )

    @staticmethod
    def _bulk_plan_token(date_start):
        """Same convention the single-cut frontend generates today."""
        import random
        from datetime import datetime
        try:
            day = datetime.fromisoformat(str(date_start)).strftime('%Y%m%d')
        except ValueError:
            day = timezone.now().strftime('%Y%m%d')
        return '{}-{}'.format(random.randint(10000, 99999), day)

    @action(detail=False, methods=['post'], url_path='sync-giswater')
    def sync_giswater(self, request):
        """Llança en segon pla la sincronització dels talls amb GIS Water.

        Només si el projecte ho té activat (`giswater_supply_cut_sync_enabled`).
        Retorna el `task_id` perquè el frontend en pugui seguir l'estat.
        """
        from integrations.outbound.giswater.sync import is_supply_cut_manual_sync_enabled
        from integrations.outbound.giswater.tasks import sync_giswater_suply_cuts_task

        if not is_supply_cut_manual_sync_enabled():
            return Response(
                {'error': 'La sincronització amb GIS Water no està activada.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        task = sync_giswater_suply_cuts_task.delay()
        return Response({'task_id': task.id}, status=status.HTTP_202_ACCEPTED)

    @action(detail=False, methods=['get'], url_path='export-public-xlsx')
    def export_public_xlsx(self, request):
        """Excel dels talls públics: el mateix subconjunt i columnes que `GET /ov/supply-cuts/`.

        Filtre opcional per explotació (`exploitation` o `exploitation_token`). Només lectura:
        el permís és el de lectura del viewset (`view_supplycut`).
        """
        from io import BytesIO

        from django.http import HttpResponse
        from django.utils.translation import gettext
        from openpyxl import Workbook

        from documentmanager.utils.csv_safety import csv_safe_value
        from service.utils.supply_cut_public_service import (
            PUBLIC_COLUMN_LABELS, PUBLIC_FIELDS, build_public_rows, public_supply_cuts_queryset,
            restrict_to_recent_window, InvalidExploitation, parse_exploitation_id, split_for_cells,
        )

        try:
            exploitation_id = parse_exploitation_id(request.query_params.get('exploitation'))
        except InvalidExploitation:
            return Response({'error': 'Invalid exploitation'}, status=status.HTTP_400_BAD_REQUEST)
        exploitation_token = (request.query_params.get('exploitation_token') or '').strip()
        # Mateix subconjunt que l'OV, també limitat a la finestra fixa dels últims dies.
        rows = build_public_rows(restrict_to_recent_window(public_supply_cuts_queryset(
            exploitation_id=exploitation_id,
            exploitation_token=exploitation_token or None,
        )), exploitation_id, exploitation_token or None)

        def cell(field, value):
            if value is None:
                return ''
            if field in ('date_start', 'date_end', 'exec_start'):
                return timezone.localtime(value).strftime('%d/%m/%Y %H:%M')
            if field == 'exploitations':
                return csv_safe_value('; '.join(item['name'] or '' for item in value))
            if field == 'addresses':
                return csv_safe_value('\n'.join(value))
            if field == 'partial_addresses':
                return gettext('Yes') if value else gettext('No')
            if isinstance(value, str):
                return csv_safe_value(value)
            return value

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = str(gettext('Public supply cuts'))[:31]
        sheet.append([str(PUBLIC_COLUMN_LABELS[field]) for field in PUBLIC_FIELDS])
        for row_number, row in enumerate(rows, start=2):
            *fields, contracts = PUBLIC_FIELDS
            chunks = split_for_cells(row[contracts])
            sheet.append([cell(field, row[field]) for field in fields] + chunks)
            # Números de contracte tal com són: com a text, mai com a fórmula. Sense l'apòstrof de
            # `csv_safe_value`, que quedaria desat al valor i pot passar del límit de la cel·la.
            for column in range(len(fields) + 1, len(fields) + len(chunks) + 1):
                if chunks[column - len(fields) - 1]:
                    sheet.cell(row=row_number, column=column).data_type = 's'
        buffer = BytesIO()
        workbook.save(buffer)
        response = HttpResponse(
            buffer.getvalue(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        response['Content-Disposition'] = 'attachment; filename="public_supply_cuts.xlsx"'
        return response

    @action(detail=False, methods=['get'], url_path='export-report-xlsx')
    def export_report_xlsx(self, request):
        """Excel «Relació de talls efectuats»: titular, NIF i adreça dels punts tallats.

        Filtre opcional per explotació (`exploitation`). Només lectura: el permís és el de
        lectura del viewset (`view_supplycut`).
        """
        from io import BytesIO

        from django.http import HttpResponse
        from django.utils.translation import gettext
        from openpyxl import Workbook
        from openpyxl.styles import Font

        from documentmanager.utils.csv_safety import csv_safe_value
        from service.utils.supply_cut_public_service import InvalidExploitation, parse_exploitation_id
        from service.utils.supply_cut_report_service import (
            REPORT_COLUMN_LABELS, build_report_rows, report_values,
        )

        try:
            exploitation_id = parse_exploitation_id(request.query_params.get('exploitation'))
        except InvalidExploitation:
            return Response({'error': 'Invalid exploitation'}, status=status.HTTP_400_BAD_REQUEST)

        title = str(gettext('Supply cuts carried out'))
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = title[:31]
        sheet.append([f"{title} - {timezone.localdate().strftime('%d/%m/%Y')}"])
        sheet.append([str(label) for label in REPORT_COLUMN_LABELS])
        for cell in (sheet['A1'], *sheet[2]):
            cell.font = Font(bold=True)
        for row in build_report_rows(exploitation_id):
            sheet.append([csv_safe_value(value) for value in report_values(row)])
        for column, width in zip('ABCDEFG', (40, 14, 60, 18, 14, 30, 12)):
            sheet.column_dimensions[column].width = width
        buffer = BytesIO()
        workbook.save(buffer)
        response = HttpResponse(
            buffer.getvalue(),
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        response['Content-Disposition'] = 'attachment; filename="supply_cuts_report.xlsx"'
        return response

    @action(detail=False, methods=['get'], url_path='permissions')
    def permissions(self, request):
        pk = request.query_params.get('id')
        if pk:
            from django.contrib.auth.models import Group
            user_permissions = PermissionManager.get_model_permissions(request.user, 'group', 'auth')
            if not user_permissions['can_view'] or not user_permissions['can_change'] or not request.user.is_superuser:
                return Response( None, status=status.HTTP_403_FORBIDDEN )
            group = Group.objects.filter(id=pk).first()
            if not group:
                return Response( None, status=status.HTTP_404_NOT_FOUND )
            group_permissions = PermissionManager.get_model_group_permissions(group, 'supplycut')
            return Response(group_permissions, status=status.HTTP_200_OK)
        permissions = PermissionManager.get_model_permissions(request.user, 'supplycut', 'service')
        return Response(permissions, status=status.HTTP_200_OK)
        
    def get_permissions(self):
        if self.action == 'permissions':
            return [IsAuthenticated()]
        if self.action == 'bulk_plan_preview':
            return [IsAuthenticated(), CanBulkPlanSupplyCuts()]
        if self.action in ('bulk_plan', 'sync_giswater'):
            return [IsAuthenticated(), CanAddSupplyCut()]
        return super().get_permissions()

    def check_permissions(self, request):
        super().check_permissions(request)
        if self.action in ('bulk_plan', 'sync_giswater') and not request.user.has_perm('service.add_supplycut'):
            self.permission_denied(request)
        if self.action == 'bulk_plan_preview' and not (
            request.user.has_perm('service.add_supplycut')
            or request.user.has_perm('service.change_supplycut')
        ):
            self.permission_denied(request)
