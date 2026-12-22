import csv
import datetime
import io

from django.conf import settings
from django.forms.utils import ValidationError
from rest_framework import viewsets, status, views
from rest_framework.permissions import IsAuthenticated, DjangoModelPermissions
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import OrderingFilter, SearchFilter
from django.db.models import Count, Max, Sum, F, Q
from rest_framework.decorators import action
from django.utils.translation import gettext as _
from django.utils.translation import override
from rest_framework.response import Response
from rest_framework import serializers
from rest_framework.views import APIView

from auth.permissions import PermissionManager
from ..filter.claim_request_filter import ClaimRequestFilter
from ..models import ClaimRequest, ClaimRequestPayment, ClaimRequestStep, Contract
from ..serializers.claim_request_serializer import ClaimRequestSerializer
from ..serializers.claim_request_list_serializer import ClaimRequestListSerializer
from ..serializers.claim_request_save_serializer import ClaimRequestSaveSerializer
from ..serializers.claim_request_payment_serializer import ContractWithClaimPaymentsSerializer
from claimrequest.tasks import generate_claim_expenses
from claimrequest.permissions import CanChangeClaimRequest, ClaimRequestModelPermission

CONTRACT_FILE_DELIMITERS = ';,\t'
XLSX_SIGNATURE = b'PK\x03\x04'
# Cel·la amb una fórmula de la qual el fitxer no porta el valor calculat
UNCACHED_FORMULA = object()


def _normalize_header(value):
  return str(value or '').strip().lower()


def _cell_to_text(value):
  """ Valor de cel·la/camp com a text sense espais; None si és buit. """
  if value is None:
    return None
  if isinstance(value, float) and value.is_integer():
    value = int(value)
  value = str(value).strip()
  return value or None


def _find_header(row, header_names):
  """ Índex de la columna de capçalera: primer coincidència exacta i després sense majúscules ni espais. """
  for normalize in (str, _normalize_header):
    cells = [normalize(cell) for cell in row]
    for name in header_names:
      if normalize(name) in cells:
        return cells.index(normalize(name))
  return None


def _extract_column(rows, header_names):
  """ Cerca la capçalera a les files i retorna els valors d'aquella columna. None si no hi és. """
  column = None
  tokens = []
  for row in rows:
    if column is None:
      column = _find_header(row, header_names)
      continue
    if column < len(row):
      if row[column] is UNCACHED_FORMULA:
        raise serializers.ValidationError(
          _("El fitxer té fórmules sense el valor calculat. Desa la columna de contractes com a valors.")
        )
      token = _cell_to_text(row[column])
      if token:
        tokens.append(token)
  return tokens if column is not None else None


def _xlsx_rows(values, formulas):
  """ Files amb els valors, marcant les fórmules que no tenen el valor desat al fitxer. """
  for value_row, formula_row in zip(values, formulas):
    yield [
      UNCACHED_FORMULA if value is None and str(formula).startswith('=') else value
      for value, formula in zip(value_row, formula_row)
    ]


def _decode_csv(raw):
  try:
    return raw.decode('utf-8-sig')
  except UnicodeDecodeError:
    return raw.decode('cp1252', errors='replace')


def _csv_delimiters(text):
  """ Delimitadors a provar: primer l'detectat, després la resta (per defecte ';'). """
  try:
    detected = csv.Sniffer().sniff(text[:4096], delimiters=CONTRACT_FILE_DELIMITERS).delimiter
  except csv.Error:
    detected = ';'
  return [detected] + [d for d in CONTRACT_FILE_DELIMITERS if d != detected]


