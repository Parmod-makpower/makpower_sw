
import hashlib
import json

from pathlib import Path
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.conf import settings

from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError


class GoogleSheetService:

    SCOPES = [
        "https://www.googleapis.com/auth/spreadsheets.readonly"
    ]

    DISPATCH_REQUIRED_HEADERS = [
        "DateTime",
        "Item Name",
        "Stock",
        "order_ID",
        "Row_ID",
        "Party",
    ]

    DATETIME_FORMATS = [
        "%d/%m/%Y %H:%M:%S",
        "%d-%m-%Y %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%Y-%m-%d",
    ]

    def __init__(self, spreadsheet_id=None):
        self.spreadsheet_id = (
            spreadsheet_id or settings.SHEET_ID_NEW
        )

        self.credentials_path = Path(settings.GOOGLE_CREDS)

        self.service = self._get_service()

    def _get_service(self):

        if not self.credentials_path.exists():
            raise FileNotFoundError(
                f"Google credentials not found: {self.credentials_path}"
            )

        credentials = Credentials.from_service_account_file(
            str(self.credentials_path),
            scopes=self.SCOPES
        )

        return build(
            "sheets",
            "v4",
            credentials=credentials,
            cache_discovery=False
        )

    def list_worksheets(self):

        try:
            response = (
                self.service.spreadsheets()
                .get(
                    spreadsheetId=self.spreadsheet_id,
                    fields="sheets.properties"
                )
                .execute()
            )

            worksheets = []

            for sheet in response.get("sheets", []):

                properties = sheet.get("properties", {})

                worksheets.append({
                    "sheet_id": properties.get("sheetId"),
                    "title": properties.get("title"),
                    "index": properties.get("index"),
                    "row_count": properties.get(
                        "gridProperties", {}
                    ).get("rowCount"),
                    "column_count": properties.get(
                        "gridProperties", {}
                    ).get("columnCount"),
                })

            return worksheets

        except HttpError as exc:

            raise RuntimeError(
                f"Google Sheet metadata error: {exc}"
            ) from exc

    def read_worksheet(
        self,
        worksheet_name,
        start_row=1,
        end_column="ZZ"
    ):

        if start_row < 1:
            raise ValueError(
                "start_row must be at least 1"
            )

        if not worksheet_name:
            raise ValueError(
                "Worksheet name is required"
            )

        safe_name = worksheet_name.replace("'", "''")

        range_name = (
            f"'{safe_name}'!A{start_row}:{end_column}"
        )

        try:

            response = (
                self.service.spreadsheets()
                .values()
                .get(
                    spreadsheetId=self.spreadsheet_id,
                    range=range_name,
                    valueRenderOption="FORMATTED_VALUE"
                )
                .execute()
            )

            values = response.get("values", [])

            if not values:

                return {
                    "worksheet": worksheet_name,
                    "headers": [],
                    "rows": [],
                    "total_rows": 0,
                }

            headers = [
                str(value).strip()
                for value in values[0]
            ]

            if not any(headers):

                raise ValueError(
                    "Google Sheet header row is empty"
                )

            non_empty_headers = [
                header for header in headers if header
            ]

            if len(non_empty_headers) != len(set(non_empty_headers)):

                raise ValueError(
                    "Duplicate column headers found"
                )

            records = []

            for row_number, row in enumerate(
                values[1:],
                start=start_row + 1
            ):

                if not any(str(value).strip() for value in row):
                    continue

                record = {
                    header: (
                        row[index]
                        if index < len(row)
                        else ""
                    )
                    for index, header in enumerate(headers)
                    if header
                }

                record["_sheet_row_number"] = row_number

                records.append(record)

            return {
                "worksheet": worksheet_name,
                "headers": headers,
                "rows": records,
                "total_rows": len(records),
            }

        except HttpError as exc:

            raise RuntimeError(
                f"Google Sheet read error: {exc}"
            ) from exc

    # --------------------------------------------------
    # DISPATCH VALIDATION AND NORMALIZATION
    # --------------------------------------------------

    @staticmethod
    def _parse_datetime(value):

        value = str(value).strip()

        if not value:
            raise ValueError(
                "DateTime is empty"
            )

        for date_format in GoogleSheetService.DATETIME_FORMATS:

            try:
                return datetime.strptime(
                    value,
                    date_format
                )

            except ValueError:
                continue

        raise ValueError(
            f"Unsupported DateTime format: {value}"
        )

    @staticmethod
    def _parse_positive_integer(value, field_name):

        value = str(value).strip()

        if not value:
            raise ValueError(
                f"{field_name} is empty"
            )

        try:

            number = Decimal(
                value.replace(",", "")
            )

        except InvalidOperation as exc:

            raise ValueError(
                f"Invalid {field_name}: {value}"
            ) from exc

        if (
            not number.is_finite()
            or number <= 0
            or number != number.to_integral_value()
        ):

            raise ValueError(
                f"{field_name} must be a positive integer: {value}"
            )

        return int(number)

    @staticmethod
    def _parse_quantity(value):

        value = str(value).strip()

        if not value:
            raise ValueError(
                "Stock quantity is empty"
            )

        try:

            quantity = Decimal(
                value.replace(",", "")
            )

        except InvalidOperation as exc:

            raise ValueError(
                f"Invalid Stock quantity: {value}"
            ) from exc

        if not quantity.is_finite() or quantity < 0:

            raise ValueError(
                f"Stock quantity cannot be negative or invalid: {value}"
            )

        return quantity

    @staticmethod
    def _generate_source_entry_id(
        dispatch_datetime,
        row_id
    ):

        timestamp = dispatch_datetime.strftime(
            "%Y%m%d%H%M%S"
        )

        return f"{timestamp}_{row_id}"

    @staticmethod
    def _generate_row_hash(record):

        hash_data = {
            key: value
            for key, value in record.items()
            if not key.startswith("_")
        }

        serialized = json.dumps(
            hash_data,
            sort_keys=True,
            ensure_ascii=False,
            default=str
        )

        return hashlib.sha256(
            serialized.encode("utf-8")
        ).hexdigest()

    @staticmethod
    def _generate_error_source_id(sheet_row):

        """
        Fallback ID for rows where DateTime or Row_ID
        cannot produce a valid dispatch source ID.
        """

        return f"SHEETROW_{sheet_row}"

    # --------------------------------------------------
    # READ AND VALIDATE DISPATCH ROWS
    # --------------------------------------------------

    def read_dispatch_rows(
        self,
        worksheet_name="Dispatch MIS",
        header_row=1,
        column_mapping=None,
    ):

        sheet_data = self.read_worksheet(
            worksheet_name=worksheet_name,
            start_row=header_row,
            end_column="Z"
        )

        column_mapping = column_mapping or {}

        canonical_headers = {
            canonical: column_mapping.get(
                canonical,
                canonical
            )
            for canonical in self.DISPATCH_REQUIRED_HEADERS
        }

        headers = sheet_data["headers"]

        required_sheet_headers = list(
            canonical_headers.values()
        )

        missing_headers = [
            header
            for header in required_sheet_headers
            if header not in headers
        ]

        if missing_headers:

            raise ValueError(
                "Missing required Google Sheet columns: "
                + ", ".join(missing_headers)
            )

        normalized_rows = []
        errors = []

        seen_source_ids = set()

        for raw_record in sheet_data["rows"]:

            sheet_row = raw_record.get(
                "_sheet_row_number"
            )

            # Fallback ID until DateTime and Row_ID are valid.
            source_entry_id = self._generate_error_source_id(
                sheet_row
            )

            source_hash = self._generate_row_hash(
                raw_record
            )

            try:

                # --------------------------------------
                # 1. Validate DateTime
                # --------------------------------------

                dispatch_datetime = self._parse_datetime(
                    raw_record.get(
                        canonical_headers["DateTime"]
                    )
                )

                # --------------------------------------
                # 2. Validate CRM Row ID
                # --------------------------------------

                row_id = self._parse_positive_integer(
                    raw_record.get(
                        canonical_headers["Row_ID"]
                    ),
                    "Row_ID"
                )

                # Generate and reserve the stable source ID immediately.
                # This catches duplicates even when the first row has another
                # validation error (for example an invalid Stock value).
                source_entry_id = self._generate_source_entry_id(
                    dispatch_datetime,
                    row_id
                )
                if source_entry_id in seen_source_ids:
                    raise ValueError(
                        f"Duplicate dispatch ID: {source_entry_id}"
                    )
                seen_source_ids.add(source_entry_id)

                # --------------------------------------
                # 3. Validate CRM Order ID
                # --------------------------------------

                order_id = self._parse_positive_integer(
                    raw_record.get(
                        canonical_headers["order_ID"]
                    ),
                    "order_ID"
                )

                # --------------------------------------
                # 4. Validate dispatch quantity
                # --------------------------------------

                quantity = self._parse_quantity(
                    raw_record.get(
                        canonical_headers["Stock"]
                    )
                )

                # --------------------------------------
                # 5. Validate product and party
                # --------------------------------------

                item_name = str(
                    raw_record.get(
                        canonical_headers["Item Name"],
                        ""
                    )
                ).strip()

                party_name = str(
                    raw_record.get(
                        canonical_headers["Party"],
                        ""
                    )
                ).strip()

                if not item_name:

                    raise ValueError(
                        "Item Name is empty"
                    )

                if not party_name:

                    raise ValueError(
                        "Party is empty"
                    )

                # --------------------------------------
                # 6. Create normalized record
                # --------------------------------------

                normalized_record = {
                    "source_entry_id": source_entry_id,
                    "dispatch_datetime": dispatch_datetime,
                    "dispatch_date": dispatch_datetime.date(),
                    "crm_order_id_from_sheet": order_id,
                    "crm_order_item_id": row_id,
                    "dispatch_quantity": quantity,
                    "product_name": item_name,
                    "party_name": party_name,
                    "raw_data": raw_record,
                    "source_hash": source_hash,
                }

                normalized_rows.append(
                    normalized_record
                )

            except (ValueError, TypeError) as exc:

                # Duplicate IDs are stored under a row fallback so they
                # cannot overwrite the first row. Other validation errors
                # retain the stable DateTime_Row_ID key for recovery.
                if str(exc).startswith("Duplicate dispatch ID:"):
                    source_entry_id = self._generate_error_source_id(sheet_row)

                errors.append({
                    "sheet_row": sheet_row,
                    "source_entry_id": source_entry_id,
                    "source_hash": source_hash,
                    "error": str(exc),
                    "raw_data": raw_record,
                })

        return {
            "worksheet": worksheet_name,
            "total_rows": sheet_data["total_rows"],
            "valid_rows": len(normalized_rows),
            "error_rows": len(errors),
            "rows": normalized_rows,
            "errors": errors,
        }
