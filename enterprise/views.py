from collections import defaultdict
from decimal import Decimal

from django.db.models import Q, Sum, Count, Max, F, Value
from django.db.models.functions import Coalesce, NullIf
from django.shortcuts import get_object_or_404
from django.utils.dateparse import parse_date
from django.utils import timezone
from datetime import timedelta
from rest_framework import generics, status
from .pagination import EnterprisePageNumberPagination
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import (
    IMSIntegration, IMSSyncRun, DispatchRecord,
    BusinessAlert, DispatchRevision, IMSRawRecord,
)
from .permissions import IsEnterpriseUser, IsEnterpriseAdmin, is_enterprise_admin
from .serializers import (
    IMSIntegrationSerializer, IMSSyncRunSerializer, DispatchRecordSerializer, DispatchRecordListSerializer,
    BusinessAlertSerializer, DispatchRevisionSerializer, IMSRawRecordSerializer,
)
from .services.dispatch_sync import sync_integration, DispatchSyncError


def _valid_date_param(params, name):
    value = params.get(name)
    if not value:
        return None
    parsed = parse_date(value)
    if parsed is None:
        raise ValueError(f"Invalid {name}; expected YYYY-MM-DD.")
    return parsed


def _dispatch_queryset(request):
    qs = DispatchRecord.objects.select_related(
        "crm_order_item__product",
        "crm_order_item__crm_order__original_order__ss_user",
        "crm_order_item__crm_order__original_order__assigned_crm",
        "crm_order_item__crm_order__crm_user",
    )
    if not is_enterprise_admin(request.user):
        # Both links must agree; the SS order assignment is authoritative.
        qs = qs.filter(
            crm_order_item__crm_order__original_order__assigned_crm=request.user,
            crm_order_item__crm_order__crm_user=request.user,
        )

    params = request.query_params
    filters = (
        ("integration", "integration_id"),
        ("order_id", "crm_order_id"),
        ("item_id", "crm_order_item_id"),
        ("product_id", "crm_order_item__product_id"),
        ("ss_id", "crm_order_item__crm_order__original_order__ss_user_id"),
        ("crm_id", "crm_order_item__crm_order__original_order__assigned_crm_id"),
    )
    for query_key, field in filters:
        value = params.get(query_key)
        if value:
            qs = qs.filter(**{field: value})

    start = _valid_date_param(params, "from_date")
    end = _valid_date_param(params, "to_date")
    if start and end and start > end:
        raise ValueError("from_date cannot be later than to_date.")
    if start:
        qs = qs.filter(dispatch_date__gte=start)
    if end:
        qs = qs.filter(dispatch_date__lte=end)

    days_value = params.get("days")
    if days_value:
        try:
            days = int(days_value)
            if days < 1 or days > 3660:
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError("days must be a whole number between 1 and 3660.")
        qs = qs.filter(dispatch_date__gte=timezone.localdate() - timedelta(days=days - 1))

    search = (params.get("search") or "").strip()
    if len(search) > 100:
        raise ValueError("search must be 100 characters or fewer.")
    if search:
        search_filter = (
            Q(party_name__icontains=search)
            | Q(product_name__icontains=search)
            | Q(ss_name__icontains=search)
            | Q(source_entry_id__icontains=search)
        )
        # Numeric order IDs use an indexed equality comparison, not a casted
        # contains search against every row.
        if search.isdigit() and len(search) <= 19 and int(search) <= 9223372036854775807:
            search_filter |= Q(crm_order_id=int(search))
        qs = qs.filter(search_filter)

    party = (params.get("party") or "").strip()
    if party:
        if len(party) > 150:
            raise ValueError("party must be 150 characters or fewer.")
        qs = qs.filter(
            Q(party_name__icontains=party)
            | Q(crm_order_item__crm_order__original_order__ss_user__party_name__icontains=party)
        )
    return qs.order_by("-dispatch_date", "-id")


