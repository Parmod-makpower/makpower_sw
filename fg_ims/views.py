import logging
import re
from datetime import timedelta
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from itertools import chain

from django.conf import settings
from django.db import transaction
from django.db.models import Sum, Q, Count, Exists, OuterRef, Max
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date
from openpyxl import Workbook, load_workbook
from openpyxl.utils.datetime import from_excel
from rest_framework.pagination import PageNumberPagination
from rest_framework.exceptions import ParseError
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.parsers import MultiPartParser, FormParser

from orders.models import CRMVerifiedOrder, CRMVerifiedOrderItem, SSOrder
from products.models import Product
from products.utils import write_to_sheet
from .models import DispatchInboxOrder, FGTransaction, IMSSamplingProduct, IMSSamplingResult, ReceivedFromOption
from .models import BalanceRefreshJob, FGIMSDeleteJob
from .balance_refresh import (
    start_balance_refresh_job, retry_balance_refresh_job,
    run_balance_refresh_inline,
)
from .permissions import IsFGIMSUser, IsFGIMSAdmin, CanDispatch, CanViewSamplingReport, is_admin
from .utils import crm_code, order_number

BATCH_SIZE = 800
logger = logging.getLogger(__name__)


def parse_import_date(value):
    """Accept Excel date cells, Excel serials, and common exported date strings."""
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
            continue
    return None


def parse_import_quantity(value):
    raw = str(value if value is not None else "").strip().replace(",", "")
    if not raw:
        raise ValueError("Quantity is blank")
    number = Decimal(raw)
    if number != number.to_integral_value():
        raise ValueError("Quantity must be a whole number")
    return int(number)


def party_for_order(order):
    ss = order.original_order.ss_user
    return (ss.party_name or ss.name or ss.user_id or "").strip()


def excel_serial(dt):
    local = timezone.localtime(dt) if timezone.is_aware(dt) else dt
    return (local.date() - date(1899, 12, 30)).days + (
        local.hour * 3600 + local.minute * 60 + local.second + local.microsecond / 1_000_000
    ) / 86400


def make_sheet_id(order, item, dt):
    # Keep the exact AP convention already used by the live Sheet writer.
    order_ref = order_number(order)
    item_ref = f"{crm_code(order.crm_user).lower()}{item.pk}"
    return f"{order_ref}@{item_ref}@{excel_serial(dt):.15f}"


def make_inout_id(dt):
    return f"@{excel_serial(dt):.15f}"


def sheet_append(rows):
    if rows:
        write_to_sheet(settings.SHEET_ID_NEW, "Main FG", rows)


def sync_item_balance(item_ids):
    """Rebuild CRM item balances from quantity and Software-origin dispatches.

    Legacy Google Sheet rows remain reportable but are not re-subtracted because
    pre-cutover CRM balances may already include those historical dispatches.
    """
    ids = list({int(x) for x in item_ids if x})
    for offset in range(0, len(ids), BATCH_SIZE):
        batch = ids[offset:offset + BATCH_SIZE]
        totals = dict(
            FGTransaction.objects.filter(
                crm_order_item_id__in=batch,
                kind=FGTransaction.Kind.DISPATCH,
                source=FGTransaction.Source.SOFTWARE,
            ).values("crm_order_item_id").annotate(v=Sum("signed_quantity"))
            .values_list("crm_order_item_id", "v")
        )
        items = list(CRMVerifiedOrderItem.objects.filter(pk__in=batch).only(
            CRMVerifiedOrderItem._meta.pk.name, "quantity"
        ))
        for item in items:
            item.balance = int(item.quantity or 0) + int(totals.get(item.pk) or 0)
        if items:
            CRMVerifiedOrderItem.objects.bulk_update(items, ["balance"], batch_size=BATCH_SIZE)


def refresh_inbox_orders_for_items(item_ids, rebuild_balances=True):
    ids = list({int(x) for x in item_ids if x})
    if not ids:
        return
    if rebuild_balances:
        sync_item_balance(ids)

    order_ids = set()
    for offset in range(0, len(ids), BATCH_SIZE):
        batch = ids[offset:offset + BATCH_SIZE]
        order_ids.update(CRMVerifiedOrderItem.objects.filter(
            pk__in=batch
        ).values_list("crm_order_id", flat=True))

    order_id_list = list(order_ids)
    cutoff = timezone.localdate() - timedelta(days=44)
    for offset in range(0, len(order_id_list), BATCH_SIZE):
        batch = order_id_list[offset:offset + BATCH_SIZE]
        valid_order_ids = set(CRMVerifiedOrder.objects.filter(
            pk__in=batch, status="APPROVED", punched=True,
            verified_at__date__gte=cutoff
        ).values_list("id", flat=True))
        pending_order_ids = set(CRMVerifiedOrderItem.objects.filter(
            crm_order_id__in=valid_order_ids, is_rejected=False, balance__gt=0
        ).values_list("crm_order_id", flat=True).distinct())
        non_pending = set(batch) - pending_order_ids
        if non_pending:
            DispatchInboxOrder.objects.filter(crm_order_id__in=non_pending).delete()
        existing = set(DispatchInboxOrder.objects.filter(
            crm_order_id__in=pending_order_ids
        ).values_list("crm_order_id", flat=True))
        missing = pending_order_ids - existing
        if missing:
            DispatchInboxOrder.objects.bulk_create(
                [DispatchInboxOrder(crm_order_id=x) for x in missing],
                ignore_conflicts=True, batch_size=BATCH_SIZE
            )


def row_data(obj):
    return {
        "id": obj.pk, "external_id": obj.external_id, "kind": obj.kind,
        "transaction_date": obj.transaction_date, "product_id": obj.product_id,
        "product_name": obj.product.product_name,
        "signed_quantity": obj.signed_quantity, "quantity": abs(obj.signed_quantity),
        "direction": obj.kind, "received_from_name": obj.party_name,
        "party_name": obj.party_name, "location": obj.location, "crm_order_id": obj.crm_order_id,
        "crm_order_item_id": obj.crm_order_item_id, "source": obj.source,
        "sheet_synced_at": obj.sheet_synced_at, "sheet_sync_error": obj.sheet_sync_error,
        "created_by_id": obj.created_by_id,
    }


