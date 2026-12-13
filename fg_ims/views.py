import csv
import hashlib
import io
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import BigIntegerField, Count, Exists, F, Max, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.http import HttpResponse
from django.utils.timezone import localtime
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import generics, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response
from rest_framework.views import APIView

from orders.models import CRMVerifiedOrder, CRMVerifiedOrderItem
from products.models import Product

from .models import (
    IMSDispatch,
    IMSDispatchItem,
    IMSImportBatch,
    IMSLocation,
    IMSSamplingProduct,
    IMSStockBalance,
    IMSStockLedger,
)
from .permissions import (
    CanDispatch,
    CanViewSamplingReport,
    IsFGIMSAdmin,
    IsFGIMSUser,
    is_admin,
)
from .serializers import (
    DispatchCreateSerializer,
    DispatchSerializer,
    LocationSerializer,
    SamplingProductSerializer,
    StockBalanceSerializer,
    StockLedgerSerializer,
)
from .services.stock import post_location_transfer, post_stock_movement, excel_serial_now, append_ledger_rows_to_main_fg, sheet_display_id, crm_dispatch_prefix
from .pagination import EnterprisePageNumberPagination


def _date_range(request, default_days=89):
    today = timezone.localdate()
    raw_start = request.query_params.get("from_date")
    raw_end = request.query_params.get("to_date")
    start = parse_date(raw_start) if raw_start else today - timedelta(days=default_days)
    end = parse_date(raw_end) if raw_end else today
    if not start or not end or start > end:
        return None, None
    return start, end


class LocationListCreateView(generics.ListCreateAPIView):
    pagination_class = None
    """All FG IMS users may view active locations; only ADMIN manages them."""
    queryset = IMSLocation.objects.filter(is_active=True).order_by("name")
    serializer_class = LocationSerializer

    def get_permissions(self):
        if self.request.method == "POST":
            return [IsFGIMSUser()]
        return [IsFGIMSUser()]

    def perform_create(self, serializer):
        if not (is_admin(self.request.user) or self.request.user.role in {"DIS", "AC", "PUR", "RW", "REJ"}):
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("Only stock operators can add locations.")
        serializer.save(created_by=self.request.user)


class StockBalanceListView(generics.ListAPIView):
    pagination_class = EnterprisePageNumberPagination
    serializer_class = StockBalanceSerializer
    permission_classes = [IsFGIMSUser]

    def get_queryset(self):
        user = self.request.user
        if not is_admin(user) and user.role == "CRM":
            return IMSStockBalance.objects.none()

        queryset = IMSStockBalance.objects.select_related(
            "product", "location"
        ).all()
        params = self.request.query_params
        if params.get("location"):
            queryset = queryset.filter(location_id=params["location"])
        if params.get("product"):
            queryset = queryset.filter(product_id=params["product"])
        if params.get("negative") == "true":
            queryset = queryset.filter(quantity__lt=0)
        if params.get("search"):
            queryset = queryset.filter(product__product_name__icontains=params["search"])
        return queryset.order_by("product__product_name", "location__name")