def _analytics_queryset(request, default_days=90):
    """Keep dashboard reports bounded unless the caller explicitly supplies a range."""
    qs = _dispatch_queryset(request)
    params = request.query_params
    if not params.get("days") and not params.get("from_date") and not params.get("to_date"):
        qs = qs.filter(
            dispatch_date__gte=timezone.localdate() - timedelta(days=default_days - 1)
        )
    return qs


def _party_name_expression():
    return Coalesce(
        NullIf(F("party_name"), Value("")),
        F("crm_order_item__crm_order__original_order__ss_user__party_name"),
        Value(""),
    )


def _summary_rows(qs):
    """Database-grouped daily totals; order quantity counts each CRM item once."""
    base = qs.order_by().annotate(
        _ss_id=F("crm_order_item__crm_order__original_order__ss_user_id"),
        _party_name=_party_name_expression(),
        _ss_name=Coalesce(
            F("crm_order_item__crm_order__original_order__ss_user__name"),
            F("crm_order_item__crm_order__original_order__ss_user__user_id"),
            Value(""),
        ),
        _product_id=F("crm_order_item__product_id"),
        _product_name=Coalesce(
            NullIf(F("product_name"), Value("")),
            F("crm_order_item__product__product_name"),
            Value(""),
        ),
    )
    group_fields = (
        "dispatch_date", "_ss_id", "_party_name", "_ss_name",
        "_product_id", "_product_name",
    )

    dispatch_groups = base.values(*group_fields).annotate(
        dispatch_quantity=Sum("dispatch_quantity"),
        dispatch_count=Count("id"),
        order_count=Count("crm_order_id", distinct=True),
    ).order_by("-dispatch_date", "_party_name", "_product_id")

    # A CRM item may have several partial dispatch rows on one date. Deduplicate
    # item IDs in SQL before adding their original CRM quantities.
    item_groups = base.values(*group_fields, "crm_order_item_id").annotate(
        item_quantity=Max("crm_order_item__quantity")
    )
    order_quantities = defaultdict(int)
    for item_row in item_groups.iterator(chunk_size=2000):
        key = tuple(item_row[field] for field in group_fields)
        order_quantities[key] += item_row["item_quantity"] or 0

    rows = []
    for group in dispatch_groups.iterator(chunk_size=1000):
        key = tuple(group[field] for field in group_fields)
        rows.append({
            "summary_date": group["dispatch_date"],
            "ss_id": group["_ss_id"] or 0,
            # No Party model/PK exists; do not invent a party ID.
            "party_id": None,
            "party_name": (group["_party_name"] or "").strip(),
            "ss_name": group["_ss_name"] or "",
            "product_id": group["_product_id"] or 0,
            "product_name": group["_product_name"] or "",
            "order_quantity": order_quantities.get(key, 0),
            "dispatch_quantity": group["dispatch_quantity"] or Decimal("0"),
            "order_count": group["order_count"] or 0,
            "dispatch_count": group["dispatch_count"] or 0,
        })
    return rows


def _unique_order_quantity(qs):
    """Sum each CRM order item quantity once, even when it has partial dispatches."""
    unique_items = (
        qs.order_by()
        .values("crm_order_item_id")
        .annotate(item_quantity=Max("crm_order_item__quantity"))
        .iterator(chunk_size=2000)
    )
    return sum((row["item_quantity"] or 0) for row in unique_items)


def _paginate_response(view, request, rows):
    paginator = EnterprisePageNumberPagination()
    page = paginator.paginate_queryset(rows, request, view=view)
    return paginator.get_paginated_response(page)


def _number(value):
    return value or Decimal("0")


class IMSIntegrationListCreateView(generics.ListCreateAPIView):
    pagination_class = EnterprisePageNumberPagination
    queryset = IMSIntegration.objects.all().order_by("-created_at", "-id")
    serializer_class = IMSIntegrationSerializer
    permission_classes = [IsEnterpriseAdmin]


