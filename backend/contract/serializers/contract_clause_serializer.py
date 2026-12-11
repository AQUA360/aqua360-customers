from rest_framework import serializers
from ..models import ( ContractClause )

class ContractClauseSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContractClause
        fields = '__all__'

    def validate(self, attrs):
        # A clause template can only be added once to the same contract request or contract
        if self.instance is None and attrs.get('template'):
            for field in ('contract_request', 'contract'):
                target = attrs.get(field)
                if target and ContractClause.objects.filter(template=attrs['template'], **{field: target}).exists():
                    raise serializers.ValidationError('This clause has already been added.')
        return attrs
