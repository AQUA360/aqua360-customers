

from datetime import timedelta
import datetime
import math
import threading
from time import timezone
import uuid
from decimal import Decimal, ROUND_HALF_UP
from dateutil.relativedelta import relativedelta
from django.core.files.base import ContentFile
from django.http import HttpResponse
import openpyxl
from rest_framework.response import Response
from django.core.files.storage import default_storage
from rest_framework import status
from django.utils.translation import gettext as _

from billing.models import EstimatedBag, EstimatedBagMovement, Reading, ReadingAlert, ReadingBatch
from django.db.models import F, Value, IntegerField, ExpressionWrapper, fields, Q
from django.db import models
from django.db.models.functions import Abs
from contract.models import Contract, ContractStatus
from coredata.models import ConfigProject
from coredata.utils.fire_usage_utils import get_fire_usage_tokens
from service.models import Meter, SupplyPointStatus, SupplyPoint
from service.utils.route_scope import effective_route
from statistics.models import ContractConsumption
from statistics.views.reports_views import add_row, adjust_column_widths
from order.models import Order, OrderPriority, OrderReason, OrderStatus, OrderType
from logger.models import LogReadingChange

# Config Project Alerts

# reading_alert_negative
# reading_alert_zero
# reading_alert_meter_cycle

def classify_reading_processing_error(exc, reading=None):
  """
  Tradueix una excepcio capturada durant el processament/assignacio/estimacio
  de lectures a una forma estructurada que el frontend pot fer servir per
  oferir una correccio directa (camp concret + missatge entenedor), en lloc
  de nomes mostrar el missatge cru de Python.
  """
  if reading is not None and getattr(reading, 'reading_date', 'SET') is None:
    return {
      'code': 'missing_reading_date',
      'message': _('La lectura no té una data de lectura assignada.'),
      'fixable': True,
      'fix_field': 'reading_date',
    }

  if isinstance(exc, ValueError) and 'None as a query value' in str(exc):
    return {
      'code': 'missing_required_field',
      'message': _('Falta un valor obligatori a la lectura per poder-la processar.'),
      'fixable': False,
      'fix_field': None,
    }

  return {
    'code': 'unknown',
    'message': str(exc),
    'fixable': False,
    'fix_field': None,
  }


def get_reading_alerts_config():
  """
  Config d'alertes de lectura necessaria per get_reading_minimal_object,
  aillada de qualsevol tasca concreta perque es pugui recalcular una lectura
  individual (p.ex. en corregir-la des del serializer) sense dependre de tot
  el context de process_reading_batch.
  """
  reading_alert_estimated_token = ConfigProject.objects.get(token='reading_alert_estimated').value
  reading_alert_estimated = ReadingAlert.objects.get(token=reading_alert_estimated_token)

  reading_alert_negative_token = ConfigProject.objects.get(token='reading_alert_negative').value
  reading_alert_negative = ReadingAlert.objects.get(token=reading_alert_negative_token)

  reading_alert_zero_token = ConfigProject.objects.get(token='reading_alert_zero').value
  reading_alert_zero = ReadingAlert.objects.get(token=reading_alert_zero_token)

  reading_alert_meter_cycle_token = ConfigProject.objects.get(token='reading_alert_meter_cycle').value
  reading_alert_meter_cycle = ReadingAlert.objects.get(token=reading_alert_meter_cycle_token)

  reading_alert_unusual_consumption_token = ConfigProject.objects.get(token='reading_alert_unusual_consumption').value
  reading_alert_unusual_consumption = ReadingAlert.objects.get(token=reading_alert_unusual_consumption_token)

  reading_alert_low_consumption_config = ConfigProject.objects.filter(token='reading_alert_low_consumption').first()
  reading_alert_low_consumption = ReadingAlert.objects.filter(token=reading_alert_low_consumption_config.value).first() if reading_alert_low_consumption_config and reading_alert_low_consumption_config.value else None

  min_consumption = ConfigProject.objects.filter(token='minimum_consumption').first()

  return {
    'negative': reading_alert_negative,
    'zero': reading_alert_zero,
    'meter_cycle': reading_alert_meter_cycle,
    'unusual_consumption': reading_alert_unusual_consumption,
    'estimated': reading_alert_estimated,
    'low_consumption': reading_alert_low_consumption,
    'min_consumption': min_consumption,
  }


def get_reading_minimal_object(reading, type, reading_alert_negative, reading_alert_zero, reading_alert_meter_cycle, reading_alert_unusual_consumption, reading_alert_estimated, batch, min_consumption = None, reading_alert_low_consumption = None):
  
  db_previousreading = Reading.objects.filter(supply_point=reading.supply_point, reading_date__lt=reading.reading_date, contract=reading.contract,is_control=False, meter=reading.meter).order_by('-reading_date', '-created_at').first()
  
  if not db_previousreading:
    db_previousreading = Reading.objects.filter(supply_point=reading.supply_point, reading_date__lt=reading.reading_date, is_control=False, meter=reading.meter).order_by('-reading_date').first()
  
  previous_reading = db_previousreading if db_previousreading else (reading.previous_reading if reading.previous_reading else None)
  
  calc_value = 0
  consumption_days = (reading.reading_date - previous_reading.reading_date).days if previous_reading else 0
  warning = False

  alert = None

  if not previous_reading and reading.contract:
    consumption_days = (reading.reading_date - reading.contract.created_at.date()).days


  if reading.is_estimated:
    calc_value = reading.calculated_value
    warning = reading.is_estimated
    alert = reading_alert_estimated

  if previous_reading:
    prev_value = previous_reading.reading_value
    curr_value = reading.reading_value
    has_prev_value = prev_value is not None
    has_curr_value = curr_value is not None

    if has_prev_value and has_curr_value and curr_value > prev_value:
      calc_value = curr_value - prev_value if not previous_reading.is_close else 0
      
    elif has_prev_value and has_curr_value and curr_value < prev_value and reading.meter == previous_reading.meter:
      warning = True
      calc_value = check_overflow_value(reading, previous_reading) if not previous_reading.is_close else 0
      alert = reading_alert_meter_cycle
    else:
      calc_value = curr_value - prev_value if has_prev_value and has_curr_value else 0
  else:
    calc_value = reading.reading_value
      
  if reading.meter and reading.meter.is_general and reading.meter.sub_meters.count() > 0:
    calc_value = recalc_calc_value_gen_meter(reading, calc_value, reading.supply_point)    

  if calc_value == 0 and not reading.is_estimated:
    warning = True
    alert = reading_alert_zero
    
  if calc_value < 0:
    warning = True
    alert = reading_alert_negative
  elif calc_value > 0 and warning == False:
    
    num_months = consumption_days / 30
    
    # Convert to Decimal to match the type returned by get_average_consumption
    monthly_consumption = Decimal(str(min_consumption.value)) if min_consumption and min_consumption.value else Decimal('6')
    num_months_decimal = Decimal(str(num_months))
    
    if calc_value > (monthly_consumption * num_months_decimal):
      warning = check_unusual_consumption(reading, calc_value)
      if warning:
        alert = reading_alert_unusual_consumption
        
    if not warning and reading_alert_low_consumption:
      warning = check_low_consumption(reading, calc_value)
      if warning:
        alert = reading_alert_low_consumption
  
  
  data = {
    'id':reading.id,
    'token': reading.token,
    'contract': reading.contract.token if reading.contract else None,
    'type': type,
    'read1': previous_reading.reading_value if previous_reading else None,
    'read2': reading.reading_value,
    'calculated_value': calc_value,
    'alert': alert.name if alert else None,
    'warning': warning
  }
  
  
  old_calculated_value = reading.calculated_value
  old_previous_reading_id = reading.previous_reading_id
  old_batch_id = reading.batch_id
  old_alert_id = reading.alert_id
  old_consumption_days = reading.consumption_days

  new_calculated_value = calc_value if not reading.is_estimated else reading.calculated_value
  new_previous_reading = previous_reading if previous_reading else None
  new_real_consumption = (reading.real_consumption if reading.is_estimated and reading.real_consumption else calc_value) - (reading.estimated_used if reading.estimated_used and reading.estimated_used > 0 else 0)

  update_fields = []

  if old_consumption_days != consumption_days:
    reading.consumption_days = consumption_days
    update_fields.append('consumption_days')

  if old_previous_reading_id != (new_previous_reading.id if new_previous_reading else None):
    reading.previous_reading = new_previous_reading
    update_fields.append('previous_reading')

  if old_batch_id != (batch.id if batch else None):
    reading.batch = batch
    update_fields.append('batch')

  if old_alert_id != (alert.id if alert else None):
    reading.alert = alert
    update_fields.append('alert')

  value_changed = old_calculated_value != new_calculated_value
  if value_changed:
    reading.calculated_value = new_calculated_value
    reading.real_consumption = new_real_consumption
    update_fields.extend(['calculated_value', 'real_consumption'])
  elif reading.real_consumption != new_real_consumption:
    reading.real_consumption = new_real_consumption
    update_fields.append('real_consumption')

  if update_fields:
    reading.save(update_fields=update_fields)

  # Si la lectura es estimada i el seu valor calculat ha canviat, cal reflectir
  # la diferencia a la bossa d'estimades (no substituir total_consumption, sumar
  # el diff), i actualitzar el moviment associat en lloc de crear-ne un nou.
  if value_changed and reading.is_estimated and reading.supply_point and reading.contract:
    diff = Decimal(str(new_calculated_value or 0)) - Decimal(str(old_calculated_value or 0))
    bag = EstimatedBag.objects.filter(supply_point=reading.supply_point, contract=reading.contract).first()
    if bag:
      bag.total_consumption = Decimal(str(bag.total_consumption or 0)) + diff
      bag.save(update_fields=['total_consumption'])

      movement = EstimatedBagMovement.objects.filter(reading=reading).first()
      if movement:
        movement.amount = new_calculated_value
        movement.save(update_fields=['amount'])

  return data

def get_existing_reading(reading):
  
  calc_value = 0
  warning = False
  alert = None
  calc_value = reading.calculated_value
  previous_reading =reading.previous_reading
  if reading.alert:
    alert = reading.alert
    warning = True
  
  communication_process_status_finalized_token = ConfigProject.objects.get(token='communication_process_status_finalized_token').value
  communication_status_sent_token = ConfigProject.objects.get(token='communication_status_sent_token').value
  
  data = {
    'id':reading.id,
    'token': reading.token,
    'reading_date': reading.reading_date,
    'contract': reading.contract.token if reading.contract else None,
    'type': reading.origin,
    'read1': previous_reading.reading_value if previous_reading else None,
    'read2': reading.reading_value,
    'calculated_value': reading.real_consumption if reading.real_consumption else calc_value,
    'alert': alert.name if alert else None,
    'warning': warning,
    'previous_leak': previous_reading.leak_value if previous_reading else None,
    'leak_value': reading.leak_value if reading.leak_value else None,
    'in_communication_process': reading.communication_processes.exists() and reading.communication_processes.exclude(status__token=communication_process_status_finalized_token).exists() and not reading.communications.filter(status__token=communication_status_sent_token).exists()
  }
  
  return data

def is_meter_change_reading(reading):
  """
  Lectura generada per un canvi de comptador: el tancament del comptador vell
  (is_close) o la primera del comptador nou, que es crea el mateix dia que un
  tancament del mateix contracte i punt de subministrament.
  """
  if reading.is_close:
    return True

  return Reading.objects.filter(
    supply_point_id=reading.supply_point_id, contract_id=reading.contract_id,
    reading_date=reading.reading_date, is_close=True, is_control=False,
  ).exclude(id=reading.id).exists()

def get_period_start_reading(reading):
  """
  Lectura real que marca l'inici del període de `reading`: si és de canvi de
  comptador, retrocedeix fins a l'última lectura anterior que no ho sigui.
  Si no n'hi ha cap, retorna la mateixa `reading`.
  """
  if not reading or not is_meter_change_reading(reading):
    return reading

  previous = Reading.objects.filter(
    supply_point_id=reading.supply_point_id, contract_id=reading.contract_id,
    is_control=False, reading_value__isnull=False, reading_date__lt=reading.reading_date,
  ).order_by('-reading_date', 'is_close').first()

  return get_period_start_reading(previous) if previous else reading

