from django.conf import settings
from django.contrib.auth.models import User
from django.db import models
from django.utils.translation import gettext_lazy as _
from contract.models import ContractUseType, PaymentType, VariableType
from coredata.models import Bank
from service.models import Exploitation, Company

class AdjustmentOperation(models.Model):
    TYPE_CHOICES = [
        ('min', 'Minim'),
        ('max', 'Màxim'),
        ('ptg', 'Percentatge'),
        ('ext', 'Ampliació de Tram'),
        ('var', 'Variable'),
    ]
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(choices=TYPE_CHOICES, default='ptg')
    name = models.CharField(max_length=255, null=True, blank=True)
    
    def __str__(self):
        return self.name

class ProductOrigin(models.Model):
    TYPE_CHOICES=[
        ('aigua', 'Aigua'),
        ('contracte', 'Contracte'),
        ('altres', 'Altres'),
        ('escomesa', 'Escomesa'),
        ('subministrament', 'Subministrament'),
        ('fianca', 'Fiança'),
    ]
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(choices=TYPE_CHOICES, default='aigua')
    name = models.CharField(max_length=255, null=True, blank=True)
    def __str__(self):
        return self.name

class VariableCalculation(models.Model):
    TYPE_CHOICES = [
        ('price', 'Preu'),
        ('consum', 'Consum'),
        ('prev_consum', 'Consum Anterior'),
        ('dies_consum', 'Dies Consum'),
        ('diferencia_fuita', 'Diferencia de Fuita'),
        ('diferencia_fuita_consum', 'Diferencia de Fuita i Consum'),
        ('units', 'Unitats'),
    ]
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(choices=TYPE_CHOICES, default='consum')
    name = models.CharField(max_length=255, null=True, blank=True)
    
    def __str__(self):
        return self.name

class BillingPeriod(models.Model):
    TYPE_CHOICES = [
        ('anual', 'Anual'),
        ('semestral', 'Semestral'),
        ('bimestral', 'Bimestral'),
        ('trimestral', 'Trimestral'),
        ('quadrimestral', 'Quadrimestral'),
        ('mensual', 'Mensual'),
        ('diaria', 'Diaria')
    ]
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(choices=TYPE_CHOICES, default='mensual')
    name = models.CharField(max_length=255, null=True, blank=True)
    days = models.IntegerField(null=True, blank=True)
    is_default = models.BooleanField(default=False)
    
    def __str__(self):
        return f"{self.name} ({self.days} days)"


class ArticleCode(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=100, null=True, blank=True)
    name = models.CharField(max_length=100)
    position = models.IntegerField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    def __str__(self):
        return f"{self.name} ({self.token})"

class Tax(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=100, null=True, blank=True)
    name = models.CharField(max_length=100)
    percent = models.FloatField(null=True, blank=True)
    start = models.DateField(null=True, blank=True)
    end = models.DateField(null=True, blank=True)
    position = models.IntegerField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    def __str__(self):
        return f"{self.name} ({self.percent} %)"

class Quantity(models.Model):
    TYPE_CHOICES = [
        ('consumreal', 'Consum Real'),
        ('adjestimacio', 'Adjustament per estimació'),
        ('adjre', 'Adjustament'),
        ('altres', 'Altres adjustaments'),
    ]
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(choices=TYPE_CHOICES, default='consumreal')
    name = models.CharField(max_length=255, null=True, blank=True)
    is_default = models.BooleanField(default=False)
    
    def __str__(self):
        return self.name
    


class Product(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)

    origin = models.ForeignKey(ProductOrigin, on_delete=models.SET_NULL, related_name='products', null=True, blank=True)
    
    product_related = models.ForeignKey('Product', on_delete=models.CASCADE, related_name='products', null=True, blank=True)
    company = models.ForeignKey(Company, on_delete=models.SET_NULL, related_name='products', null=True, blank=True)
    exploitation = models.ForeignKey(Exploitation, on_delete=models.SET_NULL, related_name='price_rates', null=True, blank=True)
    position = models.IntegerField(null=True, blank=True)
    billing_active = models.BooleanField(default=True)
    billing_inactive = models.BooleanField(default=True)
    
    order_priority = models.IntegerField(null=True, blank=True)
    
    is_active = models.BooleanField(default=True)
    
    class Meta:
        verbose_name = "Product"
        verbose_name_plural = "Products"
    
    def __str__(self):
        if self.name:
            return self.name
        else:
            return "Product ID {}".format(self.id)


