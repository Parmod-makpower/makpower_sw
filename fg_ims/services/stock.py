from decimal import Decimal, InvalidOperation
from datetime import date

from django.db import IntegrityError, transaction
from django.utils import timezone

from fg_ims.models import IMSStockAudit, IMSStockBalance, IMSStockLedger

CRM_DISPATCH_PREFIXES = {
    "Ankita Dhingra": "AD-AP", "Prince Gupta": "PG-AP", "Ajit Mishra": "AM-AP",
    "Harish Sharma": "HS-AP", "Simran Khanna": "SK-AP", "Rahul Kumar": "RK-AP",
    "Vivek Sharma": "VS-AP", "Aarti Singh": "AS-AP", "Kritika Jha": "KJ-AP",
}

def crm_dispatch_prefix(crm_user):
    name = (getattr(crm_user, "name", "") or "").strip()
    if name in CRM_DISPATCH_PREFIXES:
        return CRM_DISPATCH_PREFIXES[name]
    initials = "".join(part[0] for part in name.split() if part).upper()
    return f"{initials or 'CRM'}-AP"


def _whole_positive_quantity(value):
    """Reject fractional quantities instead of silently truncating them."""
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Quantity must be a positive whole number.")

    if not number.is_finite() or number <= 0 or number != number.to_integral_value():
        raise ValueError("Quantity must be a positive whole number.")
    return int(number)


def _same_external_movement(existing, *, product, location, direction, quantity,
                            source, transaction_date, party_name, reference):
    expected_date = transaction_date or existing.transaction_date
    return (
        existing.product_id == product.pk
        and existing.location_id == location.pk
        and existing.direction == direction
        and existing.quantity == quantity
        and existing.source == source
        and existing.transaction_date == expected_date
        and existing.party_name == (party_name or "").strip()
        and existing.reference == (reference or "").strip()
    )


def excel_serial_now(transaction_date=None):
    """Google Sheets serial date including local time fraction."""
    local_now = timezone.localtime(timezone.now())
    tx_date = transaction_date or local_now.date()
    seconds = local_now.hour * 3600 + local_now.minute * 60 + local_now.second + local_now.microsecond / 1_000_000
    return Decimal((tx_date - date(1899, 12, 30)).days) + (Decimal(str(seconds)) / Decimal(86400))


def sheet_display_id(ledger, serial=None):
    serial = serial if serial is not None else ledger.sheet_date_value
    serial_text = format(Decimal(serial), '.13f').rstrip('0').rstrip('.')
    try:
        item = ledger.dispatch_item
        order = item.dispatch.order
        prefix = crm_dispatch_prefix(order.crm_user)
        return f"{prefix}{order.pk}@{prefix.lower()}{item.crm_order_item_id}@{serial_text}"
    except Exception:
        return f"@{serial_text}"


def append_ledger_rows_to_main_fg(ledger_ids):
    """Append committed movements to Main FG; failures are recorded for retry."""
    from django.conf import settings
    from django.utils import timezone as django_timezone
    from fg_ims.models import IMSStockLedger
    from products.utils import write_to_sheet
    rows = []
    ledgers = list(IMSStockLedger.objects.select_related('product').filter(id__in=ledger_ids).order_by('id'))
    for row in ledgers:
        serial = row.sheet_date_value or excel_serial_now(row.transaction_date)
        sheet_id = row.sheet_id or sheet_display_id(row, serial)
        signed = row.quantity if row.direction == IMSStockLedger.Direction.IN else -row.quantity
        rows.append([row.transaction_date.isoformat(), row.product.product_name, int(signed), sheet_id, row.party_name, float(serial)])
    if not rows:
        return
    try:
        write_to_sheet(settings.SHEET_ID_NEW, 'Main FG', rows)
        IMSStockLedger.objects.filter(id__in=ledger_ids).update(sheet_synced_at=django_timezone.now(), sheet_sync_error='')
    except Exception as exc:
        IMSStockLedger.objects.filter(id__in=ledger_ids).update(sheet_sync_error=str(exc)[:4000])
        # Stock is already committed. Never roll it back because Sheets is unavailable.