def get_estimated_reading_minimal_object(
    supply_point, contract, date, batch, 
    offset_days: int = 90, max_day_limit = None, force_zero_consumption = False, create_reading = True
):
  
  if offset_days <= 0:
    raise ValueError("offset_days ha de ser > 0")

  # Check if this contract is within 30 days of the average batch date
  is_new_contract_exception = False
  avg_batch_date = None
  if batch:
    reading_dates = batch.readings.exclude(reading_date__isnull=True).values_list('reading_date', flat=True)
    if reading_dates:
      total_days = sum((d - datetime.date(1970, 1, 1)).days for d in reading_dates)
      avg_days = total_days // len(reading_dates)
      avg_batch_date = datetime.date(1970, 1, 1) + datetime.timedelta(days=avg_days)
      
  if avg_batch_date and abs((contract.created_at.date() - avg_batch_date).days) < 30:
    is_new_contract_exception = True

  # LÒGICA D'INCENDIS: Comprovar si el contracte o el punt de subministrament (connexió) és contra incendis per forçar consum a 0.
  fire_usage_tokens = get_fire_usage_tokens()

  try:
    fire_connection_use_type_token = ConfigProject.objects.get(token='fire_connection_use_type_token').value
  except ConfigProject.DoesNotExist:
    fire_connection_use_type_token = 'incendis'

  is_fire_contract = contract and contract.use_type and contract.use_type.token in fire_usage_tokens
  is_fire_connection = supply_point and supply_point.connection and supply_point.connection.use_type and supply_point.connection.use_type.token == fire_connection_use_type_token

  if is_fire_contract or is_fire_connection:
    force_zero_consumption = True

  no_meter_status = ConfigProject.objects.get(token='token_meter_status_no_meter').value
  is_gauge = supply_point.meter and supply_point.meter.status and supply_point.meter.status.token == no_meter_status

  # En un canvi de comptador el tancament del vell i la inicial del nou tenen la
  # mateixa data: 'is_close' fa que la del comptador nou surti primer.
  last_reading = Reading.objects.filter(supply_point=supply_point, is_control=False, contract=contract, reading_value__isnull=False).order_by('-reading_date', 'is_close').first()
  existing_reading = Reading.objects.filter(supply_point=supply_point, is_control=False, contract=contract).order_by('-reading_date', 'is_close').first()
  
  if not last_reading and not existing_reading:
    if supply_point.meter:
        last_reading = Reading.objects.filter(meter=supply_point.meter, is_control=False, reading_value__isnull=False).order_by('-reading_date', 'is_close').first()
        existing_reading = Reading.objects.filter(meter=supply_point.meter, is_control=False).order_by('-reading_date', 'is_close').first()
  
  # Les lectures d'un canvi de comptador no tanquen el període: la data nominal
  # i els dies mínims es calculen des de l'última lectura real anterior al canvi.
  period_start_reading = get_period_start_reading(last_reading)

  read1 = 0
  if last_reading and hasattr(last_reading, 'reading_value') and last_reading.reading_value is not None:
      read1 = last_reading.reading_value
      
  # 1. Busquem la mitjana diària estadística (multi-anual i estacional)
  # Fem servir la data sol·licitada original per determinar l'estacionalitat
  if is_new_contract_exception:
      min_consumption = ConfigProject.objects.filter(token='minimum_consumption').first()
      monthly_val = Decimal(str(min_consumption.value)) if min_consumption and min_consumption.value else Decimal('6')
      daily_avg = monthly_val / Decimal('30.44')
  else:
      daily_avg = get_statistical_daily_avg(contract, date.month, target_year=date.year, offset_days=offset_days)
      
      if daily_avg is None:
          min_consumption = ConfigProject.objects.filter(token='minimum_consumption').first()
          monthly_val = Decimal(str(min_consumption.value)) if min_consumption and min_consumption.value else Decimal('6')
          daily_avg = monthly_val / Decimal('30.44')
  
  if daily_avg < 0:
      daily_avg = Decimal('0')

  # 2. LÒGICA D'AJUST DE DATA I SEGURETAT (Normalització de períodes)
  final_date = date
  consumption_days = offset_days
  
  # Determinem si hem de crear una lectura nova o actualitzar una existent
  is_new = True
  if existing_reading and last_reading and existing_reading.id != last_reading.id:
      is_new = False

  try:
    limit = int(ConfigProject.objects.get(token='reading_estimate_limit_percentage').value)
  except ConfigProject.DoesNotExist:
    limit = 33
  
  contract_readings = Reading.objects.filter(contract=contract, reading_date__gte=contract.created_at, is_control=False, is_initial=False)
  
  if last_reading and last_reading.contract and last_reading.contract == contract:
    # Intentem normalitzar la data al període nominal (ex: 90 dies des de l'anterior)
    target_nominal_date = period_start_reading.reading_date + timedelta(days=offset_days)
    
    # Si la diferència entre la data demanada i la nominal és massa gran, ens quedem amb la demanada.
    # També si la nominal no és posterior a l'última lectura (canvi de comptador a final de període).
    if abs((target_nominal_date - date).days) > (offset_days * (limit / 100)) or target_nominal_date <= last_reading.reading_date:
      final_date = date
    else:
      final_date = target_nominal_date
    
    # No podem sobrepassar el límit màxim permès (p.ex. 'avui')
    if max_day_limit and final_date > max_day_limit:
      final_date = max_day_limit
    
    consumption_days = (final_date - last_reading.reading_date).days
    
  elif last_reading and last_reading.contract != contract:
    consumption_days = (final_date - last_reading.reading_date).days
  else:
    consumption_days = offset_days

  # Vigilem que la data no sigui anterior a la creació del contracte
  if final_date < contract.created_at.date():
    final_date = contract.created_at.date()
    if last_reading and last_reading.contract == contract:
      consumption_days = (final_date - last_reading.reading_date).days
  
  period_days = consumption_days
  if period_start_reading and period_start_reading != last_reading:
    period_days = (final_date - period_start_reading.reading_date).days

  # Validació de dies mínims per seguretat
  if not is_new_contract_exception and ((period_days / offset_days) * 100 < limit or consumption_days <= 0) and contract_readings.count() > 0:
    return None

  # 3. CÀLCUL FINAL DEL VOLUM basat en la DATA FINAL decidida
  average_to_add = daily_avg * Decimal(str(consumption_days))
  calc_val = int(average_to_add.quantize(Decimal('1'), rounding=ROUND_HALF_UP)) if not force_zero_consumption else 0

  # Els aforaments no tenen comptador acumulador: reutilitzem el consum de l'última lectura (0 si no n'hi ha)
  if is_gauge:
    calc_val = int(last_reading.calculated_value) if last_reading and last_reading.calculated_value is not None else 0
  
  # Mai una estimada que trepitgi una lectura ja existent a la mateixa data.
  if find_same_date_reading(supply_point, supply_point.meter, contract, final_date,
                            exclude_id=None if is_new else existing_reading.id):
    return None

  if not create_reading:
    
    return {
      'reading_date': final_date,
      'reading_value': read1,
      'calculated_value': calc_val,
      'consumption_days': consumption_days,
      'is_estimated': not is_gauge,
      'is_active': True,
      'batch': batch,
      'origin': _('Estimada') if not is_gauge else supply_point.meter.status.name
    }
    
  if is_new:
      reading = Reading.objects.create(
          supply_point=supply_point,
          reading_date=final_date,
          reading_value=read1,
          meter=supply_point.meter,
          contract=contract,
          calculated_value=calc_val,
          is_estimated=not is_gauge,
          consumption_days=consumption_days,
          is_active=True,
          batch=batch,
          previous_reading=last_reading,
          origin=_('Estimada') if not is_gauge else supply_point.meter.status.name
      )
  else:
      reading = existing_reading
      reading.reading_date = final_date
      reading.reading_value = read1
      reading.calculated_value = calc_val
      reading.consumption_days = consumption_days
      reading.is_estimated = not is_gauge
      reading.batch = batch
      reading.previous_reading = last_reading
      reading.origin = _('Estimada') if not is_gauge else supply_point.meter.status.name
      reading.save()

  # 4. PROCESSAMENT DE COMPTADOR GENERAL I SAFATA D'ESTIMATS
  if reading.is_estimated:
    try:
      estimated_consumption = recalc_calc_value_gen_meter(reading, reading.calculated_value, supply_point)
      
      try:
        estimated_bag = EstimatedBag.objects.get(supply_point=supply_point, contract=contract)
        estimated_bag.total_consumption += int(estimated_consumption)
        estimated_bag.save()
        
        EstimatedBagMovement.objects.create(
          token=uuid.uuid4(),
          estimated_bag=estimated_bag,
          movement_date=reading.reading_date,
          reading=reading,
          amount=int(estimated_consumption),
          is_positive=True
        )
      except EstimatedBag.DoesNotExist:
        pass
    except Exception as e:
      print(f'Error in estimated_bag processing: {e}')
    
  return reading

def recalc_calc_value_gen_meter(reading, calculated_value, supply_point_instance):
  
  meter = supply_point_instance.meter
  if not meter or not meter.is_general:
    return calculated_value
  
  print(f'recalc_calc_value_gen_meter: processing meter={meter.id}, is_general={meter.is_general}')
  general_meter = meter
  total_meter_general = 1
    
  try:
      active_status_token = ConfigProject.objects.get(token='supply_point_status_activate_token').value
      active_status = SupplyPointStatus.objects.get(token=active_status_token)
  except (ConfigProject.DoesNotExist, SupplyPointStatus.DoesNotExist) as e:
      print(f'Error: Could not find active status configuration: {e}')
      return calculated_value

  child_meters = meter.sub_meters.all()
  child_supply_points = SupplyPoint.objects.filter(meter__in=child_meters, status=active_status)
  supply_points = child_supply_points
  
  print(f'recalc_calc_value_gen_meter: meter={meter.id} has {child_meters.count()} child_meters, {child_supply_points.count()} child supply_points')
  
  # Prevent infinite loops by limiting iterations
  supply_points_list = list(supply_points[:1000])  # Limit to 1000 to prevent excessive processing
  if len(supply_points_list) >= 1000:
    print(f'WARNING: recalc_calc_value_gen_meter: meter={meter.id} has {supply_points.count()} supply_points, limiting to 1000')
  
  consumption_sub_meters = 0.0
  
  # Bulk fetch all readings in one query (including general child meters)
  sp_meter_pairs = [(sp.id, sp.meter.id) for sp in supply_points_list if sp.meter]
  
  sub_meter_readings_dict = {}
  revised_readings_dict = {}
  if reading.batch and reading.batch.token and sp_meter_pairs:
      supply_point_ids = [pair[0] for pair in sp_meter_pairs]
      meter_ids = [pair[1] for pair in sp_meter_pairs]

      sub_meter_readings = Reading.objects.filter(
          batch__token=reading.batch.token,
          supply_point_id__in=supply_point_ids,
          meter_id__in=meter_ids,
          is_control=False,
          is_initial=False,
      ).only('calculated_value', 'supply_point_id', 'meter_id', 'is_revised').values(
          'supply_point_id', 'meter_id', 'calculated_value', 'is_revised'
      )

      for reading_data in sub_meter_readings:
          key = (reading_data['supply_point_id'], reading_data['meter_id'])
          sub_meter_readings_dict[key] = float(reading_data['calculated_value'] or 0)
          revised_readings_dict[key] = reading_data['is_revised']

  def _get_sub_meter_consumption(parent_meter, batch_token, act_status, visited=None):
      """Recursively sum calculated_value of sub-meter readings for a revised parent meter."""
      if visited is None:
          visited = set()
      if parent_meter.id in visited:
          return 0
      visited.add(parent_meter.id)

      total = 0.0
      child_meters = parent_meter.sub_meters.all()
      if not child_meters.exists():
          return 0

      child_sps = SupplyPoint.objects.filter(
          meter__in=child_meters, status=act_status
      ).select_related('meter')

      for sp in child_sps:
          if not sp.meter:
              continue
          child_reading = Reading.objects.filter(
              batch__token=batch_token,
              supply_point=sp,
              meter=sp.meter,
              is_control=False,
              is_initial=False,
          ).only('calculated_value', 'is_revised').first()
          if child_reading:
              total += float(child_reading.calculated_value or 0)
              # Only recurse deeper if NOT revised (raw value needs sub-meter expansion)
              if not child_reading.is_revised:
                  total += _get_sub_meter_consumption(sp.meter, batch_token, act_status, visited)
      return total

  for idx, supply_point in enumerate(supply_points_list):
      if idx % 100 == 0:
          print(f'recalc_calc_value_gen_meter: processing supply_point {idx}/{len(supply_points_list)} for meter={meter.id}')
      if supply_point.meter:
          key = (supply_point.id, supply_point.meter.id)
          if key in sub_meter_readings_dict:
              consumption_sub_meters += sub_meter_readings_dict[key]
              # If the reading is NOT revised, its calculated_value is raw and we need
              # to add its sub-meters' consumption so the parent can subtract the full tree.
              # If it IS revised, calculated_value already has sub-meters subtracted — don't double-count.
              if not revised_readings_dict.get(key, False) and reading.batch and reading.batch.token:
                  consumption_sub_meters += _get_sub_meter_consumption(
                      supply_point.meter, reading.batch.token, active_status
                  )
  
  print(f'recalc_calc_value_gen_meter: meter={meter.id} - total_meter_general={total_meter_general}, consumption_sub_meters={consumption_sub_meters}')
  
  if not general_meter:
      print(f'recalc_calc_value_gen_meter: no general_meter found, calling recalc_calc_value_meter_multiple_contracts')
      return recalc_calc_value_meter_multiple_contracts(reading, calculated_value, supply_point_instance)
    
    
  if consumption_sub_meters > 0:
      calculated_value = float(calculated_value) - float(consumption_sub_meters) if float(calculated_value) - float(consumption_sub_meters) > 0 else 0
      reading.is_revised = True
      print(f'recalc_calc_value_gen_meter: using consumption_sub_meters={consumption_sub_meters}')

  print(f'recalc_calc_value_gen_meter: returning calculated_value={calculated_value}')
  return calculated_value

def get_reading_document_target_contract(supply_point, active_contract_status_token=None):
  """
  Single active contract for importing a reading document row.

  Prefer the contract that has this supply point as supply_point_default;
  otherwise the first active contract linked via M2M. Terminated/inactive
  contracts are never selected.
  """
  if active_contract_status_token is None:
    try:
      active_contract_status_token = ConfigProject.objects.get(token='contract_active_token').value
    except ConfigProject.DoesNotExist:
      return None

  active_qs = Contract.objects.filter(
    status__token=active_contract_status_token,
    is_active=True,
  )
  preferred = (
    active_qs.filter(supply_point_default=supply_point)
    .order_by('-id')
    .first()
  )
  if preferred:
    return preferred
  return (
    supply_point.contracts.filter(
      status__token=active_contract_status_token,
      is_active=True,
    )
    .order_by('-id')
    .first()
  )


def get_contract_valid_at_date_q(reading_date):
  """
  Contracts whose validity window covers a date: registration_date <= date
  (or open) and termination_date >= date (or open).
  """
  return (
    Q(registration_date__isnull=True) | Q(registration_date__lte=reading_date)
  ) & (
    Q(termination_date__isnull=True) | Q(termination_date__gte=reading_date)
  )


def resolve_reading_document_target_contract(supply_point, reading_date, active_contract_status_token=None):
  """
  Contract valid at the row's reading date for importing a reading document.

  Candidates: contracts linked to the supply point (via supply_point_default
  or the contracts M2M) with an active or terminated status and a validity
  window (registration_date / termination_date) covering the reading date.
  A terminated contract that still covers the date (recent change of
  ownership) is selected instead of an unrelated newer active contract, so
  the reading lands on the contract that was really in force.

  Preference: supply_point_default match, active status, latest
  registration_date, latest id. Returns None when no contract covers the
  reading date -- the row is then reported as no_contracts instead of being
  attached to the wrong contract.
  """
  if supply_point is None or reading_date is None:
    return None

  if active_contract_status_token is None:
    try:
      active_contract_status_token = ConfigProject.objects.get(token='contract_active_token').value
    except ConfigProject.DoesNotExist:
      return None
  try:
    terminated_contract_token = ConfigProject.objects.get(token='contract_terminated_status').value
  except ConfigProject.DoesNotExist:
    terminated_contract_token = None

  status_q = Q(status__token=active_contract_status_token)
  if terminated_contract_token:
    status_q = status_q | Q(status__token=terminated_contract_token)

  candidates = (
    Contract.objects.filter(get_contract_valid_at_date_q(reading_date))
    .filter(Q(supply_point_default=supply_point) | Q(supply_points=supply_point))
    .filter(status_q, is_active=True)
    .select_related('status')
    .distinct()
  )

  # Contractes amb la baixa iniciada que ja tenen l'alta nova en vigor al punt: la
  # lectura és del titular nou, encara que el de sortida continuï actiu.
  from billing.utils.pending_termination_service import outgoing_contract_ids_for_supply_point
  outgoing_ids = outgoing_contract_ids_for_supply_point(supply_point, reading_date)

  def _candidate_rank(contract):
    return (
      contract.id in outgoing_ids,
      contract.supply_point_default_id != supply_point.id,
      contract.status is None or contract.status.token != active_contract_status_token,
      contract.registration_date is None,
      contract.registration_date or reading_date,
      -contract.id,
    )

  return min(candidates, key=_candidate_rank, default=None)


