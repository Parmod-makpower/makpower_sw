import uuid
from django.conf import settings
from django.db import models


class DispatchInboxOrder(models.Model):
    """A lightweight queue row created when CRM punches an approved order."""
    crm_order = models.OneToOneField('orders.CRMVerifiedOrder', on_delete=models.CASCADE, related_name='fg_ims_inbox')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    class Meta:
        db_table = 'fg_ims_dispatch_inbox_order'
        ordering = ['-created_at', '-id']
    def __str__(self):
        return f"Dispatch queue: {self.crm_order_id}"


class DispatchInboxItem(models.Model):
    inbox_order = models.ForeignKey(DispatchInboxOrder, on_delete=models.CASCADE, related_name='items')
    crm_order_item = models.OneToOneField('orders.CRMVerifiedOrderItem', on_delete=models.CASCADE, related_name='fg_ims_inbox_item')
    product = models.ForeignKey('products.Product', on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        db_table = 'fg_ims_dispatch_inbox_item'
        indexes = [models.Index(fields=['inbox_order', 'id'], name='fgims_inbox_item_idx')]
    def __str__(self):
        return f"{self.product} / CRM item {self.crm_order_item_id}"


class IMSDispatch(models.Model):
    class Location(models.TextChoices):
        DELHI = 'Delhi', 'Delhi'
        MUMBAI = 'Mumbai', 'Mumbai'
    dispatch_no = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    dispatch_date = models.DateField(db_index=True)
    location = models.CharField(max_length=10, choices=Location.choices, db_index=True)
    order = models.ForeignKey('orders.CRMVerifiedOrder', on_delete=models.PROTECT, related_name='fg_ims_dispatches')
    party_name = models.CharField(max_length=180, blank=True, default='')
    # Groups imported legacy rows by CRM order and dispatch date.
    legacy_group_key = models.CharField(max_length=64, unique=True, null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='fg_ims_dispatches_created')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    sheet_synced_at = models.DateTimeField(null=True, blank=True)
    sheet_sync_error = models.TextField(blank=True, default='')
    class Meta:
        db_table = 'fg_ims_dispatch'
        ordering = ['-dispatch_date', '-id']
        indexes = [models.Index(fields=['dispatch_date', 'id'], name='fgims_disp_date_idx')]
    @property
    def remarks(self):
        return self.order.remarks or ''
    def __str__(self):
        return f"Dispatch {self.pk} - {self.order_id}"


class IMSDispatchItem(models.Model):
    dispatch = models.ForeignKey(IMSDispatch, on_delete=models.CASCADE, related_name='items')
    crm_order_item = models.ForeignKey('orders.CRMVerifiedOrderItem', on_delete=models.PROTECT, related_name='fg_ims_dispatch_items')
    product = models.ForeignKey('products.Product', on_delete=models.PROTECT, related_name='fg_ims_dispatch_items')
    quantity = models.PositiveBigIntegerField()
    sampling = models.BooleanField(default=False, db_index=True)
    # Idempotency key for historical rows imported from the legacy Google Sheet.
    legacy_key = models.CharField(max_length=64, unique=True, null=True, blank=True)
    source_timestamp = models.DateTimeField(null=True, blank=True)
    class Meta:
        db_table = 'fg_ims_dispatch_item'
        indexes = [models.Index(fields=['crm_order_item', 'id'], name='fgims_disp_item_idx')]
    def __str__(self):
        return f"{self.product} x {self.quantity}"


class IMSSamplingProduct(models.Model):
    product = models.OneToOneField('products.Product', on_delete=models.PROTECT, related_name='fg_ims_sampling_config')
    is_active = models.BooleanField(default=True, db_index=True)
    added_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        db_table = 'fg_ims_sampling_product'


class ReceivedFromOption(models.Model):
    name = models.CharField(max_length=180, unique=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        db_table = 'fg_ims_received_from_option'
        ordering = ['name']
    def __str__(self): return self.name


class IMSInOutEntry(models.Model):
    class Direction(models.TextChoices):
        IN = 'IN', 'IN'
        OUT = 'OUT', 'OUT'
    product = models.ForeignKey('products.Product', on_delete=models.PROTECT, related_name='fg_ims_inout_entries')
    direction = models.CharField(max_length=3, choices=Direction.choices, db_index=True)
    quantity = models.PositiveBigIntegerField()
    transaction_date = models.DateField(db_index=True)
    received_from = models.ForeignKey(ReceivedFromOption, on_delete=models.PROTECT, related_name='entries')
    remarks = models.TextField(blank=True, default='')
    sheet_synced_at = models.DateTimeField(null=True, blank=True)
    sheet_sync_error = models.TextField(blank=True, default='')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    class Meta:
        db_table = 'fg_ims_inout_entry'
        ordering = ['-transaction_date', '-id']
        indexes = [models.Index(fields=['direction', 'transaction_date'], name='fgims_inout_dir_date')]
    def __str__(self): return f"{self.direction} {self.product} x {self.quantity}"


class LegacyDispatchImportJob(models.Model):
    class Status(models.TextChoices):
        QUEUED = 'QUEUED', 'Queued'
        PROCESSING = 'PROCESSING', 'Processing'
        COMPLETED = 'COMPLETED', 'Completed'
        FAILED = 'FAILED', 'Failed'

    file = models.FileField(upload_to='fg_ims/legacy_dispatch_imports/')
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.QUEUED, db_index=True)
    rows_read = models.PositiveIntegerField(default=0)
    valid_rows = models.PositiveIntegerField(default=0)
    created_count = models.PositiveIntegerField(default=0)
    updated_count = models.PositiveIntegerField(default=0)
    unchanged_count = models.PositiveIntegerField(default=0)
    skipped_count = models.PositiveIntegerField(default=0)
    error_report = models.JSONField(default=list, blank=True)
    error_message = models.TextField(blank=True, default='')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='fg_ims_legacy_import_jobs')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'fg_ims_legacy_dispatch_import_job'
        ordering = ['-created_at', '-id']