def append_transactions_to_sheet(objects):
    objects = list(objects)
    if not objects:
        return
    ids = [x.pk for x in objects]
    try:
        sheet_append([[
            x.transaction_date.isoformat(), x.product.product_name,
            int(x.signed_quantity), x.external_id, x.party_name
        ] for x in objects])
        FGTransaction.objects.filter(pk__in=ids).update(
            sheet_synced_at=timezone.now(), sheet_sync_error=""
        )
    except Exception as exc:
        FGTransaction.objects.filter(pk__in=ids).update(sheet_sync_error=str(exc)[:4000])


class Pagination(PageNumberPagination):
    page_size = 50
    page_size_query_param = "page_size"
    max_page_size = 200




class PendingOrdersView(APIView):
    permission_classes = [CanDispatch]

    def get(self, request):
        inbox_qs = DispatchInboxOrder.objects.select_related(
            "crm_order__crm_user",
            "crm_order__original_order__ss_user",
        ).order_by(
            "-crm_order__verified_at",
            "-crm_order_id",
        )

        mode = (request.query_params.get("mode") or "ids").lower()

        # STEP 1: Send all Inbox order numbers to frontend.
        if mode == "ids":
            results = []

            for inbox in inbox_qs.iterator(chunk_size=1000):
                order = inbox.crm_order

                results.append({
                    "crm_order_id": order.pk,
                    "order_id": order_number(order),
                    "order_number": order_number(order),
                    "party_name": party_for_order(order),
                    "verified_at": order.verified_at,
                    "order_date": order.original_order.created_at,
                    "crm_name": order.crm_user.name or order.crm_user.user_id,
                })

            return Response({
                "count": len(results),
                "results": results,
            })

        # STEP 2: Load selected order from Inbox.
        order_id = request.query_params.get("order_id")

        if not order_id:
            return Response(
                {"detail": "order_id is required to load an order."},
                status=400,
            )

        inbox = get_object_or_404(
            inbox_qs,
            crm_order_id=order_id,
        )

        order = inbox.crm_order

        # Load only remaining pending products.
        items = order.items.select_related("product").filter(
            is_rejected=False,
            balance__gt=0,
        ).only(
            CRMVerifiedOrderItem._meta.pk.name,
            "quantity",
            "balance",
            "product_id",
            "product__product_name",
        )

        result_items = []

        for item in items:
            balance = int(item.balance or 0)

            result_items.append({
                "crm_order_item_id": item.pk,
                "product_id": item.product_id,
                "product_name": item.product.product_name,
                "order_quantity": int(item.quantity or 0),
                "dispatched_quantity": int(item.quantity or 0) - balance,
                "pending_quantity": balance,
                "balance": balance,
            })

        return Response({
            "crm_order_id": order.pk,
            "order_id": order_number(order),
            "order_number": order_number(order),
            "party_name": party_for_order(order),
            "verified_at": order.verified_at,
            "order_date": order.original_order.created_at,
            "crm_name": order.crm_user.name or order.crm_user.user_id,
            "ss_name": order.original_order.ss_user.name or "",
            "remarks": order.remarks or "",
            "location_options": ["Delhi", "Mumbai"],
            "items": result_items,
        })


class PendingTimelineView(APIView):
    """Orders with a positive balance and no dispatch transaction yet."""
    permission_classes = [CanDispatch]

    def get(self, request):
        cutoff = timezone.localdate() - timedelta(days=6)
        dispatches = FGTransaction.objects.filter(
            kind=FGTransaction.Kind.DISPATCH
        ).filter(
            Q(crm_order_id=OuterRef("pk"))
            | Q(crm_order_item__crm_order_id=OuterRef("pk"))
        )
        pending_items = CRMVerifiedOrderItem.objects.filter(
            crm_order_id=OuterRef("pk"), is_rejected=False, balance__gt=0
        )
        qs = CRMVerifiedOrder.objects.filter(
            status="APPROVED", punched=True, verified_at__date__gte=cutoff,
            verified_at__date__lte=timezone.localdate(),
        ).annotate(
            has_dispatch=Exists(dispatches),
            has_pending_items=Exists(pending_items),
            item_count=Count("items", filter=Q(items__is_rejected=False), distinct=True),
            order_quantity=Sum("items__quantity", filter=Q(items__is_rejected=False)),
        ).filter(
            has_dispatch=False, has_pending_items=True
        ).select_related(
            "crm_user", "original_order__ss_user"
        ).order_by("-verified_at", "-pk").distinct()

        if not is_admin(request.user) and request.user.role == "CRM":
            qs = qs.filter(crm_user=request.user)

        page = Pagination()
        rows = page.paginate_queryset(qs, request)
        results = []
        for order in rows:
            results.append({
                "id": order.pk,
                "inbox_id": order.pk,
                "order_number": order_number(order),
                "party_name": party_for_order(order),
                "crm_name": order.crm_user.name or order.crm_user.user_id,
                "ss_name": order.original_order.ss_user.name or "",
                "source_order_id": order.original_order.order_id,
                "punched_at": order.verified_at,
                "verified_at": order.verified_at,
                "item_count": int(order.item_count or 0),
                "order_quantity": int(order.order_quantity or 0),
                "remarks": order.remarks or "",
            })
        return page.get_paginated_response(results)


class DispatchCreateView(APIView):
    permission_classes = [CanDispatch]

    def post(self, request):
        with transaction.atomic():
            order = get_object_or_404(
                CRMVerifiedOrder.objects.select_for_update().select_related(
                    "crm_user", "original_order__ss_user"
                ), pk=request.data.get("crm_order_id"), status="APPROVED", punched=True
            )
            lines = request.data.get("items") or []
            if not isinstance(lines, list) or not lines:
                return Response({"detail": "Select at least one product."}, status=400)
            submitted_ids = [str(line.get("crm_order_item_id")) for line in lines]
            if len(submitted_ids) != len(set(submitted_ids)):
                return Response({"detail": "Duplicate product lines are not allowed in one dispatch."}, status=400)
            dispatch_date = parse_date(str(request.data.get("dispatch_date") or "")) or timezone.localdate()
            location = (request.data.get("location") or order.dispatch_location or "").strip()
            now = timezone.now()
            to_create, item_ids = [], []
            for line in lines:
                try:
                    item_id, qty = int(line.get("crm_order_item_id")), int(line.get("quantity"))
                except (TypeError, ValueError):
                    return Response({"detail": "Invalid item or quantity."}, status=400)
                if qty <= 0:
                    return Response({"detail": "Quantity must be a positive whole number."}, status=400)
                item = get_object_or_404(
                    CRMVerifiedOrderItem.objects.select_for_update().select_related("product"),
                    pk=item_id, crm_order=order, is_rejected=False
                )
                # Over-dispatch is intentionally allowed to match the Google Sheet process.
                external_id = make_sheet_id(order, item, now)
                to_create.append(FGTransaction(
                    external_id=external_id,
                    kind=FGTransaction.Kind.DISPATCH, transaction_date=dispatch_date,
                    product=item.product, signed_quantity=-qty,
                    party_name=party_for_order(order), location=location,
                    crm_order=order, crm_order_item=item,
                    source_timestamp=now, source=FGTransaction.Source.SOFTWARE,
                    created_by=request.user,
                ))
                item_ids.append(item.pk)
            created_rows = FGTransaction.objects.bulk_create(to_create, batch_size=BATCH_SIZE)
            created_ids = [x.pk for x in created_rows]
            sync_item_balance(item_ids)

        # Google Sheets is contacted after the database commit; failure never rolls back
        # the saved transaction and is visible on the returned row.
        append_transactions_to_sheet(
            FGTransaction.objects.select_related("product").filter(pk__in=created_ids).order_by("id")
        )
        refresh_inbox_orders_for_items(item_ids, rebuild_balances=False)
        saved_rows = list(FGTransaction.objects.select_related("product").filter(pk__in=created_ids).order_by("id"))
        sync_error = next((x.sheet_sync_error for x in saved_rows if x.sheet_sync_error), "")
        return Response({
            "created": len(saved_rows), "results": [row_data(x) for x in saved_rows],
            "sheet_sync_error": sync_error,
        }, status=201)