def resolve_reading_document_previous_reading(supply_point, meter, contract, reading_date, exclude_reading=None):
  """
  Previous reading for a reading document row, in two progressive tiers:

  1. Same supply point, meter and contract: the previous cycle of the
     contract receiving the row.
  2. Same supply point and meter, any contract: when the row is attached to
     a new contract (change of ownership), the only previous reading
     usually belongs to the contract that preceded it.

  Control and soft-deleted readings never chain. Returns
  (previous_reading, tier) with tier in (1, 2, None).
  """
  def _first(queryset):
    if exclude_reading is not None:
      queryset = queryset.exclude(id=exclude_reading.id)
    return queryset.order_by('-reading_date', '-reading_value').first()

  if contract is not None:
    tier_one = Reading.objects.filter(
      supply_point=supply_point,
      meter=meter,
      contract=contract,
      reading_date__lt=reading_date,
      is_control=False,
      is_active=True,
    )
    previous = _first(tier_one)
    if previous is not None:
      return previous, 1

  tier_two = Reading.objects.filter(
    supply_point=supply_point,
    meter=meter,
    reading_date__lt=reading_date,
    is_control=False,
    is_active=True,
  )
  previous = _first(tier_two)
  if previous is not None:
    return previous, 2

  return None, None


def find_previous_good_reading(supply_point_id, reading_date, contract_id=None, meter_id=None, exclude_ids=None, is_close=False):
  """
  Latest good (active, non-control) reading of a supply point before a date.

  A closing reading of another meter on the same date also counts, unless the
  reading itself is a closing one (meter change: the closing reading of the old
  meter precedes the first one of the new meter, as the screen does). The meter
  is not restricted, so a meter change still chains to the old meter.

  Tiers: first the same contract and, if it has none, any contract of the
  supply point (change of ownership: the previous reading belongs to the
  contract that preceded it).
  """
  reading_date = _parse_reading_date(reading_date)
  if not supply_point_id or reading_date is None:
    return None

  date_q = Q(reading_date__lt=reading_date)
  if meter_id and not is_close:
    date_q |= Q(reading_date=reading_date, is_close=True) & ~Q(meter__id=meter_id)

  queryset = Reading.objects.filter(
    date_q,
    supply_point__id=supply_point_id,
    is_control=False,
    is_active=True,
  )
  exclude_ids = [i for i in (exclude_ids or []) if i]
  if exclude_ids:
    queryset = queryset.exclude(id__in=exclude_ids)
  ordering = ('-reading_date', '-created_at', '-id')

  if contract_id:
    previous = queryset.filter(contract__id=contract_id).order_by(*ordering).first()
    if previous is not None:
      return previous

  return queryset.order_by(*ordering).first()


def _parse_reading_date(value):
  if not value:
    return None
  if isinstance(value, datetime.datetime):
    return value.date()
  if isinstance(value, datetime.date):
    return value
  value = str(value)
  if '|' in value:
    # Screen option key: id|date|meter|value|calculated|control
    parts = value.split('|')
    value = parts[1] if len(parts) > 1 else ''
  try:
    return datetime.datetime.strptime(value, "%Y-%m-%d").date()
  except (TypeError, ValueError):
    return None


def _resolve_modified_previous_reading(item, contract_id, supply_point_id, own_reading, replaced):
  """
  Previous reading of a reading saved from the modification screen.

  `replaced` maps the screen id (existing id or negative temporary id, as str)
  to the reading that replaces it in this same save.

  Order:
    1. The previous reading id sent by the screen.
    2. The previous reading date sent by the screen (same contract).
    3. The previous reading the reading already had.
    4. The latest good reading of the supply point before the date
       (not for initial readings).

  Returns (previous_reading, from_screen). from_screen is False when the
  screen did not know the previous reading (steps 3 and 4), so the caller must
  recompute the consumption days.
  """
  reading_date = _parse_reading_date(item.get('reading_date'))
  if reading_date is None:
    return None, False
  meter_id = item.get('meter_id')
  own_id = own_reading.id if own_reading else None
  own_is_close = bool(item.get('is_close') or (own_reading is not None and own_reading.is_close))

  def _current(candidate):
    if candidate is None:
      return None
    return replaced.get(str(candidate.id), candidate)

  def _is_valid(candidate):
    if candidate is None or not candidate.is_active or candidate.is_control:
      return False
    # Same supply point only (a change of ownership keeps the supply point).
    if supply_point_id and str(candidate.supply_point_id) != str(supply_point_id):
      return False
    if own_id and (candidate.id == own_id or candidate.previous_reading_id == own_id):
      return False
    # A reading created in this same save keeps the date as the screen sent it (str).
    candidate_date = _parse_reading_date(candidate.reading_date)
    if candidate_date is None:
      return False
    if candidate_date < reading_date:
      return True
    # Same date: only the closing reading of another meter (meter change).
    return (
      candidate_date == reading_date and
      bool(candidate.is_close) and not own_is_close and
      str(candidate.meter_id) != str(meter_id)
    )

  # 1. Id sent by the screen
  previous_id = item.get('previous_reading_id')
  if previous_id not in (None, ''):
    candidate = replaced.get(str(previous_id))
    if candidate is None:
      try:
        candidate = _current(Reading.objects.filter(id=int(previous_id)).first())
      except (TypeError, ValueError):
        candidate = None
    if _is_valid(candidate):
      return candidate, True

  # 2. Date sent by the screen
  previous_date = _parse_reading_date(item.get('previous_reading_option_key'))
  if previous_date is not None:
    candidates = Reading.objects.filter(
      contract__id=contract_id,
      supply_point__id=supply_point_id,
      reading_date=previous_date,
      is_control=False,
      is_active=True,
    )
    if own_id:
      candidates = candidates.exclude(id=own_id)
    candidates = [c for c in candidates if _is_valid(c)]
    if candidates:
      candidates.sort(key=lambda c: (
        str(c.meter_id) != str(meter_id),
        -(c.created_at.timestamp() if c.created_at else 0),
        -c.id,
      ))
      return candidates[0], True

  # 3. The previous reading it already had
  if own_reading is not None:
    candidate = _current(own_reading.previous_reading)
    if _is_valid(candidate):
      return candidate, False

  # 4. Latest good reading of the supply point
  is_initial = item.get('is_initial') or (own_reading is not None and own_reading.is_initial)
  if not is_initial:
    candidate = find_previous_good_reading(
      supply_point_id,
      reading_date,
      contract_id=contract_id,
      meter_id=meter_id,
      exclude_ids=[own_id],
      is_close=own_is_close,
    )
    if candidate is not None:
      return candidate, False

  return None, False


def _consumption_days_from_previous(reading_date, previous_reading, fallback):
  reading_date = _parse_reading_date(reading_date)
  previous_date = _parse_reading_date(previous_reading.reading_date) if previous_reading else None
  if reading_date is None or previous_date is None:
    return fallback
  return (reading_date - previous_date).days


def _get_billable_contract_for_supply_point(supply_point, contract_active_token):
  """
  Active billable contract for a supply point (block_billing=False).
  Prefers supply_point_default; falls back to M2M.
  """
  preferred = get_reading_document_target_contract(supply_point, contract_active_token)
  if preferred and not preferred.block_billing:
    return preferred
  return (
    supply_point.contracts.filter(
      status__token=contract_active_token,
      is_active=True,
      block_billing=False,
    )
    .order_by('-id')
    .first()
  )


def _get_general_meter_fanout_targets(meter, active_sp_status, contract_active_token):
  """
  Active supply points on a general meter paired with one active billable contract each.
  Prefers supply_point_default; falls back to M2M. Skips block_billing=True.
  """
  supply_points = (
    SupplyPoint.objects.filter(meter=meter, status=active_sp_status)
    .select_related('meter')
    .distinct()
  )
  targets = []
  seen_contracts = set()
  for supply_point in supply_points:
    contract = _get_billable_contract_for_supply_point(supply_point, contract_active_token)
    if not contract or contract.id in seen_contracts:
      continue
    seen_contracts.add(contract.id)
    targets.append((supply_point, contract))
  return targets


def count_general_meter_billable_targets(meter, active_sp_status=None, contract_active_token=None):
  """
  Number of (supply_point, billable contract) pairs that share a general meter.
  Used as divisor when splitting consumption without sub-meters.
  """
  if not meter:
    return 0
  if active_sp_status is None:
    try:
      active_sp_token = ConfigProject.objects.get(token='supply_point_status_activate_token').value
      active_sp_status = SupplyPointStatus.objects.get(token=active_sp_token)
    except (ConfigProject.DoesNotExist, SupplyPointStatus.DoesNotExist):
      return 0
  if contract_active_token is None:
    try:
      contract_active_token = ConfigProject.objects.get(token='contract_active_token').value
    except ConfigProject.DoesNotExist:
      return 0
  return len(_get_general_meter_fanout_targets(meter, active_sp_status, contract_active_token))


def _build_general_meter_copy_token(canonical, contract, index):
  meter_code = canonical.meter.code if canonical.meter and canonical.meter.code else canonical.meter_id
  base = canonical.token or f"{meter_code}/{canonical.id}"
  contract_token = contract.token if contract and contract.token else contract.id
  return f"{base}/{contract_token}/{index}"


def fanout_general_meter_readings(billing, readings=None):
  """
  Expand canonical general-meter readings (no sub-meters) into one Reading per
  active supply point / contract, linked via copied_from.

  Keeps calculated_value as the full meter consumption; invoice generation
  divides via recalc_consumption_general_meter_no_submeters.

  Idempotent: skips targets that already have a billing reading for that meter+contract.
  Returns the list of created copy readings.
  """
  if billing is None:
    return []

  try:
    active_sp_token = ConfigProject.objects.get(token='supply_point_status_activate_token').value
    active_sp_status = SupplyPointStatus.objects.get(token=active_sp_token)
  except (ConfigProject.DoesNotExist, SupplyPointStatus.DoesNotExist):
    return []

  try:
    contract_active_token = ConfigProject.objects.get(token='contract_active_token').value
  except ConfigProject.DoesNotExist:
    return []

  # Do not fan out chain anchors (previous_reading of another reading on this billing)
  previous_ids = set(
    billing.readings.filter(previous_reading__isnull=False)
    .values_list('previous_reading_id', flat=True)
  )

  if readings is None:
    canonical_qs = billing.readings.filter(
      meter__is_general=True,
      copied_from__isnull=True,
      is_control=False,
      is_active=True,
      is_close=False,
      is_initial=False,
    ).select_related('meter', 'batch', 'previous_reading')
  else:
    canonical_ids = [r.id for r in readings if r is not None]
    canonical_qs = Reading.objects.filter(
      id__in=canonical_ids,
      meter__is_general=True,
      copied_from__isnull=True,
      is_control=False,
      is_active=True,
      is_close=False,
      is_initial=False,
    ).select_related('meter', 'batch', 'previous_reading')

  created = []
  for canonical in canonical_qs:
    if canonical.id in previous_ids:
      continue
    meter = canonical.meter
    if not meter or meter.sub_meters.exists():
      continue

    # Ensure canonical is attached to this billing. A company billing (biller split by
    # company) shares it with the other companies' billings: it never takes it from them.
    if canonical.billing_id != billing.id and (not billing.company_id or canonical.billing_id is None):
      canonical.billing = billing
      canonical.save(update_fields=['billing'])

    all_targets = _get_general_meter_fanout_targets(meter, active_sp_status, contract_active_token)
    targets = all_targets
    if billing.company_id:
      targets = [(sp, contract) for sp, contract in all_targets if contract.company_id == billing.company_id]
    if not targets:
      continue

    for index, (supply_point, contract) in enumerate(targets):
      existing = (
        Reading.objects.filter(
          billing=billing,
          meter=meter,
          contract=contract,
          is_control=False,
          is_active=True,
          is_close=False,
          is_initial=False,
        )
        .filter(Q(copied_from=canonical) | Q(id=canonical.id) | Q(reading_date=canonical.reading_date))
        .first()
      )
      if existing:
        updates = []
        if existing.supply_point_id is None and supply_point:
          existing.supply_point = supply_point
          updates.append('supply_point')
        if existing.billing_id != billing.id:
          existing.billing = billing
          updates.append('billing')
        if existing.batch_id is None and canonical.batch_id:
          existing.batch = canonical.batch
          updates.append('batch')
        if updates:
          existing.save(update_fields=updates)
        continue

      # Canonical already matches this contract: bind supply_point and reuse it
      if canonical.contract_id == contract.id:
        updates = []
        if canonical.supply_point_id != supply_point.id:
          canonical.supply_point = supply_point
          updates.append('supply_point')
        if updates:
          canonical.save(update_fields=updates)
        continue

      if canonical.contract_id is None and len(all_targets) == 1 and canonical.billing_id == billing.id:
        # Single target: attach contract/SP to the canonical reading instead of copying
        canonical.contract = contract
        canonical.supply_point = supply_point
        canonical.save(update_fields=['contract', 'supply_point'])
        continue
      
      can_enter_readings = check_billing_period(
        reading_date=canonical.reading_date,
        supply_point=supply_point,
        meter=meter,
        contract=contract,
        previous_reading=canonical.previous_reading,
        is_termination=False,
      )
      if not can_enter_readings:
        continue

      copy = Reading.objects.create(
        token=_build_general_meter_copy_token(canonical, contract, index),
        batch=canonical.batch,
        billing=billing,
        contract=contract,
        supply_point=supply_point,
        meter=meter,
        reading_date=canonical.reading_date,
        reading_value=canonical.reading_value,
        calculated_value=canonical.calculated_value,
        leak_value=canonical.leak_value,
        estimated_used=canonical.estimated_used,
        consumption_days=canonical.consumption_days,
        real_consumption=canonical.real_consumption,
        origin=canonical.origin,
        previous_reading=canonical.previous_reading,
        is_control=False,
        is_estimated=canonical.is_estimated,
        is_close=False,
        is_initial=False,
        is_active=True,
        copied_from=canonical,
        is_revised=canonical.is_revised,
        document=canonical.document,
        reader_alert=canonical.reader_alert,
        operator=canonical.operator,
        alert=canonical.alert,
        remote_alert=canonical.remote_alert,
        alert_notes=canonical.alert_notes,
      )
      created.append(copy)

  return created