class IMSIntegrationDetailView(generics.RetrieveUpdateAPIView):
    queryset = IMSIntegration.objects.all()
    serializer_class = IMSIntegrationSerializer
    permission_classes = [IsEnterpriseAdmin]


@api_view(["POST"])
@permission_classes([IsEnterpriseAdmin])
def sync_ims_now(request, integration_id):
    integration = get_object_or_404(IMSIntegration, pk=integration_id)
    try:
        run = sync_integration(integration, initiated_by=request.user)
    except DispatchSyncError as exc:
        latest = integration.sync_history.order_by("-started_at").first()
        return Response({
            "detail": str(exc),
            "sync_run": IMSSyncRunSerializer(latest).data if latest else None,
        }, status=status.HTTP_502_BAD_GATEWAY)
    return Response(IMSSyncRunSerializer(run).data, status=status.HTTP_200_OK)


class IMSSyncRunListView(generics.ListAPIView):
    pagination_class = EnterprisePageNumberPagination
    serializer_class = IMSSyncRunSerializer
    permission_classes = [IsEnterpriseAdmin]

    def get_queryset(self):
        qs = IMSSyncRun.objects.select_related("integration").order_by("-started_at", "-id")
        integration_id = self.request.query_params.get("integration")
        return qs.filter(integration_id=integration_id) if integration_id else qs


class DispatchRecordListView(generics.ListAPIView):
    pagination_class = EnterprisePageNumberPagination
    serializer_class = DispatchRecordListSerializer
    permission_classes = [IsEnterpriseUser]

    def get_queryset(self):
        return _dispatch_queryset(self.request)

    def list(self, request, *args, **kwargs):
        try:
            return super().list(request, *args, **kwargs)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)


class DashboardDailyView(APIView):
    permission_classes = [IsEnterpriseUser]

    def get(self, request):
        try:
            rows = _summary_rows(_analytics_queryset(request, default_days=30))
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        return _paginate_response(self, request, rows)


@api_view(["GET"])
@permission_classes([IsEnterpriseUser])
def dashboard_overview(request):
    try:
        qs = _analytics_queryset(request, default_days=30)
    except ValueError as exc:
        return Response({"detail": str(exc)}, status=400)

    totals = qs.aggregate(
        dispatch_quantity=Sum("dispatch_quantity"),
        dispatch_entries=Count("id"),
        unique_orders=Count("crm_order_id", distinct=True),
        unique_items=Count("crm_order_item_id", distinct=True),
    )
    order_quantity = _unique_order_quantity(qs)
    party_count = (
        qs.filter(crm_order_item__crm_order__original_order__ss_user__is_active=True)
        .values("crm_order_item__crm_order__original_order__ss_user_id")
        .distinct()
        .count()
    )
    trend_rows = (
        qs.order_by()
        .values("dispatch_date")
        .annotate(value=Sum("dispatch_quantity"))
        .order_by("dispatch_date")
    )
    dispatch_trend = [
        {
            "date": row["dispatch_date"],
            "label": row["dispatch_date"].strftime("%d %b"),
            "value": row["value"] or Decimal("0"),
            "dispatch_quantity": row["value"] or Decimal("0"),
        }
        for row in trend_rows
    ]
    latest_integration = IMSIntegration.objects.order_by("-last_synced_at", "-id").first()
    recent_dispatches = DispatchRecordListSerializer(qs[:6], many=True).data

    return Response({
        "total_dispatch": totals["dispatch_entries"] or 0,
        "dispatch_count": totals["dispatch_entries"] or 0,
        "dispatch_entries": totals["dispatch_entries"] or 0,
        "dispatch_quantity": _number(totals["dispatch_quantity"]),
        "unique_orders": totals["unique_orders"] or 0,
        "unique_items": totals["unique_items"] or 0,
        "order_quantity": order_quantity,
        "active_parties": party_count,
        "party_count": party_count,
        "sync_status": latest_integration.last_sync_status if latest_integration else "PENDING",
        "last_synced_at": latest_integration.last_synced_at if latest_integration else None,
        "dispatch_trend": dispatch_trend,
        "recent_dispatches": recent_dispatches,
        "order_vs_dispatch_note": "CRM order quantity and dispatch quantity are separate measures. Dispatch may be lower or higher; no pending/mismatch is inferred.",
    })