class DispatchListView(APIView):
    permission_classes = [IsFGIMSUser]

    def get(self, request):
        qs = FGTransaction.objects.select_related("product")
        if not is_admin(request.user) and request.user.role == "CRM":
            qs = qs.filter(
                Q(kind__in=[FGTransaction.Kind.IN, FGTransaction.Kind.OUT])
                | Q(kind=FGTransaction.Kind.DISPATCH, crm_order__crm_user=request.user)
            )
        p = request.query_params
        if p.get("from_date"): qs = qs.filter(transaction_date__gte=p["from_date"])
        if p.get("to_date"): qs = qs.filter(transaction_date__lte=p["to_date"])
        page = Pagination()
        rows = page.paginate_queryset(qs, request)
        return page.get_paginated_response([row_data(x) for x in rows])


class TransactionListCreateView(APIView):
    permission_classes = [IsFGIMSUser]

    def get(self, request):
        qs = FGTransaction.objects.select_related("product").exclude(kind="DISPATCH")
        p = request.query_params
        if p.get("direction"): qs = qs.filter(kind=p["direction"].upper())
        if p.get("from_date"): qs = qs.filter(transaction_date__gte=p["from_date"])
        if p.get("to_date"): qs = qs.filter(transaction_date__lte=p["to_date"])
        if p.get("search"):
            t = p["search"].strip()
            qs = qs.filter(Q(external_id__startswith=t) | Q(external_id__iexact=t) |
                           Q(party_name__icontains=t) | Q(product__product_name__icontains=t))
        page = Pagination()
        rows = page.paginate_queryset(qs, request)
        return page.get_paginated_response([row_data(x) for x in rows])

    @transaction.atomic
    def post(self, request):
        kind = str(request.data.get("direction") or request.data.get("kind") or "").upper()
        if kind not in ("IN", "OUT"):
            return Response({"detail": "Direction must be IN or OUT."}, status=400)
        party = str(request.data.get("received_from") or request.data.get("party_name") or "").strip()
        lines = request.data.get("items") or [request.data]
        if not party or not isinstance(lines, list) or not lines:
            return Response({"detail": "Party and product lines are required."}, status=400)
        tx_date = parse_date(str(request.data.get("transaction_date") or "")) or timezone.localdate()
        now = timezone.now()
        result = []
        for line in lines:
            try:
                product = Product.objects.get(pk=line.get("product"))
                qty = int(line.get("quantity"))
            except (Product.DoesNotExist, TypeError, ValueError):
                return Response({"detail": "Select a valid product and quantity."}, status=400)
            if qty <= 0:
                return Response({"detail": "Quantity must be a positive whole number."}, status=400)
            signed = qty if kind == "IN" else -qty
            obj = FGTransaction.objects.create(
                external_id=make_inout_id(now + timedelta(microseconds=len(result))),
                kind=kind, transaction_date=tx_date, product=product,
                signed_quantity=signed, party_name=party,
                source_timestamp=now, source=FGTransaction.Source.SOFTWARE,
                created_by=request.user,
            )
            result.append(obj)
        transaction.on_commit(lambda ids=[x.pk for x in result]: append_transactions_to_sheet(
            FGTransaction.objects.select_related("product").filter(pk__in=ids).order_by("id")
        ))
        return Response([row_data(x) for x in result], status=201)


def can_edit_transaction(user, obj):
    """Only ADMIN and CRM may edit; CRM can edit their own dispatches and own IN/OUT rows."""
    if is_admin(user):
        return True
    if getattr(user, "role", None) != "CRM":
        return False
    if obj.kind == FGTransaction.Kind.DISPATCH:
        return bool(obj.crm_order_id and obj.crm_order.crm_user_id == user.pk)
    return obj.created_by_id == user.pk


class TransactionDetailView(APIView):
    permission_classes = [IsFGIMSUser]

    @transaction.atomic
    def patch(self, request, pk):
        # Lock only the transaction row. On PostgreSQL, select_for_update() combined
        # with select_related() on nullable crm_order can raise SQLSTATE 0A000
        # (FOR UPDATE cannot be applied to the nullable side of an outer join).
        obj = get_object_or_404(
            FGTransaction.objects.select_for_update(of=("self",)),
            pk=pk
        )
        if not can_edit_transaction(request.user, obj):
            return Response({"detail": "Only ADMIN or the owning CRM can edit this transaction."}, status=403)
        if "quantity" in request.data:
            try:
                qty = int(request.data["quantity"])
            except (TypeError, ValueError):
                return Response({"detail": "Quantity must be a whole number."}, status=400)
            if qty < 0:
                return Response({"detail": "Quantity cannot be negative. Use 0 to neutralize an entry."}, status=400)
            obj.signed_quantity = (-1 if obj.kind in ("DISPATCH", "OUT") else 1) * qty
        if "transaction_date" in request.data:
            parsed_date = parse_date(str(request.data["transaction_date"]))
            if not parsed_date:
                return Response({"detail": "Enter a valid transaction date."}, status=400)
            obj.transaction_date = parsed_date
        if "party_name" in request.data:
            obj.party_name = str(request.data["party_name"]).strip()
        obj.save()
        if obj.kind == FGTransaction.Kind.DISPATCH and obj.crm_order_item_id:
            sync_item_balance([obj.crm_order_item_id])
            refresh_inbox_orders_for_items([obj.crm_order_item_id], rebuild_balances=False)
        obj.refresh_from_db()
        obj = FGTransaction.objects.select_related("product", "crm_order").get(pk=obj.pk)
        return Response(row_data(obj))