@transaction.atomic
def post_stock_movement(
    *, product, location, direction, quantity, source, transaction_date=None,
    party_name="", reference="", external_id=None, transfer_id=None,
    remarks="", user=None, reversal_of=None, sheet_date_value=None,
):
    """
    Append one stock ledger movement and update its cached balance atomically.

    Ledger rows are the source of truth. Negative balances are intentionally
    permitted. IMSStockBalance is a transactional read-optimized projection.
    """
    quantity = _whole_positive_quantity(quantity)

    if direction not in (IMSStockLedger.Direction.IN, IMSStockLedger.Direction.OUT):
        raise ValueError("Invalid stock direction.")
    if source not in IMSStockLedger.Source.values:
        raise ValueError("Invalid stock movement source.")
    if external_id is not None:
        external_id = str(external_id).strip()
        if not external_id:
            external_id = None
        elif len(external_id) > 160:
            raise ValueError("External ID cannot exceed 160 characters.")

    tx_date = transaction_date or timezone.localdate()
    normalized_party = (party_name or "").strip()
    normalized_reference = (reference or "").strip()

    if external_id:
        existing = IMSStockLedger.objects.filter(external_id=external_id).first()
        if existing:
            if not _same_external_movement(
                existing,
                product=product,
                location=location,
                direction=direction,
                quantity=quantity,
                source=source,
                transaction_date=tx_date,
                party_name=normalized_party,
                reference=normalized_reference,
            ):
                raise ValueError(
                    "This external ID already exists with different stock movement data."
                )
            return existing, False

    try:
        with transaction.atomic():
            ledger = IMSStockLedger.objects.create(
                product=product,
                location=location,
                direction=direction,
                quantity=quantity,
                transaction_date=tx_date,
                source=source,
                party_name=normalized_party,
                reference=normalized_reference,
                external_id=external_id,
                transfer_id=transfer_id,
                remarks=remarks or "",
                created_by=user,
                reversal_of=reversal_of,
            )
    except IntegrityError:
        if external_id:
            existing = IMSStockLedger.objects.filter(external_id=external_id).first()
            if existing:
                if not _same_external_movement(
                    existing,
                    product=product,
                    location=location,
                    direction=direction,
                    quantity=quantity,
                    source=source,
                    transaction_date=tx_date,
                    party_name=normalized_party,
                    reference=normalized_reference,
                ):
                    raise ValueError(
                        "This external ID already exists with different stock movement data."
                    )
                return existing, False
        raise

    serial = sheet_date_value if sheet_date_value is not None else excel_serial_now(tx_date)
    ledger.sheet_date_value = serial
    ledger.sheet_id = f"@{format(serial, '.13f').rstrip('0').rstrip('.')}"
    ledger.save(update_fields=["sheet_date_value", "sheet_id"])

    # Savepoint handles concurrent creation of the unique product/location row.
    try:
        with transaction.atomic():
            IMSStockBalance.objects.create(product=product, location=location, quantity=0)
    except IntegrityError:
        pass

    balance = IMSStockBalance.objects.select_for_update().get(
        product=product, location=location
    )
    balance_before = balance.quantity
    balance.quantity += (
        quantity if direction == IMSStockLedger.Direction.IN else -quantity
    )
    balance.save(update_fields=["quantity", "updated_at"])

    IMSStockAudit.objects.create(
        ledger=ledger,
        action="CREATED",
        before_data={"balance_before": balance_before},
        after_data={
            "product_id": product.pk,
            "location_id": location.pk,
            "direction": direction,
            "quantity": quantity,
            "source": source,
            "balance_after": balance.quantity,
        },
        actor=user,
    )
    return ledger, True


@transaction.atomic
def post_location_transfer(
    *, product, from_location, to_location, quantity, transaction_date=None,
    party_name="", reference="", remarks="", user=None,
):
    """Create paired OUT/IN ledger entries as one atomic location transfer."""
    from uuid import uuid4

    quantity = _whole_positive_quantity(quantity)
    if from_location.pk == to_location.pk:
        raise ValueError("Source and destination locations must be different.")

    transfer_id = uuid4()
    shared_serial = excel_serial_now(transaction_date)
    out_row, _ = post_stock_movement(
        product=product,
        location=from_location,
        direction=IMSStockLedger.Direction.OUT,
        quantity=quantity,
        source=IMSStockLedger.Source.TRANSFER,
        transaction_date=transaction_date,
        party_name=party_name,
        reference=reference,
        transfer_id=transfer_id,
        remarks=remarks,
        user=user,
        sheet_date_value=shared_serial,
    )
    in_row, _ = post_stock_movement(
        product=product,
        location=to_location,
        direction=IMSStockLedger.Direction.IN,
        quantity=quantity,
        source=IMSStockLedger.Source.TRANSFER,
        transaction_date=transaction_date,
        party_name=party_name,
        reference=reference,
        transfer_id=transfer_id,
        remarks=remarks,
        user=user,
        sheet_date_value=shared_serial,
    )
    return out_row, in_row
