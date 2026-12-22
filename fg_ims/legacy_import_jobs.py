import logging
import os
import re
import time
from datetime import date, datetime
from decimal import Decimal

from django.core.files.storage import default_storage
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone
from django.utils.dateparse import parse_date
from openpyxl import load_workbook
from openpyxl.utils.datetime import from_excel
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from orders.models import CRMVerifiedOrder, CRMVerifiedOrderItem
from products.models import Product
from .models import FGTransaction, LegacyImportJob
from .permissions import IsFGIMSAdmin

logger = logging.getLogger(__name__)
BATCH_SIZE = 500

HEADER_ALIASES = {
    "date": {"date", "transactiondate", "dispatchdate"},
    "product": {"item", "itemname", "product", "productname", "fgname"},
    "quantity": {"stock", "quantity", "qty", "signedquantity"},
    "external_id": {"id", "externalid", "transactionid", "rowid"},
    "party": {"party", "partyname", "receivedfrom", "receivedfromlocation"},
}


def _header_key(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").strip().casefold())


def _header_map(row):
    normalized = [_header_key(value) for value in (row or [])]
    mapping = {}
    for field, aliases in HEADER_ALIASES.items():
        for index, value in enumerate(normalized):
            if value in aliases:
                mapping[field] = index
                break
    return mapping


def _parse_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float, Decimal)):
        try:
            converted = from_excel(float(value))
            return converted.date() if isinstance(converted, datetime) else converted
        except Exception:
            return None
    raw = str(value or "").strip()
    if not raw:
        return None
    parsed = parse_date(raw[:10])
    if parsed:
        return parsed
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%m/%d/%Y", "%Y/%m/%d", "%d.%m.%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(raw[:10], fmt).date()
        except ValueError:
            pass
    return None


def _parse_quantity(value):
    raw = str(value if value is not None else "").strip().replace(",", "")
    if not raw:
        raise ValueError("Quantity is blank")
    number = Decimal(raw)
    if number != number.to_integral_value():
        raise ValueError("Quantity must be a whole number")
    return int(number)


def _dispatch_refs(external_id):
    parts = str(external_id).strip().split("@")
    if len(parts) != 3 or not all(parts):
        raise ValueError("Dispatch ID must contain Order@Item@ExcelDateTime.")
    order_match = re.match(r"^(.*?)(\d+)$", parts[0], re.I)
    item_match = re.match(r"^(.*?)(\d+)$", parts[1], re.I)
    return (
        int(order_match.group(2)) if order_match else None,
        int(item_match.group(2)) if item_match else None,
        parts[2],
    )


def _serial_datetime(serial):
    try:
        return timezone.make_aware(from_excel(float(Decimal(serial))), timezone.get_current_timezone())
    except Exception:
        return None


def _job_update(job_id, **values):
    values["heartbeat_at"] = timezone.now()
    LegacyImportJob.objects.filter(pk=job_id).update(**values)