class TransactionBulkDeleteView(APIView):
    """Queue deletion of selected FG transactions or all FG transactions for ADMIN."""
    permission_classes = [IsFGIMSUser]

    def post(self, request):
        delete_all = request.data.get("all") is True
        if delete_all:
            if not is_admin(request.user):
                return Response({"detail": "Only ADMIN can delete all FG data."}, status=403)
            total = FGTransaction.objects.count()
            max_pk = FGTransaction.objects.aggregate(v=Max("pk"))["v"] or 0
            job = FGIMSDeleteJob.objects.create(
                delete_all=True, total_rows=total, max_pk=max_pk, created_by=request.user
            )
        else:
            raw_ids = request.data.get("ids") or []
            if not isinstance(raw_ids, list) or not raw_ids:
                return Response({"detail": "Select at least one transaction to delete."}, status=400)
            if len(raw_ids) > 50000:
                return Response({"detail": "Please select no more than 50,000 entries in one delete job."}, status=400)
            try:
                ids = list(dict.fromkeys(int(value) for value in raw_ids))
            except (TypeError, ValueError):
                return Response({"detail": "Invalid transaction IDs."}, status=400)
            objects = list(FGTransaction.objects.select_related("crm_order").filter(pk__in=ids).only(
                "id", "kind", "crm_order_id", "crm_order__crm_user_id", "created_by_id"
            ))
            if len(objects) != len(ids):
                return Response({"detail": "One or more selected transactions were not found."}, status=404)
            if any(not can_edit_transaction(request.user, obj) for obj in objects):
                return Response({"detail": "You do not have permission to delete one or more selected entries."}, status=403)
            job = FGIMSDeleteJob.objects.create(
                delete_all=False, transaction_ids=ids, total_rows=len(ids), created_by=request.user
            )

        return Response({"job": delete_job_payload(job)}, status=202)


class TransactionBulkDeleteJobStatusView(APIView):
    permission_classes = [IsFGIMSUser]

    def get(self, request, job_id):
        job = get_object_or_404(FGIMSDeleteJob, pk=job_id)
        if not is_admin(request.user) and job.created_by_id != request.user.pk:
            return Response({"detail": "You cannot view this delete job."}, status=403)
        return Response({"job": delete_job_payload(job)})


def delete_job_payload(job):
    return {
        "id": job.pk, "status": job.status, "delete_all": job.delete_all,
        "total_rows": job.total_rows, "processed_rows": job.processed_rows,
        "deleted_rows": job.deleted_rows, "progress_percent": job.progress_percent,
        "error_message": job.error_message,
        "detail": f"Deleted {job.deleted_rows:,} FG transaction(s)." if job.status == FGIMSDeleteJob.Status.COMPLETED else "",
        "created_at": job.created_at, "started_at": job.started_at, "finished_at": job.finished_at,
    }


class ReceivedFromView(APIView):
    """Shared backend list for IN/OUT Received From and location options."""
    permission_classes = [IsFGIMSUser]

    def get(self, request):
        options = ReceivedFromOption.objects.filter(
            is_active=True
        ).order_by("name")

        return Response(list(options.values("id", "name")))

    def post(self, request):
        name = str(request.data.get("name") or "").strip()

        if not name:
            return Response(
                {"detail": "Location / Received From name is required."},
                status=400
            )

        if len(name) > 180:
            return Response(
                {"detail": "Name cannot exceed 180 characters."},
                status=400
            )

        # Prevent duplicate names, ignoring uppercase/lowercase.
        obj = ReceivedFromOption.objects.filter(
            name__iexact=name
        ).first()

        created = False

        if obj:
            if not obj.is_active:
                obj.is_active = True
                obj.save(update_fields=["is_active"])
        else:
            obj = ReceivedFromOption.objects.create(
                name=name,
                created_by=request.user
            )
            created = True

        return Response(
            {"id": obj.id, "name": obj.name},
            status=201 if created else 200
        )


class SamplingProductListCreateView(APIView):
    permission_classes = [IsFGIMSUser]
    def get(self, request):
        return Response([{"id": x.id, "product": x.product_id, "product_name": x.product.product_name, "is_active": x.is_active}
                         for x in IMSSamplingProduct.objects.select_related("product").order_by("product__product_name")])
    def post(self, request):
        if not is_admin(request.user): return Response({"detail": "Only ADMIN can manage sampling products."}, status=403)
        product = get_object_or_404(Product, pk=request.data.get("product"))
        obj, _ = IMSSamplingProduct.objects.update_or_create(
            product=product, defaults={"is_active": bool(request.data.get("is_active", True)), "added_by": request.user}
        )
        return Response({"id": obj.id, "product": product.pk, "product_name": product.product_name, "is_active": obj.is_active}, status=201)


class SamplingRecalculateView(APIView):
    permission_classes = [CanViewSamplingReport]
    def post(self, request):
        # This is deliberately explicit: expensive party/product aggregation never runs on page load.
        configs = list(IMSSamplingProduct.objects.filter(is_active=True).select_related("product"))
        if not configs:
            IMSSamplingResult.objects.all().delete()
            return Response({"updated": 0})
        party_names = list(SSOrder.objects.values_list("ss_user__party_name", "ss_user__name", "ss_user__user_id").distinct())
        parties = {}
        for a, b, c in party_names:
            name = (a or b or c or "").strip()
            if name: parties[name.casefold()] = name
        sampled_rows = FGTransaction.objects.filter(
            kind="DISPATCH", product_id__in=[x.product_id for x in configs]
        ).exclude(party_name="").values("party_name", "product_id").annotate(
            total=Sum("signed_quantity")
        )
        sampled = {
            (str(row["party_name"]).strip().casefold(), row["product_id"]): abs(int(row["total"] or 0))
            for row in sampled_rows
        }
        for party in FGTransaction.objects.filter(kind="DISPATCH").exclude(party_name="").values_list("party_name", flat=True).distinct():
            name = str(party).strip()
            if name:
                parties.setdefault(name.casefold(), name)
        with transaction.atomic():
            IMSSamplingResult.objects.all().delete()
            batch = []
            for key, name in parties.items():
                for cfg in configs:
                    sampled_qty = sampled.get((key, cfg.product_id), 0)
                    batch.append(IMSSamplingResult(
                        party_key=key, party_name=name, product_id=cfg.product_id,
                        is_sampled=sampled_qty > 0, sampled_quantity=sampled_qty
                    ))
                    if len(batch) >= BATCH_SIZE:
                        IMSSamplingResult.objects.bulk_create(batch, batch_size=BATCH_SIZE)
                        batch = []
            if batch: IMSSamplingResult.objects.bulk_create(batch, batch_size=BATCH_SIZE)
        return Response({"updated": IMSSamplingResult.objects.count(), "calculated_at": timezone.now()})