def _read_contract_tokens(file):
  """
  Llegeix la columna «Contracte» d'un fitxer xlsx o CSV (separat per ;, , o tabulador).
  Llança ValidationError si el fitxer no es pot llegir o falta la capçalera.
  """
  # Les capçaleres s'escriuen amb settings.LANGUAGE_CODE (vegeu la vista d'exportació a Excel),
  # però l'ajuda de la pantalla les mostra en l'idioma de l'usuari: s'accepten totes.
  header_names = []
  # «Contracte», «Contrato» i «Contract» fixos per no dependre dels .mo compilats
  for language in (settings.LANGUAGE_CODE, *settings.SUPPORTED_LANGUAGE_CODES):
    with override(language):
      header_names.append(_("Contracte"))
  contract_header = header_names[0]
  header_names += ['Contracte', 'Contrato', 'Contract']
  raw = file.read()
  name = (getattr(file, 'name', '') or '').lower()
  tokens = None

  if name.endswith('.xlsx') or raw.startswith(XLSX_SIGNATURE):
    try:
      from openpyxl import load_workbook
      workbook = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
      formulas = load_workbook(io.BytesIO(raw), read_only=True)
      try:
        rows = _xlsx_rows(
          workbook.active.iter_rows(values_only=True), formulas.active.iter_rows(values_only=True)
        )
        tokens = _extract_column(rows, header_names)
      finally:
        workbook.close()
        formulas.close()
    except serializers.ValidationError:
      raise
    except Exception:
      raise serializers.ValidationError(_("No s'ha pogut llegir el fitxer de contractes. Comprova que sigui un fitxer CSV o XLSX vàlid."))
  else:
    text = _decode_csv(raw)
    try:
      for delimiter in _csv_delimiters(text):
        tokens = _extract_column(csv.reader(io.StringIO(text), delimiter=delimiter), header_names)
        if tokens is not None:
          break
    except csv.Error:
      raise serializers.ValidationError(_("No s'ha pogut llegir el fitxer de contractes. Comprova que sigui un fitxer CSV o XLSX vàlid."))

  if tokens is None:
    raise serializers.ValidationError(
      _("El fitxer no té la columna «%(column)s».") % {'column': contract_header}
    )
  return tokens


