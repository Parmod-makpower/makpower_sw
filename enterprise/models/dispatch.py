
from django.db import models
from django.core.validators import MinValueValidator


class IMSRawRecord(models.Model):

    integration = models.ForeignKey(
        "enterprise.IMSIntegration",
        on_delete=models.CASCADE,
        related_name="raw_records"
    )

    # Unique dispatch entry ID: DateTime + CRMVerifiedOrderItem.id
    source_entry_id = models.CharField(
        max_length=100
    )

    # Original Google Sheet row data
    raw_data = models.JSONField(default=dict)

    row_hash = models.CharField(max_length=64)

    is_processed = models.BooleanField(default=False)

    processing_error = models.TextField(blank=True)

    imported_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "enterprise_ims_raw_record"

        constraints = [
            models.UniqueConstraint(
                fields=["integration", "source_entry_id"],
                name="ent_unique_raw_entry"
            )
        ]

        indexes = [
            models.Index(
                fields=["integration", "is_processed"],
                name="ent_raw_process_idx"
            ),
            models.Index(
                fields=["updated_at", "id"],
                name="ent_raw_updated_idx"
            ),
        ]

    def __str__(self):
        return self.source_entry_id


class DispatchRecord(models.Model):

    integration = models.ForeignKey(
        "enterprise.IMSIntegration",
        on_delete=models.PROTECT,
        related_name="dispatch_records"
    )

    # Link to existing CRM order item using Google Sheet Row_ID
    crm_order_item = models.ForeignKey(
        "orders.CRMVerifiedOrderItem",
        on_delete=models.PROTECT,
        related_name="ims_dispatch_records"
    )

    # CRM order ID snapshot for fast filtering
    crm_order_id = models.PositiveBigIntegerField(
        db_index=True
    )

    dispatch_date = models.DateField(db_index=True)

    # Quantity dispatched in this individual entry
    dispatch_quantity = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)]
    )

    # Snapshot of party name from IMS
    party_name = models.CharField(
        max_length=255,
        blank=True
    )

    # Snapshot of product name
    product_name = models.CharField(
        max_length=255,
        blank=True
    )

    # Snapshot of SS name
    ss_name = models.CharField(
        max_length=255,
        blank=True
    )

    # Unique dispatch entry ID: DateTime + Row_ID
    source_entry_id = models.CharField(
        max_length=100
    )

    source_hash = models.CharField(max_length=64)

    last_synced_at = models.DateTimeField(auto_now=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "enterprise_dispatch_record"

        constraints = [
            models.UniqueConstraint(
                fields=["integration", "source_entry_id"],
                name="ent_unique_dispatch_source"
            )
        ]

        indexes = [
            models.Index(fields=["crm_order_id", "dispatch_date"], name="ent_disp_order_date_idx"),
            models.Index(fields=["dispatch_date", "crm_order_item"], name="ent_disp_date_item_idx"),
            models.Index(fields=["integration", "dispatch_date"], name="ent_disp_int_date_idx"),
            models.Index(fields=["integration", "dispatch_date", "id"], name="ent_disp_int_date_id_idx"),
            models.Index(fields=["dispatch_date", "id"], name="ent_disp_date_id_idx"),
        ]

        indexes = [
            models.Index(
                fields=["crm_order_id", "dispatch_date"],
                name="ent_disp_order_date_idx"
            ),
            models.Index(
                fields=["dispatch_date", "crm_order_item"],
                name="ent_disp_date_item_idx"
            ),
            models.Index(
                fields=["integration", "dispatch_date"],
                name="ent_disp_int_date_idx"
            ),
            # Keep these indexes in sync with migration 0003. They support
            # stable date/id pagination for both global and integration views.
            models.Index(
                fields=["integration", "dispatch_date", "id"],
                name="ent_disp_int_date_id_idx"
            ),
            models.Index(
                fields=["dispatch_date", "id"],
                name="ent_disp_date_id_idx"
            ),
        ]

    def __str__(self):
        return (
            f"Order {self.crm_order_id} | "
            f"Item {self.crm_order_item_id}"
        )


class DispatchRevision(models.Model):

    dispatch_record = models.ForeignKey(
        DispatchRecord,
        on_delete=models.CASCADE,
        related_name="revisions"
    )

    sync_run = models.ForeignKey(
        "enterprise.IMSSyncRun",
        on_delete=models.PROTECT,
        related_name="dispatch_revisions"
    )

    old_quantity = models.DecimalField(
        max_digits=14,
        decimal_places=2
    )

    new_quantity = models.DecimalField(
        max_digits=14,
        decimal_places=2
    )

    old_hash = models.CharField(max_length=64)

    new_hash = models.CharField(max_length=64)

    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "enterprise_dispatch_revision"

        indexes = [
            models.Index(
                fields=["dispatch_record", "-changed_at"],
                name="ent_disp_revision_idx"
            ),
            models.Index(
                fields=["changed_at", "id"],
                name="ent_rev_changed_idx"
            ),
        ]

    def __str__(self):
        return (
            f"{self.dispatch_record.crm_order_id}: "
            f"{self.old_quantity} -> {self.new_quantity}"
        )
