import hashlib
import re
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from itertools import chain

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.dateparse import parse_date
from openpyxl import load_workbook
from openpyxl.utils.datetime import from_excel

from orders.models import CRMVerifiedOrderItem
from .models import IMSDispatch, IMSDispatchItem, DispatchInboxOrder, DispatchInboxItem
from .utils import crm_code

BATCH_SIZE = 3000
MAX_IMPORT_ROWS = 250000


def _date_value(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    parsed = parse_date(str(value or '').strip()[:10])
    if not parsed:
        raise ValueError('Invalid dispatch date')
    return parsed


def _serial_datetime(value):
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            number = float(Decimal(str(value).strip()))
        except (InvalidOperation, TypeError, ValueError):
            try:
                dt = datetime.fromisoformat(str(value).strip())
            except ValueError:
                raise ValueError('Invalid Excel timestamp')
        else:
            dt = from_excel(number)
            if isinstance(dt, time):
                raise ValueError('Timestamp must include an Excel date')
    if timezone.is_aware(dt):
        return dt
    return timezone.make_aware(dt, timezone.get_current_timezone())


def _digest(*parts):
    raw = '|'.join(str(part) for part in parts)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _parse_order_ref(value):
    # Example: AM-AP11234@am-ap199316@46372.8035777431
    parts = str(value or '').strip().split('@')
    if len(parts) < 3:
        raise ValueError('Order/item reference must contain order@item@timestamp')
    clean = [part.strip().strip('[]()<> ') for part in parts]
    order_match = re.match(r'^(.+?)(\d+)$', clean[0], re.I)
    item_match = re.match(r'^(.+?)(\d+)$', clean[1], re.I)
    if not order_match or not item_match:
        raise ValueError('Could not read CRM order ID or CRM item ID')
    order_prefix, order_id = order_match.groups()
    item_prefix, item_id = item_match.groups()
    if order_prefix.casefold() != item_prefix.casefold():
        raise ValueError('Order and item CRM prefixes do not match')
    source_timestamp = _serial_datetime(clean[2])
    return int(order_id), int(item_id), order_prefix.casefold(), source_timestamp


def _process_batch(batch, created_by, stats, errors):
    # Last occurrence wins when the same unique key is repeated in one upload.
    deduped = {}
    for row in batch:
        deduped[row['legacy_key']] = row
    stats['unchanged'] += max(0, len(batch) - len(deduped))
    rows = list(deduped.values())
    if not rows:
        return

    item_ids = {row['item_id'] for row in rows}
    item_map = {
        item.pk: item
        for item in CRMVerifiedOrderItem.objects.select_related(
            'crm_order__crm_user', 'crm_order__original_order__ss_user', 'product'
        ).filter(pk__in=item_ids)
    }

    valid = []
    for row in rows:
        item = item_map.get(row['item_id'])
        reason = None
        if not item:
            reason = f"CRM item #{row['item_id']} was not found"
        elif item.crm_order_id != row['order_id']:
            reason = f"CRM item #{row['item_id']} does not belong to order #{row['order_id']}"
        elif crm_code(item.crm_order.crm_user).casefold() != row['crm_prefix']:
            reason = f"CRM prefix does not match item #{row['item_id']}"
        elif row['product_code'].casefold() not in {
            str(item.product.product_name).casefold(), str(item.product_id).casefold()
        }:
            reason = f"Product '{row['product_code']}' does not match CRM item #{row['item_id']}"

        if reason:
            stats['skipped'] += 1
            if len(errors) < 100:
                errors.append({'row': row['row'], 'error': reason})
            continue

        row['item'] = item
        row['group_key'] = _digest(row['order_id'], row['dispatch_date'].isoformat())
        valid.append(row)

    if not valid:
        return

    stats['valid_rows'] += len(valid)
    with transaction.atomic():
        group_keys = {row['group_key'] for row in valid}
        existing_headers = {
            obj.legacy_group_key: obj
            for obj in IMSDispatch.objects.filter(legacy_group_key__in=group_keys)
        }
        new_headers = []
        for row in valid:
            if row['group_key'] not in existing_headers:
                item = row['item']
                order = item.crm_order
                new_headers.append(IMSDispatch(
                    dispatch_date=row['dispatch_date'],
                    location=order.dispatch_location if order.dispatch_location in ('Delhi', 'Mumbai') else 'Delhi',
                    order=order,
                    party_name=(order.original_order.ss_user.party_name or order.original_order.ss_user.name or ''),
                    legacy_group_key=row['group_key'],
                    created_by=created_by,
                ))
                existing_headers[row['group_key']] = None
        if new_headers:
            IMSDispatch.objects.bulk_create(new_headers, ignore_conflicts=True, batch_size=BATCH_SIZE)
        header_map = {
            obj.legacy_group_key: obj
            for obj in IMSDispatch.objects.filter(legacy_group_key__in=group_keys)
        }

        keys = [row['legacy_key'] for row in valid]
        existing_items = {
            obj.legacy_key: obj
            for obj in IMSDispatchItem.objects.filter(legacy_key__in=keys)
        }
        to_create, to_update = [], []
        for row in valid:
            old = existing_items.get(row['legacy_key'])
            if old:
                changed = False
                if int(old.quantity) != row['quantity']:
                    old.quantity = row['quantity']
                    changed = True
                if old.source_timestamp != row['source_timestamp']:
                    old.source_timestamp = row['source_timestamp']
                    changed = True
                if changed:
                    to_update.append(old)
                    stats['updated'] += 1
                else:
                    stats['unchanged'] += 1
            else:
                item = row['item']
                to_create.append(IMSDispatchItem(
                    dispatch=header_map[row['group_key']],
                    crm_order_item=item,
                    product=item.product,
                    quantity=row['quantity'],
                    sampling=False,
                    legacy_key=row['legacy_key'],
                    source_timestamp=row['source_timestamp'],
                ))

        if to_update:
            IMSDispatchItem.objects.bulk_update(
                to_update, ['quantity', 'source_timestamp'], batch_size=BATCH_SIZE
            )
        if to_create:
            created = IMSDispatchItem.objects.bulk_create(
                to_create, ignore_conflicts=True, batch_size=BATCH_SIZE
            )
            stats['created'] += len(created)

        # Keep the lightweight dispatch queue in sync for historical rows touched by this import.
        eligible_items = [
            row['item'] for row in valid
            if row['item'].crm_order.status == 'APPROVED' and row['item'].crm_order.punched
            and not row['item'].is_rejected
        ]
        eligible_item_ids = [item.pk for item in eligible_items]
        sent_map = dict(
            IMSDispatchItem.objects.filter(crm_order_item_id__in=eligible_item_ids)
            .values('crm_order_item_id').annotate(total=Sum('quantity'))
            .values_list('crm_order_item_id', 'total')
        )
        existing_snapshot_ids = set(
            DispatchInboxItem.objects.filter(crm_order_item_id__in=eligible_item_ids)
            .values_list('crm_order_item_id', flat=True)
        )
        pending_items = [
            item for item in eligible_items
            if int(sent_map.get(item.pk, 0) or 0) < int(item.quantity)
        ]
        fully_sent_ids = [
            item.pk for item in eligible_items
            if int(sent_map.get(item.pk, 0) or 0) >= int(item.quantity)
            and item.pk in existing_snapshot_ids
        ]
        pending_order_ids = {item.crm_order_id for item in pending_items}
        existing_order_ids = set(
            DispatchInboxOrder.objects.filter(crm_order_id__in=pending_order_ids)
            .values_list('crm_order_id', flat=True)
        )
        missing_orders = [
            DispatchInboxOrder(crm_order_id=order_id)
            for order_id in pending_order_ids if order_id not in existing_order_ids
        ]
        if missing_orders:
            DispatchInboxOrder.objects.bulk_create(
                missing_orders, ignore_conflicts=True, batch_size=BATCH_SIZE
            )
        inbox_map = {
            row.crm_order_id: row.id
            for row in DispatchInboxOrder.objects.filter(crm_order_id__in=pending_order_ids)
        }
        snapshots_to_create = [
            DispatchInboxItem(
                inbox_order_id=inbox_map[item.crm_order_id],
                crm_order_item_id=item.pk, product_id=item.product_id,
            )
            for item in pending_items if item.pk not in existing_snapshot_ids
        ]
        if fully_sent_ids:
            DispatchInboxItem.objects.filter(crm_order_item_id__in=fully_sent_ids).delete()
        if snapshots_to_create:
            DispatchInboxItem.objects.bulk_create(
                snapshots_to_create, ignore_conflicts=True, batch_size=BATCH_SIZE
            )


def import_legacy_dispatch_workbook(upload, created_by, progress_callback=None):
    """Stream and idempotently import legacy Google Sheet rows into FG IMS."""
    workbook = load_workbook(upload, read_only=True, data_only=True)
    sheet = workbook.active
    iterator = sheet.iter_rows(values_only=True)
    first = next(iterator, None)
    if first is None:
        workbook.close()
        raise ValueError('The Excel file is empty.')

    first_text = ' '.join(str(value or '').strip().lower() for value in first[:5])
    has_header = any(token in first_text for token in ('date', 'item code', 'order item', 'party'))
    data_rows = iterator if has_header else chain([first], iterator)

    stats = {
        'rows_read': 0, 'valid_rows': 0, 'created': 0,
        'updated': 0, 'unchanged': 0, 'skipped': 0,
    }
    errors = []
    batch = []
    try:
        for excel_row, row in enumerate(data_rows, start=2 if has_header else 1):
            if not row or not any(value is not None for value in row[:5]):
                continue
            stats['rows_read'] += 1
            if stats['rows_read'] > MAX_IMPORT_ROWS:
                raise ValueError(f'File exceeds the {MAX_IMPORT_ROWS:,} row limit. Split it into smaller files.')
            try:
                if len(row) < 4:
                    raise ValueError('Expected Date, Item Code, Quantity and Order Item Reference columns')
                dispatch_date = _date_value(row[0])
                product_code = str(row[1] or '').strip()
                quantity_raw = Decimal(str(row[2]).strip())
                if quantity_raw == 0 or quantity_raw != quantity_raw.to_integral_value():
                    raise ValueError('Quantity must be a non-zero whole number')
                quantity = abs(int(quantity_raw))
                order_id, item_id, prefix, source_timestamp = _parse_order_ref(row[3])
                key = _digest(order_id, item_id, source_timestamp.isoformat(timespec='microseconds'))
                batch.append({
                    'row': excel_row, 'dispatch_date': dispatch_date,
                    'product_code': product_code, 'quantity': quantity,
                    'order_id': order_id, 'item_id': item_id,
                    'crm_prefix': prefix, 'source_timestamp': source_timestamp,
                    'legacy_key': key,
                })
            except Exception as exc:
                stats['skipped'] += 1
                if len(errors) < 100:
                    errors.append({'row': excel_row, 'error': str(exc)})
            if len(batch) >= BATCH_SIZE:
                _process_batch(batch, created_by, stats, errors)
                batch.clear()
                if progress_callback:
                    progress_callback(stats.copy(), errors[:])
        if batch:
            _process_batch(batch, created_by, stats, errors)
            if progress_callback:
                progress_callback(stats.copy(), errors[:])
    finally:
        workbook.close()

    return {
        **stats,
        'errors': errors,
        'errors_truncated': stats['skipped'] > len(errors),
    }
