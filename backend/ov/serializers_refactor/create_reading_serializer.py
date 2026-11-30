import math
from decimal import Decimal

from django.utils import timezone

from billing.models import Reading
from billing.utils.reading_service import check_billing_period
from contract.models import Contract
from service.models import Meter, SupplyPoint
from rest_framework import serializers
from coredata.utils.name_utils import generate_token

"""
{
"reading_at": "YYYY-mm-dd",
"contract": "<contract_token>",
"meter": "<meter_code>",
"reading": <reading_value>
}
"""

# Màxim de Reading.reading_value (Decimal 10,2)
MAX_READING_VALUE = 10**8


class CreateReadingSerializer(serializers.Serializer):
    reading_at = serializers.DateField(
        format="%Y-%m-%d", input_formats=["%Y-%m-%d"], required=True
    )
    contract = serializers.SlugRelatedField(
        slug_field="token", queryset=Contract.objects.all(), required=True
    )
    meter = serializers.CharField(required=True, trim_whitespace=False)
    reading = serializers.FloatField(required=True)

    def validate_reading(self, value):
        # Reading.reading_value és un Decimal(10, 2): ha passa d'aquí, la base de dades falla.
        if not math.isfinite(value) or value < 0 or value >= MAX_READING_VALUE:
            raise serializers.ValidationError("The reading is out of range.")
        return value

    def validate_reading_at(self, value):
        if value > timezone.localdate():
            raise serializers.ValidationError("The reading date cannot be in the future.")
        return value

    def validate(self, data):
        contract = data.get("contract")
        meter_code = data.get("meter")

        # Check if contract has a supply_point_default
        supply_point = contract.supply_point_default
        if not supply_point:
            raise serializers.ValidationError(
                {"contract": "Contract does not have a default supply point."}
            )

        # Resolve the code against the contract's meter, since codes are not unique.
        meter = Meter.objects.filter(pk=supply_point.meter_id, code=meter_code).first()
        if not meter:
            raise serializers.ValidationError(
                {
                    "meter": "The provided meter does not match the contract's default supply point meter."
                }
            )

        self._validate_monotonic(data, contract, meter, supply_point)

        # Store the resolved meter and supply point for use in create.
        data["meter"] = meter
        data["supply_point"] = supply_point
        return data

    @staticmethod
    def _validate_monotonic(data, contract, meter, supply_point):
        """El comptador només puja: una lectura per sota de l'anterior (consum negatiu) o per sobre
        d'una de posterior no es pot crear des de l'OV; ho ha de revisar el servei d'atenció."""
        reading_value = Decimal(str(data["reading"]))
        reading_date = data["reading_at"]
        history = Reading.objects.filter(
            contract=contract, meter=meter, supply_point=supply_point,
            reading_date__isnull=False, reading_value__isnull=False,
            is_control=False, is_active=True,
        )
        previous = history.filter(reading_date__lte=reading_date).order_by("-reading_date", "-id").first()
        if previous is not None and reading_value < previous.reading_value:
            raise serializers.ValidationError(
                {"reading": "The reading is lower than the previous one."}
            )
        following = history.filter(reading_date__gt=reading_date).order_by("reading_date", "id").first()
        if following is not None and reading_value > following.reading_value:
            raise serializers.ValidationError(
                {"reading": "The reading is higher than a later one."}
            )

    def create(self, validated_data):
        contract = validated_data.get("contract")
        meter = validated_data.get("meter")
        supply_point = validated_data.get("supply_point")
        reading_value = validated_data.get("reading")
        reading_date = validated_data.get("reading_at")

        # if supply point is int get supply point by id
        if isinstance(supply_point, int):
            supply_point = SupplyPoint.objects.get(id=supply_point)
            
        # Generate token for the new reading
        token = generate_token(Reading, "-id", "OV" )

        previous_reading = Reading.objects.filter(
            contract=contract,
            reading_date__lte=reading_date,
            meter=meter,
            supply_point=supply_point,
            # reading_value__isnull=False,
            reading_date__isnull=False,
            is_control=False,
        ).order_by('-reading_date').first()
        
        
        can_enter_readings = check_billing_period(
            reading_date=reading_date,
            supply_point=supply_point,
            meter=meter,
            contract=contract,
            previous_reading=previous_reading,
            is_termination=False,
        )
        
        # Create the Reading instance
        reading = Reading.objects.create(
            token=token,
            contract=contract,
            supply_point=supply_point,
            meter=meter,
            reading_value=reading_value,
            reading_date=reading_date,
            origin="OV",  # Origin from Oficina Virtual
            is_active=True,
            is_control=not can_enter_readings,
            previous_reading=previous_reading,
            calculated_value=float(reading_value) - float(previous_reading.reading_value) if previous_reading else float(reading_value),
            real_consumption=float(reading_value) - float(previous_reading.reading_value) if previous_reading else float(reading_value),
        )

        return reading
