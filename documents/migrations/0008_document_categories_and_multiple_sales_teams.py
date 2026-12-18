from django.db import migrations, models


TEAM_CHOICES = [
    ("PURCHASE_FG", "Purchase FG"),
    ("PURCHASE_STORE", "Purchase Store"),
    ("REWORK", "Rework"),
    ("VENDOR_REJECTION", "Vendor Rejection"),
    ("CUSTOMER_REJECTION", "Customer Rejection"),
    ("PRODUCTION", "Production"),
    ("RM_SALE", "RM Sale"),
    ("FG_SALE", "FG Sale"),
    ("REWORK_SALE", "Rework Sale"),
    ("SALES", "Sales (Legacy)"),
    ("ACCOUNT", "Account"),
]


class Migration(migrations.Migration):
    dependencies = [("documents", "0007_remove_draft_status")]

    operations = [
        migrations.AlterField(
            model_name="documentteammembership",
            name="team",
            field=models.CharField(choices=TEAM_CHOICES, db_index=True, max_length=20),
        ),
        migrations.AlterField(
            model_name="document",
            name="team",
            field=models.CharField(choices=TEAM_CHOICES, db_index=True, max_length=20),
        ),
        migrations.AlterField(
            model_name="document",
            name="document_type",
            field=models.CharField(
                choices=[
                    ("SALES", "Sales"),
                    ("PURCHASE", "Purchase"),
                    ("REWORK", "Rework"),
                    ("REJECTION", "Rejection"),
                    ("OTHER", "Production"),
                ],
                db_index=True,
                max_length=20,
            ),
        ),
    ]