class StockLedgerListCreateView(generics.ListCreateAPIView):
    pagination_class = EnterprisePageNumberPagination
    serializer_class = StockLedgerSerializer
    permission_classes = [IsFGIMSUser]

    def get_queryset(self):
        queryset = IMSStockLedger.objects.select_related(
            "product", "location", "created_by"
        ).all()
        user = self.request.user

        if not is_admin(user) and user.role == "CRM":
            queryset = queryset.filter(
                dispatch_item__dispatch__order__original_order__assigned_crm=user,
                dispatch_item__dispatch__order__crm_user=user,
            )
        elif not is_admin(user) and user.role not in {"DIS", "AC", "PUR", "RW", "REJ"}:
            return IMSStockLedger.objects.none()

        params = self.request.query_params
        for key, field in (
            ("product", "product_id"),
            ("location", "location_id"),
            ("source", "source"),
            ("direction", "direction"),
        ):
            if params.get(key):
                queryset = queryset.filter(**{field: params[key]})
        if params.get("from_date"):
            queryset = queryset.filter(transaction_date__gte=params["from_date"])
        if params.get("to_date"):
            queryset = queryset.filter(transaction_date__lte=params["to_date"])
        return queryset.order_by("-transaction_date", "-id")

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        if not (
            is_admin(request.user)
            or request.user.role in {"DIS", "AC", "PUR", "RW", "REJ"}
        ):
            return Response(
                {"detail": "You are not permitted to create manual stock movements."},
                status=status.HTTP_403_FORBIDDEN,
            )

        # Multi-line purchase/stock movement: all products share one Excel serial timestamp.
        bulk_items = request.data.get("items")
        if isinstance(bulk_items, list):
            from uuid import uuid4
            location = get_object_or_404(IMSLocation, pk=request.data.get("location"), is_active=True)
            direction = request.data.get("direction")
            if direction not in {IMSStockLedger.Direction.IN, IMSStockLedger.Direction.OUT}:
                return Response({"detail": "direction must be IN or OUT."}, status=status.HTTP_400_BAD_REQUEST)
            source = request.data.get("source") or ("PURCHASE" if direction == "IN" else "OTHER")
            if source not in IMSStockLedger.Source.values or source == IMSStockLedger.Source.DISPATCH:
                return Response({"detail": "Invalid manual stock source."}, status=status.HTTP_400_BAD_REQUEST)
            if not bulk_items:
                return Response({"detail": "Add at least one product line."}, status=status.HTTP_400_BAD_REQUEST)
            tx_date = parse_date(request.data.get("transaction_date") or "") or timezone.localdate()
            shared_serial = excel_serial_now(tx_date)
            party_name = (request.data.get("party_name") or "").strip()
            ledger_ids = []
            for line in bulk_items:
                product = get_object_or_404(Product, pk=line.get("product"))
                ledger, created = post_stock_movement(
                    product=product, location=location, direction=direction,
                    quantity=line.get("quantity"), source=source, transaction_date=tx_date,
                    party_name=party_name, reference=request.data.get("reference", ""),
                    external_id=f"FGIMS:{uuid4()}", remarks=request.data.get("remarks", ""),
                    user=request.user, sheet_date_value=shared_serial,
                )
                if created:
                    ledger_ids.append(ledger.id)
            if ledger_ids:
                transaction.on_commit(lambda ids=ledger_ids: append_ledger_rows_to_main_fg(ids))
            return Response({"created": len(ledger_ids), "ledger_ids": ledger_ids, "sheet_id": f"@{format(shared_serial, '.13f').rstrip('0').rstrip('.')}"}, status=status.HTTP_201_CREATED)

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        if data["source"] == IMSStockLedger.Source.DISPATCH:
            return Response(
                {"detail": "Order dispatch must use the dispatch endpoint."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            ledger, created = post_stock_movement(
                product=data["product"],
                location=data["location"],
                direction=data["direction"],
                quantity=data["quantity"],
                source=data["source"],
                transaction_date=data.get("transaction_date"),
                party_name=data.get("party_name"),
                reference=data.get("reference"),
                external_id=data.get("external_id"),
                remarks=data.get("remarks"),
                user=request.user,
            )
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if created:
            transaction.on_commit(lambda ledger_id=ledger.id: append_ledger_rows_to_main_fg([ledger_id]))
        return Response(
            self.get_serializer(ledger).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class StockTransferView(APIView):
    permission_classes = [IsFGIMSUser]

    def post(self, request):
        if not (is_admin(request.user) or request.user.role in {"DIS", "AC"}):
            return Response(
                {"detail": "Not permitted."},
                status=status.HTTP_403_FORBIDDEN,
            )

        try:
            product = get_object_or_404(Product, pk=request.data.get("product_id"))
            source = get_object_or_404(
                IMSLocation, pk=request.data.get("from_location_id"), is_active=True
            )
            target = get_object_or_404(
                IMSLocation, pk=request.data.get("to_location_id"), is_active=True
            )
            rows = post_location_transfer(
                product=product,
                from_location=source,
                to_location=target,
                quantity=request.data.get("quantity"),
                transaction_date=request.data.get("transaction_date"),
                party_name=request.data.get("party_name", ""),
                reference=request.data.get("reference", ""),
                remarks=request.data.get("remarks", ""),
                user=request.user,
            )
        except (ValueError, TypeError) as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        ledger_ids = [rows[0].id, rows[1].id]
        transaction.on_commit(lambda ids=ledger_ids: append_ledger_rows_to_main_fg(ids))
        return Response(
            {
                "out_ledger_id": rows[0].id,
                "in_ledger_id": rows[1].id,
                "transfer_id": str(rows[0].transfer_id),
            },
            status=status.HTTP_201_CREATED,
        )


def _crm_dispatch_prefix(crm_user):
    return crm_dispatch_prefix(crm_user)


class PendingOrdersView(APIView):
    """Return only approved, punched orders that still have dispatch quantity.

    The dispatch screen loads this eligible list once and performs its search
    locally, so typing in the order picker never triggers another API request.
    """
    permission_classes = [CanDispatch]

    def get(self, request):
        dispatched_total = IMSDispatchItem.objects.filter(
            crm_order_item_id=OuterRef("pk")
        ).order_by().values("crm_order_item_id").annotate(
            total=Sum("quantity")
        ).values("total")[:1]
        pending_items = CRMVerifiedOrderItem.objects.filter(
            crm_order_id=OuterRef("pk"), is_rejected=False
        ).annotate(
            dispatched_total=Coalesce(
                Subquery(dispatched_total, output_field=BigIntegerField()), Value(0)
            )
        ).filter(quantity__gt=F("dispatched_total"))
        orders = CRMVerifiedOrder.objects.filter(
            status="APPROVED", punched=True,
        ).filter(Exists(pending_items)).select_related(
            "original_order__ss_user", "original_order__assigned_crm", "crm_user"
        ).prefetch_related("items__product").order_by("-verified_at", "-id")
        order_rows = list(orders)
        item_ids = [item.id for order in order_rows for item in order.items.all() if not item.is_rejected]
        totals = {
            row["crm_order_item_id"]: row["total"] or 0
            for row in IMSDispatchItem.objects.filter(crm_order_item_id__in=item_ids)
            .values("crm_order_item_id").annotate(total=Coalesce(Sum("quantity"), 0))
        }
        results = []
        for order in order_rows:
            items = []
            for item in order.items.all():
                if item.is_rejected:
                    continue
                dispatched = int(totals.get(item.id, 0))
                pending = max(int(item.quantity) - dispatched, 0)
                if pending:
                    items.append({
                        "crm_order_item_id": item.id, "product_id": item.product_id,
                        "product_name": item.product.product_name, "order_quantity": item.quantity,
                        "dispatched_quantity": dispatched, "pending_quantity": pending,
                    })
            if not items:
                continue
            ss = order.original_order.ss_user
            crm_prefix = _crm_dispatch_prefix(order.crm_user)
            results.append({
                "crm_order_id": order.id,
                "order_id": order.original_order.order_id,
                "dispatch_search_id": f"{crm_prefix}{order.id}",
                "verified_order_id": order.id,
                "crm_prefix": crm_prefix,
                "verified_at": order.verified_at,
                "party_name": ss.party_name or ss.name or ss.user_id,
                "ss_name": ss.name or ss.user_id,
                "crm_name": order.crm_user.name or order.crm_user.user_id,
                "items": items,
            })
        return Response({"count": len(results), "results": results})


class DispatchCreateView(APIView):
    permission_classes = [CanDispatch]

    @transaction.atomic
    def post(self, request):
        serializer = DispatchCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        order = get_object_or_404(
            CRMVerifiedOrder.objects.select_for_update().select_related(
                "original_order__ss_user",
                "original_order__assigned_crm",
                "crm_user",
            ),
            pk=data["crm_order_id"],
            status="APPROVED",
            punched=True,
        )
        # Dispatch always leaves the FG Store; users do not select a location here.
        location, _ = IMSLocation.objects.get_or_create(name="FG Store", defaults={"is_active": True})
        if not location.is_active:
            location.is_active = True
            location.save(update_fields=["is_active"])


        requested_ids = [line["crm_order_item_id"] for line in data["items"]]
        if len(requested_ids) != len(set(requested_ids)):
            return Response(
                {"detail": "An order item can appear only once in a dispatch request."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Lock all requested order-item rows in a stable order to prevent
        # concurrent DIS users from dispatching the same pending quantity.
        locked_items = {
            item.pk: item
            for item in CRMVerifiedOrderItem.objects.select_for_update()
            .select_related("product")
            .filter(
                pk__in=requested_ids,
                crm_order=order,
                is_rejected=False,
            )
            .order_by("pk")
        }
        if len(locked_items) != len(requested_ids):
            return Response(
                {"detail": "One or more order items are invalid, rejected, or do not belong to this order."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        validated_lines = []
        for line in data["items"]:
            item = locked_items[line["crm_order_item_id"]]
            already_dispatched = (
                IMSDispatchItem.objects.filter(crm_order_item=item).aggregate(
                    total=Coalesce(Sum("quantity"), 0)
                )["total"]
                or 0
            )
            pending = int(item.quantity) - int(already_dispatched)
            if pending <= 0:
                return Response(
                    {"detail": f"{item.product.product_name}: no pending quantity remains."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if line["quantity"] > pending:
                return Response(
                    {
                        "detail": (
                            f"{item.product.product_name}: dispatch quantity exceeds "
                            f"pending quantity ({pending})."
                        )
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            validated_lines.append((item, line["quantity"]))

        ss_user = order.original_order.ss_user
        dispatch = IMSDispatch.objects.create(
            dispatch_date=data.get("dispatch_date") or timezone.localdate(),
            location=location,
            order=order,
            party_name=ss_user.party_name or ss_user.name or ss_user.user_id,
            remarks=data.get("remarks", ""),
            created_by=request.user,
        )

        sheet_ledger_ids = []
        for item, quantity in validated_lines:
            ledger, _ = post_stock_movement(
                product=item.product,
                location=location,
                direction=IMSStockLedger.Direction.OUT,
                quantity=quantity,
                source=IMSStockLedger.Source.DISPATCH,
                transaction_date=dispatch.dispatch_date,
                party_name=dispatch.party_name,
                reference=str(order.original_order.order_id),
                external_id=f"FGDISP:{dispatch.dispatch_no}:{item.id}",
                remarks=dispatch.remarks,
                user=request.user,
            )
            sampling = IMSSamplingProduct.objects.filter(
                product_id=item.product_id, is_active=True
            ).exists()
            dispatch_item = IMSDispatchItem.objects.create(
                dispatch=dispatch,
                crm_order_item=item,
                product=item.product,
                quantity=quantity,
                stock_ledger=ledger,
                sampling=sampling,
            )
            ledger.sheet_id = sheet_display_id(ledger, ledger.sheet_date_value)
            ledger.save(update_fields=["sheet_id"])
            sheet_ledger_ids.append(ledger.id)

        transaction.on_commit(lambda ids=sheet_ledger_ids: append_ledger_rows_to_main_fg(ids))
        return Response(
            DispatchSerializer(dispatch).data,
            status=status.HTTP_201_CREATED,
        )


class DispatchListView(generics.ListAPIView):
    pagination_class = EnterprisePageNumberPagination
    serializer_class = DispatchSerializer
    permission_classes = [IsFGIMSUser]

    def get_queryset(self):
        queryset = (
            IMSDispatch.objects.select_related(
                "location", "order", "created_by", "order__original_order", "order__crm_user"
            )
            .prefetch_related("items__product")
            .all()
        )
        user = self.request.user
        if not is_admin(user) and user.role == "CRM":
            queryset = queryset.filter(
                order__original_order__assigned_crm=user,
                order__crm_user=user,
            )

        params = self.request.query_params
        if params.get("from_date"):
            queryset = queryset.filter(dispatch_date__gte=params["from_date"])
        if params.get("to_date"):
            queryset = queryset.filter(dispatch_date__lte=params["to_date"])
        if params.get("search"):
            queryset = queryset.filter(
                Q(party_name__icontains=params["search"])
                | Q(order__original_order__order_id__icontains=params["search"])
            )
        return queryset.order_by("-dispatch_date", "-id")


class SamplingProductListCreateView(generics.ListCreateAPIView):
    pagination_class = EnterprisePageNumberPagination
    queryset = IMSSamplingProduct.objects.select_related("product").all().order_by(
        "product__product_name"
    )
    serializer_class = SamplingProductSerializer
    permission_classes = [IsFGIMSAdmin]

    def perform_create(self, serializer):
        serializer.save(added_by=self.request.user)


@api_view(["GET"])
@permission_classes([CanViewSamplingReport])
def sampling_report(request):
    """Show only mapped products that a party has not yet received as sample."""
    from orders.models import SSOrder

    products_qs = IMSSamplingProduct.objects.filter(is_active=True).values(
        "product_id", "product__product_name"
    ).order_by("product__product_name")
    parties_qs = SSOrder.objects.order_by().values(
        "ss_user_id", "ss_user__party_name", "ss_user__name", "ss_user__user_id"
    ).distinct()
    if not is_admin(request.user):
        parties_qs = parties_qs.filter(assigned_crm=request.user)
    search = (request.query_params.get("search") or "").strip()
    if search:
        parties_qs = parties_qs.filter(
            Q(ss_user__party_name__icontains=search) | Q(ss_user__name__icontains=search)
            | Q(ss_user__user_id__icontains=search)
        )
    product_search = (request.query_params.get("product_search") or "").strip()
    if product_search:
        products_qs = products_qs.filter(product__product_name__icontains=product_search)
    if request.query_params.get("product"):
        products_qs = products_qs.filter(product_id=request.query_params["product"])

    parties = list(parties_qs.order_by("ss_user__party_name", "ss_user_id"))
    products = list(products_qs)
    party_ids = [party["ss_user_id"] for party in parties]
    product_ids = [product["product_id"] for product in products]
    sent_pairs = set()
    if party_ids and product_ids:
        sent_pairs = set(IMSDispatchItem.objects.filter(
            dispatch__order__original_order__ss_user_id__in=party_ids,
            product_id__in=product_ids,
        ).values_list("dispatch__order__original_order__ss_user_id", "product_id").distinct())

        # Also account for legacy imports and manual party OUT movements that
        # do not have a CRM order-item foreign key. Their sheet rows still have
        # product + party, so they must suppress an unnecessary sample offer.
        party_name_to_ids = {}
        for party in parties:
            party_name = (party["ss_user__party_name"] or party["ss_user__name"] or party["ss_user__user_id"] or "").strip()
            if party_name:
                party_name_to_ids.setdefault(party_name.casefold(), set()).add(party["ss_user_id"])
        party_names = [party["ss_user__party_name"] or party["ss_user__name"] or party["ss_user__user_id"] for party in parties]
        historical_outs = IMSStockLedger.objects.filter(
            direction=IMSStockLedger.Direction.OUT,
            product_id__in=product_ids,
            party_name__in=party_names,
        ).filter(
            Q(source=IMSStockLedger.Source.DISPATCH)
            | Q(source=IMSStockLedger.Source.PARTY)
            | Q(source=IMSStockLedger.Source.OTHER, remarks__startswith="Bulk import batch")
        ).values_list("product_id", "party_name").distinct()
        for product_id, party_name in historical_outs:
            for party_id in party_name_to_ids.get((party_name or "").strip().casefold(), set()):
                sent_pairs.add((party_id, product_id))

    total_combinations = len(parties) * len(products)
    total_pending = max(total_combinations - len(sent_pairs), 0)
    try:
        page_no = max(1, int(request.query_params.get("page", 1)))
        page_size = min(200, max(1, int(request.query_params.get("page_size", 50))))
    except (TypeError, ValueError):
        return Response({"detail": "Invalid page or page_size."}, status=400)

    offset = (page_no - 1) * page_size
    results = []
    pending_index = 0
    if products:
        for party in parties:
            for product in products:
                if (party["ss_user_id"], product["product_id"]) in sent_pairs:
                    continue
                if offset <= pending_index < offset + page_size:
                    results.append({
                        "party_id": party["ss_user_id"],
                        "party_name": party["ss_user__party_name"] or party["ss_user__name"] or party["ss_user__user_id"],
                        "product_id": product["product_id"],
                        "product_name": product["product__product_name"],
                        "dispatched_quantity": 0,
                        "status": "PENDING",
                    })
                pending_index += 1
                if pending_index >= offset + page_size:
                    break
            if pending_index >= offset + page_size:
                break

    return Response({
        "count": total_pending, "page": page_no, "page_size": page_size, "results": results,
        "has_next": offset + page_size < total_pending, "has_previous": page_no > 1,
    })


class StockBulkImportView(APIView):
    """Import legacy signed Stock values: negative=OUT, positive=IN."""
    permission_classes = [IsFGIMSAdmin]
    MAX_ROWS = 100000

    def post(self, request):
        from fg_ims.models import IMSImportBatch

        upload = request.FILES.get("file")
        if not upload:
            return Response(
                {"detail": "Upload a CSV or XLSX file in the file field."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        filename = upload.name.lower()
        try:
            if filename.endswith(".csv"):
                content = upload.read().decode("utf-8-sig")
                rows = list(csv.DictReader(io.StringIO(content)))
            elif filename.endswith(".xlsx"):
                from openpyxl import load_workbook

                workbook = load_workbook(upload, read_only=True, data_only=True)
                worksheet = workbook.active
                iterator = worksheet.iter_rows(values_only=True)
                headers = [str(value or "").strip() for value in next(iterator)]
                rows = [dict(zip(headers, row)) for row in iterator]
                workbook.close()
            else:
                return Response(
                    {"detail": "Only .csv and .xlsx files are supported."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        except Exception as exc:
            return Response(
                {"detail": f"Could not read file: {exc}"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if len(rows) > self.MAX_ROWS:
            return Response(
                {"detail": f"Maximum {self.MAX_ROWS:,} rows per import batch."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        batch = IMSImportBatch.objects.create(
            file_name=upload.name[:255],
            created_by=request.user,
            status=IMSImportBatch.Status.RUNNING,
            total_rows=len(rows),
        )
        default_location_id = request.data.get("default_location_id")
        default_location = (
            IMSLocation.objects.filter(
                pk=default_location_id, is_active=True
            ).first()
            if default_location_id
            else None
        )

        imported = 0
        skipped = 0
        errors = []

        for row_number, row in enumerate(rows, start=2):
            try:
                normalized = {
                    str(key or "").strip().lower(): value
                    for key, value in row.items()
                }
                item_name = (
                    normalized.get("item name")
                    or normalized.get("product")
                    or normalized.get("product name")
                )
                stock_value = normalized.get("stock")
                if stock_value in (None, ""):
                    stock_value = normalized.get("quantity")

                if not item_name or stock_value in (None, ""):
                    skipped += 1
                    continue

                product_name = str(item_name).strip()
                product = Product.objects.filter(
                    product_name__iexact=product_name
                ).first()
                if not product and product_name.isdigit():
                    product = Product.objects.filter(pk=int(product_name)).first()
                if not product:
                    raise ValueError(f"Unknown product: {item_name}")

                location_name = normalized.get("location")
                if location_name not in (None, ""):
                    location_name = str(location_name).strip()
                    if not location_name:
                        raise ValueError("Location name cannot be blank.")
                    if len(location_name) > 120:
                        raise ValueError("Location name cannot exceed 120 characters.")
                    location = IMSLocation.objects.filter(
                        name__iexact=location_name
                    ).first()
                    if location is None:
                        try:
                            location = IMSLocation.objects.create(
                                name=location_name,
                                created_by=request.user,
                                is_active=True,
                            )
                        except Exception:
                            # Another importer may have created the same location.
                            location = IMSLocation.objects.filter(
                                name__iexact=location_name
                            ).first()
                            if location is None:
                                raise
                    if not location.is_active:
                        raise ValueError(f"Location is inactive: {location.name}")
                else:
                    location = default_location
                if not location:
                    raise ValueError(
                        "Location missing; provide a Location column or default_location_id."
                    )

                try:
                    numeric_quantity = Decimal(str(stock_value).replace(",", "").strip())
                except (InvalidOperation, TypeError, ValueError):
                    raise ValueError(f"Invalid Stock quantity: {stock_value}")
                if not numeric_quantity.is_finite() or numeric_quantity != numeric_quantity.to_integral_value():
                    raise ValueError("Stock quantity must be a whole number.")
                quantity = int(numeric_quantity)
                if quantity == 0:
                    skipped += 1
                    continue

                raw_date = normalized.get("date")
                transaction_date = None
                if isinstance(raw_date, datetime):
                    transaction_date = raw_date.date()
                elif isinstance(raw_date, date):
                    transaction_date = raw_date
                elif raw_date not in (None, ""):
                    transaction_date = parse_date(str(raw_date).strip())
                    if transaction_date is None:
                        for date_format in ("%d/%m/%Y", "%d-%m-%Y", "%m/%d/%Y"):
                            try:
                                transaction_date = datetime.strptime(
                                    str(raw_date).strip(), date_format
                                ).date()
                                break
                            except ValueError:
                                continue

                if transaction_date is None:
                    serial = normalized.get("date value")
                    if serial not in (None, ""):
                        transaction_date = (
                            date(1899, 12, 30)
                            + timedelta(days=int(float(serial)))
                        )
                if transaction_date is None:
                    raise ValueError("Invalid or missing Date.")

                legacy_id = normalized.get("id")
                legacy_id_text = str(legacy_id).strip() if legacy_id not in (None, "") else ""
                # The sheet ID can intentionally be shared by several IN rows
                # (same timestamp, different products), so it must not be used
                # directly as the globally-unique idempotency key.
                identity = (
                    f"{legacy_id_text}|{transaction_date}|{product.pk}|{location.pk}|"
                    f"{quantity}|{normalized.get('party', '')}"
                )
                digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
                external_id = f"IMPORT:{digest}"

                _, created = post_stock_movement(
                    product=product,
                    location=location,
                    direction=(
                        IMSStockLedger.Direction.IN
                        if quantity > 0
                        else IMSStockLedger.Direction.OUT
                    ),
                    quantity=abs(quantity),
                    source=IMSStockLedger.Source.OTHER,
                    transaction_date=transaction_date,
                    party_name=str(normalized.get("party") or "").strip(),
                    reference=legacy_id_text[:120],
                    external_id=external_id,
                    remarks=f"Bulk import batch {batch.pk}",
                    user=request.user,
                )
                if created:
                    imported += 1
                else:
                    skipped += 1
            except Exception as exc:
                errors.append({"row": row_number, "error": str(exc)[:500]})

        batch.imported_rows = imported
        batch.skipped_rows = skipped
        batch.error_rows = len(errors)
        batch.errors = errors[:2000]
        if errors:
            batch.status = (
                IMSImportBatch.Status.PARTIAL
                if imported or skipped
                else IMSImportBatch.Status.FAILED
            )
        else:
            batch.status = IMSImportBatch.Status.COMPLETED
        batch.completed_at = timezone.now()
        batch.save(
            update_fields=[
                "imported_rows",
                "skipped_rows",
                "error_rows",
                "errors",
                "status",
                "completed_at",
            ]
        )

        return Response(
            {
                "batch_id": batch.pk,
                "status": batch.status,
                "total_rows": batch.total_rows,
                "imported_rows": imported,
                "skipped_rows": skipped,
                "error_rows": len(errors),
                "errors": errors[:100],
            },
            status=status.HTTP_201_CREATED,
        )


@api_view(["GET"])
@permission_classes([IsFGIMSUser])
def ims_sales_overview(request):
    start, end = _date_range(request, default_days=29)
    if not start:
        return Response(
            {"detail": "Use valid from_date/to_date in YYYY-MM-DD format."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    queryset = IMSDispatchItem.objects.filter(
        dispatch__dispatch_date__range=(start, end)
    )
    if not is_admin(request.user):
        if request.user.role == "CRM":
            queryset = queryset.filter(
                dispatch__order__original_order__assigned_crm=request.user,
                dispatch__order__crm_user=request.user,
            )
        else:
            queryset = queryset.none()

    summary = queryset.aggregate(
        dispatch_quantity=Coalesce(Sum("quantity"), 0),
        dispatch_lines=Count("id"),
        orders=Count("dispatch__order_id", distinct=True),
        parties=Count("dispatch__party_name", distinct=True),
        products=Count("product_id", distinct=True),
    )
    return Response({"from_date": start, "to_date": end, **summary})


@api_view(["GET"])
@permission_classes([IsFGIMSUser])
def ims_product_analytics(request):
    start, end = _date_range(request)
    if not start:
        return Response(
            {"detail": "Invalid date range."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    queryset = IMSDispatchItem.objects.filter(
        dispatch__dispatch_date__range=(start, end)
    )
    if not is_admin(request.user):
        if request.user.role == "CRM":
            queryset = queryset.filter(
                dispatch__order__original_order__assigned_crm=request.user,
                dispatch__order__crm_user=request.user,
            )
        else:
            queryset = queryset.none()

    rows = (
        queryset.values("product_id", "product__product_name")
        .annotate(
            dispatch_quantity=Sum("quantity"),
            dispatch_entries=Count("id"),
            party_count=Count("dispatch__party_name", distinct=True),
            last_dispatch=Max("dispatch__dispatch_date"),
        )
        .order_by("-dispatch_quantity", "product__product_name")
    )
    return Response(
        {"from_date": start, "to_date": end, "results": list(rows)}
    )


@api_view(["GET"])
@permission_classes([IsFGIMSUser])
def ims_party_analytics(request):
    start, end = _date_range(request)
    if not start:
        return Response(
            {"detail": "Invalid date range."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    queryset = IMSDispatchItem.objects.filter(
        dispatch__dispatch_date__range=(start, end)
    )
    if not is_admin(request.user):
        if request.user.role == "CRM":
            queryset = queryset.filter(
                dispatch__order__original_order__assigned_crm=request.user,
                dispatch__order__crm_user=request.user,
            )
        else:
            queryset = queryset.none()

    rows = (
        queryset.values(
            "dispatch__order__original_order__ss_user_id",
            "dispatch__party_name",
        )
        .annotate(
            dispatch_quantity=Sum("quantity"),
            dispatch_entries=Count("id"),
            order_count=Count("dispatch__order_id", distinct=True),
            product_count=Count("product_id", distinct=True),
            last_dispatch=Max("dispatch__dispatch_date"),
        )
        .order_by("-dispatch_quantity", "dispatch__party_name")
    )
    return Response(
        {"from_date": start, "to_date": end, "results": list(rows)}
    )


@api_view(["GET"])
@permission_classes([IsFGIMSUser])
def ims_owner_dashboard(request):
    """One bounded dashboard response for summary, trend, rankings and recent activity."""
    start, end = _date_range(request, default_days=29)
    if not start:
        return Response({"detail": "Invalid date range."}, status=400)
    items = IMSDispatchItem.objects.filter(dispatch__dispatch_date__range=(start, end))
    if not is_admin(request.user):
        if request.user.role == "CRM":
            items = items.filter(
                dispatch__order__original_order__assigned_crm=request.user,
                dispatch__order__crm_user=request.user,
            )
        else:
            items = items.none()
    summary = items.aggregate(
        dispatch_quantity=Coalesce(Sum("quantity"), 0),
        dispatch_lines=Count("id"),
        orders=Count("dispatch__order_id", distinct=True),
        parties=Count("dispatch__party_name", distinct=True),
        products=Count("product_id", distinct=True),
    )
    products = list(items.values("product_id", "product__product_name").annotate(
        dispatch_quantity=Coalesce(Sum("quantity"), 0), dispatch_entries=Count("id"),
        party_count=Count("dispatch__party_name", distinct=True), last_dispatch=Max("dispatch__dispatch_date")
    ).order_by("-dispatch_quantity", "product__product_name")[:20])
    parties = list(items.values("dispatch__order__original_order__ss_user_id", "dispatch__party_name").annotate(
        dispatch_quantity=Coalesce(Sum("quantity"), 0), dispatch_entries=Count("id"),
        order_count=Count("dispatch__order_id", distinct=True), product_count=Count("product_id", distinct=True),
        last_dispatch=Max("dispatch__dispatch_date")
    ).order_by("-dispatch_quantity", "dispatch__party_name")[:20])
    crms = []
    if is_admin(request.user):
        crms = list(items.values(
            "dispatch__order__crm_user_id", "dispatch__order__crm_user__name", "dispatch__order__crm_user__user_id"
        ).annotate(
            dispatch_quantity=Coalesce(Sum("quantity"), 0), dispatch_lines=Count("id"),
            orders=Count("dispatch__order_id", distinct=True), parties=Count("dispatch__party_name", distinct=True)
        ).order_by("-dispatch_quantity", "dispatch__order__crm_user__name")[:30])
    trend = list(items.annotate(date=F("dispatch__dispatch_date")).values("date").annotate(
        dispatch_quantity=Coalesce(Sum("quantity"), 0), dispatch_lines=Count("id")
    ).order_by("date"))
    dispatches = IMSDispatch.objects.filter(dispatch_date__range=(start, end))
    if not is_admin(request.user):
        dispatches = dispatches.filter(order__original_order__assigned_crm=request.user, order__crm_user=request.user)
    recent = DispatchSerializer(dispatches.select_related(
        "location", "order", "created_by", "order__original_order"
    ).prefetch_related("items__product").order_by("-dispatch_date", "-id")[:8], many=True).data
    return Response({
        "from_date": start, "to_date": end, "summary": summary,
        "products": products, "parties": parties, "crms": crms, "trend": trend, "dispatches": recent,
    })


@api_view(["GET"])
@permission_classes([IsFGIMSUser])
def ims_dispatch_trend(request):
    start, end = _date_range(request)
    if not start:
        return Response({"detail": "Invalid date range."}, status=400)
    qs = IMSDispatchItem.objects.filter(dispatch__dispatch_date__range=(start, end))
    if not is_admin(request.user):
        if request.user.role == "CRM":
            qs = qs.filter(dispatch__order__original_order__assigned_crm=request.user, dispatch__order__crm_user=request.user)
        else:
            qs = qs.none()
    rows = list(qs.annotate(date=F("dispatch__dispatch_date")).values("date")
        .annotate(dispatch_quantity=Coalesce(Sum("quantity"), 0), dispatch_lines=Count("id")).order_by("date"))
    return Response({"from_date": start, "to_date": end, "results": rows})


@api_view(["GET"])
@permission_classes([IsFGIMSUser])
def ims_crm_analytics(request):
    start, end = _date_range(request)
    if not start:
        return Response({"detail": "Invalid date range."}, status=400)
    qs = IMSDispatchItem.objects.filter(dispatch__dispatch_date__range=(start, end))
    if not is_admin(request.user):
        if request.user.role == "CRM":
            qs = qs.filter(dispatch__order__original_order__assigned_crm=request.user, dispatch__order__crm_user=request.user)
        else:
            qs = qs.none()
    rows = list(qs.values("dispatch__order__crm_user_id", "dispatch__order__crm_user__name", "dispatch__order__crm_user__user_id")
        .annotate(dispatch_quantity=Coalesce(Sum("quantity"), 0), dispatch_lines=Count("id"),
                  orders=Count("dispatch__order_id", distinct=True), parties=Count("dispatch__party_name", distinct=True))
        .order_by("-dispatch_quantity", "dispatch__order__crm_user__name")[:100])
    return Response({"from_date": start, "to_date": end, "results": rows})


@api_view(["GET"])
@permission_classes([IsFGIMSUser])
def ims_stock_health(request):
    """Current zero/negative stock with recent party dispatch context."""
    start, end = _date_range(request, default_days=29)
    if not start:
        return Response({"detail": "Invalid date range."}, status=400)
    if not is_admin(request.user) and request.user.role == "CRM":
        return Response({"count": 0, "results": []})
    qs = Product.objects.annotate(
        total_stock=Coalesce(Sum("fg_ims_balances__quantity"), 0)
    ).filter(total_stock__lte=0).order_by("product_name")
    search = (request.query_params.get("search") or "").strip()
    if search:
        qs = qs.filter(product_name__icontains=search)
    if request.query_params.get("product"):
        qs = qs.filter(product_id=request.query_params["product"])
    paginator = EnterprisePageNumberPagination()
    page = paginator.paginate_queryset(qs, request)
    product_ids = [item.product_id for item in page]
    period_items = IMSDispatchItem.objects.filter(
        product_id__in=product_ids, dispatch__dispatch_date__range=(start, end)
    )
    activity = {
        row["product_id"]: row for row in period_items.values("product_id").annotate(
            dispatched_quantity=Coalesce(Sum("quantity"), 0),
            parties=Count("dispatch__party_name", distinct=True),
            last_dispatch=Max("dispatch__dispatch_date"),
        )
    }
    party_rows = period_items.values("product_id", "dispatch__party_name").annotate(
        quantity=Sum("quantity")
    ).order_by("product_id", "-quantity")
    party_breakdown = {}
    for row in party_rows:
        bucket = party_breakdown.setdefault(row["product_id"], [])
        if len(bucket) < 5:
            bucket.append({"party_name": row["dispatch__party_name"], "quantity": row["quantity"]})
    results = [{
        "product_id": item.product_id, "product_name": item.product_name,
        "total_stock": item.total_stock,
        "status": "NEGATIVE" if item.total_stock < 0 else "ZERO",
        "dispatched_quantity": activity.get(item.product_id, {}).get("dispatched_quantity", 0),
        "parties": activity.get(item.product_id, {}).get("parties", 0),
        "last_dispatch": activity.get(item.product_id, {}).get("last_dispatch"),
        "party_breakdown": party_breakdown.get(item.product_id, []),
    } for item in page]
    return paginator.get_paginated_response(results)


def _excel_serial_with_time(ledger):
    """Excel serial including the ledger creation time as a stable unique suffix."""
    day_number = (ledger.transaction_date - date(1899, 12, 30)).days
    created = localtime(ledger.created_at) if ledger.created_at else None
    if created:
        seconds = (created.hour * 3600) + (created.minute * 60) + created.second + (created.microsecond / 1_000_000)
        return day_number + (seconds / 86400)
    return float(day_number)


def _legacy_sheet_id(ledger):
    if getattr(ledger, "sheet_id", ""):
        return ledger.sheet_id
    # Dispatch rows use the CRM verified order PK and the individual verified
    # order-item PK, not the unrelated original SS order number.
    try:
        dispatch_item = ledger.dispatch_item
        verified_order = dispatch_item.dispatch.order
        crm_user = verified_order.crm_user
        prefix = _crm_dispatch_prefix(crm_user)
        serial = _excel_serial_with_time(ledger)
        serial_text = f"{serial:.13f}".rstrip("0").rstrip(".")
        return f"{prefix}{verified_order.pk}@{prefix.lower()}{dispatch_item.crm_order_item_id}@{serial_text}"
    except (IMSDispatchItem.DoesNotExist, AttributeError):
        if ledger.remarks.startswith("Bulk import batch") and ledger.reference:
            return ledger.reference
        if ledger.external_id and not ledger.external_id.startswith(("IMPORT:", "LEGACY:")):
            return ledger.external_id
        serial = _excel_serial_with_time(ledger)
        return f"@{serial:.13f}".rstrip("0").rstrip(".")


class StockImportTemplateView(APIView):
    permission_classes = [IsFGIMSAdmin]

    def get(self, request):
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        from openpyxl.utils import get_column_letter

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "FG IMS Import"
        headers = ["Date", "Item Name", "Stock", "ID", "Party", "Date Value"]
        sheet.append(headers)
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="334155")
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = f"A1:{get_column_letter(len(headers))}1"
        for index, width in enumerate([14, 28, 12, 48, 32, 16], start=1):
            sheet.column_dimensions[get_column_letter(index)].width = width
        guide = workbook.create_sheet("Instructions")
        guide.append(["Column", "How to fill"])
        guide.append(["Date", "YYYY-MM-DD; required for each row"])
        guide.append(["Item Name", "Product name from Makpower product master"])
        guide.append(["Stock", "Positive = IN; negative = OUT; whole numbers only"])
        guide.append(["ID", "Keep the original ID unchanged; examples: @46368.7868813426 or PG-AP11092@pg-ap197683@46368.7889333218"])
        guide.append(["Party", "Party name; optional for opening/adjustment rows"])
        guide.append(["Date Value", "Optional Excel date serial; Date column takes priority"])
        output = io.BytesIO()
        workbook.save(output)
        output.seek(0)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = 'attachment; filename="fg_ims_import_template.xlsx"'
        return response


class StockSheetExportView(APIView):
    """Export ledger rows in the legacy six-column Excel sheet format."""
    permission_classes = [IsFGIMSAdmin]
    DATA_ROWS_PER_SHEET = 1048575

    def get(self, request):
        from openpyxl import Workbook
        
        raw_after_id = request.query_params.get("after_id", "0")
        try:
            after_id = max(0, int(raw_after_id))
        except (TypeError, ValueError):
            return Response({"detail": "after_id must be an integer."}, status=status.HTTP_400_BAD_REQUEST)

        rows = (IMSStockLedger.objects.select_related(
            "product", "dispatch_item__dispatch__order__crm_user"
        ).filter(id__gt=after_id).order_by("id").iterator(chunk_size=2000))
        workbook = Workbook(write_only=True)
        sheet_number = 1
        sheet = workbook.create_sheet(f"FG IMS Stock {sheet_number}")
        headers = ["Date", "Item Name", "Stock", "ID", "Party", "Date Value"]
        sheet.append(headers)
        last_id = after_id
        for index, ledger in enumerate(rows):
            if index and index % self.DATA_ROWS_PER_SHEET == 0:
                sheet_number += 1
                sheet = workbook.create_sheet(f"FG IMS Stock {sheet_number}")
                sheet.append(headers)
            serial = ledger.sheet_date_value or _excel_serial_with_time(ledger)
            signed_quantity = ledger.quantity if ledger.direction == IMSStockLedger.Direction.IN else -ledger.quantity
            sheet.append([
                ledger.transaction_date.isoformat(), ledger.product.product_name,
                signed_quantity, _legacy_sheet_id(ledger), ledger.party_name, float(serial),
            ])
            last_id = ledger.id
        output = io.BytesIO()
        workbook.save(output)
        output.seek(0)
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = 'attachment; filename="fg_ims_stock_export.xlsx"'
        response["X-FG-IMS-Last-ID"] = str(last_id)
        return response