class ClaimRequestViewSet(viewsets.ModelViewSet):
  queryset = ClaimRequest.objects.all().order_by('-created_at','due_date', 'status')
  serializer_class = ClaimRequestSerializer
  permission_classes = [IsAuthenticated, ClaimRequestModelPermission]
  filter_backends = [DjangoFilterBackend, OrderingFilter]
  filterset_class = ClaimRequestFilter
  
  # Especifiquem els camps que es poden ordenar
  ordering_fields = [
      'id', 'created_at', 'updated_at', 'token', 'due_date',
      'status__name', 'current_step__name'
  ]
  
  # Especifiquem els camps on es pot cercar
  search_fields = [
      'token', 'description',
      'status__name', 'current_step__name', 'current_step__token',
      'payments__token'
  ]
  
  def get_queryset(self):
    queryset = super().get_queryset()
    
    if self.action in ['list', 'retrieve']:
        # Anotem el total de pagaments i contractes, i la suma dels amounts
        annotations = {
            'total_payments': Count('payments', distinct=True),
            'total_contracts': Count('payments__contract', distinct=True),
            'amount': Sum('payments__payment__amount', filter=Q(payments__is_excluded=False)),
        }
        if self.action == 'retrieve':
            # Factures amb el mateix criteri que l'import: només dels pagaments no exclosos
            annotations['total_invoices'] = Count(
                'payments__payment__invoice', distinct=True, filter=Q(payments__is_excluded=False)
            )
        queryset = queryset.annotate(**annotations).select_related(
            'status',
            'current_step'
        ).prefetch_related(
            'payments',
            'payments__payment',
            'payments__contract'
        )

    # Relax visibility: show all claim requests (filtering is handled via permissions)
    return queryset
  
  def get_serializer_class(self):
    
    if self.request.method in ['GET']:
        if self.action == 'list':  
            return ClaimRequestListSerializer
        elif self.action == 'retrieve':
            return ClaimRequestSerializer
    return ClaimRequestSaveSerializer
  
  def get_serializer_context(self):
    context = super().get_serializer_context()
    context['request'] = self.request
    return context


  @action(detail=False, methods=['post'], url_path='get-contracts-claim-request')
  def get_contracts_claim_request(self, request):
    claim_request_id = request.data.get('claim_request_id')
    if not claim_request_id:
        raise ValidationError("Claim request id is required")

    file = request.data.get('file', None)
    contracts = []
    if file:
        contract_tokens = _read_contract_tokens(file)
        contracts = Contract.objects.filter(
            token__in=contract_tokens,
            claim_requests__claim_request__id=claim_request_id
        ).distinct()
    else:
        minPendingPayments = request.data.get("min_pending_payments", None)
        maxPendingPayments = request.data.get("max_pending_payments", None)
        minPreviousVulnRequest = request.data.get("min_previous_vuln_request", None)
        maxPreviousVulnRequest = request.data.get("max_previous_vuln_request", None)
        minPendingImport = request.data.get("min_pending_import", None)
        maxPendingImport = request.data.get("max_pending_import", None)
        useTypes = request.data.get("use_types", None)
        contractStatuses = request.data.get("contract_statuses", None)

        claim_request_payment_q = Q(claim_requests__claim_request__id=claim_request_id)
        contracts = Contract.objects.filter(claim_request_payment_q).annotate(
            pending_payments_count=Count(
                'claim_requests',
                filter=claim_request_payment_q,
            ),
            pending_payments_amount=Sum(
                'claim_requests__payment__amount',
                filter=claim_request_payment_q,
            ),
            last_vulnerability_request_date=Max(
                'vulnerability_requests__request_at',
                filter=claim_request_payment_q,
            ),
        ).distinct()

        if minPendingPayments is not None and minPendingPayments != "":
            contracts = contracts.filter(pending_payments_count__gte=int(minPendingPayments))
        if maxPendingPayments is not None and maxPendingPayments != "" and maxPendingPayments > 0:
            contracts = contracts.filter(pending_payments_count__lte=int(maxPendingPayments))
        if minPreviousVulnRequest is not None and minPreviousVulnRequest != "":
            contracts = contracts.filter(last_vulnerability_request_date__gte=datetime.datetime.now() - datetime.timedelta(days=int(minPreviousVulnRequest)))
        if maxPreviousVulnRequest is not None and maxPreviousVulnRequest != "":
            contracts = contracts.filter(last_vulnerability_request_date__lte=datetime.datetime.now() - datetime.timedelta(days=int(maxPreviousVulnRequest)))
        if minPendingImport is not None and minPendingImport != "":
            contracts = contracts.filter(pending_payments_amount__gte=float(minPendingImport))
        if maxPendingImport is not None and maxPendingImport != "" and maxPendingImport > 0:
            contracts = contracts.filter(pending_payments_amount__lte=float(maxPendingImport))
        if useTypes is not None and len(useTypes) > 0:
            contracts = contracts.filter(use_type__id__in=useTypes)
        if contractStatuses is not None and len(contractStatuses) > 0:
            contracts = contracts.filter(status__id__in=contractStatuses)

    # contracts = ContractWithClaimPaymentsSerializer(contracts, many=True).data
    contract_ids = contracts.values_list('id', flat=True)
    return Response({"contract_ids": contract_ids}, status=status.HTTP_200_OK)

  @action(detail=False, methods=['post'], url_path='generate-expenses')
  def generate_expenses(self, request):
      
    """ 
        claim_request_id: props.request.id,
        claim_request_step_id: props.step.id,
        contract_ids: [...selectedContracts.value],
        price_rate_ids: availablePriceRates.value.map(priceRate => priceRate.id),
    """
    claim_request_id = request.data.get('claim_request_id')
    claim_request_step_id = request.data.get('claim_request_step_id')
    contract_ids = request.data.get('contract_ids')
    price_rate_ids = request.data.get('price_rate_ids')
    if not claim_request_step_id or not contract_ids or len(contract_ids) == 0 or not price_rate_ids or len(price_rate_ids) == 0:
        raise Exception("Invalid request data")
    
    try:
        claim_request_step = ClaimRequestStep.objects.get(id=claim_request_step_id)
    except ClaimRequest.DoesNotExist:
        raise Exception("Claim request step not found")
    
    task = generate_claim_expenses.delay(claim_request_id, claim_request_step_id, contract_ids, price_rate_ids)
    claim_request_step.task_id = task.id
    claim_request_step.save()
    
    return Response({"task_id": task.id}, status=status.HTTP_200_OK)
    
  def destroy(self, request, *args, **kwargs):
    # Una reclamació no s'esborra: s'esborrarien els agrupats i els números de referència
    # de les cartes ja enviades. Es cancel·la (acció «cancel»), i queda visible com a cancel·lada.
    return Response(
        {"error": _("Una reclamació no es pot esborrar: cancel·la-la.")},
        status=status.HTTP_405_METHOD_NOT_ALLOWED,
    )

  @action(detail=True, methods=['post'], url_path='cancel')
  def cancel(self, request, pk=None):
    from claimrequest.utils.claim_request_cancel_service import ClaimRequestCancelError, cancel_claim_request
    if not request.user.has_perm('claimrequest.change_claimrequest'):
        return Response(status=status.HTTP_403_FORBIDDEN)
    claim_request = self.get_object()
    try:
        result = cancel_claim_request(claim_request, request.user)
    except ClaimRequestCancelError as error:
        messages = {
            'already_cancelled': _("La reclamació ja està cancel·lada"),
            'finalized': _("Una reclamació finalitzada no es pot cancel·lar"),
        }
        message = messages.get(error.code, _("No s'ha pogut cancel·lar la reclamació"))
        return Response({"error": message}, status=status.HTTP_400_BAD_REQUEST)
    return Response(result, status=status.HTTP_200_OK)

  def get_permissions(self):
      if self.action == 'permissions':
          return [IsAuthenticated()]
      return super().get_permissions()
  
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
        group_permissions = PermissionManager.get_model_group_permissions(group, 'claimrequest')
        return Response(group_permissions, status=status.HTTP_200_OK)
    permissions = PermissionManager.get_model_permissions(request.user, 'claimrequest', 'claimrequest')
    return Response(permissions, status=status.HTTP_200_OK)
    
  def get_permissions(self):
      if self.action == 'permissions':
          return [IsAuthenticated()]
      return super().get_permissions()