def get_reading_copy_group_root(reading):
  """
  Original reading of the copy group (copied_from chain) this reading belongs to.
  """
  root = reading
  seen = {root.id}
  while root.copied_from_id and root.copied_from_id not in seen:
    seen.add(root.copied_from_id)
    root = root.copied_from
  return root


def get_reading_copy_group(reading):
  """
  Other active, non-control readings linked to this one via copied_from: the
  original it was copied from plus every copy of that original (or, for an
  original, its own copies). Editing one of them must keep the rest in sync.
  """
  if reading is None or reading.id is None:
    return Reading.objects.none()
  root = get_reading_copy_group_root(reading)
  return Reading.objects.filter(
    Q(id=root.id) | Q(copied_from=root),
    is_active=True,
    is_control=False,
  ).exclude(id=reading.id)


def get_copy_calculated_value(copy_previous, source_reading_value, source_calculated_value, source_previous):
  """
  Consumption for a copy whose reading value follows the edited (source) reading.
  Each copy keeps its own previous reading, so the consumption is its own delta
  against it, plus any manual adjustment applied to the source consumption.
  """
  if source_calculated_value is None:
    return None
  source_calculated = Decimal(str(source_calculated_value))
  if source_reading_value is None:
    return source_calculated
  source_value = Decimal(str(source_reading_value))
  manual_offset = Decimal(0)
  if source_previous and source_previous.reading_value is not None:
    manual_offset = source_calculated - (source_value - source_previous.reading_value)
  if copy_previous and copy_previous.reading_value is not None:
    return source_value - copy_previous.reading_value + manual_offset
  return source_calculated


def find_canonical_general_meter_reading(meter, reading_date=None, batch=None, start_date=None, end_date=None):
  """
  Find the physical (non-copy) reading for a general meter, typically with no contract.
  Used when assigning readings to a batch before billing fan-out.
  """
  if not meter or not meter.is_general:
    return None
  qs = Reading.objects.filter(
    meter=meter,
    copied_from__isnull=True,
    is_control=False,
    is_active=True,
    is_close=False,
    is_initial=False,
  ).filter(
      Q(previous_reading__is_close=False) |
      Q(previous_reading__isnull=True)
    )
  if batch is not None:
    qs = qs.filter(Q(batch=batch) | Q(batch__isnull=True))
  if reading_date is not None:
    qs = qs.filter(reading_date=reading_date)
  elif start_date is not None and end_date is not None:
    qs = qs.filter(reading_date__range=(start_date, end_date))
  # Prefer contract-less canonical readings
  qs = qs.order_by('contract_id', '-reading_date', '-id')
  return qs.first()


def recalc_calc_value_meter_multiple_contracts(reading, calculated_value, supply_point_instance):
  meter_instance = supply_point_instance.meter
    
  if not meter_instance:
      return calculated_value 
  
  try:
      contract_active_token = ConfigProject.objects.get(token='contract_active_token').value
  except ConfigProject.DoesNotExist:
      print(f'Warning: contract_active_token not found in ConfigProject, returning original calculated_value')
      return calculated_value
  
  total_contracts = supply_point_instance.contracts.filter(status__token=contract_active_token).count()
  
  # Prevent division by zero
  if total_contracts == 0:
      print(f'Warning: No active contracts found for supply_point {supply_point_instance.id}, returning original calculated_value')
      return calculated_value
  
  calculated_value = float(calculated_value) / float(total_contracts)
  
  return calculated_value


def check_overflow_value(reading, previous_reading):
  if len(str(int(previous_reading.reading_value))) == reading.meter.digits and len(str(int(reading.reading_value))) <= 3:
    max_number = 10**reading.meter.digits
    calc_value = (max_number - previous_reading.reading_value) + reading.reading_value
  else:
    calc_value = reading.reading_value - previous_reading.reading_value if previous_reading and previous_reading.reading_value else 0
  return calc_value

DEFAULT_READING_MIN_FACTOR = 0.3
DEFAULT_READING_MAX_FACTOR = 1.7

def get_reading_consumption_factors():
  """Factors (mínim, màxim) que defineixen el marge de consum esperat d'una
  lectura respecte del consum mitjà. Configurables amb
  reading_consumption_min_factor i reading_consumption_max_factor.
  Si hi ha tokens repetits es fa servir el primer valor vàlid (el de pk més baix),
  igual que la resta de configuracions que es llegeixen amb .first()."""
  defaults = {'reading_consumption_min_factor': DEFAULT_READING_MIN_FACTOR, 'reading_consumption_max_factor': DEFAULT_READING_MAX_FACTOR}
  values = {}
  for config in ConfigProject.objects.filter(token__in=defaults).order_by('pk'):
    if config.token in values:
      continue
    try:
      value = float(str(config.value).replace(',', '.'))
    except (TypeError, ValueError):
      continue
    # Només valors finits i positius (float() accepta 'inf' i '1e309')
    if math.isfinite(value) and value > 0:
      values[config.token] = value
  min_factor = values.get('reading_consumption_min_factor', defaults['reading_consumption_min_factor'])
  max_factor = values.get('reading_consumption_max_factor', defaults['reading_consumption_max_factor'])
  if min_factor > max_factor:
    return defaults['reading_consumption_min_factor'], defaults['reading_consumption_max_factor']
  return min_factor, max_factor

def check_unusual_consumption(reading, calc_value):
  
  # Get minimum consumption for warning from ConfigProject
  try:
      min_val_config = ConfigProject.objects.get(token='reading_alert_unusual_consumption_min_value')
      min_val = Decimal(str(min_val_config.value))
  except Exception:
      min_val = Decimal('20')

  if calc_value is not None and Decimal(str(calc_value)) < min_val:
      return False

  # The difference between the previous reading's consumption and the current one must be at least min_val
  if reading.previous_reading:
      prev_consumption = reading.previous_reading.real_consumption if reading.previous_reading.real_consumption is not None else reading.previous_reading.calculated_value
      if prev_consumption is not None:
          if abs(Decimal(str(calc_value)) - Decimal(str(prev_consumption))) < min_val:
              return False

  if reading.contract:
      previous_readings = Reading.objects.filter(
          contract=reading.contract,
          reading_date__lt=reading.reading_date,
          is_control=False
      ).order_by('reading_date')
      if previous_readings.count() == 1:
          first_reading = previous_readings.first()
          if first_reading.reading_value is not None and reading.reading_value is not None:
              if reading.reading_value > first_reading.reading_value:
                  return False
  average_consumption = get_average_consumption(reading.contract, reading.reading_date.month)
  checked_average = False
  
  if average_consumption:
    if average_consumption > calc_value:
      return False
    
    diff = percent_difference(average_consumption, calc_value)
    if diff is not None and diff > 100:
      print(f"Warning: Consumption difference is {diff}% between {average_consumption} and {calc_value}")
      checked_average = True
    else:
      return False
    
  last_calc_values = Reading.objects.filter(
    contract=reading.contract, is_control=False, is_active=True
  ).exclude(id=reading.id).order_by('-reading_date')[:5].values('calculated_value')

  for row in last_calc_values:
    last_val = row.get('calculated_value')
    if last_val is None:
      continue
    diff_last = percent_difference(last_val, calc_value)
    if diff_last is not None and diff_last < 50:
      return False
  
  if checked_average:
    return True
  
  previous_year_reading = get_previous_year_reading(reading.reading_date, reading.supply_point)
  
  if previous_year_reading:
    previous_year_calc_value = previous_year_reading.real_consumption if previous_year_reading.real_consumption else previous_year_reading.calculated_value
    if not previous_year_calc_value or previous_year_calc_value is None:
      previous_year_previous_reading = Reading.objects.filter(supply_point=previous_year_reading.supply_point, reading_date__lt=previous_year_reading.reading_date, is_control=False, is_initial=False).order_by('-reading_date').first()
      if previous_year_previous_reading:
        previous_year_calc_value = previous_year_reading.reading_value - previous_year_previous_reading.reading_value
      else:
        # If no previous reading found, can't calculate difference, skip this check
        return False
    diff = percent_difference(previous_year_calc_value, calc_value)
    if diff is not None and diff > 100:
      #print(f"Warning: Consumption difference is {diff}% between {previous_year_reading.reading_date} and {reading.reading_date}")
      return True
  return False

def check_low_consumption(reading, calc_value):
  average_consumption = get_average_consumption(reading.contract, reading.reading_date.month)
  checked_average = False
  
  if average_consumption and average_consumption > float(calc_value):
    diff = percent_difference(average_consumption, calc_value)
    if diff is not None and diff > 50:
      checked_average = True
    else:
      return False
      
  last_calc_values = Reading.objects.filter(
    contract=reading.contract, is_control=False, is_active=True
  ).exclude(id=reading.id).order_by('-reading_date')[:5].values('calculated_value')

  for row in last_calc_values:
    last_val = row.get('calculated_value')
    if last_val is None or last_val == 0:
      continue
    diff_last = percent_difference(last_val, calc_value)
    if diff_last is not None and diff_last < 50:
      return False
      
  if checked_average:
    return True
    
  previous_year_reading = get_previous_year_reading(reading.reading_date, reading.supply_point)
  
  if previous_year_reading:
    previous_year_calc_value = previous_year_reading.real_consumption if previous_year_reading.real_consumption else previous_year_reading.calculated_value
    if not previous_year_calc_value or previous_year_calc_value is None:
      previous_year_previous_reading = Reading.objects.filter(supply_point=previous_year_reading.supply_point, reading_date__lt=previous_year_reading.reading_date, is_control=False, is_initial=False).order_by('-reading_date').first()
      if previous_year_previous_reading:
        previous_year_calc_value = previous_year_reading.reading_value - previous_year_previous_reading.reading_value
      else:
        return False
    if previous_year_calc_value and previous_year_calc_value > float(calc_value):
      diff = percent_difference(previous_year_calc_value, calc_value)
      if diff is not None and diff > 50:
        return True
  return False

def get_statistical_daily_avg(contract, month, target_year, offset_days):
  """
  Calcula la mitjana diària de consum basada en l'històric dels últims 5 anys.
  Per a cada any, busca el mes sol·licitat, i si no el té, busca el mes més proper 
  d'aquell any. Després fa la mitjana d'aquests valors anuals recollits.
  """
  records = list(ContractConsumption.objects.filter(contract=contract).order_by('pk'))
  return statistical_daily_avg_from_records(records, month, target_year, offset_days)


def statistical_daily_avg_from_records(records, month, target_year, offset_days):
  """
  El càlcul de get_statistical_daily_avg sobre els registres de
  ContractConsumption d'un contracte ja carregats (ordenats per pk), per
  poder-los llegir en bloc per a molts contractes alhora.
  """
  import datetime

  if target_year is None:
      target_year = datetime.datetime.now().year

  # El primer registre de cada (any, mes)
  by_year_period = {}
  for r in records:
      by_year_period.setdefault((r.year, r.period), r)

  dailies = []
  
  # Prioritat de cerca mensual: mateix mes, -1, +1, -2, +2...
  # Preferim el mes anterior si estan a la mateixa distància
  month_offsets = [0, -1, 1, -2, 2, -3, 3, -4, 4, -5, 5, -6, 6]
  
  # Busquem en els darrers 5 anys incloent l'any actual
  for y in range(target_year - 5, target_year + 1):
      record_found = None
      
      for m_off in month_offsets:
          search_month = ((month + m_off - 1) % 12) + 1
          
          record = by_year_period.get((y, search_month))
          if record:
              record_found = record
              break
              
      if record_found:
          val = None
          if record_found.daily_consumption is not None:
              val = Decimal(str(record_found.daily_consumption))
          elif record_found.consumption is not None:
              if offset_days > 45:
                  val = Decimal(str(record_found.consumption)) / Decimal(str(offset_days))
              else:
                  val = Decimal(str(record_found.consumption)) / Decimal('30.44')
                  
          if val is not None:
              dailies.append(val)
              
  if dailies:
      return sum(dailies) / len(dailies)
      
  # Fallback a registres antics sense any 'legacy' o global
  fallback = [r for r in records if r.year is None or r.year <= target_year]
  if fallback:
      global_dailies = []
      for r in fallback:
          if r.daily_consumption is not None:
              global_dailies.append(Decimal(str(r.daily_consumption)))
          elif r.consumption is not None:
              if not r.year and offset_days > 45:
                  global_dailies.append(Decimal(str(r.consumption)) / Decimal(str(offset_days)))
              else:
                  global_dailies.append(Decimal(str(r.consumption)) / Decimal('30.44'))
      if global_dailies:
          return sum(global_dailies) / len(global_dailies)

  return None

def calculate_month_multiyear_avg(contract, month, target_year, offset_days):
  """
  Calcula la mitjana aritmètica dels registres de ContractConsumption per a un mes concret
  considerant tots els anys anteriors disponibles.
  """
  query = ContractConsumption.objects.filter(contract=contract, period=month)
  if target_year:
      query = query.filter(Q(year__lt=target_year) | Q(year__isnull=True))
  
  records = query.all()
  if not records:
    return None
  
  dailies = []
  for r in records:
    # Acceptem el 0.0 com a dada vàlida (no volem que salti al mínim si el client realment no consumeix)
    if r.daily_consumption is not None:
      dailies.append(Decimal(str(r.daily_consumption)))
    elif r.consumption is not None:
      # Cas Legacy
      if not r.year and offset_days > 45:
        dailies.append(Decimal(str(r.consumption)) / Decimal(str(offset_days)))
      else:
        dailies.append(Decimal(str(r.consumption)) / Decimal('30.44'))
  
  if dailies:
    return sum(dailies) / len(dailies)
  
  return None

def get_average_consumption_object(contract, month, target_year=None):
  # Mantingut per compatibilitat de signatura, però ara és un wrapper de la nova lògica
  # Retorna un "pseudoregistre" o el primer que trobi (ja no s'utilitza per a l'estimació principal)
  return ContractConsumption.objects.filter(contract=contract, period=month).order_by('-year').first()

def get_average_consumption(contract, month, records=None):
  """Consum mitjà mensual del contracte. `records`: els seus registres de
  ContractConsumption ja carregats (ordenats per pk), si se'n tenen."""
  from datetime import datetime
  # Fem servir la nova lògica de mitjana multi-anual (assumint mensualitat per defecte en aquest wrapper)
  if records is None:
    daily_avg = get_statistical_daily_avg(contract, month, datetime.now().year, 30)
  else:
    daily_avg = statistical_daily_avg_from_records(records, month, datetime.now().year, 30)
  if daily_avg is not None:
    return daily_avg * Decimal('30.44')
  return None
    
  return average

