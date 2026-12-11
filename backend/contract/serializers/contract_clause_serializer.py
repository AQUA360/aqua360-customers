from rest_framework import serializers
from ..models import ( ContractClause )

class ContractClauseSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContractClause
        fields = '__all__'

    def validate(self, attrs):
        # A clause template can only be added once to the same contract request or contract.
        # On updates the omitted fields keep the instance values, and the clause itself is excluded,
        # so editing the text of a clause is not rejected as a duplicate.
        def final_value(field):
            if field in attrs:
                return attrs[field]
            return getattr(self.instance, field, None) if self.instance else None

        template = final_value('template')
        if template:
            for field in ('contract_request', 'contract'):
                target = final_value(field)
                if not target:
                    continue
                duplicates = ContractClause.objects.filter(template=template, **{field: target})
                if self.instance:
                    duplicates = duplicates.exclude(pk=self.instance.pk)
                if duplicates.exists():
                    raise serializers.ValidationError('This clause has already been added.')
        return attrs
