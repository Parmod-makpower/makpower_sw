# Generated for resumable FG IMS CRM balance refresh jobs.
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("fg_ims", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="BalanceRefreshJob",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("status", models.CharField(choices=[("PENDING", "Pending"), ("RUNNING", "Running"), ("COMPLETED", "Completed"), ("FAILED", "Failed")], db_index=True, default="PENDING", max_length=12)),
                ("phase", models.CharField(choices=[("BALANCES", "Recalculating balances"), ("INBOX_CLEANUP", "Synchronizing dispatch inbox"), ("INBOX_CREATE", "Synchronizing dispatch inbox"), ("COMPLETED", "Completed")], default="BALANCES", max_length=20)),
                ("active_slot", models.PositiveSmallIntegerField(blank=True, editable=False, null=True, unique=True)),
                ("total_items", models.PositiveBigIntegerField(default=0)),
                ("processed_items", models.PositiveBigIntegerField(default=0)),
                ("last_processed_pk", models.PositiveBigIntegerField(default=0)),
                ("max_item_pk", models.PositiveBigIntegerField(default=0)),
                ("total_inbox_orders", models.PositiveBigIntegerField(default=0)),
                ("processed_inbox_orders", models.PositiveBigIntegerField(default=0)),
                ("last_inbox_order_pk", models.PositiveBigIntegerField(default=0)),
                ("max_order_pk", models.PositiveBigIntegerField(default=0)),
                ("inbox_cutoff_date", models.DateField()),
                ("error_message", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("started_at", models.DateTimeField(blank=True, null=True)),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
                ("heartbeat_at", models.DateTimeField(blank=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("created_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="fg_ims_balance_refresh_jobs", to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "db_table": "fg_ims_balance_refresh_job",
                "ordering": ["-created_at"],
            },
        ),
        migrations.AddIndex(
            model_name="balancerefreshjob",
            index=models.Index(fields=["status", "created_at"], name="fgims_baljob_status_created"),
        ),
    ]
