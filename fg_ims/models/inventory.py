from django.conf import settings
from django.db import models


class DispatchInboxOrder(models.Model):
    """Lightweight marker for an approved, punched CRM order."""
    crm_order = models.OneToOneField(
        "orders.CRMVerifiedOrder", on_delete=models.CASCADE,
        related_name="fg_ims_inbox"
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "fg_ims_dispatch_inbox_order"
        indexes = [models.Index(fields=["created_at", "crm_order"])]

    def __str__(self):
        return f"Dispatch Inbox #{self.crm_order_id}"


class FGTransaction(models.Model):
    class Kind(models.TextChoices):
        DISPATCH = "DISPATCH", "Dispatch"
        IN = "IN", "IN"
        OUT = "OUT", "OUT"

    class Source(models.TextChoices):
        SOFTWARE = "SOFTWARE", "Software"
        GOOGLE_SHEET = "GOOGLE_SHEET", "Google Sheet"

    # Google Sheet's column-D identity is the canonical cross-system key.
    external_id = models.CharField(max_length=190, unique=True)
    kind = models.CharField(max_length=10, choices=Kind.choices, db_index=True)
    transaction_date = models.DateField(db_index=True)
    product = models.ForeignKey(
        "products.Product", on_delete=models.PROTECT,
        related_name="fg_ims_transactions"
    )
    # Sheet convention: Dispatch/OUT negative; IN positive.
    signed_quantity = models.BigIntegerField()
    party_name = models.CharField(max_length=180, blank=True, default="")
    location = models.CharField(max_length=30, blank=True, default="")
    crm_order = models.ForeignKey(
        "orders.CRMVerifiedOrder", null=True, blank=True,
        on_delete=models.PROTECT, related_name="fg_ims_transactions"
    )
    crm_order_item = models.ForeignKey(
        "orders.CRMVerifiedOrderItem", null=True, blank=True,
        on_delete=models.PROTECT, related_name="fg_ims_transactions"
    )
    source_timestamp = models.DateTimeField(null=True, blank=True, db_index=True)
    source = models.CharField(max_length=12, choices=Source.choices, default=Source.SOFTWARE)
    sheet_synced_at = models.DateTimeField(null=True, blank=True)
    sheet_sync_error = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="fg_ims_transactions_created"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "fg_ims_transaction"
        ordering = ["-transaction_date", "-id"]
        indexes = [
            models.Index(fields=["transaction_date", "kind"], name="fgims_tx_date_kind"),
            models.Index(fields=["product", "transaction_date"], name="fgims_tx_prod_date"),
            models.Index(fields=["crm_order_item", "kind"], name="fgims_tx_item_kind"),
            models.Index(fields=["party_name", "transaction_date"], name="fgims_tx_party_date"),
            models.Index(fields=["source", "transaction_date"], name="fgims_tx_source_date"),
        ]

    def __str__(self):
        return f"{self.kind} {self.external_id}: {self.signed_quantity}"


class IMSSamplingProduct(models.Model):
    product = models.OneToOneField(
        "products.Product", on_delete=models.PROTECT,
        related_name="fg_ims_sampling_config"
    )
    is_active = models.BooleanField(default=True, db_index=True)
    added_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "fg_ims_sampling_product"


class IMSSamplingResult(models.Model):
    """Materialized party/product sampling result; rebuilt only on user request."""
    party_key = models.CharField(max_length=100, db_index=True)
    party_name = models.CharField(max_length=180)
    product = models.ForeignKey("products.Product", on_delete=models.PROTECT)
    is_sampled = models.BooleanField(default=False, db_index=True)
    sampled_quantity = models.BigIntegerField(default=0)
    last_calculated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "fg_ims_sampling_result"
        constraints = [
            models.UniqueConstraint(fields=["party_key", "product"], name="fgims_samp_party_prod_uq")
        ]
        indexes = [
            models.Index(fields=["is_sampled", "product"], name="fgims_sampling_status_prod")
        ]


class ReceivedFromOption(models.Model):
    name = models.CharField(max_length=180, unique=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "fg_ims_received_from_option"
        ordering = ["name"]

    def __str__(self):
        return self.name



class BalanceRefreshJob(models.Model):
    """Persistent, resumable progress for a full CRM balance rebuild."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        RUNNING = "RUNNING", "Running"
        COMPLETED = "COMPLETED", "Completed"
        FAILED = "FAILED", "Failed"

    class Phase(models.TextChoices):
        BALANCES = "BALANCES", "Recalculating balances"
        INBOX_CLEANUP = "INBOX_CLEANUP", "Synchronizing dispatch inbox"
        INBOX_CREATE = "INBOX_CREATE", "Synchronizing dispatch inbox"
        COMPLETED = "COMPLETED", "Completed"

    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    phase = models.CharField(
        max_length=20, choices=Phase.choices, default=Phase.BALANCES
    )
    # A unique non-null slot guarantees only one active full refresh at a time.
    # Completed/failed jobs release the slot by setting it back to NULL.
    active_slot = models.PositiveSmallIntegerField(
        null=True, blank=True, unique=True, editable=False
    )
    total_items = models.PositiveBigIntegerField(default=0)
    processed_items = models.PositiveBigIntegerField(default=0)
    last_processed_pk = models.PositiveBigIntegerField(default=0)
    max_item_pk = models.PositiveBigIntegerField(default=0)
    total_inbox_orders = models.PositiveBigIntegerField(default=0)
    processed_inbox_orders = models.PositiveBigIntegerField(default=0)
    last_inbox_order_pk = models.PositiveBigIntegerField(default=0)
    max_order_pk = models.PositiveBigIntegerField(default=0)
    inbox_cutoff_date = models.DateField()
    error_message = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="fg_ims_balance_refresh_jobs",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "fg_ims_balance_refresh_job"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "created_at"], name="fgims_baljob_status_created"),
        ]

    def __str__(self):
        return f"Balance refresh #{self.pk} ({self.status})"


class LegacyImportJob(models.Model):
    """Queued, database-tracked progress for large Main FG Excel imports."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        RUNNING = "RUNNING", "Running"
        COMPLETED = "COMPLETED", "Completed"
        FAILED = "FAILED", "Failed"

    file = models.FileField(upload_to="fg_ims/imports/%Y/%m/")
    original_filename = models.CharField(max_length=255, blank=True, default="")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True)
    phase = models.CharField(max_length=30, blank=True, default="UPLOAD")
    progress_percent = models.PositiveSmallIntegerField(default=0)
    processed_rows = models.PositiveBigIntegerField(default=0)
    total_rows = models.PositiveBigIntegerField(default=0)
    touched_items = models.PositiveBigIntegerField(default=0)
    stats = models.JSONField(default=dict, blank=True)
    error_message = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="fg_ims_legacy_import_jobs",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "fg_ims_legacy_import_job"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "created_at"], name="fgims_impjob_status_created")]

    def __str__(self):
        return f"FG IMS import #{self.pk} ({self.status})"


class FGIMSDeleteJob(models.Model):
    """Background, progress-tracked deletion of FG transactions only."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        RUNNING = "RUNNING", "Running"
        COMPLETED = "COMPLETED", "Completed"
        FAILED = "FAILED", "Failed"

    delete_all = models.BooleanField(default=False)
    transaction_ids = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True)
    total_rows = models.PositiveBigIntegerField(default=0)
    processed_rows = models.PositiveBigIntegerField(default=0)
    deleted_rows = models.PositiveBigIntegerField(default=0)
    progress_percent = models.PositiveSmallIntegerField(default=0)
    max_pk = models.PositiveBigIntegerField(default=0)
    last_pk = models.PositiveBigIntegerField(default=0)
    error_message = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="fg_ims_delete_jobs",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "fg_ims_delete_job"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "created_at"], name="fgims_deljob_status_created")]

    def __str__(self):
        return f"FG IMS delete #{self.pk} ({self.status})"
