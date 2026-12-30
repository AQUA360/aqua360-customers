from rest_framework import serializers


class UnpaidBlockSerializer(serializers.Serializer):
    invoice_ids = serializers.ListField(child=serializers.IntegerField(), allow_empty=False)
    blocked = serializers.BooleanField()
    reason = serializers.CharField(required=False, allow_blank=True, allow_null=True, default=None)
    exclude_from_claims = serializers.BooleanField(required=False, default=False)