def get_previous_year_reading(date, supply_point):
  
  start_date = date - timedelta(days=25) - relativedelta(years=1)
  end_date = date + timedelta(days=25) - relativedelta(years=1)
  
  reading = (
    Reading.objects.filter(reading_date__range=(start_date, end_date), supply_point=supply_point)
      .annotate(
        date_difference=ExpressionWrapper(
          F('reading_date') - date,
          output_field=fields.DurationField()
        )
      )
    .order_by('date_difference')
    .first()
  )
  
  return reading

def get_reading_same_period_previous_year(supply_point, contract, target_date, max_months_back=11):
  """
  Cerca una lectura real (supply_point + contract) del mateix mes que target_date
  de l'any anterior. Si no n'hi ha, retrocedeix mes a mes (sempre dins l'any
  anterior) fins a max_months_back mesos.
  Retorna (reading, mesos_retrocedits) o (None, None) si no es troba res.
  """
  for months_back in range(0, max_months_back + 1):
    period_date = target_date - relativedelta(years=1) - relativedelta(months=months_back)
    reading = (
      Reading.objects.filter(
        supply_point=supply_point,
        contract=contract,
        is_control=False,
        is_active=True,
        reading_date__year=period_date.year,
        reading_date__month=period_date.month,
        calculated_value__isnull=False,
      )
      # Preferim una lectura real (is_estimated=False) per sobre d'una d'estimada del mateix mes
      .order_by('is_estimated', '-reading_date')
      .first()
    )
    if reading:
      return reading, months_back

  return None, None

def get_contract_multiyear_daily_avg(contract, target_date, years_back=2):
  """
  Mitjana diària de consum del contracte a partir de totes les seves lectures
  reals dels darrers `years_back` anys. Fallback per a contractes nous que no
  tenen cap lectura en el mateix període de l'any anterior.
  """
  start_date = target_date - relativedelta(years=years_back)
  readings = Reading.objects.filter(
    contract=contract,
    is_control=False,
    is_active=True,
    reading_date__gte=start_date,
    reading_date__lte=target_date,
    calculated_value__isnull=False,
    consumption_days__gt=0,
  )

  total_value = Decimal('0')
  total_days = 0
  for r in readings:
    total_value += Decimal(str(r.calculated_value))
    total_days += r.consumption_days

  if total_days <= 0:
    return None

  return total_value / Decimal(total_days)

LEAK_ESTIMATE_STATISTIC_MEAN = 'mean'
LEAK_ESTIMATE_STATISTIC_MAX = 'max'
LEAK_ESTIMATE_STATISTIC_CHOICES = (LEAK_ESTIMATE_STATISTIC_MEAN, LEAK_ESTIMATE_STATISTIC_MAX)
LEAK_ESTIMATE_DEFAULT_YEARS = 2
LEAK_ESTIMATE_MAX_YEARS = 10

def get_leak_estimate_config():
  """
  Criteri per defecte del càlcul de fuites (ConfigProject): anys enrere
  ('leak_estimate_years') i estadístic ('leak_estimate_statistic': mean o max).
  """
  config = dict(
    ConfigProject.objects.filter(token__in=('leak_estimate_years', 'leak_estimate_statistic'))
    .values_list('token', 'value')
  )
  try:
    years = int(config.get('leak_estimate_years') or LEAK_ESTIMATE_DEFAULT_YEARS)
  except (TypeError, ValueError):
    years = LEAK_ESTIMATE_DEFAULT_YEARS
  if not 1 <= years <= LEAK_ESTIMATE_MAX_YEARS:
    years = LEAK_ESTIMATE_DEFAULT_YEARS
  statistic = config.get('leak_estimate_statistic') or LEAK_ESTIMATE_STATISTIC_MEAN
  if statistic not in LEAK_ESTIMATE_STATISTIC_CHOICES:
    statistic = LEAK_ESTIMATE_STATISTIC_MEAN
  return years, statistic

def get_leak_estimate(contract, supply_point, reading_date, consumption_days, consumption,
                      years_back=None, statistic=None):
  """
  Proposta de repartiment del consum d'una lectura amb fuita entre consum habitual
  i consum de fuita (criteri ACA / ordenances municipals).

  El consum habitual és el consum diari dels darrers `years_back` anys comptats des
  de l'inici del període de la lectura (abans de la fuita) multiplicat pels dies de
  consum de la lectura. El consum diari és la mitjana (total de m3 / total de dies)
  o el màxim de les lectures del període. De cada lectura es fa servir el consum
  net: sense les fuites ja declarades ni la correcció d'estimades. Una lectura que
  comença abans de la finestra només hi compta pels dies que hi cauen.

  La resta del consum de la lectura es proposa com a fuita. Retorna None si no hi
  ha historial.
  """
  default_years, default_statistic = get_leak_estimate_config()
  years_back = years_back or default_years
  statistic = statistic or default_statistic
  if statistic not in LEAK_ESTIMATE_STATISTIC_CHOICES:
    raise ValueError(f"Estadístic desconegut: {statistic}")
  if not 1 <= years_back <= LEAK_ESTIMATE_MAX_YEARS:
    raise ValueError(f"Anys fora de rang: {years_back}")

  consumption_days = int(consumption_days or 0)
  if consumption_days <= 0:
    return None

  period_start = reading_date - timedelta(days=consumption_days)
  window_start = period_start - relativedelta(years=years_back)

  readings = Reading.objects.filter(
    contract=contract,
    is_control=False,
    is_active=True,
    reading_date__gt=window_start,
    reading_date__lte=period_start,
    calculated_value__isnull=False,
    consumption_days__gt=0,
  )
  if supply_point:
    readings = readings.filter(supply_point=supply_point)

  total_value = Decimal('0')
  total_days = 0
  dailies = []
  for r in readings:
    net = Decimal(str(r.calculated_value)) - Decimal(str(r.leak_value or 0)) - Decimal(str(r.estimated_used or 0))
    if net < 0:
      net = Decimal('0')
    daily = net / Decimal(r.consumption_days)
    days_in_window = min(r.consumption_days, (r.reading_date - window_start).days)
    total_value += daily * Decimal(days_in_window)
    total_days += days_in_window
    dailies.append(daily)

  if total_days <= 0:
    return None

  if statistic == LEAK_ESTIMATE_STATISTIC_MAX:
    daily_value = max(dailies)
  else:
    daily_value = total_value / Decimal(total_days)

  consumption = Decimal(str(consumption or 0)).quantize(Decimal('1'), rounding=ROUND_HALF_UP)
  habitual = (daily_value * Decimal(consumption_days)).quantize(Decimal('1'), rounding=ROUND_HALF_UP)
  habitual = max(Decimal('0'), min(habitual, consumption))

  return {
    'years': years_back,
    'statistic': statistic,
    'window_start': window_start,
    'window_end': period_start,
    'readings_count': len(dailies),
    'history_days': total_days,
    'history_consumption': int(total_value.quantize(Decimal('1'), rounding=ROUND_HALF_UP)),
    'daily_value': float(daily_value.quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP)),
    'consumption_days': consumption_days,
    'consumption': int(consumption),
    'habitual_consumption': int(habitual),
    'leak_value': int(consumption - habitual),
  }

READING_ESTIMATE_PERIOD_LAST_READING = 'last_reading'
READING_ESTIMATE_PERIOD_LAST_YEAR = 'last_year'
READING_ESTIMATE_PERIOD_SAME_PERIOD_PREVIOUS_YEAR = 'same_period_previous_year'
READING_ESTIMATE_PERIOD_HISTORIC = 'historic'

READING_ESTIMATE_PERIOD_CHOICES = (
  READING_ESTIMATE_PERIOD_LAST_READING,
  READING_ESTIMATE_PERIOD_LAST_YEAR,
  READING_ESTIMATE_PERIOD_SAME_PERIOD_PREVIOUS_YEAR,
  READING_ESTIMATE_PERIOD_HISTORIC,
)
PERIOD_MONTHS_MAP = {
      'trimestral': 90,
      'semestral': 180,
      'bimestral': 60,
      'quadrimestral': 120,
      'anual': 360,
      'mensual': 30,
  }
READING_ESTIMATE_STATISTIC_MEAN = 'mean'
READING_ESTIMATE_STATISTIC_MEDIAN = 'median'

READING_ESTIMATE_STATISTIC_CHOICES = (
  READING_ESTIMATE_STATISTIC_MEAN,
  READING_ESTIMATE_STATISTIC_MEDIAN,
)

def collect_last_reading_daily_values(supply_point, contract, date):
  """Consum diari de l'última lectura real anterior a `date`."""
  last_reading = Reading.objects.filter(
    supply_point=supply_point, contract=contract, is_control=False, is_active=True,
    reading_date__lt=date, calculated_value__isnull=False, consumption_days__gt=0,
  ).order_by('-reading_date').first()

  if not last_reading:
    return []

  return [Decimal(str(last_reading.calculated_value)) / Decimal(last_reading.consumption_days)]

def collect_last_year_daily_values(supply_point, contract, date):
  """Consum diari de totes les lectures reals de l'últim any anterior a `date`."""
  start_date = date - relativedelta(years=1)
  readings = Reading.objects.filter(
    supply_point=supply_point, contract=contract, is_control=False, is_active=True,
    reading_date__gte=start_date, reading_date__lt=date,
    calculated_value__isnull=False, consumption_days__gt=0,
  )

  return [Decimal(str(r.calculated_value)) / Decimal(r.consumption_days) for r in readings]

def collect_same_period_previous_year_daily_values(supply_point, contract, date):
  """
  Consum diari de la lectura real del mateix mes de l'any anterior (supply_point +
  contract); si no n'hi ha, retrocedeix mes a mes dins l'any anterior.
  """
  reading, _ = get_reading_same_period_previous_year(supply_point, contract, date)
  if not reading:
    return []

  days = reading.consumption_days if reading.consumption_days else 30
  return [Decimal(str(reading.calculated_value)) / Decimal(days)]

def collect_historic_daily_values(contract, month, target_year, offset_days=90):
  """
  Recopila els valors de consum diari de l'històric de ContractConsumption (fins a
  5 anys enrere), cercant per a cada any el mes sol·licitat (o el més proper).
  Mateixa font de dades que get_statistical_daily_avg, però retorna la llista de
  valors sense agregar, per poder-hi aplicar mitjana o mediana.
  """
  if target_year is None:
    target_year = datetime.datetime.now().year

  dailies = []
  month_offsets = [0, -1, 1, -2, 2, -3, 3, -4, 4, -5, 5, -6, 6]

  for y in range(target_year - 5, target_year + 1):
    record_found = None
    for m_off in month_offsets:
      search_month = ((month + m_off - 1) % 12) + 1
      record = ContractConsumption.objects.filter(contract=contract, year=y, period=search_month).first()
      if record:
        record_found = record
        break

    if record_found:
      val = None
      if record_found.daily_consumption is not None:
        val = Decimal(str(record_found.daily_consumption))
      elif record_found.consumption is not None:
        if offset_days > 45:
          val = Decimal(str(record_found.consumption)) / Decimal(str(offset_days))
        else:
          val = Decimal(str(record_found.consumption)) / Decimal('30.44')

      if val is not None:
        dailies.append(val)

  if dailies:
    return dailies

  # Fallback a registres antics sense any 'legacy' o global
  query = ContractConsumption.objects.filter(contract=contract)
  if target_year:
    query = query.filter(Q(year__lte=target_year) | Q(year__isnull=True))

  global_dailies = []
  for r in query.all():
    if r.daily_consumption is not None:
      global_dailies.append(Decimal(str(r.daily_consumption)))
    elif r.consumption is not None:
      if not r.year and offset_days > 45:
        global_dailies.append(Decimal(str(r.consumption)) / Decimal(str(offset_days)))
      else:
        global_dailies.append(Decimal(str(r.consumption)) / Decimal('30.44'))

  return global_dailies

def aggregate_daily_values(values, statistic=READING_ESTIMATE_STATISTIC_MEAN):
  """
  Agrega una llista de Decimal segons l'estadístic triat (mitjana o mediana).
  No es fa servir el modul estandard `statistics` perque aquest projecte te una
  app Django anomenada igual (`statistics.models`/`statistics.views`), que tapa
  el modul de la libreria estandard un cop importada.
  """
  if not values:
    return None

  if statistic == READING_ESTIMATE_STATISTIC_MEDIAN:
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
      return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2

  return sum(values) / len(values)

