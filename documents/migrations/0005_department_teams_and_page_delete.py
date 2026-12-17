from django.db import migrations, models


def map_legacy_teams(apps, schema_editor):
    Membership = apps.get_model("documents", "DocumentTeamMembership")
    Document = apps.get_model("documents", "Document")
    mapping = {"PURCHASE": "PURCHASE_FG", "REJECTION": "CUSTOMER_REJECTION", "RETURN": "VENDOR_REJECTION", "OTHER": "PRODUCTION"}
    for old, new in mapping.items():
        Membership.objects.filter(team=old).update(team=new)
        Document.objects.filter(team=old).update(team=new)


class Migration(migrations.Migration):
    dependencies = [("documents", "0004_remove_documentreplacementpolicy")]
    operations = [
        migrations.RunPython(map_legacy_teams, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="documentteammembership", name="team",
            field=models.CharField(choices=[("PURCHASE_FG", "Purchase FG"), ("PURCHASE_STORE", "Purchase Store"), ("REWORK", "Rework"), ("VENDOR_REJECTION", "Vender Rejection"), ("CUSTOMER_REJECTION", "Customer Rejection"), ("PRODUCTION", "Production"), ("SALES", "Sales"), ("ACCOUNT", "Account")], db_index=True, max_length=20),
        ),
        migrations.AlterField(
            model_name="document", name="team",
            field=models.CharField(choices=[("PURCHASE_FG", "Purchase FG"), ("PURCHASE_STORE", "Purchase Store"), ("REWORK", "Rework"), ("VENDOR_REJECTION", "Vender Rejection"), ("CUSTOMER_REJECTION", "Customer Rejection"), ("PRODUCTION", "Production"), ("SALES", "Sales"), ("ACCOUNT", "Account")], db_index=True, max_length=20),
        ),
    ]
