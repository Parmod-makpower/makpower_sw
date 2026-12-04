
from django.db import models


class IMSIntegration(models.Model):

    class SyncStatus(models.TextChoices):
        PENDING = "PENDING", "Pending"
        RUNNING = "RUNNING", "Running"
        SUCCESS = "SUCCESS", "Success"
        PARTIAL = "PARTIAL", "Partial"
        FAILED = "FAILED", "Failed"

    name = models.CharField(
        max_length=150,
        default="Company IMS"
    )

    # Google Spreadsheet configuration
    spreadsheet_id = models.CharField(
        max_length=255
    )

    worksheet_name = models.CharField(
        max_length=150
    )

    header_row = models.PositiveSmallIntegerField(
        default=1
    )

    # Column mapping will be configurable
    column_mapping = models.JSONField(
        default=dict,
        blank=True
    )

    is_active = models.BooleanField(default=True)

    sync_interval_minutes = models.PositiveSmallIntegerField(
        default=15
    )

    last_synced_at = models.DateTimeField(
        null=True,
        blank=True
    )

    last_sync_status = models.CharField(
        max_length=20,
        choices=SyncStatus.choices,
        default=SyncStatus.PENDING,
        db_index=True
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "enterprise_ims_integration"

        constraints = [
            models.UniqueConstraint(
                fields=["spreadsheet_id", "worksheet_name"],
                name="ent_unique_ims_worksheet"
            )
        ]

    def __str__(self):
        return f"{self.name} - {self.worksheet_name}"


class IMSSyncRun(models.Model):

    class Status(models.TextChoices):
        RUNNING = "RUNNING", "Running"
        SUCCESS = "SUCCESS", "Success"
        PARTIAL = "PARTIAL", "Partial"
        FAILED = "FAILED", "Failed"

    integration = models.ForeignKey(
        IMSIntegration,
        on_delete=models.CASCADE,
        related_name="sync_history"
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.RUNNING,
        db_index=True
    )

    rows_fetched = models.PositiveIntegerField(default=0)
    rows_created = models.PositiveIntegerField(default=0)
    rows_updated = models.PositiveIntegerField(default=0)
    rows_unchanged = models.PositiveIntegerField(default=0)
    rows_failed = models.PositiveIntegerField(default=0)

    started_at = models.DateTimeField(auto_now_add=True)

    completed_at = models.DateTimeField(
        null=True,
        blank=True
    )

    error_message = models.TextField(blank=True)

    class Meta:
        db_table = "enterprise_ims_sync_run"

        indexes = [
            models.Index(
                fields=["integration", "-started_at"],
                name="ent_sync_history_idx"
            ),
            models.Index(
                fields=["started_at", "id"],
                name="ent_sync_started_idx"
            ),
        ]

    def __str__(self):
        return f"{self.integration.name} - {self.status}"
