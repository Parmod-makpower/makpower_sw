
from decimal import Decimal

from django.db import transaction
from django.db.models import F, Max, Sum, Count
from django.utils import timezone

from orders.models import CRMVerifiedOrderItem

from enterprise.models import (
    IMSRawRecord,
    DispatchRecord,
    DispatchRevision,
    DashboardDailySummary,
    BusinessAlert,
    IMSSyncRun,
)

from .google_sheets import GoogleSheetService


class DispatchSyncError(Exception):
    """Raised when an IMS integration cannot be synchronized."""


def _ss_name(order_item):
    try:
        ss_user = order_item.crm_order.original_order.ss_user

        if not ss_user:
            return ""

        return (
            ss_user.name
            or str(ss_user.user_id)
            or ""
        ).strip()

    except (AttributeError, TypeError):
        return ""


def _refresh_daily_summaries(integration):
    """Rebuild compact daily summaries using database aggregation.

    CRM order quantity is deduplicated by CRM item ID for each date/SS/product
    group; dispatch quantity remains the sum of actual dispatch rows.
    """
    base = (
        DispatchRecord.objects
        .filter(integration=integration)
        .order_by()
        .annotate(
            _ss_id=F("crm_order_item__crm_order__original_order__ss_user_id"),
            _product_id=F("crm_order_item__product_id"),
        )
    )
    group_fields = ("dispatch_date", "_ss_id", "_product_id")

    dispatch_groups = base.values(*group_fields).annotate(
        dispatch_quantity=Sum("dispatch_quantity"),
        dispatch_count=Count("id"),
        order_count=Count("crm_order_id", distinct=True),
    )

    item_groups = base.values(*group_fields, "crm_order_item_id").annotate(
        item_quantity=Max("crm_order_item__quantity")
    )
    order_quantities = {}
    for item_row in item_groups.iterator(chunk_size=2000):
        key = tuple(item_row[field] for field in group_fields)
        order_quantities[key] = order_quantities.get(key, 0) + (item_row["item_quantity"] or 0)

    summary_rows = []
    for group in dispatch_groups.iterator(chunk_size=1000):
        key = tuple(group[field] for field in group_fields)
        summary_rows.append(DashboardDailySummary(
            integration=integration,
            summary_date=group["dispatch_date"],
            ss_id=group["_ss_id"] or 0,
            party_id=0,
            product_id=group["_product_id"] or 0,
            order_quantity=Decimal(order_quantities.get(key, 0)),
            dispatch_quantity=group["dispatch_quantity"] or Decimal("0"),
            order_count=group["order_count"] or 0,
            dispatch_count=group["dispatch_count"] or 0,
        ))

    with transaction.atomic():
        DashboardDailySummary.objects.filter(integration=integration).delete()
        if summary_rows:
            DashboardDailySummary.objects.bulk_create(summary_rows, batch_size=2000)


def _create_unread_alert_once(integration, *, alert_type, severity, title, message, entity_type="", entity_id=None):
    exists = BusinessAlert.objects.filter(
        integration=integration,
        alert_type=alert_type,
        message=message,
        is_read=False,
    ).exists()
    if exists:
        return None
    return BusinessAlert.objects.create(
        integration=integration,
        alert_type=alert_type,
        severity=severity,
        title=title,
        message=message,
        entity_type=entity_type,
        entity_id=entity_id,
    )


