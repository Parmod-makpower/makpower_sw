from django.db import migrations, models


def rename_draft_status(apps, schema_editor):
    Document = apps.get_model("documents", "Document")
    Document.objects.filter(status="DRAFT").update(status="UPLOADING")


class Migration(migrations.Migration):
    dependencies = [("documents", "0006_remove_documentuploadsession")]
    operations = [
        migrations.RunPython(rename_draft_status, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="document", name="status",
            field=models.CharField(choices=[("UPLOADING", "Uploading"), ("ACTIVE", "Active"), ("ARCHIVED", "Archived")], db_index=True, default="UPLOADING", max_length=12),
        ),
    ]