def get_estimated_reading(
    supply_point, contract, date, batch=None, offset_days=30,
    period=READING_ESTIMATE_PERIOD_SAME_PERIOD_PREVIOUS_YEAR,
    statistic=READING_ESTIMATE_STATISTIC_MEAN, create_reading=True, max_day_limit=None,
):
  """
  Genera/actualitza una lectura estimada. El consum diari es calcula recopilant
  els valors del `period` triat i agregant-los amb l'`statistic` triat:

  Periodes disponibles (READING_ESTIMATE_PERIOD_*):
    - last_reading: només l'última lectura real.
    - last_year: totes les lectures reals de l'últim any.
    - same_period_previous_year: lectura real del mateix mes de l'any anterior
      (retrocedint mes a mes si cal). Comportament anterior per defecte.
    - historic: mitjana/mediana històrica multi-any per mes (ContractConsumption),
      comportament de get_statistical_daily_avg.

  Si el període triat no retorna cap valor (p.ex. contracte nou sense historial),
  es fa servir com a fallback la mitjana multi-anual (2 anys) de totes les
  lectures del contracte, i en última instància el consum mínim configurat
  (ConfigProject 'minimum_consumption').
  """
  if period not in READING_ESTIMATE_PERIOD_CHOICES:
    raise ValueError(f"Periode desconegut: {period}")
  if statistic not in READING_ESTIMATE_STATISTIC_CHOICES:
    raise ValueError(f"Estadístic desconegut: {statistic}")

  fire_usage_tokens = get_fire_usage_tokens()

  try:
    fire_connection_use_type_token = ConfigProject.objects.get(token='fire_connection_use_type_token').value
  except ConfigProject.DoesNotExist:
    fire_connection_use_type_token = 'incendis'

  is_fire_contract = contract and contract.use_type and contract.use_type.token in fire_usage_tokens
  is_fire_connection = supply_point and supply_point.connection and supply_point.connection.use_type and supply_point.connection.use_type.token == fire_connection_use_type_token
  force_zero_consumption = is_fire_contract or is_fire_connection

  no_meter_status = ConfigProject.objects.get(token='token_meter_status_no_meter').value
  is_gauge = supply_point.meter and supply_point.meter.status and supply_point.meter.status.token == no_meter_status

  last_reading = Reading.objects.filter(
    supply_point=supply_point, contract=contract, is_control=False, reading_value__isnull=False
  ).order_by('-reading_date', 'is_close').first()
  existing_reading = Reading.objects.filter(
    supply_point=supply_point, contract=contract, is_control=False
  ).order_by('-reading_date', 'is_close').first()

  read1 = last_reading.reading_value if last_reading and last_reading.reading_value is not None else 0

  period_collectors = {
    READING_ESTIMATE_PERIOD_LAST_READING: lambda: collect_last_reading_daily_values(supply_point, contract, date),
    READING_ESTIMATE_PERIOD_LAST_YEAR: lambda: collect_last_year_daily_values(supply_point, contract, date),
    READING_ESTIMATE_PERIOD_SAME_PERIOD_PREVIOUS_YEAR: lambda: collect_same_period_previous_year_daily_values(supply_point, contract, date),
    READING_ESTIMATE_PERIOD_HISTORIC: lambda: collect_historic_daily_values(contract, date.month, date.year, offset_days),
  }

  # Etiquetes traduïbles (claus de .po a locale/<lang>/LC_MESSAGES/django.po).
  # Es defineixen dins la funció perquè _() s'avaluï amb l'idioma actiu de la petició.
  period_labels = {
    READING_ESTIMATE_PERIOD_LAST_READING: _('última lectura'),
    READING_ESTIMATE_PERIOD_LAST_YEAR: _('últim any'),
    READING_ESTIMATE_PERIOD_SAME_PERIOD_PREVIOUS_YEAR: _('mateix període any anterior'),
    READING_ESTIMATE_PERIOD_HISTORIC: _('històric multianual'),
  }
  statistic_labels = {
    READING_ESTIMATE_STATISTIC_MEAN: _('mitjana'),
    READING_ESTIMATE_STATISTIC_MEDIAN: _('mediana'),
  }
  period_label = period_labels.get(period, period)
  statistic_label = statistic_labels.get(statistic, statistic)

  values = period_collectors[period]()
  daily_avg = aggregate_daily_values(values, statistic)
  source = f"{period_label} / {statistic_label}" if daily_avg is not None else None

  if daily_avg is None:
    daily_avg = get_contract_multiyear_daily_avg(contract, date)
    if daily_avg is not None:
      source = f"{_('mitjana multianual')} ({_('alternativa a')} {period_label})"

  if daily_avg is None:
    min_consumption = ConfigProject.objects.filter(token='minimum_consumption').first()
    monthly_val = Decimal(str(min_consumption.value)) if min_consumption and min_consumption.value else Decimal('6')
    daily_avg = monthly_val / Decimal('30.44')
    source = _('consum mínim')

  if daily_avg < 0:
    daily_avg = Decimal('0')

  final_date = date

  # Mai generar una lectura amb data futura (mateix criteri que get_estimated_reading_minimal_object)
  if max_day_limit and final_date > max_day_limit:
    final_date = max_day_limit

  consumption_days = (final_date - last_reading.reading_date).days if last_reading else offset_days
  if consumption_days <= 0:
    consumption_days = offset_days

  if final_date < contract.created_at.date():
    final_date = contract.created_at.date()

  calc_val = int((daily_avg * Decimal(str(consumption_days))).quantize(Decimal('1'), rounding=ROUND_HALF_UP)) if not force_zero_consumption else 0

  if is_gauge:
    calc_val = int(last_reading.calculated_value) if last_reading and last_reading.calculated_value is not None else 0

  is_new = not (existing_reading and last_reading and existing_reading.id != last_reading.id)

  origin_label = f"{_('Estimada')} ({source})" if not is_gauge else supply_point.meter.status.name

  # Mai una estimada que trepitgi una lectura ja existent a la mateixa data.
  if find_same_date_reading(supply_point, supply_point.meter, contract, final_date,
                            exclude_id=None if is_new else existing_reading.id):
    return None

  if not create_reading:
    return {
      'reading_date': final_date,
      'reading_value': read1,
      'calculated_value': calc_val,
      'consumption_days': consumption_days,
      'is_estimated': not is_gauge,
      'is_active': True,
      'batch': batch,
      'origin': origin_label,
      'source': source,
    }

  if is_new:
    reading = Reading.objects.create(
      supply_point=supply_point,
      contract=contract,
      meter=supply_point.meter,
      reading_date=final_date,
      reading_value=read1,
      calculated_value=calc_val,
      consumption_days=consumption_days,
      is_estimated=not is_gauge,
      is_active=True,
      batch=batch,
      previous_reading=last_reading,
      origin=origin_label,
    )
  else:
    reading = existing_reading
    reading.reading_date = final_date
    reading.reading_value = read1
    reading.calculated_value = calc_val
    reading.consumption_days = consumption_days
    reading.is_estimated = not is_gauge
    reading.batch = batch
    reading.previous_reading = last_reading
    reading.origin = origin_label
    reading.save()

  return reading

def get_estimated_reading_previous_year(supply_point, contract, date, batch=None, offset_days=30, create_reading=True):
  """
  Wrapper de compatibilitat: equivalent a get_estimated_reading amb
  period=same_period_previous_year i statistic=mean (comportament original).
  """
  return get_estimated_reading(
    supply_point, contract, date, batch=batch, offset_days=offset_days,
    period=READING_ESTIMATE_PERIOD_SAME_PERIOD_PREVIOUS_YEAR,
    statistic=READING_ESTIMATE_STATISTIC_MEAN, create_reading=create_reading,
  )

def percent_difference(num1, num2):
  try:
  ### Previous code for relative difference (40 to 80 -> 66%)
    # difference = abs(num1 - num2)
    # average = (num1 + num2) / 2
    # return (difference / average) * 100 if average != 0 else float('inf')
      
  ## Current code for normal percentage change (40 to 80 -> 100%)
    difference = abs(num1 - num2)
    return (difference / num1) * 100 if num1 != 0 else float('inf')

  except Exception as e:
    print(f"Error: {e}")
    return None


def get_copy_target_contracts(supply_point, reading_contract, reading_date):
  """Contractes actius del punt on es copia una lectura nova amb add_to_all."""
  active_contract = ContractStatus.objects.get(token=ConfigProject.objects.get(token='contract_active_token').value)
  contracts = Contract.objects.filter(supply_points__in=[supply_point], status=active_contract)
  if reading_contract:
    contracts = contracts.exclude(id=reading_contract.id)
  # No es copia al contracte de sortida d'un canvi de titular (baixa iniciada amb l'alta
  # nova ja en vigor al punt): la lectura és del titular nou i es facturaria dues vegades.
  from billing.utils.pending_termination_service import outgoing_contract_ids_for_supply_point
  outgoing_ids = outgoing_contract_ids_for_supply_point(supply_point, reading_date)
  if outgoing_ids:
    contracts = contracts.exclude(id__in=outgoing_ids)
  return contracts


def copy_new_reading_to_all(new_reading, has_future_reading):
  contracts = get_copy_target_contracts(new_reading.supply_point, new_reading.contract, new_reading.reading_date)

  for contract in contracts:
    try:
      if not new_reading.is_control:
        previous_reading = Reading.objects.filter(supply_point=new_reading.supply_point, meter=new_reading.meter, reading_date__lt=new_reading.reading_date, is_control=False).order_by('-reading_date').first()
      else:
        previous_reading = None
    except:
      previous_reading = None
      
    reading_copy = Reading.objects.create(
      token=new_reading.token,
      supply_point=new_reading.supply_point,
      reading_date=new_reading.reading_date,
      reading_value=new_reading.reading_value,
      calculated_value=new_reading.calculated_value,
      real_consumption=new_reading.real_consumption,
      leak_value=new_reading.leak_value,
      consumption_days=new_reading.consumption_days,
      origin=new_reading.origin,
      meter=new_reading.meter,
      contract=contract,
      previous_reading=previous_reading,
      is_control=new_reading.is_control,
      is_estimated=new_reading.is_estimated,
    )
    
    if new_reading.estimated_used and new_reading.estimated_used > 0:
      try:
        estimated_bag = EstimatedBag.objects.get(
          supply_point=reading_copy.supply_point, contract=reading_copy.contract)
      except:
        estimated_bag = None
      
      if estimated_bag:
        calculate_estimated_bag(reading_copy.calculated_value, reading_copy.is_estimated, reading_copy, estimated_bag)
    
    if not new_reading.is_control:
      future_reading = Reading.objects.filter(
        supply_point=new_reading.supply_point, meter=new_reading.meter, 
        reading_date__gt=new_reading.reading_date, is_control=False, is_initial=False).order_by('reading_date').first()
      if future_reading:
        future_reading.previous_reading = reading_copy
        future_reading.save()
        
    if new_reading.is_estimated and not has_future_reading:
      try:
        estimated_bag = EstimatedBag.objects.get(
          supply_point=reading_copy.supply_point, contract=reading_copy.contract)
        estimated_bag.total_consumption += reading_copy.calculated_value
        estimated_bag.save()
        EstimatedBagMovement.objects.create(
            token=uuid.uuid4(),
            estimated_bag=estimated_bag,
            movement_date=reading_copy.reading_date,
            reading=reading_copy,
            amount=reading_copy.calculated_value,
            is_positive=True
        )
      except:
          pass


def recalculate_estimated_readings(reading_ids):
  """
  Recalculates estimated readings by re-running the estimation algorithm.
  Updates calculated_value, reading_value, consumption and the estimated bag movements.
  Returns a list of updated Reading objects.
  """
  PERIOD_MONTHS_MAP = {
    'trimestral': 90,
    'semestral': 180,
    'bimestral': 60,
    'quadrimestral': 120,
    'anual': 360,
    'mensual': 30,
  }

  no_meter_status = ConfigProject.objects.get(token='token_meter_status_no_meter').value

  fire_usage_tokens = get_fire_usage_tokens()

  try:
    fire_connection_use_type_token = ConfigProject.objects.get(token='fire_connection_use_type_token').value
  except ConfigProject.DoesNotExist:
    fire_connection_use_type_token = 'incendis'

  readings = Reading.objects.filter(id__in=reading_ids, is_active=True, is_estimated=True).select_related(
    'supply_point', 'contract', 'meter', 'previous_reading',
    'supply_point__meter', 'supply_point__meter__status',
    'contract__use_type', 'supply_point__connection', 'supply_point__connection__use_type',
    'supply_point__route_position__route__biller',
    'supply_point__route_position__route__biller',
  )

  updated_readings = []

  for reading in readings:
    supply_point = reading.supply_point
    contract = reading.contract

    if not supply_point or not contract:
      continue

    try:
      biller = effective_route(supply_point).biller
      offset_days = PERIOD_MONTHS_MAP.get(biller.period_type, 90) if biller else 90
    except Exception:
      offset_days = 90

    is_fire_contract = contract.use_type and contract.use_type.token in fire_usage_tokens
    is_fire_connection = (supply_point.connection and supply_point.connection.use_type
                          and supply_point.connection.use_type.token == fire_connection_use_type_token)
    force_zero_consumption = is_fire_contract or is_fire_connection

    is_gauge = (supply_point.meter and supply_point.meter.status
                and supply_point.meter.status.token == no_meter_status)

    daily_avg = get_statistical_daily_avg(
      contract, reading.reading_date.month,
      target_year=reading.reading_date.year,
      offset_days=offset_days
    )
    if daily_avg is None:
      min_consumption = ConfigProject.objects.filter(token='minimum_consumption').first()
      monthly_val = Decimal(str(min_consumption.value)) if min_consumption and min_consumption.value else Decimal('6')
      daily_avg = monthly_val / Decimal('30.44')
    if daily_avg < 0:
      daily_avg = Decimal('0')

    consumption_days = reading.consumption_days or offset_days

    if is_gauge:
      previous = reading.previous_reading
      new_calc_val = int(previous.calculated_value) if previous and previous.calculated_value is not None else 0
    elif force_zero_consumption:
      new_calc_val = 0
    else:
      average_to_add = daily_avg * Decimal(str(consumption_days))
      new_calc_val = int(average_to_add.quantize(Decimal('1'), rounding=ROUND_HALF_UP))

    old_calc_val = int(reading.calculated_value) if reading.calculated_value is not None else 0

    if new_calc_val == old_calc_val:
      updated_readings.append(reading)
      continue

    delta = new_calc_val - old_calc_val
    reading.calculated_value = new_calc_val

    # Update reading_value for estimated readings: it reflects the previous reading's value
    if reading.previous_reading and reading.previous_reading.reading_value is not None:
      reading.reading_value = reading.previous_reading.reading_value

    reading.save()

    # Update estimated bag and its movement
    try:
      estimated_bag = EstimatedBag.objects.get(supply_point=supply_point, contract=contract)
      estimated_bag.total_consumption += delta
      estimated_bag.save()

      movement = EstimatedBagMovement.objects.filter(reading=reading, is_positive=True).first()
      if movement:
        movement.amount = new_calc_val
        movement.save()
      else:
        EstimatedBagMovement.objects.create(
          token=uuid.uuid4(),
          estimated_bag=estimated_bag,
          movement_date=reading.reading_date,
          reading=reading,
          amount=new_calc_val,
          is_positive=True
        )
    except EstimatedBag.DoesNotExist:
      pass

    updated_readings.append(reading)

  return updated_readings


def calculate_estimated_bag(calculated_value, is_estimated, new_reading, estimated_bag):
  cal_value = calculated_value
  if is_estimated:
      try:
          estimated_bag.total_consumption += cal_value
          estimated_bag.save()
          EstimatedBagMovement.objects.create(
              token=uuid.uuid4(),
              estimated_bag=estimated_bag,
              movement_date=new_reading.reading_date,
              reading=new_reading,
              amount=new_reading.calculated_value,
              is_positive=True
          )
      except:
          pass
  else:
      bag_amount = estimated_bag.total_consumption
      try:
          if bag_amount > 0:
              total_used = 0
              if bag_amount > cal_value:
                  total_used = cal_value
              else:
                  total_used = bag_amount
              if total_used > 0:
                  estimated_bag.total_consumption -= total_used
                  estimated_bag.save()
                  EstimatedBagMovement.objects.create(
                      token=uuid.uuid4(),
                      estimated_bag=estimated_bag,
                      movement_date=new_reading.reading_date,
                      reading=new_reading,
                      amount=total_used,
                      is_positive=False
                  )
                  new_reading.estimated_used = total_used
                  new_reading.save()
      except:
          pass

def _resolve_copy_previous_reading(copy, source, new_previous):
  """
  Previous reading for a copy being replaced along with its source reading:
  the same one when both shared it, otherwise the copy's own reading on the same
  date as the source's new previous reading (or its current one).
  """
  if copy.previous_reading_id == source.previous_reading_id:
    return new_previous
  if new_previous is None or new_previous.id == source.previous_reading_id:
    return copy.previous_reading
  match = Reading.objects.filter(
    contract=copy.contract,
    meter_id=new_previous.meter_id,
    reading_date=new_previous.reading_date,
    is_control=False,
    is_active=True,
  ).exclude(id=copy.id).first()
  return match or copy.previous_reading


