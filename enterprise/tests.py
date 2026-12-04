from decimal import Decimal
from django.test import SimpleTestCase

from .services.google_sheets import GoogleSheetService
from .pagination import EnterprisePageNumberPagination


class DispatchSheetParserTests(SimpleTestCase):
    def _parser(self, rows):
        service = object.__new__(GoogleSheetService)
        service.read_worksheet = lambda **kwargs: {
            "worksheet": "Dispatch MIS",
            "headers": ["DateTime", "Item Name", "Stock", "order_ID", "Row_ID", "Party"],
            "rows": rows,
            "total_rows": len(rows),
        }
        return service

    def _row(self, row_number, stock="10", row_id="137", order_id="17"):
        return {
            "DateTime": "29/10/2026 11:07:12",
            "Item Name": "BT CELL07 Battery",
            "Stock": stock,
            "order_ID": order_id,
            "Row_ID": row_id,
            "Party": "DHANLAXMI MOBILE AND ACCESSORIES PUNE",
            "_sheet_row_number": row_number,
        }

    def test_dispatch_quantity_is_independent_of_crm_order_quantity(self):
        self.assertEqual(GoogleSheetService._parse_quantity("5,000"), Decimal("5000"))

    def test_zero_dispatch_quantity_is_valid(self):
        self.assertEqual(GoogleSheetService._parse_quantity("0"), Decimal("0"))

    def test_negative_dispatch_quantity_is_rejected(self):
        with self.assertRaises(ValueError):
            GoogleSheetService._parse_quantity("-1")

    def test_row_id_must_be_positive_integer(self):
        self.assertEqual(GoogleSheetService._parse_positive_integer("137", "Row_ID"), 137)
        for value in ("0", "137.5", "abc"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    GoogleSheetService._parse_positive_integer(value, "Row_ID")

    def test_invalid_stock_keeps_stable_source_id_for_recovery(self):
        payload = self._parser([self._row(3, stock="INVALID")]).read_dispatch_rows()
        self.assertEqual(payload["error_rows"], 1)
        self.assertEqual(payload["errors"][0]["source_entry_id"], "20261029110712_137")

    def test_duplicate_id_is_rejected_even_if_first_row_has_invalid_stock(self):
        payload = self._parser([
            self._row(3, stock="INVALID"),
            self._row(4, stock="10"),
        ]).read_dispatch_rows()
        self.assertEqual(payload["valid_rows"], 0)
        self.assertEqual(payload["error_rows"], 2)
        self.assertEqual(payload["errors"][0]["source_entry_id"], "20261029110712_137")
        self.assertEqual(payload["errors"][1]["source_entry_id"], "SHEETROW_4")



class EnterprisePaginationConfigTests(SimpleTestCase):
    def test_page_size_is_bounded_for_large_tables(self):
        pagination = EnterprisePageNumberPagination()
        self.assertEqual(pagination.page_size, 50)
        self.assertEqual(pagination.page_size_query_param, "page_size")
        self.assertEqual(pagination.max_page_size, 200)