class ProductI18n(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='translations')
    language = models.CharField(max_length=2, choices=settings.LANGUAGES)
    name = models.CharField(max_length=255)

    class Meta:
        unique_together = ('product', 'language')

    def __str__(self):
        return f"Product {self.product_id} [{self.language}] {self.name}"


class PriceRate(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)

    product = models.ForeignKey(Product, on_delete=models.SET_NULL, related_name='price_rates', null=True, blank=True)
    billing_range_active = models.ForeignKey("BillingRange", on_delete=models.SET_NULL, related_name='price_rates', null=True, blank=True)

    is_bail = models.BooleanField(default=False)
    # Marca la tarifa de despeses de devolucio. Nomes n'hi pot haver una: en
    # marcar-la, `sync_return_fee_config()` desmarca la que hi hagues i deixa
    # els ConfigProject de `RETURN_FEE_CONFIG_TOKENS` apuntant al seu token.
    is_return_fee = models.BooleanField(default=False)
    # Tarifes que la reobertura ràpida d'un tall proposa per a la factura de
    # reconnexió. N'hi pot haver més d'una (drets de reconnexió, desplaçament...).
    is_supply_reopen_fee = models.BooleanField(default=False)
    #is_process_fee = models.BooleanField(default=False)
    
    is_active = models.BooleanField(default=True)
    
    class Meta:
        verbose_name = "Price Rate"
        verbose_name_plural = "Price Rates"
        
    def __str__(self):
        if self.name:
            return self.name
        elif self.token:
            return self.token
        else:
            return "PriceRate ID {}".format(self.id)


class PriceRateI18n(models.Model):
    price_rate = models.ForeignKey(PriceRate, on_delete=models.CASCADE, related_name='translations')
    language = models.CharField(max_length=2, choices=settings.LANGUAGES)
    name = models.CharField(max_length=255)

    class Meta:
        unique_together = ('price_rate', 'language')

    def __str__(self):
        return f"PriceRate {self.price_rate_id} [{self.language}] {self.name}"


class Publication(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    
    name = models.CharField(max_length=255, null=True, blank=True, verbose_name="Publication Name")
    boe_number = models.CharField(max_length=50, null=True, blank=True, verbose_name="BOE Number")
    boe_date = models.DateField(null=True, blank=True, verbose_name="BOE Date")
    reference = models.CharField(max_length=100, null=True, blank=True, unique=True, verbose_name = "Reference BOE")
    content = models.TextField(null=True, blank=True, verbose_name="Content BOE")
    
    amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="Amount")
    
    
    is_active = models.BooleanField(default=True)
    def __str__(self):
        if self.name and self.boe_number:
            return self.name + " - BOE: " + self.boe_number
        else:
            return "Publication ID {}".format(self.id)


