# Generated for progress-tracked FG IMS transaction deletion.
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("fg_ims", "0003_legacy_import_job"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="FGIMSDeleteJob",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("delete_all", models.BooleanField(default=False)),
                ("transaction_ids", models.JSONField(blank=True, default=list)),
                ("status", models.CharField(choices=[("PENDING", "Pending"), ("RUNNING", "Running"), ("COMPLETED", "Completed"), ("FAILED", "Failed")], db_index=True, default="PENDING", max_length=12)),
                ("total_rows", models.PositiveBigIntegerField(default=0)),
                ("processed_rows", models.PositiveBigIntegerField(default=0)),
                ("deleted_rows", models.PositiveBigIntegerField(default=0)),
                ("progress_percent", models.PositiveSmallIntegerField(default=0)),
                ("max_pk", models.PositiveBigIntegerField(default=0)),
                ("last_pk", models.PositiveBigIntegerField(default=0)),
                ("error_message", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("started_at", models.DateTimeField(blank=True, null=True)),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
                ("heartbeat_at", models.DateTimeField(blank=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("created_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="fg_ims_delete_jobs", to=settings.AUTH_USER_MODEL)),
            ],
            options={"db_table": "fg_ims_delete_job", "ordering": ["-created_at"]},
        ),
        migrations.AddIndex(
            model_name="fgimsdeletejob",
            index=models.Index(fields=["status", "created_at"], name="fgims_deljob_status_created"),
        ),
    ]