@api_view(["GET"])
@permission_classes([IsEnterpriseUser])
def enterprise_dashboard(request):
    """Compatibility endpoint used by the separately packaged React dashboard."""
    try:
        qs = _analytics_queryset(request, default_days=30)
    except ValueError as exc:
        return Response({"detail": str(exc)}, status=400)

    if request.query_params.get("report") == "analytics":
        summary = _summary_rows(_analytics_queryset(request, default_days=30))
        result = []
        for row in summary:
            result.append({
                "period": str(row["summary_date"]),
                "date": row["summary_date"],
                "ss_id": row["ss_id"],
                "ss_name": row["ss_name"],
                "party_id": None,
                "party_name": row["party_name"],
                "product_id": row["product_id"],
                "product_name": row["product_name"],
                "order_quantity": row["order_quantity"],
                "dispatch_quantity": row["dispatch_quantity"],
                "dispatch_count": row["dispatch_count"],
                "order_count": row["order_count"],
            })
        return _paginate_response(None, request, result)

    totals = qs.aggregate(
        dispatch_quantity=Sum("dispatch_quantity"),
        dispatch_entries=Count("id"),
        unique_orders=Count("crm_order_id", distinct=True),
    )
    order_quantity = _unique_order_quantity(qs)

    trend_days = []
    days_value = request.query_params.get("days", "30")
    try:
        days = max(1, min(int(days_value), 3660))
    except (TypeError, ValueError):
        days = 30
    start_date = timezone.localdate() - timedelta(days=days - 1)
    trend_qs = qs.filter(dispatch_date__gte=start_date).values("dispatch_date").annotate(value=Sum("dispatch_quantity")).order_by("dispatch_date")
    trend_map = {row["dispatch_date"]: row["value"] for row in trend_qs}
    for offset in range(days):
        day = start_date + timedelta(days=offset)
        trend_days.append({"label": day.strftime("%d %b"), "value": trend_map.get(day, Decimal("0"))})

    latest_integration = IMSIntegration.objects.order_by("-last_synced_at").first()
    recent = DispatchRecordListSerializer(qs[:6], many=True).data
    party_count = qs.filter(crm_order_item__crm_order__original_order__ss_user__is_active=True).values("crm_order_item__crm_order__original_order__ss_user_id").distinct().count()
    return Response({
        "total_dispatch": totals["dispatch_entries"] or 0,
        "dispatch_count": totals["dispatch_entries"] or 0,
        "dispatch_quantity": totals["dispatch_quantity"] or Decimal("0"),
        "order_quantity": order_quantity,
        "active_parties": party_count,
        "party_count": party_count,
        "sync_status": latest_integration.last_sync_status if latest_integration else "PENDING",
        "last_synced_at": latest_integration.last_synced_at if latest_integration else None,
        "dispatch_trend": trend_days,
        "recent_dispatches": recent,
    })


@api_view(["POST"])
@permission_classes([IsEnterpriseAdmin])
def enterprise_sync_now(request):
    integration_id = request.data.get("integration_id") or request.query_params.get("integration_id")
    integration = get_object_or_404(IMSIntegration, pk=integration_id) if integration_id else IMSIntegration.objects.filter(is_active=True).order_by("id").first()
    if integration is None:
        return Response({"detail": "No active IMS integration is configured."}, status=404)
    try:
        run = sync_integration(integration, initiated_by=request.user)
    except DispatchSyncError as exc:
        latest = integration.sync_history.order_by("-started_at").first()
        return Response({"detail": str(exc), "sync_run": IMSSyncRunSerializer(latest).data if latest else None}, status=502)
    return Response(IMSSyncRunSerializer(run).data, status=200)


