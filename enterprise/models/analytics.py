
from django.db import models


class DashboardDailySummary(models.Model):

    integration = models.ForeignKey(
        "enterprise.IMSIntegration",
        on_delete=models.CASCADE,
        related_name="daily_summaries"
    )

    summary_date = models.DateField()

    # 0 represents an unmapped dimension
    ss_id = models.PositiveBigIntegerField(default=0)
    party_id = models.PositiveBigIntegerField(default=0)
    product_id = models.PositiveBigIntegerField(default=0)

    order_quantity = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0
    )

    dispatch_quantity = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0
    )

    order_count = models.PositiveIntegerField(default=0)

    dispatch_count = models.PositiveIntegerField(default=0)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "enterprise_dashboard_daily"

        constraints = [
            models.UniqueConstraint(
                fields=[
                    "integration",
                    "summary_date",
                    "ss_id",
                    "party_id",
                    "product_id"
                ],
                name="ent_unique_daily_summary"
            )
        ]

        indexes = [
            models.Index(
                fields=["integration", "summary_date"],
                name="ent_daily_date_idx"
            ),

            models.Index(
                fields=["integration", "ss_id", "summary_date"],
                name="ent_daily_ss_idx"
            ),

            models.Index(
                fields=["integration", "party_id", "summary_date"],
                name="ent_daily_party_idx"
            ),

            models.Index(
                fields=["integration", "product_id", "summary_date"],
                name="ent_daily_product_idx"
            )
        ]


class BusinessAlert(models.Model):

    class Severity(models.TextChoices):
        INFO = "INFO", "Information"
        WARNING = "WARNING", "Warning"
        CRITICAL = "CRITICAL", "Critical"

    integration = models.ForeignKey(
        "enterprise.IMSIntegration",
        on_delete=models.CASCADE,
        related_name="alerts"
    )

    alert_type = models.CharField(
        max_length=80,
        db_index=True
    )

    severity = models.CharField(
        max_length=20,
        choices=Severity.choices,
        default=Severity.INFO
    )

    title = models.CharField(max_length=255)

    message = models.TextField()

    entity_type = models.CharField(
        max_length=50,
        blank=True
    )

    entity_id = models.BigIntegerField(
        null=True,
        blank=True
    )

    is_read = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "enterprise_business_alert"

        indexes = [
            models.Index(
                fields=["integration", "is_read", "-created_at"],
                name="ent_alert_read_idx"
            ),
            models.Index(
                fields=["created_at", "id"],
                name="ent_alert_created_idx"
            ),
        ]
