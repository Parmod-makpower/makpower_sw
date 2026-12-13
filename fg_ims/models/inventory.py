import uuid
from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models

class IMSLocation(models.Model):
    name = models.CharField(max_length=120, unique=True, db_index=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='fg_ims_locations_created')
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        db_table = 'fg_ims_location'
        ordering = ['name']
    def __str__(self): return self.name

class IMSStockBalance(models.Model):
    product = models.ForeignKey('products.Product', on_delete=models.PROTECT, related_name='fg_ims_balances')
    location = models.ForeignKey(IMSLocation, on_delete=models.PROTECT, related_name='stock_balances')
    quantity = models.BigIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        db_table = 'fg_ims_stock_balance'
        constraints = [models.UniqueConstraint(fields=['product','location'], name='fgims_unique_product_loc')]
        indexes = [models.Index(fields=['location','product'], name='fgims_bal_loc_prod_idx')]

class IMSStockLedger(models.Model):
    class Direction(models.TextChoices):
        IN = 'IN', 'Stock In'
        OUT = 'OUT', 'Stock Out'
    class Source(models.TextChoices):
        PURCHASE = 'PURCHASE', 'Purchase'
        DISPATCH = 'DISPATCH', 'Order Dispatch'
        REJECTION = 'REJECTION', 'Rejection'
        REWORK = 'REWORK', 'Rework'
        PARTY = 'PARTY', 'Party'
        PERSON = 'PERSON', 'Person'
        TRANSFER = 'TRANSFER', 'Location Transfer'
        OPENING = 'OPENING', 'Opening Stock'
        ADJUSTMENT = 'ADJUSTMENT', 'Adjustment'
        RETURN = 'RETURN', 'Return'
        OTHER = 'OTHER', 'Other'
    product = models.ForeignKey('products.Product', on_delete=models.PROTECT, related_name='fg_ims_ledger')
    location = models.ForeignKey(IMSLocation, on_delete=models.PROTECT, related_name='ledger_entries')
    direction = models.CharField(max_length=3, choices=Direction.choices, db_index=True)
    quantity = models.PositiveBigIntegerField(validators=[MinValueValidator(1)])
    transaction_date = models.DateField(db_index=True)
    source = models.CharField(max_length=20, choices=Source.choices, db_index=True)
    party_name = models.CharField(max_length=180, blank=True, default='', db_index=True)
    reference = models.CharField(max_length=120, blank=True, default='', db_index=True)
    external_id = models.CharField(max_length=160, unique=True, null=True, blank=True)
    # Human-readable Google Sheet key; deliberately separate from the DB PK/idempotency key.
    sheet_id = models.CharField(max_length=220, blank=True, default='', db_index=True)
    sheet_date_value = models.DecimalField(max_digits=24, decimal_places=13, null=True, blank=True)
    sheet_synced_at = models.DateTimeField(null=True, blank=True)
    sheet_sync_error = models.TextField(blank=True, default='')
    transfer_id = models.UUIDField(null=True, blank=True, db_index=True)
    remarks = models.TextField(blank=True, default='')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='fg_ims_ledger_entries')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    reversal_of = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='reversals')
    class Meta:
        db_table = 'fg_ims_stock_ledger'
        ordering = ['-transaction_date','-id']
        indexes = [
            models.Index(fields=['product','location','transaction_date','id'], name='fgims_led_prod_loc_dt'),
            models.Index(fields=['source','transaction_date'], name='fgims_led_src_date'),
            models.Index(fields=['location','transaction_date','id'], name='fgims_led_loc_date'),
        ]
    @property
    def signed_quantity(self): return self.quantity if self.direction == self.Direction.IN else -self.quantity

class IMSStockAudit(models.Model):
    ledger = models.ForeignKey(IMSStockLedger, on_delete=models.PROTECT, related_name='audit_events')
    action = models.CharField(max_length=30, default='CREATED')
    before_data = models.JSONField(default=dict, blank=True)
    after_data = models.JSONField(default=dict, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        db_table = 'fg_ims_stock_audit'
        indexes = [models.Index(fields=['created_at','id'], name='fgims_audit_date_idx')]

class IMSDispatch(models.Model):
    dispatch_no = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    dispatch_date = models.DateField(db_index=True)
    location = models.ForeignKey(IMSLocation, on_delete=models.PROTECT, related_name='dispatches')
    order = models.ForeignKey('orders.CRMVerifiedOrder', on_delete=models.PROTECT, related_name='fg_ims_dispatches')
    party_name = models.CharField(max_length=180, blank=True, default='')
    remarks = models.TextField(blank=True, default='')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='fg_ims_dispatches_created')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    class Meta:
        db_table = 'fg_ims_dispatch'
        indexes = [models.Index(fields=['dispatch_date','id'], name='fgims_disp_date_id')]

class IMSDispatchItem(models.Model):
    dispatch = models.ForeignKey(IMSDispatch, on_delete=models.PROTECT, related_name='items')
    crm_order_item = models.ForeignKey('orders.CRMVerifiedOrderItem', on_delete=models.PROTECT, related_name='fg_ims_dispatch_items')
    product = models.ForeignKey('products.Product', on_delete=models.PROTECT, related_name='fg_ims_dispatch_items')
    quantity = models.PositiveBigIntegerField(validators=[MinValueValidator(1)])
    stock_ledger = models.OneToOneField(IMSStockLedger, on_delete=models.PROTECT, related_name='dispatch_item')
    sampling = models.BooleanField(default=False, db_index=True)
    class Meta:
        db_table = 'fg_ims_dispatch_item'
        indexes = [models.Index(fields=['crm_order_item','id'], name='fgims_disp_item_order')]

class IMSSamplingProduct(models.Model):
    product = models.OneToOneField('products.Product', on_delete=models.PROTECT, related_name='fg_ims_sampling_config')
    is_active = models.BooleanField(default=True, db_index=True)
    added_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta: db_table = 'fg_ims_sampling_product'

class IMSImportBatch(models.Model):
    class Status(models.TextChoices):
        PENDING='PENDING','Pending'; RUNNING='RUNNING','Running'; COMPLETED='COMPLETED','Completed'; PARTIAL='PARTIAL','Partial'; FAILED='FAILED','Failed'
    file_name = models.CharField(max_length=255, blank=True, default='')
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True)
    total_rows = models.PositiveIntegerField(default=0)
    imported_rows = models.PositiveIntegerField(default=0)
    skipped_rows = models.PositiveIntegerField(default=0)
    error_rows = models.PositiveIntegerField(default=0)
    errors = models.JSONField(default=list, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    class Meta: db_table = 'fg_ims_import_batch'