def _replace_reading_copy_group(reading, new_reading, user, skip_ids=()):
  """
  Replicates the modification of `reading` (already replaced by `new_reading`)
  on the rest of its copy group: each linked reading is replaced the same way,
  keeping its own contract, supply point and previous reading, and the new
  readings stay linked to each other via copied_from.
  """
  related = list(get_reading_copy_group(reading).exclude(id__in=list(skip_ids)))
  if not related:
    return []

  new_reading.refresh_from_db()
  root = get_reading_copy_group_root(reading)
  replacements = {reading.id: new_reading}
  unchanged = []

  for copy in related:
    copy_previous = _resolve_copy_previous_reading(copy, reading, new_reading.previous_reading)
    calculated_value = get_copy_calculated_value(
      copy_previous, new_reading.reading_value, new_reading.calculated_value, new_reading.previous_reading
    )
    if copy_previous and copy_previous.reading_date and new_reading.reading_date:
      consumption_days = (new_reading.reading_date - copy_previous.reading_date).days
    else:
      consumption_days = new_reading.consumption_days

    if (
      copy.reading_value == new_reading.reading_value and
      (copy.leak_value or 0) == (new_reading.leak_value or 0) and
      copy.reading_date == new_reading.reading_date and
      copy.meter_id == new_reading.meter_id and
      copy.calculated_value == calculated_value and
      copy.previous_reading_id == (copy_previous.id if copy_previous else None)
    ):
      unchanged.append(copy)
      continue

    estimated_used = copy.estimated_used
    available = (calculated_value or 0) - (new_reading.leak_value or 0)
    if estimated_used and estimated_used > available:
      estimated_used = max(available, 0)

    new_copy = Reading.objects.create(
      token=new_reading.token,
      batch=new_reading.batch if copy.batch_id == reading.batch_id else copy.batch,
      contract=copy.contract,
      supply_point=copy.supply_point,
      meter=new_reading.meter,
      estimated_used=estimated_used,
      reading_date=new_reading.reading_date,
      reading_value=new_reading.reading_value,
      leak_value=new_reading.leak_value,
      calculated_value=calculated_value,
      consumption_days=consumption_days,
      real_consumption=calculated_value,
      origin=new_reading.origin,
      is_close=copy.is_close,
      is_active=True,
      is_control=False,
      previous_reading=copy_previous,
    )
    copy.is_control = True
    copy.save()
    og_copy = copy.original_readings.first() or copy
    og_copy.modified_readings.add(new_copy)
    LogReadingChange.objects.create(
      contract=copy.contract,
      meter=new_reading.meter,
      user=user,
      reading_date=copy.reading_date,
      previous_value=copy.reading_value,
      current_value=new_reading.reading_value,
      observation="Modificació de lectura (lectura enllaçada)"
    )
    for contract_termination in copy.contract_termination_requests.all():
      contract_termination.readings.remove(copy)
      contract_termination.readings.add(new_copy)

    if new_copy.calculated_value is not None and new_copy.calculated_value < 0:
      try:
        alert_token = ConfigProject.objects.get(token='reading_alert_negative').value
        new_copy.alert = ReadingAlert.objects.get(token=alert_token)
        new_copy.alert_notes = new_copy.alert.name
        new_copy.save(update_fields=['alert', 'alert_notes'])
      except Exception:
        pass

    replacements[copy.id] = new_copy

  # Keep the group linked to its current original: the replacement of the root
  # when it was replaced, otherwise the root itself.
  new_root = replacements.get(root.id) or root
  for member in list(replacements.values()) + unchanged:
    target_id = None if member.id == new_root.id else new_root.id
    if member.copied_from_id != target_id:
      member.copied_from_id = target_id
      member.save(update_fields=['copied_from'])

  return [r for r in replacements.values() if r.id != new_reading.id]


def _pending_batch_for_manual_reading(meter, reading_date, is_estimated=False, is_close=False):
  """Lot obert de lectura manual per a una lectura entrada sense lot (None si no toca)."""
  if is_estimated or is_close:
    return None
  from lecturapp.utils.batch_scope_service import pending_manual_batch_for_reading
  return pending_manual_batch_for_reading(meter, reading_date)


def find_overlapping_modified_readings(readings_data, readings_to_update, readings_to_delete=None):
  """
  Dates de les lectures noves o amb la data canviada de "modificar lectures" que
  trepitgen una altra lectura (mateix punt, contracte i comptador i mateixa data), ja
  sigui una del mateix desat o una de la base de dades que no se substitueix ni s'esborra.
  Les lectures de control, inicials i de tancament no compten, i una lectura que ja
  tenia aquesta data no es considera nova (no es bloqueja l'edició de dades antigues).
  """
  # Només les lectures esborrades queden fora de la cerca: una lectura de readings_to_update que
  # no porta cap element al desament no es substitueix i continua activa. Les que sí que hi
  # van estan representades pel seu element (payload_ids).
  replaced_ids = {str(i) for i in (readings_to_delete or [])}
  payload_ids = {str(item.get('id')) for data in readings_data for item in data.get('readings', []) if item.get('id')}
  existing = {str(r.id): r for r in Reading.objects.filter(id__in=[i for i in payload_ids if i.lstrip('-').isdigit() and int(i) > 0])}
  conflicts = set()

  def counts(item):
    return (
      not item.get('is_control') and not item.get('is_initial') and not item.get('is_close')
      and item.get('reading_date') and item.get('reading_value') not in (None, '')
    )

  for data in readings_data:
    items = [item for item in data.get('readings', []) if counts(item)]
    for item in items:
      current = existing.get(str(item.get('id')))
      if current and str(current.reading_date) == str(item['reading_date']):
        continue
      key = (str(item.get('meter_id')), str(item['reading_date']))
      same_payload = [
        other for other in items
        if other is not item and (str(other.get('meter_id')), str(other['reading_date'])) == key
      ]
      in_db = Reading.objects.filter(
        supply_point_id=data.get('supply_point_id'),
        contract_id=data.get('contract_id'),
        meter_id=item.get('meter_id') or None,
        reading_date=item['reading_date'],
        is_control=False, is_initial=False, is_close=False, is_active=True,
        reading_value__isnull=False,
      ).exclude(id__in=[int(i) for i in replaced_ids | payload_ids if str(i).isdigit()])
      if same_payload or in_db.exists():
        conflicts.add(str(item['reading_date']))

  conflicts.update(_find_copy_recipient_overlaps(readings_data, readings_to_delete, payload_ids, existing))
  return sorted(conflicts)


def _find_copy_recipient_overlaps(readings_data, readings_to_delete, payload_ids, existing):
  """
  Dates que acabarien duplicades en altres contractes quan el desament copia o replica una
  lectura: les lectures noves amb add_to_all es creen a tots els contractes actius del
  comptador, i les modificades es repliquen al seu grup de còpies (copied_from). Es comprova
  l'estat resultant de cada destinatari abans de qualsevol escriptura.
  """
  deleted_ids = {int(i) for i in (readings_to_delete or []) if str(i).isdigit()}
  conflicts = set()

  def has_reading(contract_id, meter_id, reading_date, exclude_ids=()):
    return Reading.objects.filter(
      contract_id=contract_id, meter_id=meter_id or None, reading_date=reading_date,
      is_control=False, is_initial=False, is_close=False, is_active=True,
      reading_value__isnull=False,
    ).exclude(id__in=list(deleted_ids) + list(exclude_ids)).exists()

  active_token = ConfigProject.objects.filter(token='contract_active_token').values_list('value', flat=True).first()
  payload_int_ids = {int(i) for i in payload_ids if str(i).lstrip('-').isdigit() and int(i) > 0}

  for data in readings_data:
    for item in data.get('readings', []):
      if item.get('is_control') or item.get('is_initial') or item.get('is_close'):
        continue
      if not item.get('reading_date') or item.get('reading_value') in (None, ''):
        continue
      item_id = str(item.get('id', ''))
      current = existing.get(item_id)
      if current is None:
        # Lectura nova: amb add_to_all es crea a la resta de contractes actius del comptador.
        if not item.get('add_to_all') or not item.get('meter_id') or not active_token:
          continue
        recipients = Contract.objects.filter(
          supply_points__meter__id=item['meter_id'], status__token=active_token,
        ).exclude(id=data.get('contract_id')).distinct()
        for recipient in recipients:
          if has_reading(recipient.id, item['meter_id'], item['reading_date']):
            conflicts.add(str(item['reading_date']))
      elif str(current.reading_date) != str(item['reading_date']):
        # Data canviada: es replica a les còpies que no tenen element propi al desament.
        for copy in get_reading_copy_group(current).exclude(id__in=payload_int_ids):
          if has_reading(copy.contract_id, item.get('meter_id'), item['reading_date'], exclude_ids=[copy.id]):
            conflicts.add(str(item['reading_date']))
  return conflicts


# Marge de check_billing_period: una lectura és massa propera si és a menys del 80 % del període.
BILLING_PERIOD_MIN_FRACTION_GAP = 0.2


def find_too_close_modified_readings(readings_data, readings_to_update, readings_to_delete=None):
  """
  Dates de lectures noves o amb la data canviada de "modificar lectures" massa properes a
  la lectura anterior o a la següent: mateix criteri que check_billing_period (afegir una
  lectura): a menys del 80 % del període del facturador. Només compten les lectures normals del mateix punt,
  contracte i comptador; les de control, inicials, de tancament i la de la baixa no.
  """
  # Com a find_overlapping_modified_readings: només les esborrades queden fora de la cerca.
  replaced_ids = {int(i) for i in (readings_to_delete or []) if str(i).isdigit()}
  payload_ids = {int(item['id']) for data in readings_data for item in data.get('readings', []) if str(item.get('id', '')).isdigit()}
  existing = {r.id: r for r in Reading.objects.filter(id__in=payload_ids)}

  def counts(item):
    return (
      not item.get('is_control') and not item.get('is_initial') and not item.get('is_close')
      and item.get('reading_date') and item.get('reading_value') not in (None, '')
    )

  def as_date(value):
    return value if isinstance(value, datetime.date) else datetime.date.fromisoformat(str(value)[:10])

  too_close = set()
  for data in readings_data:
    # El facturador és el del punt que es modifica, no el predeterminat del contracte.
    supply_point = SupplyPoint.objects.filter(id=data.get('supply_point_id')).first()
    try:
      route = effective_route(supply_point) if supply_point else None
      biller = route.biller if route else None
    except Exception:
      biller = None
    # Sense facturador (o amb una periodicitat desconeguda) es compta un trimestre, com
    # fan l'estimació i el control d'afegir lectures.
    period_days = {
      'trimestral': 90, 'semestral': 180, 'bimestral': 60,
      'quadrimestral': 120, 'anual': 360, 'mensual': 30,
    }.get(biller.period_type, 90) if biller else 90
    terminated_ids = set(
      Reading.objects.filter(contract_id=data.get('contract_id'), contract_termination_requests__isnull=False)
      .values_list('id', flat=True)
    )

    items = [item for item in data.get('readings', []) if counts(item)]
    for meter_id in {str(item.get('meter_id')) for item in items}:
      meter_items = [item for item in items if str(item.get('meter_id')) == meter_id]
      # Les lectures de la baixa no compten ni com a candidates ni com a veïnes.
      def is_terminated(item):
        item_id = item.get('id')
        return str(item_id).isdigit() and int(item_id) in terminated_ids
      points = [(as_date(item['reading_date']), item) for item in meter_items if not is_terminated(item)]
      excluded = replaced_ids | payload_ids | terminated_ids
      db_readings = Reading.objects.filter(
        supply_point_id=data.get('supply_point_id'), contract_id=data.get('contract_id'),
        meter_id=meter_id if meter_id not in ('None', '') else None,
        is_control=False, is_initial=False, is_close=False, is_active=True,
        reading_value__isnull=False,
      ).exclude(id__in=excluded)
      points += [(r.reading_date, None) for r in db_readings]
      points.sort(key=lambda p: p[0])
      dates = [p[0] for p in points]

      for index, (reading_date, item) in enumerate(points):
        if item is None:
          continue
        current = existing.get(int(item['id'])) if str(item.get('id', '')).isdigit() else None
        if current and str(current.reading_date) == str(item['reading_date']):
          continue
        if current and current.id in terminated_ids:
          continue
        for other_index in (index - 1, index + 1):
          if other_index < 0 or other_index >= len(points):
            continue
          other_date = dates[other_index]
          days = abs((reading_date - other_date).days)
          if (period_days - days) / period_days > BILLING_PERIOD_MIN_FRACTION_GAP:
            too_close.add(str(reading_date))
  return sorted(too_close)


