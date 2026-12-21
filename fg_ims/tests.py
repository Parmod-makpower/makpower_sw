from datetime import datetime
from types import SimpleNamespace
from django.test import SimpleTestCase
from django.utils import timezone
from .utils import crm_code, order_number
from .views import make_sheet_id, make_inout_id, parse_import_date, parse_import_quantity, LegacyDispatchImportView

class CRMOrderNumberTests(SimpleTestCase):
    def test_order_number_uses_ap_code(self):
        order = SimpleNamespace(pk=293, crm_user=SimpleNamespace(name="Rahul Kumar"))
        self.assertEqual(order_number(order), "RK-AP293")

    def test_crm_name_matching_is_case_insensitive(self):
        self.assertEqual(crm_code(SimpleNamespace(name="AJIT MISHRA")), "AM-AP")

    def test_unknown_crm_has_safe_fallback(self):
        self.assertEqual(crm_code(SimpleNamespace(name="Unmapped CRM")), "CRM-AP")

    def test_sheet_dispatch_id_contains_order_item_and_timestamp(self):
        order = SimpleNamespace(pk=293, crm_user=SimpleNamespace(name="Rahul Kumar"))
        item = SimpleNamespace(pk=847)
        dt = timezone.make_aware(datetime(2026, 12, 21, 10, 30, 0))
        value = make_sheet_id(order, item, dt)
        self.assertTrue(value.startswith("RK-AP293@rk-ap847@"))
        self.assertEqual(len(value.split("@")), 3)

    def test_inout_id_contains_only_timestamp(self):
        dt = timezone.make_aware(datetime(2026, 12, 21, 10, 30, 0))
        self.assertTrue(make_inout_id(dt).startswith("@"))
        self.assertEqual(len(make_inout_id(dt).split("@")), 2)


class LegacyImportParsingTests(SimpleTestCase):
    def test_parse_excel_and_common_string_dates(self):
        self.assertEqual(str(parse_import_date("21/12/2026")), "2026-12-21")
        self.assertEqual(str(parse_import_date("2026-12-21")), "2026-12-21")

    def test_parse_signed_integer_quantity(self):
        self.assertEqual(parse_import_quantity("-1,250"), -1250)
        self.assertEqual(parse_import_quantity("75.0"), 75)

    def test_reject_fractional_quantity(self):
        with self.assertRaises(ValueError):
            parse_import_quantity("12.5")

    def test_dispatch_external_id_parsing(self):
        order_id, item_id, serial = LegacyDispatchImportView._dispatch_refs(
            "AD-AP293@ad-ap847@46377.5"
        )
        self.assertEqual(order_id, 293)
        self.assertEqual(item_id, 847)
        self.assertEqual(serial, "46377.5")

    def test_reject_malformed_dispatch_external_id(self):
        with self.assertRaises(ValueError):
            LegacyDispatchImportView._dispatch_refs("AD-AP293@ad-ap847")

    def test_legacy_dispatch_refs_do_not_require_matching_prefixes(self):
        self.assertEqual(
            LegacyDispatchImportView._dispatch_refs("SS293@FG847@46377.5"),
            (293, 847, "46377.5"),
        )

    def test_legacy_dispatch_refs_without_numeric_ids_remain_importable(self):
        self.assertEqual(
            LegacyDispatchImportView._dispatch_refs("OLDORDER@ITEMCODE@46377.5"),
            (None, None, "46377.5"),
        )