class SamplingReportView(APIView):
    permission_classes = [CanViewSamplingReport]
    def get(self, request):
        qs = IMSSamplingResult.objects.select_related("product").order_by("party_name", "product__product_name")
        term = (request.query_params.get("search") or "").strip()
        if term: qs = qs.filter(Q(party_name__icontains=term) | Q(product__product_name__icontains=term))
        page = Pagination()
        rows = page.paginate_queryset(qs, request)
        return page.get_paginated_response([{
            "party_name": x.party_name, "product_id": x.product_id,
            "product_name": x.product.product_name, "status": "DONE" if x.is_sampled else "PENDING",
            "is_sampled": x.is_sampled, "sampled_quantity": x.sampled_quantity,
            "last_calculated_at": x.last_calculated_at,
        } for x in rows])


class LegacyDispatchImportView(APIView):
    """
    Stream-import the Main FG workbook.

    Expected columns: Date, Item Name, Stock, ID, Party.
    Dispatch and OUT quantities are stored negative; IN is stored positive.
    External ID is the upsert key, so retrying a partially completed large file is safe.
    """
    permission_classes = [IsFGIMSAdmin]
    parser_classes = [MultiPartParser, FormParser]

    HEADER_ALIASES = {
        "date": {"date", "transactiondate", "dispatchdate"},
        "product": {"item", "itemname", "product", "productname", "fgname"},
        "quantity": {"stock", "quantity", "qty", "signedquantity"},
        "external_id": {"id", "externalid", "transactionid", "rowid"},
        "party": {"party", "partyname", "receivedfrom", "receivedfromlocation"},
    }

    @staticmethod
    def _header_key(value):
        return re.sub(r"[^a-z0-9]", "", str(value or "").strip().casefold())

    @classmethod
    def _header_map(cls, row):
        normalized = [cls._header_key(value) for value in (row or [])]
        mapping = {}
        for field, aliases in cls.HEADER_ALIASES.items():
            for index, value in enumerate(normalized):
                if value in aliases:
                    mapping[field] = index
                    break
        return mapping

    @staticmethod
    def _cell(row, index, default=None):
        if index is None or index >= len(row):
            return default
        return row[index]

    @staticmethod
    def _dispatch_refs(external_id):
        parts = str(external_id).strip().split("@")
        if len(parts) != 3 or not all(parts):
            raise ValueError("Dispatch ID must contain Order@Item@ExcelDateTime.")
        # Different legacy systems may use different prefixes, and some
        # dispatch IDs may not map to CRM database IDs at all. Extract numeric
        # suffixes when present; the transaction itself is still importable.
        order_match = re.match(r"^(.*?)(\d+)$", parts[0], re.I)
        item_match = re.match(r"^(.*?)(\d+)$", parts[1], re.I)
        order_id = int(order_match.group(2)) if order_match else None
        item_id = int(item_match.group(2)) if item_match else None
        return order_id, item_id, parts[2]

    def post(self, request):
        try:
            upload = (
                request.FILES.get("file")
                or request.FILES.get("excel_file")
                or request.FILES.get("upload")
            )
            if upload is None:
                return Response({
                    "detail": "No Excel file was received. Send the workbook in multipart field 'file'.",
                    "received_file_fields": list(request.FILES.keys()),
                }, status=400)

            filename = str(getattr(upload, "name", "") or "").lower()
            if filename and not filename.endswith((".xlsx", ".xlsm")):
                return Response({
                    "detail": "Unsupported file type. Save the workbook as .xlsx or .xlsm and upload again."
                }, status=400)
            if not getattr(upload, "size", 0):
                return Response({"detail": "The uploaded Excel file is empty."}, status=400)

            try:
                workbook = load_workbook(upload, read_only=True, data_only=True)
            except Exception as exc:
                return Response({
                    "detail": "Could not open this Excel workbook. Open it in Excel and save it as .xlsx before uploading.",
                    "reason": str(exc)[:300],
                }, status=400)

            stats = {
                "created": 0, "updated": 0, "unchanged": 0,
                "skipped": 0, "processed": 0, "errors": [],
            }
            touched_count = 0
            try:
                required_headers = {"date", "product", "quantity", "external_id"}
                selected_sheet = None
                selected_header = None
                selected_header_row = 1
                partial_header = None

                # The workbook may have an Instructions tab selected when saved.
                # Find the actual Main FG data tab by its column headings.
                for candidate_sheet in workbook.worksheets:
                    candidate_iterator = candidate_sheet.iter_rows(values_only=True)
                    for candidate_row_number, candidate in enumerate(candidate_iterator, 1):
                        if not candidate or not any(value not in (None, "") for value in candidate):
                            continue
                        candidate_map = self._header_map(candidate)
                        if required_headers.issubset(candidate_map):
                            selected_sheet = candidate_sheet
                            selected_header = candidate
                            selected_header_row = candidate_row_number
                            break
                        if partial_header is None and set(candidate_map) & required_headers:
                            partial_header = (candidate_sheet, candidate, candidate_row_number)
                        break
                    if selected_sheet is not None:
                        break

                if selected_sheet is not None:
                    worksheet = selected_sheet
                    first_nonempty = selected_header
                    first_nonempty_row_number = selected_header_row
                    iterator = worksheet.iter_rows(values_only=True)
                    for _ in range(first_nonempty_row_number):
                        next(iterator, None)
                    header_map = self._header_map(first_nonempty)
                elif partial_header is not None:
                    worksheet, first_nonempty, first_nonempty_row_number = partial_header
                    iterator = worksheet.iter_rows(values_only=True)
                    for _ in range(first_nonempty_row_number):
                        next(iterator, None)
                    header_map = self._header_map(first_nonempty)
                else:
                    worksheet = workbook.active
                    iterator = worksheet.iter_rows(values_only=True)
                    first_nonempty = None
                    first_nonempty_row_number = 1
                    for candidate_row_number, candidate in enumerate(iterator, 1):
                        if candidate and any(value not in (None, "") for value in candidate):
                            first_nonempty = candidate
                            first_nonempty_row_number = candidate_row_number
                            break
                    if first_nonempty is None:
                        return Response(stats, status=200)
                    header_map = self._header_map(first_nonempty)
                    iterator = worksheet.iter_rows(values_only=True)
                    for _ in range(first_nonempty_row_number):
                        next(iterator, None)

                has_header = required_headers.issubset(header_map)
                header_like = bool(set(header_map) & {"date", "product", "quantity", "external_id"})
                if header_like and not has_header:
                    missing = sorted(required_headers - set(header_map))
                    return Response({
                        "detail": "Excel header is incomplete. Required columns: Date, Item Name, Stock, ID. Missing: " + ", ".join(missing)
                    }, status=400)
                if has_header:
                    indexes = {
                        "date": header_map["date"],
                        "product": header_map["product"],
                        "quantity": header_map["quantity"],
                        "external_id": header_map["external_id"],
                        "party": header_map.get("party"),
                    }
                    data_rows = iterator
                    first_data_row_number = first_nonempty_row_number + 1
                else:
                    # Headerless exports retain the agreed five-column order.
                    indexes = {
                        "date": 0, "product": 1, "quantity": 2,
                        "external_id": 3, "party": 4,
                    }
                    data_rows = chain([first_nonempty], iterator)
                    first_data_row_number = first_nonempty_row_number

                products = Product.objects.only(Product._meta.pk.name,"product_name",).iterator(chunk_size=3000)
                product_by_name, product_by_id = {}, {}
                for product in products:
                    name = str(product.product_name or "").strip().casefold()
                    if name:
                        product_by_name.setdefault(name, product)
                    product_by_id[str(product.pk)] = product

                batch = []
                seen_inout_external_ids = set()

                def add_error(row_number, message):
                    stats["skipped"] += 1
                    if len(stats["errors"]) < 100:
                        stats["errors"].append({"row": row_number, "error": str(message)[:300]})

                def process_batch(rows):
                    nonlocal touched_count
                    if not rows:
                        return
                    # If an ID repeats in one workbook batch, the last row is authoritative.
                    deduped = {}
                    for parsed in rows:
                        deduped[parsed["external_id"]] = parsed
                    stats["unchanged"] += len(rows) - len(deduped)
                    parsed_rows = list(deduped.values())

                    order_ids = {
                        row["order_id"] for row in parsed_rows
                        if row["kind"] == FGTransaction.Kind.DISPATCH
                    }
                    item_ids = {
                        row["item_id"] for row in parsed_rows
                        if row["kind"] == FGTransaction.Kind.DISPATCH
                    }
                    order_map = {
                        obj.pk: obj for obj in CRMVerifiedOrder.objects.filter(pk__in=order_ids)
                    }
                    item_map = {
                        obj.pk: obj
                        for obj in CRMVerifiedOrderItem.objects.only(
                            CRMVerifiedOrderItem._meta.pk.name,
                            "crm_order_id",
                            "product_id",
                        ).filter(pk__in=item_ids)
                    }

                    valid_rows = []
                    touched_batch = set()
                    for parsed in parsed_rows:
                        # A dispatch can originate from the legacy SS/Google Sheet flow and
                        # may have no matching CRMVerifiedOrder / CRMVerifiedOrderItem.
                        # Keep the transaction for reporting; link it only when both refs
                        # resolve consistently and the product matches.
                        parsed["crm_order_id"] = None
                        parsed["crm_order_item_id"] = None
                        if parsed["kind"] == FGTransaction.Kind.DISPATCH:
                            order = order_map.get(parsed["order_id"])
                            item = item_map.get(parsed["item_id"])
                            if (
                                order and item
                                and item.crm_order_id == order.pk
                                and item.product_id == parsed["product"].pk
                            ):
                                parsed["crm_order_id"] = order.pk
                                parsed["crm_order_item_id"] = item.pk
                                touched_batch.add(item.pk)
                        valid_rows.append(parsed)

                    if not valid_rows:
                        return

                    external_ids = [row["external_id"] for row in valid_rows]
                    existing_map = {
                        obj.external_id: obj
                        for obj in FGTransaction.objects.filter(external_id__in=external_ids)
                    }
                    to_create, to_update = [], []
                    update_fields = [
                        "kind", "transaction_date", "product", "signed_quantity",
                        "party_name", "crm_order", "crm_order_item",
                        "source_timestamp", "source", "updated_at",
                    ]
                    now = timezone.now()

                    for parsed in valid_rows:
                        defaults = {
                            "kind": parsed["kind"],
                            "transaction_date": parsed["date"],
                            "product_id": parsed["product"].pk,
                            "signed_quantity": parsed["signed"],
                            "party_name": parsed["party"],
                            "crm_order_id": parsed["crm_order_id"],
                            "crm_order_item_id": parsed["crm_order_item_id"],
                            "source_timestamp": parsed["source_timestamp"],
                            "source": parsed["source"],
                        }
                        old = existing_map.get(parsed["external_id"])
                        if old is None:
                            to_create.append(FGTransaction(
                                external_id=parsed["external_id"],
                                kind=parsed["kind"],
                                transaction_date=parsed["date"],
                                product=parsed["product"],
                                signed_quantity=parsed["signed"],
                                party_name=parsed["party"],
                                crm_order_id=parsed["crm_order_id"],
                                crm_order_item_id=parsed["crm_order_item_id"],
                                source_timestamp=parsed["source_timestamp"],
                                source=parsed["source"],
                            ))
                            stats["created"] += 1
                        else:
                            if old.crm_order_item_id:
                                touched_batch.add(old.crm_order_item_id)
                            changed = (
                                old.kind != defaults["kind"]
                                or old.transaction_date != defaults["transaction_date"]
                                or old.product_id != defaults["product_id"]
                                or old.signed_quantity != defaults["signed_quantity"]
                                or old.party_name != defaults["party_name"]
                                or old.crm_order_id != defaults["crm_order_id"]
                                or old.crm_order_item_id != defaults["crm_order_item_id"]
                                or old.source_timestamp != defaults["source_timestamp"]
                                or old.source != defaults["source"]
                            )
                            if changed:
                                for field, value in defaults.items():
                                    setattr(old, field, value)
                                old.updated_at = now
                                to_update.append(old)
                                stats["updated"] += 1
                            else:
                                stats["unchanged"] += 1

                    with transaction.atomic():
                        if to_create:
                            FGTransaction.objects.bulk_create(
                                to_create, ignore_conflicts=True, batch_size=BATCH_SIZE
                            )
                        if to_update:
                            FGTransaction.objects.bulk_update(
                                to_update, update_fields, batch_size=BATCH_SIZE
                            )

                    if touched_batch:
                        refresh_inbox_orders_for_items(touched_batch, rebuild_balances=True)
                        touched_count += len(touched_batch)

                for row_number, row in enumerate(data_rows, first_data_row_number):
                    if not row or not any(value not in (None, "") for value in row):
                        continue
                    try:
                        raw_date = self._cell(row, indexes["date"])
                        raw_product = self._cell(row, indexes["product"])
                        raw_quantity = self._cell(row, indexes["quantity"])
                        raw_external_id = self._cell(row, indexes["external_id"])
                        raw_party = self._cell(row, indexes["party"], "")
                        parsed_date = parse_import_date(raw_date)
                        product_code = str(raw_product or "").strip()
                        if isinstance(raw_product, (int, float, Decimal)):
                            numeric_product_id = Decimal(str(raw_product))
                            if numeric_product_id == numeric_product_id.to_integral_value():
                                product_code = str(int(numeric_product_id))
                        signed_quantity = parse_import_quantity(raw_quantity)
                        # Zero-quantity rows are valid audit entries and must be retained.
                        external_id = str(raw_external_id or "").strip()
                        party_name = str(raw_party or "").strip()

                        if not parsed_date:
                            raise ValueError("Invalid or blank transaction date.")
                        if not product_code:
                            raise ValueError("Product / Item Name is blank.")
                        if not external_id:
                            raise ValueError("External ID is blank.")
                        if len(external_id) > 190:
                            raise ValueError("External ID exceeds 190 characters.")

                        product = (
                            product_by_name.get(product_code.casefold())
                            or product_by_id.get(product_code)
                        )
                        if product is None:
                            raise ValueError(f"Product not found: {product_code}")

                        order_id = item_id = None
                        source_timestamp = None
                        if external_id.startswith("@"):
                            inout_parts = external_id.split("@")
                            if len(inout_parts) != 2 or not inout_parts[1]:
                                raise ValueError("IN/OUT ID must have the format @ExcelDateTime.")
                            kind = (
                                FGTransaction.Kind.IN if signed_quantity > 0
                                else FGTransaction.Kind.OUT
                            )
                            signed_quantity = abs(signed_quantity) if kind == FGTransaction.Kind.IN else -abs(signed_quantity)
                            source = FGTransaction.Source.GOOGLE_SHEET
                            # Main FG IN/OUT IDs contain only Excel timestamp. Keep the
                            # original ID for its first occurrence (so existing imports
                            # continue to upsert), and disambiguate later rows with their
                            # stable worksheet row number. This prevents different products
                            # sharing the timestamp from overwriting one another.
                            if external_id in seen_inout_external_ids:
                                external_id = f"{external_id}#R{row_number}"
                            else:
                                seen_inout_external_ids.add(external_id)
                            try:
                                source_timestamp = timezone.make_aware(
                                    from_excel(float(Decimal(inout_parts[1]))),
                                    timezone.get_current_timezone()
                                )
                            except Exception:
                                source_timestamp = None
                        elif "@" in external_id:
                            kind = FGTransaction.Kind.DISPATCH
                            order_id, item_id, serial = self._dispatch_refs(external_id)
                            source = (
                                FGTransaction.Source.SOFTWARE
                                if "-AP" in external_id.split("@", 1)[0].upper()
                                else FGTransaction.Source.GOOGLE_SHEET
                            )
                            try:
                                source_timestamp = timezone.make_aware(
                                    from_excel(float(Decimal(serial))),
                                    timezone.get_current_timezone()
                                )
                            except Exception:
                                source_timestamp = None
                            signed_quantity = -abs(signed_quantity)
                        else:
                            raise ValueError("ID must start with @ for IN/OUT or contain Order@Item@Date for Dispatch.")

                        batch.append({
                            "row": row_number, "date": parsed_date,
                            "product": product, "signed": signed_quantity,
                            "external_id": external_id, "party": party_name,
                            "kind": kind, "order_id": order_id, "item_id": item_id,
                            "source_timestamp": source_timestamp, "source": source,
                        })
                        stats["processed"] += 1
                        if len(batch) >= BATCH_SIZE:
                            process_batch(batch)
                            batch.clear()
                    except Exception as exc:
                        add_error(row_number, exc)

                if batch:
                    process_batch(batch)

                return Response({
                    **stats,
                    "touched_items": touched_count,
                }, status=200)
            finally:
                workbook.close()

        except ParseError as exc:
            logger.warning("FG IMS multipart upload parse failed: %s", exc)
            return Response({
                "detail": "The Excel upload request could not be read as multipart form data. Please retry the upload.",
                "reason": str(exc)[:300],
            }, status=400)
        except Exception as exc:
            logger.exception("FG IMS Excel import failed")
            return Response({
                "detail": "Excel import stopped because the server could not process a batch.",
                "reason": str(exc)[:500],
            }, status=500)