def _process_workbook(job_id):
    job = LegacyImportJob.objects.get(pk=job_id)
    stats = {"created": 0, "updated": 0, "unchanged": 0, "skipped": 0, "processed": 0, "errors": []}
    touched_item_ids = set()
    workbook = None
    file_handle = None

    try:
        file_handle = default_storage.open(job.file.name, "rb")
        workbook = load_workbook(file_handle, read_only=True, data_only=True)
        required = {"date", "product", "quantity", "external_id"}
        selected = None
        selected_header = None
        selected_header_row = 1
        partial = None

        # Search workbook tabs for the Main FG header without loading worksheets into memory.
        for sheet in workbook.worksheets:
            for row_no, candidate in enumerate(sheet.iter_rows(values_only=True), 1):
                if not candidate or not any(v not in (None, "") for v in candidate):
                    continue
                mapping = _header_map(candidate)
                if required.issubset(mapping):
                    selected, selected_header, selected_header_row = sheet, candidate, row_no
                    break
                if partial is None and set(mapping) & required:
                    partial = (sheet, candidate, row_no)
                break
            if selected is not None:
                break

        if selected is not None:
            sheet, header, header_row = selected, selected_header, selected_header_row
            iterator = sheet.iter_rows(values_only=True)
            for _ in range(header_row):
                next(iterator, None)
            mapping = _header_map(header)
            has_header = True
            first_data_row = header_row + 1
        elif partial is not None:
            sheet, header, header_row = partial
            iterator = sheet.iter_rows(values_only=True)
            for _ in range(header_row):
                next(iterator, None)
            mapping = _header_map(header)
            has_header = False
            first_data_row = header_row + 1
        else:
            sheet = workbook.active
            iterator0 = sheet.iter_rows(values_only=True)
            header = None
            header_row = 1
            for row_no, candidate in enumerate(iterator0, 1):
                if candidate and any(v not in (None, "") for v in candidate):
                    header, header_row = candidate, row_no
                    break
            if header is None:
                _job_update(job_id, status=LegacyImportJob.Status.COMPLETED, progress_percent=100,
                            total_rows=0, processed_rows=0, stats=stats, finished_at=timezone.now())
                return
            mapping = _header_map(header)
            has_header = required.issubset(mapping)
            iterator = sheet.iter_rows(values_only=True)
            for _ in range(header_row if has_header else header_row - 1):
                next(iterator, None)
            first_data_row = header_row + 1 if has_header else header_row

        header_like = bool(set(mapping) & {"date", "product", "quantity", "external_id"})
        if header_like and not required.issubset(mapping):
            missing = sorted(required - set(mapping))
            raise ValueError("Excel header is incomplete. Required columns: Date, Item Name, Stock, ID. Missing: " + ", ".join(missing))

        if has_header:
            indexes = {"date": mapping["date"], "product": mapping["product"],
                       "quantity": mapping["quantity"], "external_id": mapping["external_id"],
                       "party": mapping.get("party")}
        else:
            # Preserve the agreed headerless five-column layout.
            indexes = {"date": 0, "product": 1, "quantity": 2, "external_id": 3, "party": 4}
            # In headerless mode, the first non-empty row is actual data.
            iterator = sheet.iter_rows(values_only=True)
            for _ in range(first_data_row - 1):
                next(iterator, None)

        total_rows = max(0, int(sheet.max_row or 0) - first_data_row + 1)
        _job_update(job_id, total_rows=total_rows, processed_rows=0, progress_percent=0,
                    status=LegacyImportJob.Status.RUNNING, stats=stats)

        product_by_name, product_by_id = {}, {}
        for product in Product.objects.only(Product._meta.pk.name, "product_name").iterator(chunk_size=3000):
            name = str(product.product_name or "").strip().casefold()
            if name:
                product_by_name.setdefault(name, product)
            product_by_id[str(product.pk)] = product

        batch = []
        seen_inout_ids = set()
        row_number = first_data_row
        last_progress_update = 0

        def add_error(number, exc):
            stats["skipped"] += 1
            if len(stats["errors"]) < 100:
                stats["errors"].append({"row": number, "error": str(exc)[:300]})

        def process_batch(rows):
            if not rows:
                return
            # Same external ID in one batch: last worksheet row wins.
            deduped = {}
            for parsed in rows:
                deduped[parsed["external_id"]] = parsed
            stats["unchanged"] += len(rows) - len(deduped)
            parsed_rows = list(deduped.values())

            order_ids = {x["order_id"] for x in parsed_rows if x["kind"] == FGTransaction.Kind.DISPATCH and x["order_id"]}
            item_ids = {x["item_id"] for x in parsed_rows if x["kind"] == FGTransaction.Kind.DISPATCH and x["item_id"]}
            order_map = {x.pk: x for x in CRMVerifiedOrder.objects.filter(pk__in=order_ids)}
            item_map = {x.pk: x for x in CRMVerifiedOrderItem.objects.only(
                CRMVerifiedOrderItem._meta.pk.name, "crm_order_id", "product_id"
            ).filter(pk__in=item_ids)}

            valid = []
            for parsed in parsed_rows:
                parsed["crm_order_id"] = None
                parsed["crm_order_item_id"] = None
                if parsed["kind"] == FGTransaction.Kind.DISPATCH:
                    order = order_map.get(parsed["order_id"])
                    item = item_map.get(parsed["item_id"])
                    if order and item and item.crm_order_id == order.pk and item.product_id == parsed["product"].pk:
                        parsed["crm_order_id"] = order.pk
                        parsed["crm_order_item_id"] = item.pk
                        touched_item_ids.add(item.pk)
                valid.append(parsed)

            external_ids = [x["external_id"] for x in valid]
            existing = {x.external_id: x for x in FGTransaction.objects.filter(external_id__in=external_ids)}
            to_create, to_update = [], []
            now = timezone.now()
            update_fields = ["kind", "transaction_date", "product", "signed_quantity", "party_name",
                             "crm_order", "crm_order_item", "source_timestamp", "source", "updated_at"]

            for parsed in valid:
                defaults = {
                    "kind": parsed["kind"], "transaction_date": parsed["date"],
                    "product_id": parsed["product"].pk, "signed_quantity": parsed["signed"],
                    "party_name": parsed["party"], "crm_order_id": parsed["crm_order_id"],
                    "crm_order_item_id": parsed["crm_order_item_id"],
                    "source_timestamp": parsed["source_timestamp"], "source": parsed["source"],
                }
                old = existing.get(parsed["external_id"])
                if old is None:
                    to_create.append(FGTransaction(
                        external_id=parsed["external_id"], kind=parsed["kind"],
                        transaction_date=parsed["date"], product=parsed["product"],
                        signed_quantity=parsed["signed"], party_name=parsed["party"],
                        crm_order_id=parsed["crm_order_id"], crm_order_item_id=parsed["crm_order_item_id"],
                        source_timestamp=parsed["source_timestamp"], source=parsed["source"],
                    ))
                    stats["created"] += 1
                else:
                    if old.crm_order_item_id:
                        touched_item_ids.add(old.crm_order_item_id)
                    changed = any(getattr(old, field) != value for field, value in {
                        "kind": defaults["kind"], "transaction_date": defaults["transaction_date"],
                        "product_id": defaults["product_id"], "signed_quantity": defaults["signed_quantity"],
                        "party_name": defaults["party_name"], "crm_order_id": defaults["crm_order_id"],
                        "crm_order_item_id": defaults["crm_order_item_id"],
                        "source_timestamp": defaults["source_timestamp"], "source": defaults["source"],
                    }.items())
                    if changed:
                        for field, value in defaults.items():
                            setattr(old, field, value)
                        old.updated_at = now
                        to_update.append(old)
                        stats["updated"] += 1
                    else:
                        stats["unchanged"] += 1

            # Keep each DB transaction small so the web request never waits on this work.
            with transaction.atomic():
                if to_create:
                    FGTransaction.objects.bulk_create(to_create, ignore_conflicts=True, batch_size=BATCH_SIZE)
                if to_update:
                    FGTransaction.objects.bulk_update(to_update, update_fields, batch_size=BATCH_SIZE)

        for row in iterator:
            current_row = row_number
            row_number += 1
            if not row or not any(value not in (None, "") for value in row):
                if current_row % 1000 == 0:
                    _job_update(job_id, processed_rows=current_row - first_data_row + 1,
                                progress_percent=min(99, int(((current_row - first_data_row + 1) / max(total_rows, 1)) * 90)))
                continue
            try:
                raw_date = row[indexes["date"]] if indexes["date"] is not None and indexes["date"] < len(row) else None
                raw_product = row[indexes["product"]] if indexes["product"] is not None and indexes["product"] < len(row) else None
                raw_quantity = row[indexes["quantity"]] if indexes["quantity"] is not None and indexes["quantity"] < len(row) else None
                raw_external_id = row[indexes["external_id"]] if indexes["external_id"] is not None and indexes["external_id"] < len(row) else None
                raw_party = row[indexes["party"]] if indexes["party"] is not None and indexes["party"] < len(row) else ""
                parsed_date = _parse_date(raw_date)
                product_code = str(raw_product or "").strip()
                if isinstance(raw_product, (int, float, Decimal)):
                    numeric_id = Decimal(str(raw_product))
                    if numeric_id == numeric_id.to_integral_value():
                        product_code = str(int(numeric_id))
                signed = _parse_quantity(raw_quantity)
                external_id = str(raw_external_id or "").strip()
                party = str(raw_party or "").strip()
                if not parsed_date: raise ValueError("Invalid or blank transaction date.")
                if not product_code: raise ValueError("Product / Item Name is blank.")
                if not external_id: raise ValueError("External ID is blank.")
                if len(external_id) > 190: raise ValueError("External ID exceeds 190 characters.")
                product = product_by_name.get(product_code.casefold()) or product_by_id.get(product_code)
                if product is None: raise ValueError(f"Product not found: {product_code}")

                order_id = item_id = None
                source_timestamp = None
                if external_id.startswith("@"):
                    parts = external_id.split("@")
                    if len(parts) != 2 or not parts[1]:
                        raise ValueError("IN/OUT ID must have the format @ExcelDateTime.")
                    kind = FGTransaction.Kind.IN if signed > 0 else FGTransaction.Kind.OUT
                    signed = abs(signed) if kind == FGTransaction.Kind.IN else -abs(signed)
                    source = FGTransaction.Source.GOOGLE_SHEET
                    if external_id in seen_inout_ids:
                        external_id = f"{external_id}#R{current_row}"
                    else:
                        seen_inout_ids.add(external_id)
                    source_timestamp = _serial_datetime(parts[1])
                elif "@" in external_id:
                    kind = FGTransaction.Kind.DISPATCH
                    order_id, item_id, serial = _dispatch_refs(external_id)
                    source = (FGTransaction.Source.SOFTWARE if "-AP" in external_id.split("@", 1)[0].upper()
                              else FGTransaction.Source.GOOGLE_SHEET)
                    source_timestamp = _serial_datetime(serial)
                    signed = -abs(signed)
                else:
                    raise ValueError("ID must start with @ for IN/OUT or contain Order@Item@Date for Dispatch.")

                batch.append({"date": parsed_date, "product": product, "signed": signed,
                              "external_id": external_id, "party": party, "kind": kind,
                              "order_id": order_id, "item_id": item_id,
                              "source_timestamp": source_timestamp, "source": source})
                stats["processed"] += 1
            except Exception as exc:
                add_error(current_row, exc)

            if len(batch) >= BATCH_SIZE:
                process_batch(batch)
                batch.clear()

            done = current_row - first_data_row + 1
            if done - last_progress_update >= 500 or done >= total_rows:
                _job_update(job_id, processed_rows=done,
                            progress_percent=min(90, int((done / max(total_rows, 1)) * 90)), stats=stats)
                last_progress_update = done

        if batch:
            process_batch(batch)

        # Balance/inbox work is deliberately outside the import batches and also runs in the worker.
        _job_update(job_id, phase="BALANCE_SYNC", progress_percent=92, stats=stats,
                    processed_rows=total_rows)
        from .views import refresh_inbox_orders_for_items
        ids = list(touched_item_ids)
        for offset in range(0, len(ids), 5000):
            refresh_inbox_orders_for_items(ids[offset:offset + 5000], rebuild_balances=True)
            pct = 92 + int((min(offset + 5000, len(ids)) / max(len(ids), 1)) * 7)
            _job_update(job_id, progress_percent=min(99, pct), touched_items=min(offset + 5000, len(ids)))

        stats["touched_items"] = len(touched_item_ids)
        _job_update(job_id, status=LegacyImportJob.Status.COMPLETED, phase="COMPLETED",
                    progress_percent=100, processed_rows=total_rows, stats=stats,
                    finished_at=timezone.now(), error_message="")
    finally:
        if workbook is not None:
            workbook.close()
        if file_handle is not None:
            file_handle.close()