def modify_existing_readings(readings_data, readings_to_update, readings_to_delete=None, user=None):

  # El servidor imposa que cap lectura en trepitgi una altra, encara que el frontend
  # no ho hagi detectat (p. ex. en canviar la data d'una lectura ja afegida al bloc).
  overlaps = find_overlapping_modified_readings(readings_data or [], readings_to_update, readings_to_delete)
  if overlaps:
    return Response(
      {'error': _('Hi ha lectures que trepitgen una altra lectura amb la mateixa data: %(dates)s.') % {'dates': ', '.join(overlaps)}, 'status': 'error'},
      status=status.HTTP_400_BAD_REQUEST,
    )
  too_close = find_too_close_modified_readings(readings_data or [], readings_to_update, readings_to_delete)
  if too_close:
    return Response(
      {'error': _('Hi ha lectures massa properes a una altra dins el mateix període: %(dates)s.') % {'dates': ', '.join(too_close)}, 'status': 'error'},
      status=status.HTTP_400_BAD_REQUEST,
    )

  # Una lectura de tancament d'una baixa no es pot passar a control: la baixa
  # quedaria vinculada a una lectura que la facturació de baixa no fa servir.
  to_mark_control_ids = {
    item.get('id')
    for data in readings_data
    for item in data.get('readings', [])
    if item.get('id') and item.get('is_control', False)
  }
  if to_mark_control_ids:
    blocked_by_termination = Reading.objects.filter(
      id__in=to_mark_control_ids, is_control=False, contract_termination_requests__is_active=True,
    ).exists()
    if blocked_by_termination:
      return Response(
        {'error': _("No es pot marcar com a control una lectura de tancament d'una baixa."), 'status': 'error'},
        status=status.HTTP_400_BAD_REQUEST,
      )

  if readings_to_delete:
    Reading.objects.filter(id__in=readings_to_delete).update(is_active=False, is_control=True, batch=None, billing=None)
    
  # We don't mark all as control at the beginning anymore, we'll do it selectively.
  # readings = Reading.objects.filter(id__in=readings_to_update)
  # readings.update(is_control=True)
  
  # readings to update should not have ids in readings_to_delete
  
  readings_cache = {r.id: r for r in Reading.objects.filter(id__in=readings_to_update)}
  active_contract = ConfigProject.objects.get(token='contract_active_token').value
  # Screen id (existing id or negative temporary id, as str) -> reading that
  # replaces it in this save, so later readings can chain to it.
  replaced = {}

  for data in readings_data:
    print("\ndata", data)
    supply_point_id = data.get('supply_point_id')
    contract_id = data.get('contract_id')
    bag_to_maintain = data.get('bag_to_maintain')
    readings_list = data.get('readings', [])
    supply_point = SupplyPoint.objects.get(id=supply_point_id)
    contract = Contract.objects.get(id=contract_id)
    
    estimated_from_readings = 0
    current_meter_id = supply_point.meter.id if supply_point.meter else None
    try:
      estimated_bag = EstimatedBag.objects.get(supply_point=supply_point, contract__id=contract_id)
    except:
      estimated_bag = None

    for reading_item in sorted(readings_list, key=lambda x: (x['reading_date'], str(x.get('meter_id')) == str(current_meter_id))):
        # print("reading_item", reading_item)
        
        reading_id = reading_item.get('id')
        reading_date = reading_item.get('reading_date')
        reading_value = reading_item.get('reading_value')
        leak_value = reading_item.get('leak_value')
        calculated_value = reading_item.get('calculated_value')
        origin = reading_item.get('origin')
        reading_batch_id = reading_item.get('batch_id')
        meter_id = reading_item.get('meter_id')
        consumption_days = reading_item.get('consumption_days')
        is_control = reading_item.get('is_control', False)
        is_estimated = reading_item.get('is_estimated', False)
        is_initial = reading_item.get('is_initial', False)
        estimated_used = reading_item.get('estimated_used', None)
        block_estimate_correction = reading_item.get('block_estimate_correction', False)
        
        add_to_all = reading_item.get('add_to_all', False)
        print("\n")
        print("reading_id", reading_id)
        print("calculated_value", calculated_value)
        try:
          batch = ReadingBatch.objects.get(id=reading_batch_id)
        except:
          batch = None
        own_reading = readings_cache.get(reading_id) if reading_id else None
        if is_control:
          previous_reading, previous_from_screen = None, True
        else:
          previous_reading, previous_from_screen = _resolve_modified_previous_reading(
            reading_item, contract_id, supply_point_id, own_reading, replaced,
          )

        try:
          meter = Meter.objects.get(id=meter_id)
        except:
          meter = None
        
        new_reading = None
        if reading_id and reading_id in readings_cache:
            reading = readings_cache[reading_id]
            if reading.is_control:
              continue
            # Check for value changes (reading, leak)
            # We use strings for comparison to handle potential decimal/int edge cases from JSON
            val_changed = (
                str(float(reading.reading_value if reading.reading_value != None else -1)) != str(float(reading_value if reading_value else 0)) or
                str(float(reading.leak_value or 0)) != str(float(leak_value or 0)) or 
                str(float(reading.consumption_days or 0)) != str(float(consumption_days or 0)) or 
                str(reading.reading_date) != str(reading_date) or 
                (reading.is_estimated and not is_estimated) or 
                str(float(reading.meter.id)) != str(float(meter_id)) or 
                str(float(reading.calculated_value)) != str(float(calculated_value)) or
                (reading.estimated_used != 0 and block_estimate_correction) or
                (
                  float(reading.estimated_used or 0) != float(estimated_used or 0) and 
                  ((reading.estimated_used != 0 and reading.estimated_used != None) or (float(estimated_used or 0) != 0 and float(estimated_used or 0) != None))
                  )
            )

            # Marcar com a control només desa la marca: el frontend posa a 0 els dies de
            # consum de la lectura de control, i això no s'ha de tractar com una modificació
            # (crearia una còpia normal i deixaria l'original com a control amagat).
            if is_control:
              val_changed = False

            if val_changed:
                # reading.reading_date = reading_date
                if block_estimate_correction:
                  estimated_used = 0
                if not block_estimate_correction and estimated_used == 0:
                  estimated_used = None
                calculated_int = int(float(calculated_value or 0))
                leak_int = int(float(leak_value or 0))
                if estimated_used and int(float(estimated_used) )> (calculated_int - (leak_int or 0)):
                  estimated_used = calculated_int - (leak_int or 0)
                if not previous_from_screen:
                  consumption_days = _consumption_days_from_previous(reading_date, previous_reading, consumption_days)

                contract_terminations = reading.contract_termination_requests.all()
                
                new_reading = Reading.objects.create(
                    token=f"{supply_point.meter.code}/MOD",
                    batch=batch or _pending_batch_for_manual_reading(
                      meter, reading_date, is_estimated=is_estimated, is_close=reading.is_close,
                    ),
                    contract=reading.contract,
                    supply_point=reading.supply_point,
                    meter=meter,
                    estimated_used=estimated_used,
                    reading_date=reading_date,
                    reading_value=reading_value,
                    leak_value=leak_value if leak_value else 0,
                    calculated_value=calculated_value,
                    consumption_days=consumption_days,
                    real_consumption=calculated_value,
                    origin=origin,
                    is_close=reading.is_close,
                    is_active=True,
                    is_control=False, 
                    previous_reading=previous_reading
                )
                replaced[str(reading_id)] = new_reading
                reading.is_control = True
                if reading.original_readings and reading.original_readings.count() > 0:
                  og_reading = reading.original_readings.first()
                else:
                  og_reading = reading
                og_reading.modified_readings.add(new_reading)
                reading.save()
                og_reading.save()
                LogReadingChange.objects.create(
                    contract=reading.contract,
                    meter=meter,
                    user=user,
                    reading_date=reading.reading_date,
                    previous_value=reading.reading_value,
                    current_value=reading_value,
                    observation="Modificació de lectura"
                )
                
                if contract_terminations and contract_terminations.count() > 0:
                  for contract_termination in contract_terminations:
                    if contract_termination.readings.filter(id=reading_id).exists():
                      contract_termination.readings.remove(reading)
                      contract_termination.readings.add(new_reading)
                      contract_termination.save()

                _replace_reading_copy_group(reading, new_reading, user, skip_ids=readings_cache.keys())

            else:
              # Unchanged reading: if it chains to another previous reading now
              # (it had none, or it was replaced or deleted), keep the days
              # consistent in place instead of creating a modification.
              if (
                previous_reading is not None and
                not previous_from_screen and
                reading.previous_reading_id != previous_reading.id
              ):
                reading.consumption_days = _consumption_days_from_previous(
                  reading.reading_date, previous_reading, reading.consumption_days,
                )
              if not is_control:
                # En desar només la marca de control es conserva la lectura anterior
                # (la factura ja generada hi pot apuntar).
                reading.previous_reading = previous_reading
              reading.is_control = is_control
              reading.origin = origin
              reading.batch = batch if not is_control else None
              if reading.is_control:
                reading.batch = None
              reading.save()
                
        else:
            # New reading (no ID or not in update list)
            if add_to_all:
              contracts = Contract.objects.filter(supply_points__meter__id=meter.id, status__token=active_contract)
            else:
              contracts = [contract]
            
            if not is_control and not previous_from_screen:
              consumption_days = _consumption_days_from_previous(reading_date, previous_reading, consumption_days)
            if batch is None and not is_control and not is_initial:
              # Un sol cop per lectura: amb add_to_all, la de cada contracte va al mateix lot
              batch = _pending_batch_for_manual_reading(meter, reading_date, is_estimated=is_estimated)
            for cr in contracts:
              new_cal_value = calculated_value
              if cr.id == contract.id:
                cr_prev_reading = previous_reading
              else:
                try:
                  cr_prev_reading = Reading.objects.get(
                    contract__id=cr.id,
                    reading_date=previous_reading.reading_date,
                    is_control=False,
                    meter__id=meter_id,
                  )
                except:
                  cr_prev_reading = Reading.objects.filter(
                    contract__id=cr.id,
                    is_control=False,
                    meter__id=meter_id,
                  ).order_by('-reading_date').first()
                  if not cr_prev_reading:
                    continue
                  new_cal_value = reading_value - cr_prev_reading.reading_value
              
              
              created_reading = Reading.objects.create(
                  token=f"{supply_point.meter.code}",
                  batch=batch if not is_control else None,
                  contract=cr,
                  supply_point=cr.supply_points.filter(meter__id=supply_point.meter.id).first(),
                  meter=meter,
                  reading_date=reading_date,
                  reading_value=reading_value,
                  leak_value=leak_value,
                  calculated_value=new_cal_value,
                  consumption_days=consumption_days,
                  real_consumption=calculated_value,
                  origin=origin,
                  is_initial=is_initial,
                  is_estimated=is_estimated,
                  is_active=True,
                  is_control=is_control,
                  previous_reading=cr_prev_reading if not is_control else None,
              )
              LogReadingChange.objects.create(
                  contract=cr,
                  meter=meter,
                  user=user,
                  reading_date=reading_date,
                  previous_value=cr_prev_reading.reading_value if cr_prev_reading else None,
                  current_value=reading_value,
                  observation=f"Creació de lectura (Origen: {origin or 'Manual'})"
              )
              if is_estimated:
                estimated_from_readings += new_cal_value
                if estimated_bag:
                  EstimatedBagMovement.objects.create(
                    token=uuid.uuid4(),
                    estimated_bag=estimated_bag,
                    movement_date=datetime.datetime.now().date(),
                    reading=created_reading,
                    amount=new_cal_value,
                    is_positive=True
                  )
                
              print("created_reading", created_reading)
              if created_reading.contract.id == contract.id:
                new_reading = created_reading
                if reading_id not in (None, ''):
                  replaced[str(reading_id)] = created_reading
                print("new_reading", new_reading)
        
        if new_reading and new_reading.calculated_value and int(float(new_reading.calculated_value)) < 0:
            original_calc = new_reading.calculated_value
            try:
                alert_token = ConfigProject.objects.get(token='reading_alert_negative').value
                new_reading.alert = ReadingAlert.objects.get(token=alert_token)
                new_reading.alert_notes = new_reading.alert.name
                new_reading.save(update_fields=['alert', 'alert_notes'])
            except:
                pass
    try:
      if estimated_bag:
        if float(estimated_bag.total_consumption) > 0:
          EstimatedBagMovement.objects.create(
            token=uuid.uuid4(),
            estimated_bag=estimated_bag,
            movement_date=datetime.datetime.now().date(),
            reading=None,
            amount=estimated_bag.total_consumption,
            is_positive=False
          )
        estimated_bag.total_consumption = bag_to_maintain
        estimated_bag.save()
        extra_consumption = int(float(bag_to_maintain) - float(estimated_from_readings))
        if extra_consumption != 0:
          EstimatedBagMovement.objects.create(
            token=uuid.uuid4(),
            estimated_bag=estimated_bag,
            movement_date=datetime.datetime.now().date(),
            reading=None,
            amount=abs(extra_consumption),
            is_positive=extra_consumption > 0
          )
    except Exception as e:
      raise e
  return Response({'status': 'ok'}, status=status.HTTP_200_OK)

def find_same_date_reading(supply_point, meter, contract, reading_date, exclude_id=None):
  """
  Lectura real ja existent amb la mateixa data per al mateix punt, comptador i contracte.
  Una lectura nova mai pot trepitjar-la (check_billing_period només mira les anteriors i
  les posteriors, no la mateixa data). Els controls i les lectures esborrades no compten.
  """
  if not reading_date or not supply_point:
    return None
  readings = Reading.objects.filter(
    supply_point=supply_point,
    meter=meter,
    contract=contract,
    reading_date=reading_date,
    is_control=False,
    is_active=True,
    reading_value__isnull=False,
  )
  if exclude_id:
    readings = readings.exclude(id=exclude_id)
  return readings.first()


def check_billing_period(reading_date, supply_point, meter, contract, previous_reading, is_termination=False):
  """ 
  if closest related billing period to this reading, check previous reading and
  if previous reading is in same period by at least 80% of period, 
  example reading 2026-01-01, previous reading 2025-12-01, period 90 days, 
  previous reading is in same period by at least 80% of period, do not allow new reading
  example 2 reading 2026-01-01, previous reading 2025-10-20, period 90 days, 
  previous reading is not in same period by at least 80% of period, allow new reading
  return True -> allow to add reading OR overwrite reading
  """
  
  PERIOD_MONTHS_MAP = {
      'trimestral': 90,
      'semestral': 180,
      'bimestral': 60,
      'quadrimestral': 120,
      'anual': 360,
      'mensual': 30,
  }
  
  if is_termination:
    return True

  # Si la lectura anterior és la primera d'un comptador nou (la seva anterior és un
  # tancament per canvi de comptador, no cal que sigui is_initial), no hi ha període
  # facturat que trepitgem: no es comprova la proximitat amb l'anterior. La comprovació
  # amb la lectura següent es manté.
  previous_is_after_meter_change = bool(
    previous_reading and previous_reading.previous_reading_id and previous_reading.previous_reading.is_close
  )
  
  previous_readings = Reading.objects.filter(
    supply_point=supply_point,
    meter=meter,
    reading_date__lt=reading_date,
    is_control=False,
    is_initial=False,
    contract=contract,
  )
  
  try:
    next_reading = Reading.objects.filter(
      supply_point=supply_point,
      meter=meter,
      reading_date__gt=reading_date,
      is_control=False,
      contract=contract,
    ).order_by('reading_date').first()
  except:
    next_reading = None
  
  if not previous_readings or previous_readings.count() == 0:
    print("no previous readings found")
    return True
  
  # readings_have_period = any(reading.billing.biller for reading in previous_readings if reading.billing)
  # if not readings_have_period:
  #   print("readings do not have period")
  #   return True
  
  # Un punt sense ruta (o sense facturador) compta un trimestre, com l'estimació.
  route = effective_route(supply_point)
  biller = route.biller if route else None
  billing_period_days = PERIOD_MONTHS_MAP.get(biller.period_type, 90) if biller else 90
  
  reading_date = reading_date
  prev_reading_date = previous_reading.reading_date
  next_reading_date = next_reading.reading_date if next_reading else None
  
  days_difference = (reading_date - prev_reading_date).days
  next_days_difference = (next_reading_date - reading_date).days if next_reading and next_reading_date else None
  # print("days_difference", days_difference)
  
  if not previous_is_after_meter_change and (billing_period_days-days_difference)/billing_period_days > 0.2:
    # print("reading is within previous period")
    return False
  
  if next_reading and next_reading_date and ((billing_period_days-next_days_difference)/billing_period_days > 0.2):
    return False
  
  return True