from types import SimpleNamespace
from django.test import SimpleTestCase

from .utils import crm_code, order_number


class CRMOrderNumberTests(SimpleTestCase):
    def test_order_number_uses_crm_verified_order_primary_key(self):
        order = SimpleNamespace(
            pk=293,
            crm_user=SimpleNamespace(name="Rahul Kumar"),
        )
        self.assertEqual(order_number(order), "RK-AP293")

    def test_crm_name_matching_is_case_insensitive(self):
        user = SimpleNamespace(name="AJIT MISHRA")
        self.assertEqual(crm_code(user), "AM-AP")

    def test_unknown_crm_has_safe_fallback(self):
        user = SimpleNamespace(name="Unmapped CRM")
        self.assertEqual(crm_code(user), "CRM-AP")
