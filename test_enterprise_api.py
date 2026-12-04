
from rest_framework.test import APIClient
from accounts.models import CustomUser
from django.db.models import Q

owner = CustomUser.objects.filter(Q(role="ADMIN") | Q(is_superuser=True)).first()
crm = CustomUser.objects.get(pk=2)

client = APIClient()

urls = [
    "/api/enterprise/integrations/",
    "/api/enterprise/sync-runs/",
    "/api/enterprise/dispatch-records/",
    "/api/enterprise/dashboard/overview/",
    "/api/enterprise/dashboard/",
    "/api/enterprise/dashboard/daily/",
    "/api/enterprise/dashboard/analytics/",
    "/api/enterprise/dashboard/parties/",
    "/api/enterprise/dashboard/products/",
    "/api/enterprise/dashboard/ss/",
    "/api/enterprise/dashboard/crms/",
    "/api/enterprise/revisions/",
    "/api/enterprise/alerts/",
    "/api/enterprise/raw-records/",
]

print("\n===== OWNER TEST =====")
client.force_authenticate(user=owner)
for url in urls:
    r = client.get(url)
    print(r.status_code, url)

print("\n===== CRM TEST =====")
client.force_authenticate(user=crm)
for url in urls:
    r = client.get(url)
    print(r.status_code, url)

print("\n===== TEST FINISHED =====")
