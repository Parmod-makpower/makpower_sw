# Generated for secure upload sessions and user-specific replacement policies.
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterField(
            model_name="documentreplacementpolicy",
            name="team",
            field=models.CharField(
                choices=[
                    ("SALES", "Sales"), ("PURCHASE", "Purchase"),
                    ("REWORK", "Rework"), ("REJECTION", "Rejection"),
                    ("RETURN", "Return"), ("OTHER", "Other"),
                    ("ACCOUNT", "Account"),
                ],
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="documentreplacementpolicy",
            name="user",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.CASCADE,
                related_name="document_replacement_policies",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AlterField(
            model_name="documentreplacementpolicy",
            name="updated_by",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name="updated_document_policies",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddConstraint(
            model_name="documentreplacementpolicy",
            constraint=models.UniqueConstraint(
                condition=models.Q(("user__isnull", True)),
                fields=("team",),
                name="uniq_doc_team_default_policy",
            ),
        ),
        migrations.AddConstraint(
            model_name="documentreplacementpolicy",
            constraint=models.UniqueConstraint(
                condition=models.Q(("user__isnull", False)),
                fields=("team", "user"),
                name="uniq_doc_team_user_policy",
            ),
        ),
        migrations.AddIndex(
            model_name="documentreplacementpolicy",
            index=models.Index(fields=["team", "user"], name="doc_policy_team_user_idx"),
        ),
        migrations.CreateModel(
            name="DocumentUploadSession",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("purpose", models.CharField(choices=[("INITIAL", "Initial page upload"), ("REPLACEMENT", "Page replacement")], max_length=12)),
                ("object_keys", models.JSONField(default=dict)),
                ("status", models.CharField(choices=[("PENDING", "Pending"), ("COMPLETED", "Completed"), ("EXPIRED", "Expired")], db_index=True, default="PENDING", max_length=12)),
                ("expires_at", models.DateTimeField(db_index=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("completed_at", models.DateTimeField(blank=True, null=True)),
                ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="document_upload_sessions", to=settings.AUTH_USER_MODEL)),
                ("page", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="upload_sessions", to="documents.documentpage")),
            ],
        ),
        migrations.AddIndex(
            model_name="documentuploadsession",
            index=models.Index(fields=["page", "purpose", "status"], name="doc_upload_page_purp_idx"),
        ),
        migrations.AddIndex(
            model_name="documentuploadsession",
            index=models.Index(fields=["created_by", "created_at"], name="doc_upload_user_date_idx"),
        ),
    ]
