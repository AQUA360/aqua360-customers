from django.contrib.auth.models import Group, User
from django.db import models
from contract.models import Contract
from documentmanager.models import Document
from service.models import SupplyPoint


class DailyDocumentStatus(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    color = models.CharField(max_length=255, null=True, blank=True)
    position = models.IntegerField(null=True, blank=True)
    
    is_active = models.BooleanField(default=True)
    def __str__(self):
        return self.name


class DailyDocumentSubmissionStatus(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    color = models.CharField(max_length=255, null=True, blank=True)
    position = models.IntegerField(null=True, blank=True)
    # Marks outcomes that need attention (anything other than pending / correct).
    is_error = models.BooleanField(default=False)

    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['position', 'id']
        verbose_name = "Daily Document Submission Status"
        verbose_name_plural = "Daily Document Submission Statuses"

    def __str__(self):
        return self.name or self.token or f"DailyDocumentSubmissionStatus {self.id}"

class AccountingCode(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    position = models.IntegerField(null=True, blank=True)
    
    is_active = models.BooleanField(default=True)
    def __str__(self):
        return f"{self.token} - {self.name}" if self.token and self.name else f"AccountingCode {self.id}"

class AccountingValue(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    code = models.ForeignKey(AccountingCode, on_delete=models.CASCADE, null=True, blank=True, related_name='values')
    description = models.TextField(null=True, blank=True)
    
    is_active = models.BooleanField(default=True)
    def __str__(self):
        return self.token

class ReportType(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    position = models.IntegerField(null=True, blank=True)
    
    is_default = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name

class SupplyPointConsumption(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    year = models.IntegerField(null=True, blank=True)
    period = models.IntegerField(null=False, blank=False)
    supply_point = models.ForeignKey(SupplyPoint, on_delete=models.CASCADE, null=False, blank=False)
    consumption = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    daily_consumption = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)

    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.supply_point.name + " " + self.period + " - " + self.consumption

class ContractConsumption(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    year = models.IntegerField(null=True, blank=True)
    period = models.IntegerField(null=False, blank=False)
    contract = models.ForeignKey(Contract, on_delete=models.CASCADE, null=False, blank=False, related_name='consumption_stats')
    consumption = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    daily_consumption = models.DecimalField(max_digits=10, decimal_places=4, null=True, blank=True)

    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.contract.token + " " + str(self.period) + " - " + str(self.consumption)


class BillingReport(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    start_date = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    end_date = models.DateTimeField(auto_now=True, null=True, blank=True)
    type = models.CharField(max_length=255, null=False, blank=False)
    document = models.ForeignKey(Document, on_delete=models.CASCADE, null=False, blank=False)

    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.type + " " + self.start_date.strftime("%Y-%m-%d") + " - " + self.end_date.strftime("%Y-%m-%d")

class GeneralReport(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    
    start_date = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    end_date = models.DateTimeField(auto_now=True, null=True, blank=True)
    type = models.ForeignKey(ReportType, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="Report Type")
    document = models.ForeignKey(Document, on_delete=models.CASCADE, null=True, blank=True)

    is_active = models.BooleanField(default=True)

    # Filtres amb què es va generar l'informe (copiats des del ReportQueue corresponent,
    # units pel mateix document_id, en finalitzar la tasca a statistics/tasks.py::run_report_task).
    filters = models.JSONField(null=True, blank=True)
    filters_display = models.JSONField(null=True, blank=True)

    def __str__(self):
        return self.token if self.token else f"GeneralReport {self.id}"


class BillingConsumption(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    
    invoice = models.OneToOneField('billing.Invoice', on_delete=models.CASCADE, related_name='billing_consumption')
    contract = models.ForeignKey(Contract, on_delete=models.CASCADE, null=True, blank=True, related_name='billing_stats')
    
    year = models.IntegerField(null=True, blank=True)
    month = models.IntegerField(null=True, blank=True)
    
    # Consumption metrics
    consumption = models.FloatField(null=True, blank=True)
    consumption_days = models.IntegerField(null=True, blank=True)
    consumption_daily_avg = models.FloatField(null=True, blank=True)
    consumption_avg = models.FloatField(null=True, blank=True)
    
    # Financial metrics
    total_amount = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    total_amount_avg = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    tax_amount = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    net_amount = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    
    # Barra del gràfic de consum del PDF (veure billing.utils.charts_service.invoice_chart_bar): data de
    # l'última lectura activa de la factura i consum facturat. De moment el gràfic encara no les llegeix.
    chart_date = models.DateField(null=True, blank=True)
    chart_consumption = models.FloatField(null=True, blank=True)

    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Billing Consumption"
        verbose_name_plural = "Billing Consumptions"

    def __str__(self):
        return f"Consumption for {self.invoice.token if self.invoice and self.invoice.token else self.id}"


class ReadingBatchExportColumn(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    value = models.CharField(max_length=255, null=True, blank=True)
    position = models.IntegerField(null=True, blank=True)
    def __str__(self):
        return self.name

class ReadingBatchImportTemplate(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    is_liters = models.BooleanField(default=False)

    def __str__(self):
        return self.name or f"ReadingBatchImportTemplate {self.id}"


class ReadingBatchImportColumn(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    original_name = models.CharField(max_length=255, null=True, blank=True)
    mapped_name = models.CharField(max_length=255, null=True, blank=True)
    template = models.ForeignKey(ReadingBatchImportTemplate, on_delete=models.CASCADE, null=True, blank=True, related_name='columns')

    def __str__(self):
        return self.original_name or self.mapped_name or f"ReadingBatchImportColumn {self.id}"

class AvailableReport(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    
    # Dades de presentació
    name = models.CharField(max_length=255, verbose_name="Nom de l'informe")
    description = models.TextField(null=True, blank=True, verbose_name="Descripció de l'informe")
    is_active = models.BooleanField(default=True, verbose_name="Està activat")
    
    # Funció a cridar (mapejat directe a les claus de tasks.py)
    function_name = models.CharField(
        max_length=255, 
        verbose_name="Funció a cridar / Tasca Celery",
        help_text="Clau que s'utilitza a run_report_task de Celery (ex. 'accounting_values_report')"
    )
    
    # Secció a la qual correspon (relació amb el ReportType existent)
    section = models.ForeignKey(
        ReportType, 
        on_delete=models.SET_NULL, 
        null=True, 
        blank=True, 
        related_name="available_reports",
        verbose_name="Secció a la qual correspon"
    )
    
    # Text del botó
    download_button_name = models.CharField(
        max_length=255, 
        default="Descarregar Excel", 
        verbose_name="Nom del botó de descàrrega"
    )
    
    # Control per a informes amb pantalles complexes a mida al front-end
    has_custom_config = models.BooleanField(
        default=False, 
        verbose_name="Té configuració personalitzada al front",
        help_text="Si està actiu, el front-end pintarà un formulari dissenyat a mida per a aquest informe."
    )
    
    # Camps necessaris en cas de formulari genèric (ex: ['start_date', 'end_date', 'exploitation_id'])
    required_fields = models.JSONField(
        default=list, 
        blank=True, 
        verbose_name="Camps requerits",
        help_text="Llista de camps que necessita el formulari genèric. Exemple: ['start_date', 'end_date', 'exploitation_id']"
    )
    
    # Resolució d'ordre de visualització
    position = models.IntegerField(default=0, verbose_name="Posició")

    # Permet descarregar l'informe també en PDF (versió de presentació generada
    # a partir de l'Excel amb la plantilla genèrica report_pdf_template.html).
    allow_pdf_export = models.BooleanField(
        default=False,
        verbose_name="Permet descarregar en PDF",
        help_text="Si està actiu, el front-end mostra un botó per descarregar l'informe en PDF a més de l'Excel.",
    )

    # Canal d'enviament opcional (null = només descàrrega/revisió).
    # El valor ha de coincidir amb un handler registrat a submission_service
    # (p. ex. 'sii_emitidas').
    submission_channel = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        verbose_name="Canal d'enviament",
        help_text="Si està buit, l'informe no s'envia a cap organisme. Ha de coincidir amb un handler registrat (ex.: 'sii_emitidas').",
    )

    class Meta:
        ordering = ['section__position', 'position', 'name']
        verbose_name = "Informe Disponible"
        verbose_name_plural = "Informes Disponibles"

    def __str__(self):
        section_name = self.section.name if self.section else "Sense secció"
        return f"{self.name} [{section_name}]"


class ReportQueue(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('running', 'Running'),
        ('completed', 'Completed'),
        ('failed', 'Failed'),
        ('skipped', 'Skipped'),
        ('warning', 'Warning'),
    ]
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    
    report = models.ForeignKey(AvailableReport, on_delete=models.CASCADE, related_name='queue_items')
    payload = models.JSONField(null=True, blank=True)
    # Versio "humana" de payload (labels/noms en lloc d'ids crus), calculada a
    # AvailableReportViewSet.trigger via report_filters.resolve_filter_labels().
    filters_display = models.JSONField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    task_id = models.CharField(max_length=255, null=True, blank=True)
    error_message = models.TextField(null=True, blank=True)
    total_items = models.IntegerField(default=0)
    processed_items = models.IntegerField(default=0)
    document = models.ForeignKey(Document, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        verbose_name = "Report Queue"
        verbose_name_plural = "Report Queues"
        ordering = ['created_at']

    def __str__(self):
        return f"ReportQueueItem {self.id} - {self.report.name if self.report else 'No report'} ({self.status})"


class DailyDocumentTemplate(models.Model):
    PERIODICITY_DAILY = 'daily'
    PERIODICITY_WEEKLY = 'weekly'
    PERIODICITY_MONTHLY = 'monthly'
    PERIODICITY_EVERY_X_DAYS = 'every_x_days'
    PERIODICITY_CHOICES = [
        (PERIODICITY_DAILY, 'Daily'),
        (PERIODICITY_WEEKLY, 'Weekly (day of week)'),
        (PERIODICITY_MONTHLY, 'Monthly (day of month)'),
        (PERIODICITY_EVERY_X_DAYS, 'Every X days'),
    ]

    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    description = models.TextField(null=True, blank=True)
    
    available_report = models.ForeignKey(AvailableReport, on_delete=models.SET_NULL, null=True, blank=True, related_name='daily_document_templates')
    # Alternativa a available_report: en comptes de generar un fitxer d'informe, cada
    # execució diària crea els lots d'enviament de la integració (p. ex. Odoo) i genera
    # 1 document diari per cada SendBatch creat. Una plantilla usa un o l'altre.
    integration = models.ForeignKey(
        'integrations.SendBatchProvider',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='daily_document_templates',
    )
    create_without_data = models.BooleanField(default=False)
    days_to_complete = models.IntegerField(null=True, blank=True)
    is_work_days = models.BooleanField(default=False)

    # How often the document is generated. Default remains daily (single-day range).
    periodicity = models.CharField(
        max_length=32,
        choices=PERIODICITY_CHOICES,
        default=PERIODICITY_DAILY,
    )
    # Python weekday: 0=Monday ... 6=Sunday. Used when periodicity=weekly.
    weekday = models.PositiveSmallIntegerField(null=True, blank=True)
    # Day of month: 1–31. Used when periodicity=monthly (clamped to last day if needed).
    month_day = models.PositiveSmallIntegerField(null=True, blank=True)
    # Interval length in days. Used when periodicity=every_x_days (e.g. 15).
    interval_days = models.PositiveIntegerField(null=True, blank=True)
    # Anchor date for every_x_days cycles (generation on anchor, anchor+N, ...).
    period_anchor_date = models.DateField(null=True, blank=True)

    # Users/groups alerted when submission errors appear for documents of this template.
    notify_users = models.ManyToManyField(
        User,
        blank=True,
        related_name='daily_document_templates_to_notify',
    )
    notify_groups = models.ManyToManyField(
        Group,
        blank=True,
        related_name='daily_document_templates_to_notify',
    )
    
    is_active = models.BooleanField(default=True)
    def __str__(self):
        return self.name

class DailyDocument(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)
    
    token = models.CharField(max_length=255, null=True, blank=True)
    name = models.CharField(max_length=255, null=True, blank=True)
    
    document_date = models.DateField(null=True, blank=True)
    # Inclusive data window covered by this document (equals document_date for daily).
    period_start_date = models.DateField(null=True, blank=True)
    period_end_date = models.DateField(null=True, blank=True)
    due_date = models.DateField(null=True, blank=True)
    status = models.ForeignKey(DailyDocumentStatus, on_delete=models.SET_NULL, null=True, blank=True, related_name='daily_documents')
    template = models.ForeignKey(DailyDocumentTemplate, on_delete=models.SET_NULL, null=True, blank=True, related_name='daily_documents')
    
    is_completed = models.BooleanField(default=False)
    completed_at = models.DateTimeField(null=True, blank=True)
    completed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='completed_daily_documents')
    
    cancelled_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='cancelled_daily_documents')
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_observation = models.TextField(null=True, blank=True)
    
    document = models.ForeignKey(Document, on_delete=models.CASCADE, null=True, blank=True)
    # Lot d'enviament a revisar (documents diaris de plantilles amb integració).
    send_batch = models.ForeignKey(
        'integrations.SendBatch',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='daily_documents',
    )
    creation_error = models.TextField(null=True, blank=True)
    no_data_found = models.BooleanField(default=False)

    submission_status = models.ForeignKey(
        DailyDocumentSubmissionStatus,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='daily_documents',
    )
    submitted_at = models.DateTimeField(null=True, blank=True)
    submission_csv = models.CharField(max_length=255, null=True, blank=True)
    submission_response = models.TextField(null=True, blank=True)
    submission_error = models.TextField(null=True, blank=True)
    
    is_active = models.BooleanField(default=True)

    @property
    def has_submission_error(self):
        return bool(self.submission_status_id and self.submission_status.is_error)

    def __str__(self):
        return self.date.strftime("%Y-%m-%d")

class AcaDeclaration(models.Model):
    """Declaració ACA (A1) d'un mes ja presentada per a una explotació. Les línies de cànon declarades
    queden congelades: l'A1 per dates i el FACTDETA d'aquell mes surten sempre igual que el que es va
    presentar, i les factures del mes que no s'hi van declarar passen al primer mes encara obert."""
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)

    exploitation = models.ForeignKey('service.Exploitation', on_delete=models.PROTECT, related_name='aca_declarations')
    year = models.PositiveSmallIntegerField()
    month = models.PositiveSmallIntegerField()
    # Moment de l'informe presentat: les factures creades després hi queden fora
    presented_at = models.DateTimeField()
    # Totals presentats, per comprovar que les línies congelades els reprodueixen
    fixed_amount = models.DecimalField(max_digits=14, decimal_places=2)
    variable_amount = models.DecimalField(max_digits=14, decimal_places=2)
    source = models.CharField(max_length=255, blank=True, default='')
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='aca_declarations')

    line_items = models.ManyToManyField('billing.InvoiceLineItem', related_name='aca_declarations', blank=True)
    # Factures declarades sense cap línia de cànon (ús agrícola, amb només el volum consumit)
    invoices = models.ManyToManyField('billing.Invoice', related_name='aca_declarations', blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['exploitation', 'year', 'month'], name='unique_aca_declaration_month'),
        ]

    def __str__(self):
        return f"ACA {self.exploitation_id} {self.year}-{self.month:02d}"