def refresh_all_crm_balances():
    """CLI compatibility wrapper; HTTP requests must use the background job API."""
    return run_balance_refresh_inline()


def _balance_refresh_job_data(job):
    if not job:
        return None

    total = int(job.total_items or 0) + int(job.total_inbox_orders or 0)
    processed = int(job.processed_items or 0) + int(job.processed_inbox_orders or 0)

    if job.status == BalanceRefreshJob.Status.COMPLETED:
        percent = 100
    elif job.phase == BalanceRefreshJob.Phase.BALANCES:
        percent = int((job.processed_items / job.total_items) * 95) if job.total_items else 0
    elif job.phase == BalanceRefreshJob.Phase.INBOX_CLEANUP:
        percent = 95
    else:
        inbox_percent = (
            int((job.processed_inbox_orders / job.total_inbox_orders) * 5)
            if job.total_inbox_orders else 0
        )
        percent = min(99, 95 + inbox_percent)

    return {
        "id": job.pk,
        "status": job.status,
        "phase": job.phase,
        "progress_percent": max(0, min(100, percent)),
        "processed_items": int(job.processed_items or 0),
        "total_items": int(job.total_items or 0),
        "processed_inbox_orders": int(job.processed_inbox_orders or 0),
        "total_inbox_orders": int(job.total_inbox_orders or 0),
        "processed_records": processed,
        "total_records": total,
        "error_message": job.error_message,
        "created_at": job.created_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "heartbeat_at": job.heartbeat_at,
    }