def _aggregate_dimension(qs, dimension):
    """Aggregate report dimensions in SQL instead of hydrating every dispatch model."""
    base = qs.order_by().annotate(
        _ss_id=F("crm_order_item__crm_order__original_order__ss_user_id"),
        _ss_name=Coalesce(
            F("crm_order_item__crm_order__original_order__ss_user__name"),
            F("crm_order_item__crm_order__original_order__ss_user__user_id"),
            Value(""),
        ),
        _party_name=_party_name_expression(),
        _crm_id=F("crm_order_item__crm_order__original_order__assigned_crm_id"),
        _crm_name=Coalesce(
            F("crm_order_item__crm_order__original_order__assigned_crm__name"),
            Value(""),
        ),
        _is_active=F("crm_order_item__crm_order__original_order__ss_user__is_active"),
        _product_id=F("crm_order_item__product_id"),
        _product_name=Coalesce(
            NullIf(F("product_name"), Value("")),
            F("crm_order_item__product__product_name"),
            Value(""),
        ),
    )

    dimension_fields = {
        "party": ("_ss_id", "_party_name", "_ss_name", "_crm_id", "_crm_name", "_is_active"),
        "ss": ("_ss_id", "_ss_name"),
        "product": ("_product_id", "_product_name"),
        "crm": ("_crm_id", "_crm_name"),
        "date": ("dispatch_date",),
    }
    if dimension not in dimension_fields:
        raise ValueError("Unsupported analytics dimension")
    fields = dimension_fields[dimension]

    grouped = base.values(*fields).annotate(
        dispatch_quantity=Sum("dispatch_quantity"),
        dispatch_count=Count("id"),
        order_count=Count("crm_order_id", distinct=True),
    )
    if dimension == "product":
        grouped = grouped.annotate(
            party_count=Count(
                "crm_order_item__crm_order__original_order__ss_user_id",
                distinct=True,
            )
        )
    grouped = grouped.order_by("-dispatch_quantity")

    # Sum each unique CRM item once per report group. This preserves the
    # business rule that dispatch quantity and CRM order quantity are distinct.
    item_groups = base.values(*fields, "crm_order_item_id").annotate(
        item_quantity=Max("crm_order_item__quantity")
    )
    order_quantities = defaultdict(int)
    for item_row in item_groups.iterator(chunk_size=2000):
        key = tuple(item_row[field] for field in fields)
        order_quantities[key] += item_row["item_quantity"] or 0

    results = []
    for row in grouped.iterator(chunk_size=1000):
        key = tuple(row[field] for field in fields)
        item = {
            "order_quantity": order_quantities.get(key, 0),
            "dispatch_quantity": row["dispatch_quantity"] or Decimal("0"),
            "dispatch_count": row["dispatch_count"] or 0,
            "order_count": row["order_count"] or 0,
        }
        if dimension == "party":
            item.update({
                "ss_id": row["_ss_id"] or 0,
                "party_id": None,
                "party_name": (row["_party_name"] or "").strip() or "Unmapped party",
                "ss_name": row["_ss_name"] or "",
                "crm_id": row["_crm_id"] or 0,
                "crm_name": row["_crm_name"] or "",
                "is_active": bool(row["_is_active"]),
            })
        elif dimension == "ss":
            item.update({"ss_id": row["_ss_id"] or 0, "ss_name": row["_ss_name"] or ""})
        elif dimension == "product":
            item.update({
                "product_id": row["_product_id"],
                "product_name": row["_product_name"] or "",
                "party_count": row.get("party_count", 0) or 0,
            })
        elif dimension == "crm":
            item.update({"crm_id": row["_crm_id"] or 0, "crm_name": row["_crm_name"] or ""})
        else:
            item.update({"date": row["dispatch_date"]})
        results.append(item)
    return results