class BillingRange(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    
    publication = models.ForeignKey(Publication, on_delete=models.CASCADE, related_name='billing_ranges',null=True, blank=True)
    price_rate = models.ForeignKey(PriceRate, on_delete=models.CASCADE, related_name='billing_ranges',null=True, blank=True)
    
    name = models.CharField(max_length=255, null=True, blank=True)
    start = models.DateField(null=True, blank=True)
    end = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    def __str__(self):
        if self.name:
            return self.name
        else:
            return "BillingRange ID {}".format(self.id)



class PriceInterval(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    TYPE_CHOICES=[
        ('m3', 'm3'),
        ('dm_met', 'diametre_met'),
        ('dm_con', 'diametre_conn'),
    ]
    units = models.CharField(choices=TYPE_CHOICES, default='m3')
    is_active = models.BooleanField(default=True)
    def __str__(self):
        return self.token if self.token else "PriceInterval ID {}".format(self.id)
   

class PriceIntervalStretch(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name_stretch = models.CharField(max_length=255, null=True, blank=True)
    
    price_interval = models.ForeignKey(PriceInterval, on_delete=models.SET_NULL, related_name='price_interval_stretches', null=True, blank=True)
    
    price = models.FloatField(null=True, blank=True)
    proportional_price = models.FloatField(null=True, blank=True)
    
    stretch = models.IntegerField(null=True, blank=True)
    end_stretch = models.IntegerField(null=True, blank=True)
    
    article = models.ForeignKey(ArticleCode, on_delete=models.SET_NULL, related_name='price_interval_stretches',null=True, blank=True)
    code = models.CharField(max_length=255, null=True, blank=True)
    
    is_active = models.BooleanField(default=True)
    
    def __str__(self):
        return "PriceIntervalStretch ID {}".format(self.id)


class PriceIntervalStretchI18n(models.Model):
    price_interval_stretch = models.ForeignKey(PriceIntervalStretch, on_delete=models.CASCADE, related_name='translations')
    language = models.CharField(max_length=2, choices=settings.LANGUAGES)
    name_stretch = models.CharField(max_length=255)

    class Meta:
        unique_together = ('price_interval_stretch', 'language')

    def __str__(self):
        return f"PriceIntervalStretch {self.price_interval_stretch_id} [{self.language}] {self.name_stretch}"


class PriceVariableInterval(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    TYPE_CHOICES=[
        ('m3', 'm3'),
        ('dm_met', 'diametre_met'),
        ('dm_con', 'diametre_conn'),
    ]
    units = models.CharField(choices=TYPE_CHOICES, default='m3')
    is_active = models.BooleanField(default=True)
    def __str__(self):
        return "PriceInterval ID {}".format(self.id)
   

class PriceVariableIntervalStretch(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name_stretch = models.CharField(max_length=255, null=True, blank=True)
    
    price = models.FloatField(null=True, blank=True)
    proportional_price = models.FloatField(null=True, blank=True)
    
    stretch = models.IntegerField(null=True, blank=True)
    end_stretch = models.IntegerField(null=True, blank=True)
    price_variable_interval = models.ForeignKey(PriceVariableInterval, on_delete=models.SET_NULL, related_name='price_variable_interval_stretches', null=True, blank=True)
    
    article = models.ForeignKey(ArticleCode, on_delete=models.SET_NULL, related_name='price_variable_stretches',null=True, blank=True)
    code = models.CharField(max_length=255, null=True, blank=True)
    
    is_active = models.BooleanField(default=True)
    
    def __str__(self):
        return "PriceIntervalStretch ID {}".format(self.id)




class LineItemType(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    billing_range = models.ForeignKey(BillingRange, on_delete=models.CASCADE, related_name='line_item_types',null=True, blank=True)
    
    formula = models.TextField(null=True, blank=True)
    price = models.FloatField(null=True, blank=True)
    proportional_price = models.FloatField(null=True, blank=True)
    quantity = models.ForeignKey(VariableCalculation, on_delete=models.CASCADE, related_name='line_item_types',null=True, blank=True)
    price_interval = models.ForeignKey(PriceInterval, on_delete=models.CASCADE, related_name='line_item_types',null=True, blank=True)
    price_variable = models.ForeignKey(PriceVariableInterval, on_delete=models.CASCADE, related_name='line_item_types',null=True, blank=True)
    operation = models.CharField(max_length=255, null=True, blank=True)
    
    CHOICES = [
        ('DAYS', 'Correcció per dies'),
        ('MONTHS', 'Correcció per mesos'),
        ('NOADJ', 'Sense correcció'),
    ]
    active_choice = models.CharField(max_length=255, null=True, blank=True, choices=CHOICES, default='NOADJ')
    inactive_choice = models.CharField(max_length=255, null=True, blank=True, choices=CHOICES, default='NOADJ')
    is_positive = models.BooleanField(default=True)
    
    is_prorated = models.BooleanField(default=False)
    
    billing_period = models.ForeignKey(BillingPeriod, on_delete=models.CASCADE, related_name='line_item_type',null=True, blank=True)
    tax = models.ForeignKey(Tax, on_delete=models.CASCADE, related_name='line_item_type',null=True, blank=True)
    
    article = models.ForeignKey(ArticleCode, on_delete=models.SET_NULL, related_name='line_item_types',null=True, blank=True)
    code = models.CharField(max_length=255, null=True, blank=True)
    always_show = models.BooleanField(default=True)
    
    is_active = models.BooleanField(default=True)
    def __str__(self):
        return self.name + ' - ' + self.token


class LineItemTypeI18n(models.Model):
    line_item_type = models.ForeignKey(LineItemType, on_delete=models.CASCADE, related_name='translations')
    language = models.CharField(max_length=2, choices=settings.LANGUAGES)
    name = models.CharField(max_length=255)

    class Meta:
        unique_together = ('line_item_type', 'language')

    def __str__(self):
        return f"LineItemType {self.line_item_type_id} [{self.language}] {self.name}"


class Adjustment(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    start_at = models.DateField(null=True, blank=True)
    end_at = models.DateField(null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    
    
    operation = models.ForeignKey(AdjustmentOperation, on_delete=models.CASCADE, related_name='adjustments',null=True, blank=True)
    variable_calculation = models.ForeignKey(VariableCalculation, on_delete=models.SET_NULL, related_name='adjustments',null=True, blank=True)
    variable_type = models.ForeignKey(VariableType, on_delete=models.SET_NULL, related_name='adjustments',null=True, blank=True)
    quantity = models.FloatField(null=True, blank=True)
    formula = models.TextField(null=True, blank=True)
    position = models.IntegerField(null=True, blank=True)
    
    line_item_type = models.ForeignKey(LineItemType, on_delete=models.SET_NULL, related_name='adjustments',null=True, blank=True)
    
    is_active = models.BooleanField(default=True)
    def __str__(self):
        return self.token


class AdjustmentIntervalStretch(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    
    adjustment = models.ForeignKey(Adjustment, on_delete=models.CASCADE, related_name='adjustment_interval_stretches',null=True, blank=True)
    price_variable_stretch = models.ForeignKey(PriceVariableIntervalStretch, on_delete=models.CASCADE, related_name='adjustments',null=True, blank=True)
    price_interval_stretch = models.ForeignKey(PriceIntervalStretch, on_delete=models.CASCADE, related_name='adjustments',null=True, blank=True)
    coefficient = models.FloatField(null=True, blank=True)
    formula = models.TextField(null=True, blank=True)
    
    def __str__(self):
        return "AdjustmentInterval ID {}".format(self.id)

class AdjustmentCondition(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    adjustment = models.ForeignKey(Adjustment, on_delete=models.CASCADE, related_name='conditions', null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    quantity = models.JSONField(null=True, blank=True)
    OPERATION_CHOICES=[
        ('eq', 'Equal'),
        ('ne', 'Not Equal'),
        ('gt', 'Greater Than'),
        ('lt', 'Less Than'),
        ('ge', 'Greater or Equal'),
        ('le', 'Less or Equal'),
        ('in', 'In'),
        ('ni', 'Not In'),
        ('is_true', 'Is True'),
        ('is_false', 'Is False'),
        ('is_null', 'Is Null'),
        ('is_not_null', 'Is Not Null')
    ]
    operation = models.CharField(choices=OPERATION_CHOICES, default='eq')
    formula = models.TextField(null=True, blank=True)
    position = models.IntegerField(null=True, blank=True)
    
    def __str__(self):
        return f"Condition {self.name}..."


class AccountingType(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    
    add_taxes = models.BooleanField(default=False)
    add_subtotals = models.BooleanField(default=False)
    
    is_active = models.BooleanField(default=True)
    def __str__(self):
        return f"AccountingType {self.name}"

class AccountingCostCenter(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    
    is_active = models.BooleanField(default=True)
    def __str__(self):
        return f"AccountingType {self.name}"
    
class AccountingConcept(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    
    
    # Llista (no set): amb un set l'ordre canvia a cada procés i makemigrations hi veu canvis.
    # Mateix ordre que la migració 0119.
    CATEGORY_CHOICES = [
        ('lineitem', 'Line Item'),
        ('payment', 'Payment'),
        ('invoice', 'Invoice'),
    ]
    category = models.CharField(choices=CATEGORY_CHOICES, default='invoice')
    type = models.ForeignKey(AccountingType, on_delete=models.CASCADE, related_name='accounting_concepts', null=True, blank=True)
    is_active = models.BooleanField(default=True)
    def __str__(self):
        return f"AccountingConcept {self.name}"

class AccountingPricing(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_accounting_pricings')
    last_updated_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='last_updated_accounting_pricings')
    
    token = models.CharField(max_length=255, null=True, blank=True)
    # Replaces the accounting concept token when the declared line is negative or an undeclaration.
    # Default fallback when a category-specific return token below is empty.
    token_return = models.CharField(max_length=255, null=True, blank=True)
    # Optional overrides by the operation that caused the return/undeclare.
    token_return_invoice = models.CharField(max_length=255, null=True, blank=True)
    token_return_payment = models.CharField(max_length=255, null=True, blank=True)
    token_return_lineitem = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    # Accounting line title. When empty, the line keeps name.
    declared_as = models.CharField(max_length=255, null=True, blank=True)
    # Optional title for returns/undeclares. When empty, declared_as / name is used.
    declared_as_return = models.CharField(max_length=255, null=True, blank=True)
    # When True, counterpart and related (additional) lines in the same
    # declaration use this pricing's declared_as title instead of their own.
    declared_as_on_counterpart = models.BooleanField(default=False)
    # When True, the exported movement date column uses the register (file)
    # date instead of the original movement date. Grouping is unchanged.
    use_register_date = models.BooleanField(default=False)
    # Conditional overrides for the accounting concept token (account prefix).
    # Ordered list of {field, op, value, concept_token, apply_to_return, position}.
    # First match wins; matched invoices/payments split into a separate declaration line.
    concept_token_rules = models.JSONField(default=list, blank=True)

    accounting_concept = models.ForeignKey(AccountingConcept, on_delete=models.SET_NULL, related_name='accounting_pricings', null=True, blank=True)
    accounting_cost_center = models.ForeignKey(AccountingCostCenter, on_delete=models.SET_NULL, related_name='accounting_pricings', null=True, blank=True)
    # Payment category: when True, the payment have/counterpart line also
    # receives this pricing's cost center (normally only the payment line does).
    cost_center_on_counterpart = models.BooleanField(default=False)
    #invoices category
    invoice_category = models.CharField(max_length=255, null=True, blank=True) # normal - irrecoverable - endownment
    # this value also works for payment to allow and detect if a marked invoice is being paid
    # if TRUE, undeclare previous declarations (example, declared normal invoice
    # set as endowment will first be subtracted from normal invoices accounting
    # and then declared on endowment accounting).
    # undeclare_declare_as / undeclare_sign (below) control how that reversal
    # is written on the previous account, as an exception to its return settings.
    undeclare_previous = models.BooleanField(default=False)
    # When collecting an endowment/irrecoverable invoice with no payment pricing
    # for that category: if TRUE (and undeclare_previous), restore the previous
    # clients tier for the paid amount and put the payment counterpart there.
    # If FALSE, only reverse this pricing (plus additional lines) and the bank
    # payment line — no FACTURACIÓ / normal-clients restore lines.
    restore_previous_on_payment = models.BooleanField(default=True)
    origins = models.ManyToManyField(ProductOrigin, related_name='accounting_pricings') # declare only if separated by these, otherwise all together
    separate_by_origin = models.BooleanField(default=False) # if TRUE, separate by origin of the product in case invoices share one same pricing
    contract_types = models.ManyToManyField(ContractUseType, related_name='accounting_pricings')
    # lineitem category
    products = models.ManyToManyField(Product, related_name='accounting_pricings')
    price_rates = models.ManyToManyField(PriceRate, related_name='accounting_pricings')
    line_item_types = models.ManyToManyField(LineItemType, related_name='accounting_pricings')
    price_intervals = models.ManyToManyField(PriceInterval, related_name='accounting_pricings')
    price_variables = models.ManyToManyField(PriceVariableInterval, related_name='accounting_pricings')
    # payment category
    payment_types = models.ManyToManyField(PaymentType, related_name='accounting_pricings')
    banks = models.ManyToManyField(Bank, related_name='accounting_pricings') # handled if DIRECT_DEBIT and BANK_TRANSFER (when returns)
    national_iban = models.BooleanField(default=False) # handled if DIRECT_DEBIT
    foreign_iban = models.BooleanField(default=False) # handled if DIRECT_DEBIT
    outgoing_payments = models.BooleanField(default=False) # handled if BANK_TRANSFER
    incoming_payments = models.BooleanField(default=False) # handled if BANK_TRANSFER
    separate_by_type = models.BooleanField(default=False) # if TRUE, separate by type of payment (DIRECT_DEBIT, BANK_TRANSFER, CASH, etc.)
    # BANK_PAYMENT only. Empty handles every origin. A single origin is stored
    # only when BANK_PAYMENT is the sole selected payment type.
    PAYMENT_ORIGIN_CHOICES = [
        ('box_office', _('Box Office')),
        ('post_office', _('Post Office')),
    ]
    payment_origin = models.CharField(max_length=20, choices=PAYMENT_ORIGIN_CHOICES, null=True, blank=True)
    # When grouped_lines and BANK_PAYMENT is among the payment types, split those lines by origin.
    separate_by_payment_origin = models.BooleanField(default=False)
    # When grouped_lines, keep positive cobraments and negative returns on
    # separate summed lines instead of netting them into one total.
    separate_by_sign = models.BooleanField(default=False)
    # Payment category only. When set, the payment have counterpart uses this
    # pricing's account instead of the matched invoice clients account.
    counterpart_accounting_pricing = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='payment_counterpart_of',
    )

    grouped_lines = models.BooleanField(default=True) # if FALSE, each value will be a separate line

    # How normal amounts and returns/undeclares are placed on debt/have.
    DECLARE_CHOICES = [
        ('debt', _('Debt')),
        ('have', _('Have')),
    ]
    SIGN_CHOICES = [
        ('positive', _('Normal')),
        ('negative', _('Negative')),
    ]
    declare_as = models.CharField(max_length=10, choices=DECLARE_CHOICES, default='debt')
    declare_sign = models.CharField(max_length=10, choices=SIGN_CHOICES, default='positive')
    # Defaults used when a category-specific return pair below is empty.
    return_declare_as = models.CharField(max_length=10, choices=DECLARE_CHOICES, default='debt')
    return_sign = models.CharField(max_length=10, choices=SIGN_CHOICES, default='negative')
    # Used when undeclare_previous is True: how the previous-account reversal
    # is declared (overrides that previous pricing's return_* settings).
    undeclare_declare_as = models.CharField(max_length=10, choices=DECLARE_CHOICES, default='debt')
    undeclare_sign = models.CharField(max_length=10, choices=SIGN_CHOICES, default='negative')
    # Optional overrides by the operation that caused the return/undeclare.
    return_declare_as_invoice = models.CharField(max_length=10, choices=DECLARE_CHOICES, null=True, blank=True)
    return_sign_invoice = models.CharField(max_length=10, choices=SIGN_CHOICES, null=True, blank=True)
    return_declare_as_payment = models.CharField(max_length=10, choices=DECLARE_CHOICES, null=True, blank=True)
    return_sign_payment = models.CharField(max_length=10, choices=SIGN_CHOICES, null=True, blank=True)
    return_declare_as_lineitem = models.CharField(max_length=10, choices=DECLARE_CHOICES, null=True, blank=True)
    return_sign_lineitem = models.CharField(max_length=10, choices=SIGN_CHOICES, null=True, blank=True)
    
    company = models.ForeignKey(Company, on_delete=models.SET_NULL, related_name='accounting_pricings', null=True, blank=True)
    exploitation = models.ForeignKey(Exploitation, on_delete=models.SET_NULL, related_name='accounting_pricings', null=True, blank=True)
    
    is_default = models.BooleanField(default=False)
    # Lineitem/payment: catch amounts not claimed by a more specific pricing
    # in the same category. Relations (products, payment types, …) are optional.
    covers_undeclared = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    
    def __str__(self):
        return f"AccountingPricing {self.name}"

class AccountingAdditionalLine(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    accounting_pricing = models.ForeignKey(AccountingPricing, on_delete=models.CASCADE, related_name='aditional_lines', null=True, blank=True)

    token = models.CharField(max_length=255, null=True, blank=True)
    token_return = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    declared_as = models.CharField(max_length=255, null=True, blank=True)
    declared_as_return = models.CharField(max_length=255, null=True, blank=True)
    
    accounting_concept = models.ForeignKey(AccountingConcept, on_delete=models.SET_NULL, related_name='additional_lines', null=True, blank=True)
    # Optional override; when empty, the emitted line keeps the parent pricing cost center.
    accounting_cost_center = models.ForeignKey(
        AccountingCostCenter,
        on_delete=models.SET_NULL,
        related_name='additional_lines',
        null=True,
        blank=True,
    )

    is_negative = models.BooleanField(default=False)
    # debt/have/none — none skips emitting this extra line for that path.
    DECLARE_CHOICES = [
        ('debt', _('Debt')),
        ('have', _('Have')),
        ('none', _('Not declared')),
    ]
    SIGN_CHOICES = AccountingPricing.SIGN_CHOICES
    declare_as = models.CharField(max_length=10, choices=DECLARE_CHOICES, default='debt')
    declare_sign = models.CharField(max_length=10, choices=SIGN_CHOICES, default='positive')
    # Credit notes and category undeclare (e.g. endowment → irrecoverable).
    return_declare_as = models.CharField(max_length=10, choices=DECLARE_CHOICES, default='debt')
    return_sign = models.CharField(max_length=10, choices=SIGN_CHOICES, default='negative')
    # Paid endowment/irrecoverable reversal (independent of return_* above).
    return_declare_as_payment = models.CharField(max_length=10, choices=DECLARE_CHOICES, default='debt')
    return_sign_payment = models.CharField(max_length=10, choices=SIGN_CHOICES, default='negative')
    is_active = models.BooleanField(default=True)
    def __str__(self):
        return f"AccountingAditionalLine {self.name}"


class AccountingConfig(models.Model):
    """Per-exploitation settings for accounting declaration rules."""

    DECLARE_CHOICES = [
        ('debt', _('Debt')),
        ('have', _('Have')),
    ]
    COUNTER_DECLARE_CHOICES = [
        ('debt', _('Debt')),
        ('have', _('Have')),
        ('none', _('Not declared')),
    ]
    SIGN_CHOICES = [
        ('positive', _('Positive')),
        ('negative', _('Negative')),
    ]
    DOCUMENT_FORMAT_CHOICES = [
        ('xml', _('XML')),
        ('csv', _('CSV')),
    ]

    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)

    # Scoped like AccountingPricing: one active config per exploitation.
    # Null exploitation keeps a legacy/global fallback for older rows.
    exploitation = models.ForeignKey(
        Exploitation,
        on_delete=models.SET_NULL,
        related_name='accounting_configs',
        null=True,
        blank=True,
    )

    # When True, piggy-bank movement amounts stay negative (legacy style).
    # When False, amounts follow incoming_sign / return_sign (usually positive).
    piggybank_as_negative = models.BooleanField(default=False)
    # Movements whose current_status matches payment_status_piggy_token are
    # always treated as piggy-bank and declared (even with invoice/commitment/BALANCE).
    include_piggy_status_payments = models.BooleanField(default=False)
    # Export document type: fixed-width XML/SGT (default) or CSV with variable columns.
    document_format = models.CharField(
        max_length=10, choices=DOCUMENT_FORMAT_CHOICES, default='xml',
    )
    # HAS_IVA export block (only written on invoice lines with IVA). Fixed widths.
    iva_document_code = models.CharField(max_length=2, default='IR', blank=True)
    iva_series_code = models.CharField(max_length=2, default='02', blank=True)
    iva_operation_code = models.CharField(max_length=15, default='SENSE', blank=True)
    # Optional: IVA-only lines (tax account) that share the same account but
    # come from different cost centers are merged into the biggest one.
    group_iva_by_biggest_cost_center = models.BooleanField(default=False)

    # Incoming piggy-bank deposit (movement.is_positive=False)
    incoming_declare_as = models.CharField(max_length=10, choices=DECLARE_CHOICES, default='debt')
    incoming_sign = models.CharField(max_length=10, choices=SIGN_CHOICES, default='positive')
    incoming_counter_declare_as = models.CharField(
        max_length=10, choices=COUNTER_DECLARE_CHOICES, default='have',
    )
    incoming_counter_pricing = models.ForeignKey(
        AccountingPricing,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='incoming_piggybank_configs',
    )

    # Outgoing piggy-bank return (movement.is_positive=True)
    return_declare_as = models.CharField(max_length=10, choices=DECLARE_CHOICES, default='have')
    return_sign = models.CharField(max_length=10, choices=SIGN_CHOICES, default='positive')
    return_counter_declare_as = models.CharField(
        max_length=10, choices=COUNTER_DECLARE_CHOICES, default='debt',
    )
    return_counter_pricing = models.ForeignKey(
        AccountingPricing,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='return_piggybank_configs',
    )

    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = 'Accounting config'
        verbose_name_plural = 'Accounting configs'

    def __str__(self):
        if self.exploitation_id:
            return f"AccountingConfig #{self.pk} ({self.exploitation_id})"
        return f"AccountingConfig #{self.pk}"

    @classmethod
    def _copy_settings(cls, source):
        """Field values copied when seeding a new exploitation config."""
        return {
            'piggybank_as_negative': source.piggybank_as_negative,
            'include_piggy_status_payments': source.include_piggy_status_payments,
            'document_format': source.document_format or 'xml',
            'iva_document_code': source.iva_document_code or 'IR',
            'iva_series_code': source.iva_series_code or '02',
            'iva_operation_code': source.iva_operation_code or 'SENSE',
            'group_iva_by_biggest_cost_center': source.group_iva_by_biggest_cost_center,
            'incoming_declare_as': source.incoming_declare_as or 'debt',
            'incoming_sign': source.incoming_sign or 'positive',
            'incoming_counter_declare_as': source.incoming_counter_declare_as or 'have',
            'incoming_counter_pricing_id': source.incoming_counter_pricing_id,
            'return_declare_as': source.return_declare_as or 'have',
            'return_sign': source.return_sign or 'positive',
            'return_counter_declare_as': source.return_counter_declare_as or 'debt',
            'return_counter_pricing_id': source.return_counter_pricing_id,
            'is_active': True,
        }

    @classmethod
    def get_for_exploitation(cls, exploitation_id=None):
        """Active config for an exploitation, creating one when missing."""
        qs = cls.objects.filter(is_active=True).order_by('id')
        if exploitation_id:
            config = qs.filter(exploitation_id=exploitation_id).first()
            if config:
                return config
            legacy = qs.filter(exploitation__isnull=True).first() or qs.first()
            if legacy:
                settings = cls._copy_settings(legacy)
                # Counter pricings are exploitation-scoped; leave them unset
                # so the UI picks accounts from the same exploitation.
                settings['incoming_counter_pricing_id'] = None
                settings['return_counter_pricing_id'] = None
                return cls.objects.create(
                    exploitation_id=exploitation_id,
                    **settings,
                )
            return cls.objects.create(exploitation_id=exploitation_id)

        config = qs.filter(exploitation__isnull=True).first() or qs.first()
        if config:
            return config
        return cls.objects.create()

    @classmethod
    def get_solo(cls):
        """Backward-compatible alias: legacy/global or first active config."""
        return cls.get_for_exploitation(None)