def _save_parse_errors(integration, errors):
    """
    Save invalid Google Sheet rows in IMSRawRecord
    and create BusinessAlert entries.
    """

    for row_error in errors:

        source_entry_id = row_error.get("source_entry_id")

        if not source_entry_id:
            source_entry_id = (
                f"SHEETROW_{row_error.get('sheet_row')}"
            )

        raw_data = row_error.get("raw_data") or {}

        row_hash = row_error.get("source_hash") or ""

        error_message = str(
            row_error.get("error", "Unknown sheet validation error")
        )[:4000]

        with transaction.atomic():

            IMSRawRecord.objects.update_or_create(
                integration=integration,
                source_entry_id=source_entry_id,
                defaults={
                    "raw_data": raw_data,
                    "row_hash": row_hash,
                    "is_processed": False,
                    "processing_error": error_message,
                },
            )

            _create_unread_alert_once(
                integration,
                alert_type="SHEET_ROW_VALIDATION",
                severity=BusinessAlert.Severity.WARNING,
                title="Dispatch row could not be read",
                message=f"Sheet row {row_error.get('sheet_row')}: {error_message}",
                entity_type="SHEET_ROW",
                entity_id=row_error.get("sheet_row"),
            )


def sync_integration(integration, *, initiated_by=None):

    if not integration.is_active:
        raise DispatchSyncError(
            "This IMS integration is inactive."
        )

    run = IMSSyncRun.objects.create(
        integration=integration
    )

    integration.last_sync_status = (
        integration.SyncStatus.RUNNING
    )

    integration.save(
        update_fields=[
            "last_sync_status",
            "updated_at",
        ]
    )

    try:

        sheet = GoogleSheetService(
            spreadsheet_id=integration.spreadsheet_id
        )

        payload = sheet.read_dispatch_rows(
            worksheet_name=integration.worksheet_name,
            header_row=integration.header_row,
            column_mapping=integration.column_mapping or None,
        )

        run.rows_fetched = payload["total_rows"]

        # ----------------------------------------------
        # 1. Save sheet parsing errors
        # ----------------------------------------------

        run.rows_failed += payload["error_rows"]

        _save_parse_errors(
            integration,
            payload["errors"],
        )

        # ----------------------------------------------
        # 2. Process valid rows
        # ----------------------------------------------

        for row in payload["rows"]:

            try:

                with transaction.atomic():

                    raw, _ = (
                        IMSRawRecord.objects
                        .select_for_update()
                        .get_or_create(
                            integration=integration,
                            source_entry_id=row["source_entry_id"],
                            defaults={
                                "raw_data": row["raw_data"],
                                "row_hash": row["source_hash"],
                            },
                        )
                    )

                    raw_changed = (
                        raw.row_hash != row["source_hash"]
                    )

                    if raw_changed:

                        raw.raw_data = row["raw_data"]
                        raw.row_hash = row["source_hash"]
                        raw.is_processed = False
                        raw.processing_error = ""

                        raw.save(
                            update_fields=[
                                "raw_data",
                                "row_hash",
                                "is_processed",
                                "processing_error",
                                "updated_at",
                            ]
                        )

                    # Already successfully processed and unchanged.
                    if raw.is_processed and not raw_changed:

                        run.rows_unchanged += 1
                        continue

                    # ----------------------------------
                    # CRM item validation
                    # ----------------------------------

                    order_item = (
                        CRMVerifiedOrderItem.objects
                        .select_related(
                            "crm_order__original_order__ss_user",
                            "product",
                        )
                        .filter(
                            pk=row["crm_order_item_id"]
                        )
                        .first()
                    )

                    if not order_item:

                        raise ValueError(
                            "CRM order item "
                            f"Row_ID={row['crm_order_item_id']} "
                            "does not exist"
                        )

                    if (
                        order_item.crm_order_id
                        != row["crm_order_id_from_sheet"]
                    ):

                        raise ValueError(
                            f"Row_ID={order_item.pk} belongs to "
                            f"CRM order {order_item.crm_order_id}, "
                            "but sheet has order_ID="
                            f"{row['crm_order_id_from_sheet']}"
                        )

                    if order_item.is_rejected:

                        raise ValueError(
                            f"CRM order item {order_item.pk} is rejected"
                        )

                    # ----------------------------------
                    # Create or update dispatch record
                    # ----------------------------------

                    dispatch, created = (
                        DispatchRecord.objects
                        .select_for_update()
                        .get_or_create(
                            integration=integration,
                            source_entry_id=row["source_entry_id"],
                            defaults={
                                "crm_order_item": order_item,
                                "crm_order_id": order_item.crm_order_id,
                                "dispatch_date": row["dispatch_date"],
                                "dispatch_quantity": row["dispatch_quantity"],
                                "party_name": row["party_name"],
                                "product_name": row["product_name"],
                                "ss_name": _ss_name(order_item),
                                "source_hash": row["source_hash"],
                            },
                        )
                    )

                    if created:

                        run.rows_created += 1

                    elif dispatch.source_hash == row["source_hash"]:

                        run.rows_unchanged += 1

                    else:

                        # Save revision before changing the record.
                        DispatchRevision.objects.create(
                            dispatch_record=dispatch,
                            sync_run=run,
                            old_quantity=dispatch.dispatch_quantity,
                            new_quantity=row["dispatch_quantity"],
                            old_hash=dispatch.source_hash,
                            new_hash=row["source_hash"],
                        )

                        dispatch.crm_order_item = order_item
                        dispatch.crm_order_id = order_item.crm_order_id
                        dispatch.dispatch_date = row["dispatch_date"]
                        dispatch.dispatch_quantity = row["dispatch_quantity"]
                        dispatch.party_name = row["party_name"]
                        dispatch.product_name = row["product_name"]
                        dispatch.ss_name = _ss_name(order_item)
                        dispatch.source_hash = row["source_hash"]

                        dispatch.save()

                        run.rows_updated += 1

                    # Mark raw record successfully processed.
                    raw.is_processed = True
                    raw.processing_error = ""

                    raw.save(
                        update_fields=[
                            "is_processed",
                            "processing_error",
                            "updated_at",
                        ]
                    )

            except Exception as exc:

                run.rows_failed += 1

                error_message = str(exc)[:4000]

                IMSRawRecord.objects.update_or_create(
                    integration=integration,
                    source_entry_id=row["source_entry_id"],
                    defaults={
                        "raw_data": row["raw_data"],
                        "row_hash": row["source_hash"],
                        "is_processed": False,
                        "processing_error": error_message,
                    },
                )

                _create_unread_alert_once(
                    integration,
                    alert_type="DISPATCH_ROW_PROCESSING",
                    severity=BusinessAlert.Severity.WARNING,
                    title="Dispatch row needs attention",
                    message=f"{row['source_entry_id']}: {error_message}",
                    entity_type="DISPATCH_SOURCE",
                )

        # ----------------------------------------------
        # 3. Refresh dashboard daily summaries
        # ----------------------------------------------

        _refresh_daily_summaries(integration)

        # ----------------------------------------------
        # 4. Complete sync run
        # ----------------------------------------------

        if run.rows_failed:
            run.status = IMSSyncRun.Status.PARTIAL
        else:
            run.status = IMSSyncRun.Status.SUCCESS

        run.completed_at = timezone.now()

        run.save()

        integration.last_synced_at = run.completed_at

        if run.rows_failed:
            integration.last_sync_status = (
                integration.SyncStatus.PARTIAL
            )
        else:
            integration.last_sync_status = (
                integration.SyncStatus.SUCCESS
            )

        integration.save(
            update_fields=[
                "last_synced_at",
                "last_sync_status",
                "updated_at",
            ]
        )

        return run

    except Exception as exc:

        run.status = IMSSyncRun.Status.FAILED
        run.error_message = str(exc)[:10000]
        run.completed_at = timezone.now()

        run.save()

        integration.last_synced_at = run.completed_at
        integration.last_sync_status = (
            integration.SyncStatus.FAILED
        )

        integration.save(
            update_fields=[
                "last_synced_at",
                "last_sync_status",
                "updated_at",
            ]
        )

        raise DispatchSyncError(str(exc)) from exc