class DashboardAnalyticsView(APIView):
    permission_classes = [IsEnterpriseUser]

    def get(self, request):
        try:
            qs = _analytics_queryset(request)
            dimension = (request.query_params.get("group_by") or "party").lower()
            if dimension not in {"party", "ss", "product", "date", "crm"}:
                return Response({"detail": "group_by must be party, ss, product, date or crm."}, status=400)
            rows = _aggregate_dimension(qs, dimension)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        return _paginate_response(self, request, rows)


class PartyAnalyticsView(APIView):
    permission_classes = [IsEnterpriseUser]

    def get(self, request):
        try:
            return _paginate_response(self, request, _aggregate_dimension(_analytics_queryset(request), "party"))
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)


class ProductAnalyticsView(APIView):
    permission_classes = [IsEnterpriseUser]

    def get(self, request):
        try:
            rows = _aggregate_dimension(_analytics_queryset(request), "product")
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        return _paginate_response(self, request, rows)


class SSAnalyticsView(APIView):
    permission_classes = [IsEnterpriseUser]

    def get(self, request):
        try:
            return _paginate_response(self, request, _aggregate_dimension(_analytics_queryset(request), "ss"))
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)


class CRMAnalyticsView(APIView):
    permission_classes = [IsEnterpriseAdmin]

    def get(self, request):
        try:
            return _paginate_response(self, request, _aggregate_dimension(_analytics_queryset(request), "crm"))
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)


class DispatchRevisionListView(generics.ListAPIView):
    pagination_class = EnterprisePageNumberPagination
    serializer_class = DispatchRevisionSerializer
    permission_classes = [IsEnterpriseUser]

    def get_queryset(self):
        qs = DispatchRevision.objects.select_related(
            "dispatch_record__crm_order_item__crm_order__original_order"
        ).order_by("-changed_at", "-id")
        if not is_enterprise_admin(self.request.user):
            qs = qs.filter(
                dispatch_record__crm_order_item__crm_order__original_order__assigned_crm=self.request.user,
                dispatch_record__crm_order_item__crm_order__crm_user=self.request.user,
            )
        return qs


class BusinessAlertListView(generics.ListAPIView):
    pagination_class = EnterprisePageNumberPagination
    serializer_class = BusinessAlertSerializer
    permission_classes = [IsEnterpriseAdmin]

    def get_queryset(self):
        qs = BusinessAlert.objects.order_by("-created_at", "-id")
        integration = self.request.query_params.get("integration")
        if integration:
            qs = qs.filter(integration_id=integration)
        if self.request.query_params.get("unread", "").lower() in {"1", "true", "yes"}:
            qs = qs.filter(is_read=False)
        severity = self.request.query_params.get("severity")
        if severity:
            qs = qs.filter(severity=severity.upper())
        return qs


@api_view(["PATCH"])
@permission_classes([IsEnterpriseAdmin])
def mark_alert_read(request, alert_id):
    alert = get_object_or_404(BusinessAlert, pk=alert_id)
    value = request.data.get("is_read", True)
    if not isinstance(value, bool):
        return Response({"detail": "is_read must be true or false."}, status=400)
    alert.is_read = value
    alert.save(update_fields=["is_read"])
    return Response(BusinessAlertSerializer(alert).data)


class IMSRawRecordListView(generics.ListAPIView):
    pagination_class = EnterprisePageNumberPagination
    serializer_class = IMSRawRecordSerializer
    permission_classes = [IsEnterpriseAdmin]

    def get_queryset(self):
        qs = IMSRawRecord.objects.order_by("-updated_at", "-id")
        status_value = self.request.query_params.get("processed")
        if status_value in {"true", "1"}:
            qs = qs.filter(is_processed=True)
        elif status_value in {"false", "0"}:
            qs = qs.filter(is_processed=False)
        integration = self.request.query_params.get("integration")
        if integration:
            qs = qs.filter(integration_id=integration)
        return qs