class BalanceRefreshView(APIView):
    permission_classes = [IsFGIMSAdmin]

    def get(self, request):
        job = BalanceRefreshJob.objects.order_by("-created_at", "-pk").first()
        return Response({"job": _balance_refresh_job_data(job)})

    def post(self, request):
        try:
            job, created = start_balance_refresh_job(request.user)
            return Response(
                {
                    "detail": (
                        "Balance refresh job queued."
                        if created else "A balance refresh job is already active."
                    ),
                    "created": created,
                    "job": _balance_refresh_job_data(job),
                },
                status=202 if created else 200,
            )
        except Exception:
            logger.exception("Could not start FG IMS balance refresh job")
            return Response(
                {"detail": "Could not start the balance refresh. Check server logs."},
                status=500,
            )


class BalanceRefreshRetryView(APIView):
    permission_classes = [IsFGIMSAdmin]

    def post(self, request, job_id):
        try:
            job = retry_balance_refresh_job(job_id)
            return Response({
                "detail": "Balance refresh resumed from its last saved checkpoint.",
                "job": _balance_refresh_job_data(job),
            }, status=202)
        except BalanceRefreshJob.DoesNotExist:
            return Response({"detail": "Balance refresh job was not found."}, status=404)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=409)
        except Exception:
            logger.exception("Could not retry FG IMS balance refresh job")
            return Response(
                {"detail": "Could not retry the balance refresh. Check server logs."},
                status=500,
            )


