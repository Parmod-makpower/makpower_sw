from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("documents", "0005_department_teams_and_page_delete")]
    operations = [migrations.DeleteModel(name="DocumentUploadSession")]