def process_next_legacy_import_job(job_id=None):
    with transaction.atomic():
        qs = LegacyImportJob.objects.select_for_update().filter(
            status=LegacyImportJob.Status.PENDING
        )
        if job_id is not None:
            qs = qs.filter(pk=job_id)
        job = qs.order_by("created_at", "pk").first()
        if not job:
            return None
        job.status = LegacyImportJob.Status.RUNNING
        job.started_at = job.started_at or timezone.now()
        job.heartbeat_at = timezone.now()
        job.error_message = ""
        job.save()
        job_id = job.pk

    try:
        _process_workbook(job_id)
    except Exception as exc:
        logger.exception("FG IMS import job %s failed", job_id)
        LegacyImportJob.objects.filter(pk=job_id).update(
            status=LegacyImportJob.Status.FAILED,
            error_message=str(exc)[:4000], finished_at=timezone.now(),
            heartbeat_at=timezone.now(),
        )
    return LegacyImportJob.objects.get(pk=job_id)


def job_payload(job):
    if not job:
        return None
    stats = job.stats or {}
    return {
        "id": job.pk, "status": job.status, "phase": job.phase,
        "progress_percent": int(job.progress_percent or 0),
        "processed_rows": int(job.processed_rows or 0), "total_rows": int(job.total_rows or 0),
        "created": int(stats.get("created", 0)), "updated": int(stats.get("updated", 0)),
        "unchanged": int(stats.get("unchanged", 0)), "skipped": int(stats.get("skipped", 0)),
        "processed": int(stats.get("processed", 0)), "touched_items": int(stats.get("touched_items", 0)),
        "errors": stats.get("errors", []), "error_message": job.error_message,
        "created_at": job.created_at, "started_at": job.started_at,
        "finished_at": job.finished_at, "heartbeat_at": job.heartbeat_at,
    }