class DashboardView(APIView):
    permission_classes = [IsFGIMSUser]

    def get(self, request):
        today = timezone.localdate()
        p = request.query_params
        start_date = parse_date(p.get("from_date", "")) or (today - timedelta(days=29))
        end_date = parse_date(p.get("to_date", "")) or today
        qs = FGTransaction.objects.select_related("product", "crm_order__crm_user").filter(
            transaction_date__gte=start_date, transaction_date__lte=end_date
        )
        if not is_admin(request.user) and request.user.role == "CRM":
            qs = qs.filter(crm_order__crm_user=request.user)

        totals = {r["kind"]: int(r["total"] or 0) for r in qs.values("kind").annotate(total=Sum("signed_quantity"))}
        daily_rows = qs.values("transaction_date", "kind").annotate(total=Sum("signed_quantity")).order_by("transaction_date")
        daily = {}
        for row in daily_rows:
            key = row["transaction_date"].isoformat()
            daily.setdefault(key, {"date": key, "dispatch_quantity": 0, "in_quantity": 0, "out_quantity": 0})
            kind = row["kind"]
            value = abs(int(row["total"] or 0))
            if kind == "DISPATCH": daily[key]["dispatch_quantity"] = value
            elif kind == "IN": daily[key]["in_quantity"] = value
            elif kind == "OUT": daily[key]["out_quantity"] = value

        dispatch_qs = qs.filter(kind="DISPATCH")
        top_products_qs = dispatch_qs.values("product__product_name").annotate(
            total=Sum("signed_quantity"), entries=Count("id")
        ).order_by("total")[:10]
        top_products = [{"product_name": r["product__product_name"], "quantity": abs(int(r["total"] or 0)), "entries": r["entries"]} for r in top_products_qs]
        party_qs = dispatch_qs.exclude(party_name="").values("party_name").annotate(
            total=Sum("signed_quantity"), entries=Count("id")
        ).order_by("total")[:10]
        party_performance = [{"party_name": r["party_name"], "quantity": abs(int(r["total"] or 0)), "entries": r["entries"]} for r in party_qs]
        crm_qs = dispatch_qs.filter(crm_order__isnull=False).values(
            "crm_order__crm_user_id", "crm_order__crm_user__name", "crm_order__crm_user__user_id"
        ).annotate(total=Sum("signed_quantity"), entries=Count("id")).order_by("total")[:10]
        crm_performance = [{"crm_name": r["crm_order__crm_user__name"] or r["crm_order__crm_user__user_id"] or f'CRM #{r["crm_order__crm_user_id"]}',
                            "quantity": abs(int(r["total"] or 0)), "entries": r["entries"]} for r in crm_qs]
        latest = [row_data(x) for x in qs.order_by("-transaction_date", "-id")[:12]]
        return Response({
            "from_date": start_date, "to_date": end_date,
            "dispatch_quantity": abs(totals.get("DISPATCH", 0)),
            "in_quantity": abs(totals.get("IN", 0)), "out_quantity": abs(totals.get("OUT", 0)),
            "total_entries": qs.count(), "trend": list(daily.values()),
            "top_products": top_products, "party_performance": party_performance,
            "crm_performance": crm_performance, "latest_activity": latest,
        })


class TransactionImportTemplateView(APIView):
    permission_classes = [IsFGIMSAdmin]

    def get(self, request):
        wb = Workbook(write_only=True)
        ws = wb.create_sheet("Main FG Import")
        ws.append(["Date", "Item Name", "Stock", "ID", "Party"])
        guide = wb.create_sheet("Instructions")
        guide.append(["Column", "Required format"])
        guide.append(["Date", "Excel date or YYYY-MM-DD"])
        guide.append(["Item Name", "Exact Product Name or existing Product ID"])
        guide.append(["Stock", "Dispatch/OUT negative; IN positive"])
        guide.append(["ID", "Unique external ID; existing ID is updated only when values change"])
        guide.append(["Party", "Party / Received From"])
        out = BytesIO()
        wb.save(out)
        out.seek(0)
        return FileResponse(out, as_attachment=True, filename="fg-ims-import-template.xlsx")


class TransactionExportView(APIView):
    permission_classes = [IsFGIMSAdmin]
    def get(self, request):
        qs = FGTransaction.objects.select_related("product").order_by("transaction_date", "id")
        wb = Workbook(write_only=True); ws = wb.create_sheet("Main FG")
        ws.append(["Date", "Item Name", "Stock", "ID", "Party"])
        for x in qs.iterator(chunk_size=3000):
            ws.append([x.transaction_date.isoformat(), x.product.product_name, x.signed_quantity, x.external_id, x.party_name])
        out = BytesIO(); wb.save(out); out.seek(0)
        return FileResponse(out, as_attachment=True, filename="fg-ims-main-fg-export.xlsx")