# Vista per obtenir els contractes d'una reclamació
# Permet filtrar per is_juridic

class ClaimRequestContractsViewSet(viewsets.ViewSet):
    permission_classes = [IsAuthenticated, ClaimRequestModelPermission]
    queryset = ClaimRequest.objects.all().order_by('-created_at')
    lookup_field = 'id'
    
    def retrieve(self, request, id=None):
        try:
            claim_request = ClaimRequest.objects.get(id=id)
            
            # Obtenim el paràmetre is_juridic del query string
            is_juridic = request.query_params.get('is_juridic')
            step_id = request.query_params.get('step', None)
            contract_id = request.query_params.get('contract', None)

            # Obtenim els contractes únics dels pagaments de la reclamació
            contracts_query = Contract.objects.filter(
                claim_requests__claim_request=claim_request
            ).distinct()
            
            # Si hi ha filtre per is_juridic, l'apliquem
            if is_juridic is not None:
                is_juridic_bool = is_juridic.lower() == 'true'
                contracts_query = contracts_query.filter(holder__is_juridic=is_juridic_bool)

            # Filtre opcional per un sol contracte (p. ex. des de la fitxa del contracte)
            if contract_id:
                if not str(contract_id).isdigit():
                    return Response(
                        {"error": "El paràmetre contract ha de ser numèric"},
                        status=status.HTTP_400_BAD_REQUEST
                    )
                contracts_query = contracts_query.filter(id=int(contract_id))

            contracts = list(contracts_query.prefetch_related('additional_categories'))
            
            serializer = ContractWithClaimPaymentsSerializer(
                contracts, 
                many=True, 
                context={'request': request, 'claim_request_id': id, 'step_id': step_id}
            )
            
            # Calculem els comptadors
            count_excluded = sum(1 for contract in contracts if all(
                payment.is_excluded 
                for payment in contract.claim_requests.filter(claim_request_id=id)
            ))
            
            return Response({
                'count': len(contracts),
                'count_excluded': count_excluded,
                'results': serializer.data
            })
            
        except ClaimRequest.DoesNotExist:
            return Response(
                {"error": "La reclamació no existeix"},
                status=status.HTTP_404_NOT_FOUND
            )

class MarkContractsVulnerableSerializer(serializers.Serializer):
    request_id = serializers.IntegerField(required=True)
    contract_ids = serializers.ListField(
        child=serializers.IntegerField(),
        required=True
    )

class MarkContractsVulnerableViewSet(views.APIView):
    permission_classes = [IsAuthenticated, CanChangeClaimRequest]
    queryset = ClaimRequest.objects.all().order_by('-created_at')
    def get(self, request, *args, **kwargs):
        return Response({"message": "Aquesta vista només accepta mètodes POST"}, status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def post(self, request, *args, **kwargs):
        serializer = MarkContractsVulnerableSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        
        request_id = serializer.validated_data['request_id']
        contract_ids = serializer.validated_data['contract_ids']
        
        try:
            claim_request = ClaimRequest.objects.get(id=request_id)
            
            # Obtenim els ClaimRequestPayment que tenen els contractes especificats
            claim_payments = ClaimRequestPayment.objects.filter(
                claim_request=claim_request,
                contract__id__in=contract_ids
            )
            
            # Actualitzem el camp is_vulnerable a True
            updated_count = claim_payments.update(is_vulnerable=True)
            
            return Response({
                "message": f"S'han marcat {updated_count} contractes com a vulnerables",
                "updated_count": updated_count
            })
            
        except ClaimRequest.DoesNotExist:
            return Response(
                {"error": "La reclamació no existeix"},
                status=status.HTTP_404_NOT_FOUND
            )
            