class LegacyDispatchImportQueueView(APIView):
    permission_classes = [IsFGIMSAdmin]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        upload = request.FILES.get("file") or request.FILES.get("excel_file") or request.FILES.get("upload")
        if upload is None:
            return Response({"detail": "No Excel file was received. Send the workbook in multipart field 'file'."}, status=400)
        filename = str(getattr(upload, "name", "") or "").lower()
        if filename and not filename.endswith((".xlsx", ".xlsm")):
            return Response({"detail": "Only .xlsx and .xlsm Excel files are supported."}, status=400)
        if not getattr(upload, "size", 0):
            return Response({"detail": "The uploaded Excel file is empty."}, status=400)
        job = LegacyImportJob.objects.create(
            file=upload, original_filename=os.path.basename(upload.name),
            status=LegacyImportJob.Status.PENDING,
            created_by=request.user if request.user.is_authenticated else None,
        )
        return Response({"detail": "File uploaded. Import queued for background processing.", "job": job_payload(job)}, status=202)


class LegacyDispatchImportJobStatusView(APIView):
    permission_classes = [IsFGIMSAdmin]

    def get(self, request, job_id):
        from .models import LegacyImportJob
        job = LegacyImportJob.objects.filter(pk=job_id).first()
        if not job:
            return Response({"detail": "Import job not found."}, status=404)
        return Response({"job": job_payload(job)})

    def post(self, request, job_id):
        job = LegacyImportJob.objects.filter(pk=job_id).first()
        if not job:
            return Response({"detail": "Import job not found."}, status=404)
        if job.status != LegacyImportJob.Status.FAILED:
            return Response({"detail": "Only failed import jobs can be retried."}, status=400)
        job.status = LegacyImportJob.Status.PENDING
        job.progress_percent = 0
        job.processed_rows = 0
        job.total_rows = 0
        job.stats = {}
        job.error_message = ""
        job.finished_at = None
        job.started_at = None
        job.save(update_fields=["status", "progress_percent", "processed_rows", "total_rows", "stats",
                                "error_message", "finished_at", "started_at", "updated_at"])
        return Response({"detail": "Import job queued for retry.", "job": job_payload(job)}, status=202)
