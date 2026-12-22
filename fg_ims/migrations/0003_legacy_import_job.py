# Generated for background processing of large FG IMS Excel imports.
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("fg_ims", "0002_balance_refresh_job"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="LegacyImportJob",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("file", models.FileField(upload_to="fg_ims/imports/%Y/%m/")),
                ("original_filename", models.CharField(blank=True, default="", max_length=255)),
                ("status", models.CharField(choices=[("PENDING", "Pending"), ("RUNNING", "Running"), ("COMPLETED", "Completed"), ("FAILED", "Failed")], db_index=True, default="PENDING", max_length=12)),
                ("phase", models.CharField(blank=True, default="UPLOAD", max_length=30)),
                ("progress_percent", models.PositiveSmallIntegerField(default=0)),
                ("processed_rows", models.PositiveBigIntegerField(default=0)),
                ("total_rows", models.PositiveBigIntegerField(default=0)),
                ("touched_items", models.PositiveBigIntegerField(default=0)),
                ("stats", models.JSONField(blank=True, default=dict)),
                ("error_message", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("started_at", models.DateTimeField(blank=True, null=True)),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
                ("heartbeat_at", models.DateTimeField(blank=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("created_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="fg_ims_legacy_import_jobs", to=settings.AUTH_USER_MODEL)),
            ],
            options={"db_table": "fg_ims_legacy_import_job", "ordering": ["-created_at"]},
        ),
        migrations.AddIndex(
            model_name="legacyimportjob",
            index=models.Index(fields=["status", "created_at"], name="fgims_impjob_status_created"),
        ),
    ]
