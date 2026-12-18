from datetime import timedelta, date as date_type, datetime, time as time_type
import os
import subprocess
import sys
from django.conf import settings
from django.db import transaction
from django.http import HttpResponse
from io import BytesIO
from openpyxl import Workbook
from django.db.models import Sum, Count, Q, F, ExpressionWrapper, IntegerField, OuterRef, Subquery, CharField, Value, Exists
from django.db.models.functions import Coalesce, TruncDate, Greatest, Cast
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.generics import ListAPIView
from rest_framework.pagination import PageNumberPagination
from rest_framework.decorators import api_view, permission_classes
from orders.models import CRMVerifiedOrder, CRMVerifiedOrderItem, SSOrder
from products.models import Product
from products.utils import write_to_sheet
from .models import (DispatchInboxOrder, DispatchInboxItem, IMSDispatch, IMSDispatchItem,
                     IMSSamplingProduct, ReceivedFromOption, IMSInOutEntry, LegacyDispatchImportJob)
from .serializers import (DispatchReadSerializer, SamplingProductSerializer,
                          ReceivedFromSerializer, InOutSerializer)
from .permissions import IsFGIMSUser, CanDispatch, CanViewSamplingReport, is_admin
from .utils import crm_code, order_number
from .legacy_import import import_legacy_dispatch_workbook


def _party(order):
    ss = order.original_order.ss_user
    return ss.party_name or ss.name or ss.user_id or ''


def _excel_serial(value):
    local_value = timezone.localtime(value) if timezone.is_aware(value) else value
    return (local_value.date() - date_type(1899, 12, 30)).days + (
        local_value.hour * 3600 + local_value.minute * 60 + local_value.second
    ) / 86400


def _write_dispatch_sheet(dispatch_id):
    """Append one row per dispatched CRM item to the Main FG worksheet."""
    dispatch = IMSDispatch.objects.select_related(
        "order__crm_user", "order__original_order__ss_user"
    ).prefetch_related("items__product").filter(pk=dispatch_id).first()
    if not dispatch:
        return
    try:
        now = timezone.localtime(timezone.now())
        order_code = order_number(dispatch.order)
        crm_item_code = crm_code(dispatch.order.crm_user).lower()
        serial = _excel_serial(now)
        rows = [
            [
                dispatch.dispatch_date.isoformat(),
                line.product.product_name,
                -int(line.quantity),
                f"{order_code}@{crm_item_code}{line.crm_order_item_id}@{serial:.15f}",
                dispatch.party_name,
            ]
            for line in dispatch.items.all()
        ]
        if rows:
            write_to_sheet(settings.SHEET_ID_NEW, "Main FG", rows)
        IMSDispatch.objects.filter(pk=dispatch_id).update(
            sheet_synced_at=timezone.now(), sheet_sync_error=""
        )
    except Exception as exc:
        IMSDispatch.objects.filter(pk=dispatch_id).update(
            sheet_sync_error=str(exc)[:4000]
        )
        import logging
        logging.getLogger(__name__).exception(
            "FG IMS dispatch %s saved locally but Google Sheet append failed", dispatch_id
        )


def _write_inout_sheet(entry_ids):
    entries = list(
        IMSInOutEntry.objects.select_related("product", "received_from")
        .filter(pk__in=entry_ids).order_by("id")
    )
    if not entries:
        return
    try:
        rows = []
        for entry in entries:
            signed = int(entry.quantity) if entry.direction == "IN" else -int(entry.quantity)
            serial = _excel_serial(timezone.localtime(timezone.now()))
            rows.append([
                entry.transaction_date.isoformat(),
                entry.product.product_name,
                signed,
                f"@{serial:.15f}",
                entry.received_from.name,
            ])
        write_to_sheet(settings.SHEET_ID_NEW, "Main FG", rows)
        IMSInOutEntry.objects.filter(pk__in=entry_ids).update(
            sheet_synced_at=timezone.now(), sheet_sync_error=""
        )
    except Exception as exc:
        IMSInOutEntry.objects.filter(pk__in=entry_ids).update(
            sheet_sync_error=str(exc)[:4000]
        )


class FGIMSPagination(PageNumberPagination):
    page_size = 50
    page_size_query_param = 'page_size'
    max_page_size = 100


class LegacyDispatchTemplateView(APIView):
    permission_classes = [CanDispatch]

    def get(self, request):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Legacy Dispatch"
        sheet.append(["Date", "Item Code", "Quantity", "Order Item Reference", "Party"])
        sheet.append(["2026-12-16", "DC08", -240, "AM-AP11234@am-ap199316@46372.8035777431", "MOBILE NETWORK RANCHI"])
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = "A1:E1"
        for column, width in {"A": 15, "B": 18, "C": 14, "D": 58, "E": 32}.items():
            sheet.column_dimensions[column].width = width
        output = BytesIO()
        workbook.save(output)
        response = HttpResponse(
            output.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = 'attachment; filename="fg-ims-legacy-dispatch-template.xlsx"'
        return response


class LegacyDispatchImportView(APIView):
    permission_classes = [CanDispatch]

    def post(self, request):
        upload = request.FILES.get("file")
        if not upload:
            return Response({"detail": "Please select an Excel file."}, status=400)
        if not upload.name.lower().endswith((".xlsx", ".xlsm")):
            return Response({"detail": "Only .xlsx or .xlsm Excel files are supported."}, status=400)
        if upload.size > 50 * 1024 * 1024:
            return Response({"detail": "File size must be 50 MB or less."}, status=400)
        job = LegacyDispatchImportJob.objects.create(
            file=upload, created_by=request.user
        )
        # Do not queue a job unless the storage backend confirms the upload exists.
        if not job.file or not job.file.storage.exists(job.file.name):
            job.delete()
            return Response({
                "detail": "Excel upload was received but could not be verified in media storage. Check MEDIA_ROOT / storage configuration and try again."
            }, status=500)
        return Response({
            "id": job.pk, "status": job.status,
            "file_name": os.path.basename(job.file.name),
            "detail": "Excel saved successfully. Click Start Import to process it.",
        }, status=202)


class LegacyDispatchImportStartView(APIView):
    permission_classes = [CanDispatch]

    def post(self, request, pk):
        job = get_object_or_404(LegacyDispatchImportJob, pk=pk)
        if not is_admin(request.user) and job.created_by_id != request.user.id:
            return Response({"detail": "You cannot start this import job."}, status=403)
        if job.status == LegacyDispatchImportJob.Status.PROCESSING:
            return Response({"id": job.pk, "status": job.status, "detail": "Import is already processing."}, status=200)
        if job.status != LegacyDispatchImportJob.Status.QUEUED:
            return Response({"detail": f"Only queued jobs can be started. Current status: {job.status}. Upload the Excel again for a fresh job."}, status=409)
        if not job.file or not job.file.storage.exists(job.file.name):
            return Response({"detail": "The uploaded Excel file is missing from media storage. Please upload it again."}, status=409)

        command = [sys.executable, "manage.py", "process_fg_ims_imports", "--once", "--job-id", str(job.pk)]
        popen_kwargs = {
            "cwd": str(settings.BASE_DIR),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "close_fds": True,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        else:
            popen_kwargs["start_new_session"] = True
        try:
            subprocess.Popen(command, **popen_kwargs)
        except Exception as exc:
            return Response({"detail": f"Could not start the import worker: {exc}"}, status=500)
        return Response({"id": job.pk, "status": job.status, "detail": "Import worker started."}, status=202)


class LegacyDispatchImportStatusView(APIView):
    permission_classes = [CanDispatch]

    def get(self, request, pk):
        job = get_object_or_404(LegacyDispatchImportJob, pk=pk)
        if not is_admin(request.user) and job.created_by_id != request.user.id:
            return Response({"detail": "You cannot view this import job."}, status=403)
        return Response({
            "id": job.pk, "status": job.status,
            "rows_read": job.rows_read, "valid_rows": job.valid_rows,
            "created": job.created_count, "updated": job.updated_count,
            "unchanged": job.unchanged_count, "skipped": job.skipped_count,
            "errors": job.error_report, "error_message": job.error_message,
            "created_at": job.created_at, "started_at": job.started_at,
            "finished_at": job.finished_at,
        })


class PendingOrdersView(APIView):
    permission_classes = [CanDispatch]

    def get(self, request):
        # The order-number list is intentionally tiny: no party, CRM, product,
        # or item payload is joined/prefetched for the search dropdown.
        qs = DispatchInboxOrder.objects.filter(
            crm_order__status="APPROVED",
            crm_order__punched=True,
            items__isnull=False,
            items__crm_order_item__is_rejected=False,
        ).distinct().order_by("-created_at", "-id")

        mode = (request.query_params.get("mode") or "detail").lower()
        if mode == "ids":
            order_ids = list(qs.values_list("crm_order_id", flat=True))
            order_map = CRMVerifiedOrder.objects.select_related("crm_user").in_bulk(order_ids)
            results = [
                {
                    "crm_order_id": order_id,
                    "order_number": order_number(order_map[order_id]),
                }
                for order_id in order_ids
                if order_id in order_map
            ]
            return Response({"count": len(results), "results": results})

        order_id = request.query_params.get("order_id")
        if not order_id:
            return Response({"detail": "Use mode=ids or provide order_id to load one order."}, status=400)
        try:
            order_id = int(order_id)
        except (TypeError, ValueError):
            return Response({"detail": "Invalid order_id."}, status=400)

        inbox = qs.filter(crm_order_id=order_id).select_related(
            "crm_order__original_order__ss_user", "crm_order__crm_user"
        ).prefetch_related("items__crm_order_item__product").first()
        if not inbox:
            return Response({"detail": "This order is no longer pending dispatch."}, status=404)

        order = inbox.crm_order
        snapshots = [
            snap for snap in inbox.items.all()
            if not snap.crm_order_item.is_rejected
        ]
        item_ids = [snap.crm_order_item_id for snap in snapshots]
        totals = {
            row["crm_order_item_id"]: int(row["sent"] or 0)
            for row in IMSDispatchItem.objects.filter(
                crm_order_item_id__in=item_ids
            ).values("crm_order_item_id").annotate(sent=Coalesce(Sum("quantity"), 0))
        }

        items = []
        for snap in snapshots:
            item = snap.crm_order_item
            sent = totals.get(item.pk, 0)
            balance = max(int(item.quantity) - sent, 0)
            if balance:
                items.append({
                    "crm_order_item_id": item.pk,
                    "product_id": item.product_id,
                    "product_name": item.product.product_name,
                    "category": item.product.sub_category or "",
                    "order_quantity": int(item.quantity),
                    "dispatched_quantity": sent,
                    "pending_quantity": balance,
                    "balance": balance,
                    "live_stock": None,
                })

        if not items:
            return Response({"detail": "This order has no pending items."}, status=404)

        return Response({
            "inbox_id": inbox.pk,
            "crm_order_id": order.pk,
            "order_id": order_number(order),
            "order_number": order_number(order),
            "source_order_id": order.original_order.order_id,
            "dispatch_search_id": str(order.pk),
            "verified_order_id": order.pk,
            "order_date": order.original_order.created_at.date() if order.original_order.created_at else None,
            "verified_at": order.verified_at,
            "party_name": _party(order),
            "ss_name": order.original_order.ss_user.name or "",
            "crm_name": order.crm_user.name or order.crm_user.user_id,
            "remarks": order.remarks or "",
            "location_options": ["Delhi", "Mumbai"],
            "items": items,
        })


class DispatchTimelineView(APIView):
    """CRM/admin/dispatch timeline of orders with absolutely no dispatch entry."""
    permission_classes = [IsFGIMSUser]

    def get(self, request):
        dispatched_orders = IMSDispatchItem.objects.filter(
            crm_order_item__crm_order_id=OuterRef("crm_order_id")
        )
        qs = DispatchInboxOrder.objects.select_related(
            "crm_order__original_order__ss_user", "crm_order__crm_user"
        ).prefetch_related("items__crm_order_item").filter(
            crm_order__status="APPROVED",
            crm_order__punched=True,
            items__isnull=False,
        ).annotate(
            has_any_dispatch=Exists(dispatched_orders),
        ).filter(has_any_dispatch=False).distinct().order_by("-created_at", "-id")

        user = request.user
        if not is_admin(user) and getattr(user, "role", None) == "CRM":
            qs = qs.filter(crm_order__original_order__assigned_crm=user)

        period = (request.query_params.get("period") or "today").lower()
        today = timezone.localdate()
        if period == "today":
            qs = qs.filter(created_at__date=today)
        elif period == "yesterday":
            qs = qs.filter(created_at__date=today - timedelta(days=1))
        elif period == "last_7_days":
            qs = qs.filter(created_at__date__range=(today - timedelta(days=6), today))
        elif period == "last_30_days":
            qs = qs.filter(created_at__date__range=(today - timedelta(days=29), today))
        elif period == "custom":
            start = parse_date(request.query_params.get("from_date") or "")
            end = parse_date(request.query_params.get("to_date") or "")
            if start:
                qs = qs.filter(created_at__date__gte=start)
            if end:
                qs = qs.filter(created_at__date__lte=end)

        rows = []
        for inbox in qs:
            order = inbox.crm_order
            valid_items = [x for x in inbox.items.all() if not x.crm_order_item.is_rejected]
            if not valid_items:
                continue
            rows.append({
                "inbox_id": inbox.pk,
                "crm_order_id": order.pk,
                "order_number": order_number(order),
                "source_order_id": order.original_order.order_id,
                "party_name": _party(order),
                "crm_name": order.crm_user.name or order.crm_user.user_id,
                "ss_name": order.original_order.ss_user.name or "",
                "punched_at": inbox.created_at,
                "verified_at": order.verified_at,
                "item_count": len(valid_items),
                "order_quantity": sum(int(x.crm_order_item.quantity) for x in valid_items),
                "remarks": order.remarks or "",
            })
        return Response({"count": len(rows), "results": rows})


class DispatchCreateView(APIView):
    permission_classes = [CanDispatch]

    def post(self, request):
        order_id = request.data.get("crm_order_id")
        location = request.data.get("location")
        lines = request.data.get("items") or []
        if location not in ("Delhi", "Mumbai"):
            return Response({"detail": "Location must be Delhi or Mumbai."}, status=400)
        if not isinstance(lines, list) or not lines:
            return Response({"detail": "At least one item is required."}, status=400)

        with transaction.atomic():
            order = get_object_or_404(
                CRMVerifiedOrder.objects.select_for_update().select_related("original_order__ss_user", "crm_user"),
                pk=order_id, status="APPROVED", punched=True,
            )
            ids = [line.get("crm_order_item_id") for line in lines]
            if len(ids) != len(set(ids)):
                return Response({"detail": "An item can appear only once in one dispatch."}, status=400)
            items = {
                item.pk: item
                for item in CRMVerifiedOrderItem.objects.select_for_update()
                .select_related("product")
                .filter(pk__in=ids, crm_order=order, is_rejected=False)
                .order_by("pk")
            }
            if len(items) != len(ids):
                return Response({"detail": "Invalid item in this order."}, status=400)

            clean = []
            existing_totals = {
                row["crm_order_item_id"]: int(row["total"] or 0)
                for row in IMSDispatchItem.objects.filter(
                    crm_order_item_id__in=ids
                ).values("crm_order_item_id").annotate(total=Sum("quantity"))
            }
            sampling_product_ids = set(
                IMSSamplingProduct.objects.filter(
                    product_id__in=[obj.product_id for obj in items.values()],
                    is_active=True,
                ).values_list("product_id", flat=True)
            )

            for line in lines:
                try:
                    item_id = int(line.get("crm_order_item_id"))
                    quantity = int(line.get("quantity"))
                except (TypeError, ValueError):
                    return Response({"detail": "Select a valid item and whole dispatch quantity."}, status=400)
                if quantity < 1 or str(quantity) != str(line.get("quantity")).strip():
                    return Response({"detail": "Dispatch quantity must be a positive whole number."}, status=400)
                item = items[item_id]
                already_sent = existing_totals.get(item_id, 0)
                remaining = max(int(item.quantity) - already_sent, 0)
                if quantity > remaining:
                    return Response({
                        "detail": f"{item.product.product_name}: dispatch quantity {quantity} exceeds pending quantity {remaining}."
                    }, status=400)
                clean.append((item, quantity))

            dispatch = IMSDispatch.objects.create(
                dispatch_date=parse_date(request.data.get("dispatch_date") or "") or timezone.localdate(),
                location=location, order=order, party_name=_party(order), created_by=request.user,
            )
            IMSDispatchItem.objects.bulk_create([
                IMSDispatchItem(
                    dispatch=dispatch, crm_order_item=item, product=item.product,
                    quantity=quantity, sampling=item.product_id in sampling_product_ids,
                )
                for item, quantity in clean
            ])

            for item, quantity in clean:
                item.balance = max(
                    int(item.quantity) - existing_totals.get(item.pk, 0) - quantity,
                    0,
                )
            CRMVerifiedOrderItem.objects.bulk_update(
                [item for item, _ in clean], ["balance"], batch_size=100
            )

            # bulk_create bypasses model signals, so keep the pending inbox in sync explicitly.
            fully_dispatched_ids = [
                item.pk for item, quantity in clean
                if existing_totals.get(item.pk, 0) + quantity >= int(item.quantity)
            ]
            still_pending = [
                item for item, quantity in clean
                if existing_totals.get(item.pk, 0) + quantity < int(item.quantity)
            ]
            if fully_dispatched_ids:
                DispatchInboxItem.objects.filter(
                    crm_order_item_id__in=fully_dispatched_ids
                ).delete()
            if still_pending:
                inbox, _ = DispatchInboxOrder.objects.get_or_create(crm_order=order)
                existing_snapshot_ids = set(
                    DispatchInboxItem.objects.filter(
                        crm_order_item_id__in=[item.pk for item in still_pending]
                    ).values_list("crm_order_item_id", flat=True)
                )
                DispatchInboxItem.objects.bulk_create([
                    DispatchInboxItem(
                        inbox_order=inbox, crm_order_item=item, product=item.product
                    )
                    for item in still_pending if item.pk not in existing_snapshot_ids
                ], ignore_conflicts=True)

        # Sheet write is intentionally after the DB transaction commits. The dispatch
        # remains saved if Google Sheets is unavailable, and the failure is visible/retryable.
        _write_dispatch_sheet(dispatch.pk)
        dispatch.refresh_from_db()
        return Response(
            DispatchReadSerializer(dispatch).data,
            status=status.HTTP_201_CREATED,
        )


class DispatchSheetRetryView(APIView):
    permission_classes = [CanDispatch]

    def post(self, request, pk):
        dispatch = get_object_or_404(
            IMSDispatch.objects.select_related("order__crm_user", "order__original_order__ss_user"),
            pk=pk,
        )
        if not is_admin(request.user) and dispatch.created_by_id != request.user.id:
            return Response({"detail": "You cannot retry this dispatch sync."}, status=403)
        _write_dispatch_sheet(dispatch.pk)
        dispatch.refresh_from_db()
        if dispatch.sheet_sync_error:
            return Response({
                "detail": "Dispatch is saved, but Google Sheets sync failed.",
                "sheet_sync_error": dispatch.sheet_sync_error,
            }, status=502)
        return Response({"detail": "Google Sheets sync completed.", "sheet_synced_at": dispatch.sheet_synced_at})


class DispatchListView(ListAPIView):
    permission_classes=[IsFGIMSUser]
    serializer_class=DispatchReadSerializer
    pagination_class=FGIMSPagination
    def get_queryset(self):
        qs=IMSDispatch.objects.select_related('order__crm_user','order__original_order').prefetch_related('items__product','items__crm_order_item')
        user=self.request.user
        if not is_admin(user) and user.role=='CRM':
            qs=qs.filter(order__original_order__assigned_crm=user)
        p=self.request.query_params
        if p.get('location'): qs=qs.filter(location=p['location'])
        period = (p.get('period') or '').lower()
        today = timezone.localdate()
        if period == 'today':
            qs = qs.filter(dispatch_date=today)
        elif period == 'latest_day':
            latest = qs.order_by('-dispatch_date').values_list('dispatch_date', flat=True).first()
            if latest: qs = qs.filter(dispatch_date=latest)
        elif period == 'yesterday':
            qs = qs.filter(dispatch_date=today - timedelta(days=1))
        elif period in ('last_7_days', 'last_week'):
            qs = qs.filter(dispatch_date__range=(today - timedelta(days=6), today))
        elif period in ('last_30_days', 'last_month'):
            qs = qs.filter(dispatch_date__range=(today - timedelta(days=29), today))
        elif period == 'custom':
            if p.get('from_date'): qs=qs.filter(dispatch_date__gte=p['from_date'])
            if p.get('to_date'): qs=qs.filter(dispatch_date__lte=p['to_date'])
        elif not period:
            if p.get('from_date'): qs=qs.filter(dispatch_date__gte=p['from_date'])
            if p.get('to_date'): qs=qs.filter(dispatch_date__lte=p['to_date'])
        if p.get('search'):
            term=p['search'].strip()
            search_filter=(Q(party_name__icontains=term) |
                Q(order__original_order__order_id__icontains=term) |
                Q(order__crm_user__name__icontains=term))
            digits=''.join(ch for ch in term if ch.isdigit())
            if digits and len(digits)<=12:
                search_filter |= Q(order_id=int(digits))
            qs=qs.filter(search_filter)
        return qs


class InOutProductsView(APIView):
    permission_classes=[IsFGIMSUser]
    def get(self,request):
        qs=Product.objects.filter(is_active=True)
        search=(request.query_params.get('search') or '').strip()
        if search:
            product_filter=Q(product_name__icontains=search)
            if search.isdigit():
                product_filter |= Q(product_id=int(search))
            qs=qs.filter(product_filter)
        qs=qs.order_by('product_name').values('product_id','product_name')
        try:
            limit=min(50,max(1,int(request.query_params.get('page_size',30))))
        except (TypeError,ValueError):
            limit=30
        return Response({'results':list(qs[:limit])})


class ReceivedFromView(APIView):
    permission_classes=[IsFGIMSUser]
    def get(self,request): return Response(ReceivedFromSerializer(ReceivedFromOption.objects.filter(is_active=True),many=True).data)
    def post(self,request):
        s=ReceivedFromSerializer(data=request.data); s.is_valid(raise_exception=True)
        obj,created=ReceivedFromOption.objects.get_or_create(name=s.validated_data['name'],defaults={'created_by':request.user})
        return Response(ReceivedFromSerializer(obj).data,status=201 if created else 200)


class InOutView(APIView):
    permission_classes=[IsFGIMSUser]
    def get(self,request):
        qs=IMSInOutEntry.objects.select_related('product','received_from','created_by')
        p=request.query_params
        if p.get('direction'): qs=qs.filter(direction=p['direction'])
        if p.get('from_date'): qs=qs.filter(transaction_date__gte=p['from_date'])
        if p.get('to_date'): qs=qs.filter(transaction_date__lte=p['to_date'])
        if p.get('search'):
            qs=qs.filter(Q(product__product_name__icontains=p['search']) | Q(received_from__name__icontains=p['search']))
        try:
            page=max(1,int(p.get('page',1)))
            page_size=min(100,max(1,int(p.get('page_size',50))))
        except (TypeError,ValueError):
            return Response({'detail':'Invalid page or page_size.'},status=400)
        total=qs.count()
        rows=qs[(page-1)*page_size:page*page_size]
        return Response({'count':total,'page':page,'page_size':page_size,
            'results':InOutSerializer(rows,many=True).data,
            'has_next':page*page_size<total,'has_previous':page>1})
    @transaction.atomic
    def post(self,request):
        rows=request.data.get('items') or [request.data]
        if not isinstance(rows,list) or not rows:
            return Response({'detail':'Add at least one product line.'},status=400)
        direction=request.data.get('direction')
        if direction not in ('IN','OUT'): return Response({'detail':'Direction must be IN or OUT.'},status=400)
        name=(request.data.get('received_from') or '').strip()
        if not name: return Response({'detail':'Received from is required.'},status=400)
        source,_=ReceivedFromOption.objects.get_or_create(name=name,defaults={'created_by':request.user})
        created=[]
        tx_date=parse_date(request.data.get('transaction_date') or '') or timezone.localdate()
        for line in rows:
            try: product=Product.objects.get(pk=line.get('product'))
            except (Product.DoesNotExist,TypeError,ValueError): return Response({'detail':'Select a valid product.'},status=400)
            try: qty=int(line.get('quantity'))
            except (TypeError,ValueError): qty=0
            if qty<1 or str(qty)!=str(line.get('quantity')).strip(): return Response({'detail':'Quantity must be a positive whole number.'},status=400)
            created.append(IMSInOutEntry.objects.create(product=product,direction=direction,quantity=qty,
                transaction_date=tx_date,received_from=source,remarks=request.data.get('remarks',''),created_by=request.user))
        # Write only after the local transaction commits; a Sheets outage never rolls back entries.
        entry_ids=[x.pk for x in created]
        transaction.on_commit(lambda ids=entry_ids: _write_inout_sheet(ids))
        return Response(InOutSerializer(created,many=True).data,status=201)


class NotInStockView(APIView):
    """Outstanding item lines dated by the latest dispatch entry, never by order date.

    An order item is eligible only after at least one dispatch entry exists. The
    remaining balance is attributed to the latest dispatch date for that item.
    """
    permission_classes = [IsFGIMSUser]

    def get(self, request):
        today = timezone.localdate()
        period = (request.query_params.get("period") or "latest_day").lower()
        start = parse_date(request.query_params.get("from_date") or "")
        end = parse_date(request.query_params.get("to_date") or "")

        if period == "today":
            start = end = today
        elif period == "latest_day":
            start = end = None
        elif period == "yesterday":
            start = end = today - timedelta(days=1)
        elif period in ("last_7_days", "last_week"):
            start, end = today - timedelta(days=6), today
        elif period in ("last_30_days", "last_month"):
            start, end = today - timedelta(days=29), today
        elif period in ("last_90_days", "last_3_months"):
            start, end = today - timedelta(days=89), today
        elif period == "all":
            start = end = None

        dispatched_totals = (
            IMSDispatchItem.objects.filter(crm_order_item_id=OuterRef("crm_order_item_id"))
            .order_by().values("crm_order_item_id")
            .annotate(total=Sum("quantity")).values("total")[:1]
        )
        latest_dispatch_date = (
            IMSDispatchItem.objects.filter(crm_order_item_id=OuterRef("crm_order_item_id"))
            .order_by("-dispatch__dispatch_date", "-dispatch_id")
            .values("dispatch__dispatch_date")[:1]
        )

        qs = DispatchInboxItem.objects.select_related(
            "inbox_order__crm_order__original_order__ss_user",
            "inbox_order__crm_order__crm_user", "crm_order_item__product", "product",
        ).filter(
            inbox_order__crm_order__status="APPROVED",
            inbox_order__crm_order__punched=True,
            crm_order_item__is_rejected=False,
        ).annotate(
            dispatched_quantity=Coalesce(Subquery(dispatched_totals, output_field=IntegerField()), Value(0), output_field=IntegerField()),
            dispatch_date=Subquery(latest_dispatch_date),
        ).annotate(
            remaining_quantity=ExpressionWrapper(F("crm_order_item__quantity") - F("dispatched_quantity"), output_field=IntegerField())
        ).filter(remaining_quantity__gt=0, dispatch_date__isnull=False)

        user = request.user
        if not is_admin(user):
            qs = qs.filter(inbox_order__crm_order__original_order__assigned_crm=user)

        # Latest Day is the latest date on which an outstanding balance was
        # generated/updated by a dispatch entry.
        if period == "latest_day":
            latest_day = qs.order_by("-dispatch_date").values_list("dispatch_date", flat=True).first()
            start = end = latest_day or today

        if start:
            qs = qs.filter(dispatch_date__gte=start)
        if end:
            qs = qs.filter(dispatch_date__lte=end)

        search = (request.query_params.get("search") or "").strip()
        if search:
            search_filter = (
                Q(inbox_order__crm_order__original_order__order_id__icontains=search)
                | Q(inbox_order__crm_order__original_order__ss_user__party_name__icontains=search)
                | Q(inbox_order__crm_order__original_order__ss_user__name__icontains=search)
                | Q(inbox_order__crm_order__crm_user__name__icontains=search)
                | Q(product__product_name__icontains=search)
            )
            digits = "".join(ch for ch in search if ch.isdigit())
            if digits and len(digits) <= 12:
                number = int(digits)
                search_filter |= Q(inbox_order__crm_order_id=number) | Q(inbox_order__crm_order__original_order__ss_user_id=number) | Q(product_id=number) | Q(crm_order_item_id=number)
            qs = qs.filter(search_filter)

        summary = qs.aggregate(
            pending_quantity=Coalesce(Sum("remaining_quantity"), Value(0), output_field=IntegerField()),
            pending_lines=Count("id"), pending_orders=Count("inbox_order__crm_order_id", distinct=True),
            pending_parties=Count("inbox_order__crm_order__original_order__ss_user_id", distinct=True),
        )
        product_rows = list(qs.values("product__product_name").annotate(
            pending_quantity=Coalesce(Sum("remaining_quantity"), Value(0), output_field=IntegerField()), pending_lines=Count("id")
        ).order_by("-pending_quantity")[:10])
        trend_rows = list(qs.values("dispatch_date").annotate(
            pending_quantity=Coalesce(Sum("remaining_quantity"), Value(0), output_field=IntegerField()), pending_lines=Count("id")
        ).order_by("dispatch_date")[:180])
        crm_rows = list(qs.values("inbox_order__crm_order__crm_user__name").annotate(
            pending_quantity=Coalesce(Sum("remaining_quantity"), Value(0), output_field=IntegerField()),
            pending_orders=Count("inbox_order__crm_order_id", distinct=True),
        ).order_by("-pending_quantity")[:10])

        try:
            page = max(1, int(request.query_params.get("page", 1)))
            page_size = min(100, max(1, int(request.query_params.get("page_size", 50))))
        except (TypeError, ValueError):
            return Response({"detail": "Invalid page or page_size."}, status=400)

        total = qs.count()
        page_items = qs.select_related(
            "inbox_order__crm_order__original_order__ss_user", "inbox_order__crm_order__crm_user",
            "crm_order_item__product",
        ).order_by("-dispatch_date", "-inbox_order__crm_order_id", "id")[(page - 1) * page_size:page * page_size]
        results = []
        for line in page_items:
            order = line.inbox_order.crm_order
            party = order.original_order.ss_user
            item = line.crm_order_item
            results.append({
                "id": line.pk, "crm_order_id": order.pk, "crm_order_code": order_number(order),
                "source_order_id": order.original_order.order_id, "party_name": _party(order), "party_id": party.pk,
                "crm_user_name": order.crm_user.name or order.crm_user.user_id,
                "product_id": item.product_id, "product_name": item.product.product_name,
                "original_quantity": int(item.quantity), "dispatched_quantity": int(line.dispatched_quantity or 0),
                "remaining_quantity": int(line.remaining_quantity or 0), "dispatch_date": line.dispatch_date,
                "verified_at": order.verified_at, "remarks": order.remarks or "",
            })

        return Response({
            "count": total, "page": page, "page_size": page_size, "summary": summary,
            "products": product_rows,
            "trend": [{"date": row["dispatch_date"], "pending_quantity": int(row["pending_quantity"] or 0), "pending_lines": int(row["pending_lines"] or 0)} for row in trend_rows],
            "crms": crm_rows, "results": results, "has_next": page * page_size < total,
            "has_previous": page > 1, "period": period,
        })


class SamplingProductListCreateView(APIView):
    permission_classes=[IsFGIMSUser]
    def get(self,request): return Response(SamplingProductSerializer(IMSSamplingProduct.objects.select_related('product'),many=True).data)
    def post(self,request):
        if not is_admin(request.user): return Response({'detail':'Only ADMIN can manage sampling products.'},status=403)
        product=get_object_or_404(Product,pk=request.data.get('product'))
        obj,_=IMSSamplingProduct.objects.update_or_create(product=product,defaults={'is_active':bool(request.data.get('is_active',True)),'added_by':request.user})
        return Response(SamplingProductSerializer(obj).data,status=201)


# @api_view(['GET'])
# @permission_classes([CanViewSamplingReport])
# def sampling_report(request):
#     products_qs=IMSSamplingProduct.objects.filter(is_active=True).values('product_id','product__product_name').order_by('product__product_name')
#     parties_qs=SSOrder.objects.order_by().values('ss_user_id','ss_user__party_name','ss_user__name','ss_user__user_id').distinct()
#     if not is_admin(request.user):
#         parties_qs=parties_qs.filter(assigned_crm=request.user)
#     search=(request.query_params.get('search') or '').strip()
#     if search:
#         parties_qs=parties_qs.filter(Q(ss_user__party_name__icontains=search)|Q(ss_user__name__icontains=search)|Q(ss_user__user_id__icontains=search))
#     product_search=(request.query_params.get('product_search') or '').strip()
#     if product_search: products_qs=products_qs.filter(product__product_name__icontains=product_search)
#     if request.query_params.get('product'): products_qs=products_qs.filter(product_id=request.query_params['product'])
#     parties=list(parties_qs.order_by('ss_user__party_name','ss_user_id'))
#     products=list(products_qs)
#     party_ids=[x['ss_user_id'] for x in parties]
#     product_ids=[x['product_id'] for x in products]
#     sent_pairs=set()
#     if party_ids and product_ids:
#         sent_pairs=set(IMSDispatchItem.objects.filter(dispatch__order__original_order__ss_user_id__in=party_ids,product_id__in=product_ids).values_list('dispatch__order__original_order__ss_user_id','product_id').distinct())
#         name_to_ids={}
#         for party in parties:
#             name=(party['ss_user__party_name'] or party['ss_user__name'] or party['ss_user__user_id'] or '').strip()
#             if name: name_to_ids.setdefault(name.casefold(),set()).add(party['ss_user_id'])
#         names=[p['ss_user__party_name'] or p['ss_user__name'] or p['ss_user__user_id'] for p in parties]
#         out_rows=IMSInOutEntry.objects.filter(direction='OUT',product_id__in=product_ids,received_from__name__in=names).values_list('product_id','received_from__name').distinct()
#         for product_id,name in out_rows:
#             for party_id in name_to_ids.get((name or '').strip().casefold(),set()): sent_pairs.add((party_id,product_id))
#     total_pending=max(len(parties)*len(products)-len(sent_pairs),0)
#     try:
#         page_no=max(1,int(request.query_params.get('page',1)))
#         page_size=min(200,max(1,int(request.query_params.get('page_size',50))))
#     except (TypeError,ValueError): return Response({'detail':'Invalid page or page_size.'},status=400)
#     offset=(page_no-1)*page_size
#     results=[]; pending_index=0
#     for party in parties:
#         for product in products:
#             if (party['ss_user_id'],product['product_id']) in sent_pairs: continue
#             if offset <= pending_index < offset+page_size:
#                 results.append({'party_id':party['ss_user_id'],'party_name':party['ss_user__party_name'] or party['ss_user__name'] or party['ss_user__user_id'],
#                     'product_id':product['product_id'],'product_name':product['product__product_name'],'dispatched_quantity':0,'status':'PENDING'})
#             pending_index+=1
#             if pending_index>=offset+page_size: break
#         if pending_index>=offset+page_size: break
#     return Response({'count':total_pending,'page':page_no,'page_size':page_size,'results':results,
#                      'has_next':offset+page_size<total_pending,'has_previous':page_no>1})


@api_view(['GET'])
@permission_classes([CanViewSamplingReport])
def sampling_report(request):
    """Return the complete CRM/party sampling matrix; all filtering is client-side."""
    products = list(
        IMSSamplingProduct.objects.filter(is_active=True)
        .values('product_id', 'product__product_name')
        .order_by('product__product_name')
    )
    product_ids = [item['product_id'] for item in products]

    parties_qs = SSOrder.objects.select_related('ss_user', 'assigned_crm').order_by()
    if not is_admin(request.user):
        parties_qs = parties_qs.filter(assigned_crm=request.user)

    # One row per SS party even when it has multiple CRM orders.
    party_map = {}
    for order in parties_qs:
        ss = order.ss_user
        if not ss:
            continue
        party_id = ss.pk
        if party_id in party_map:
            continue
        crm = order.assigned_crm
        crm_name = ''
        if crm:
            crm_name = (crm.get_full_name() or getattr(crm, 'name', '') or
                        getattr(crm, 'username', '') or str(crm.pk))
        party_map[party_id] = {
            'party_id': party_id,
            'party_name': ss.party_name or ss.name or ss.user_id or str(party_id),
            'crm_id': getattr(crm, 'pk', None),
            'crm_name': crm_name,
            'sampled_product_ids': [],
        }

    party_ids = list(party_map.keys())
    sampled_pairs = set()
    if party_ids and product_ids:
        sampled_pairs = set(
            IMSDispatchItem.objects.filter(
                dispatch__order__original_order__ss_user_id__in=party_ids,
                product_id__in=product_ids,
                sampling=True,
            ).values_list(
                'dispatch__order__original_order__ss_user_id', 'product_id'
            ).distinct()
        )

        # Include sampling products recorded through the FG In/Out workflow too.
        name_to_ids = {}
        for party in party_map.values():
            name_to_ids.setdefault(party['party_name'].strip().casefold(), set()).add(party['party_id'])
        names = [party['party_name'] for party in party_map.values()]
        out_rows = IMSInOutEntry.objects.filter(
            direction='OUT', product_id__in=product_ids, received_from__name__in=names
        ).values_list('product_id', 'received_from__name').distinct()
        for product_id, name in out_rows:
            for party_id in name_to_ids.get((name or '').strip().casefold(), set()):
                sampled_pairs.add((party_id, product_id))

    for party_id, product_id in sampled_pairs:
        if party_id in party_map:
            party_map[party_id]['sampled_product_ids'].append(product_id)

    results = sorted(
        party_map.values(),
        key=lambda item: (item['crm_name'].casefold(), item['party_name'].casefold(), str(item['party_id']))
    )
    return Response({
        'count': len(results),
        'results': results,
        'products': products,
    })




class CRMOrderReportView(APIView):
    """Paged CRM order-item report with dispatch and outstanding balances."""
    permission_classes = [IsFGIMSUser]

    def get(self, request):
        from django.db.models import (
            DecimalField,
            ExpressionWrapper,
            F,
            IntegerField,
            OuterRef,
            Subquery,
            Sum,
            Value,
            Count,
            Q,
        )
        from django.db.models.functions import (
            Coalesce,
            Greatest,
            TruncDate,
        )
        from orders.models import SSOrderItem

        user = request.user

        qs = CRMVerifiedOrderItem.objects.select_related(
            "crm_order__crm_user",
            "crm_order__original_order__ss_user",
            "crm_order__original_order__assigned_crm",
            "product",
        ).filter(
            crm_order__status="APPROVED",
            crm_order__punched=True,
            is_rejected=False,
        )

        # CRM sees only its assigned orders. ADMIN sees all orders.
        if not is_admin(user):
            qs = qs.filter(
                crm_order__original_order__assigned_crm=user
            )

        # Date presets for CRM Orders always use CRM verified_at.
        period = (request.query_params.get("period") or "").lower()
        today = timezone.localdate()
        from_date = parse_date(request.query_params.get("from_date") or "")
        to_date = parse_date(request.query_params.get("to_date") or "")
        if period == "today":
            from_date = to_date = today
        elif period == "latest_day":
            latest_verified = qs.order_by("-crm_order__verified_at").values_list("crm_order__verified_at", flat=True).first()
            latest_day = timezone.localtime(latest_verified).date() if latest_verified else today
            from_date = to_date = latest_day
        elif period == "yesterday":
            from_date = to_date = today - timedelta(days=1)
        elif period in ("last_7_days", "last_week"):
            from_date, to_date = today - timedelta(days=6), today
        elif period in ("last_30_days", "last_month"):
            from_date, to_date = today - timedelta(days=29), today
        elif period == "all":
            from_date = to_date = None

        if from_date:
            start_dt = timezone.make_aware(
                datetime.combine(from_date, time_type.min)
            )
            qs = qs.filter(
                crm_order__verified_at__gte=start_dt
            )

        if to_date:
            end_dt = timezone.make_aware(
                datetime.combine(
                    to_date + timedelta(days=1),
                    time_type.min,
                )
            )
            qs = qs.filter(
                crm_order__verified_at__lt=end_dt
            )

        # Search
        search = (
            request.query_params.get("search") or ""
        ).strip()

        if search:
            search_filter = (
                Q(product__product_name__icontains=search)
                | Q(
                    crm_order__original_order__ss_user__party_name__icontains=search
                )
                | Q(
                    crm_order__original_order__ss_user__name__icontains=search
                )
                | Q(crm_order__crm_user__name__icontains=search)
                | Q(
                    crm_order__original_order__order_id__icontains=search
                )
            )

            digits = "".join(
                ch for ch in search if ch.isdigit()
            )

            if digits and len(digits) <= 12:
                numeric_id = int(digits)
                search_filter |= (
                    Q(crm_order_id=numeric_id)
                    | Q(id=numeric_id)
                    | Q(product_id=numeric_id)
                    | Q(crm_order__original_order__ss_user_id=numeric_id)
                )

            qs = qs.filter(search_filter)

        # Actual dispatch quantity from IMSDispatchItem.
        # No dispatched_quantity column is required in CRMVerifiedOrderItem.
        dispatched_subquery = (
            IMSDispatchItem.objects.filter(
                crm_order_item_id=OuterRef("pk")
            )
            .order_by()
            .values("crm_order_item_id")
            .annotate(
                total=Sum("quantity")
            )
            .values("total")[:1]
        )

        dispatched_expr = Coalesce(
            Subquery(
                dispatched_subquery,
                output_field=IntegerField(),
            ),
            Value(0),
            output_field=IntegerField(),
        )

        # Unit price from original SS order item.
        price_subquery = (
            SSOrderItem.objects.filter(
                order_id=OuterRef(
                    "crm_order__original_order_id"
                ),
                product_id=OuterRef("product_id"),
            )
            .order_by("id")
            .values("price")[:1]
        )

        price_expr = Coalesce(
            Subquery(
                price_subquery,
                output_field=DecimalField(
                    max_digits=10,
                    decimal_places=2,
                ),
            ),
            Value(0),
            output_field=DecimalField(
                max_digits=10,
                decimal_places=2,
            ),
        )

        balance_expr = Greatest(
            F("quantity") - dispatched_expr,
            Value(0),
            output_field=IntegerField(),
        )

        amount_expr = ExpressionWrapper(
            F("quantity") * price_expr,
            output_field=DecimalField(
                max_digits=18,
                decimal_places=2,
            ),
        )

        # Annotations for individual report rows.
        qs = qs.annotate(
            dispatched_quantity=dispatched_expr,
            unit_price=price_expr,
            balance_quantity=balance_expr,
            amount=amount_expr,
        )

        # Summary: use direct expressions, not annotation aliases.
        summary = qs.aggregate(
            total_quantity=Coalesce(
                Sum("quantity"),
                Value(0),
                output_field=IntegerField(),
            ),
            dispatched_quantity=Coalesce(
                Sum(dispatched_expr),
                Value(0),
                output_field=IntegerField(),
            ),
            balance_quantity=Coalesce(
                Sum(balance_expr),
                Value(0),
                output_field=IntegerField(),
            ),
            total_amount=Coalesce(
                Sum(amount_expr),
                Value(0),
                output_field=DecimalField(
                    max_digits=18,
                    decimal_places=2,
                ),
            ),
            item_lines=Count("id"),
            orders=Count(
                "crm_order_id",
                distinct=True,
            ),
            parties=Count(
                "crm_order__original_order__ss_user_id",
                distinct=True,
            ),
        )

        # Pagination
        try:
            page_size = min(
                100,
                max(
                    10,
                    int(request.query_params.get("page_size", 50)),
                ),
            )
            page = max(
                1,
                int(request.query_params.get("page", 1)),
            )
        except (TypeError, ValueError):
            return Response(
                {"detail": "Invalid page or page_size."},
                status=400,
            )

        total = qs.count()

        rows = qs.order_by(
            "-crm_order__verified_at",
            "-crm_order_id",
            "id",
        )[
            (page - 1) * page_size:
            page * page_size
        ]

        results = []

        for item in rows:
            order = item.crm_order
            ss_order = order.original_order
            party = ss_order.ss_user

            results.append({
                "id": item.pk,
                "crm_order_id": order.pk,
                "order_number": order_number(order),
                "source_order_id": ss_order.order_id,
                "item_name": item.product.product_name,
                "product_id": item.product_id,
                "quantity": int(item.quantity or 0),
                "unit_price": str(item.unit_price or 0),
                "amount": str(item.amount or 0),
                "date": (
                    timezone.localtime(
                        order.verified_at
                    ).date().isoformat()
                    if order.verified_at else None
                ),
                "party_name": (
                    party.party_name
                    or party.name
                    or party.user_id
                    or ""
                ),
                "party_id": party.pk,
                "crm_name": (
                    order.crm_user.name
                    or order.crm_user.user_id
                ),
                "remarks": order.remarks or "",
                "timestamp": order.verified_at,
                "dispatched_quantity": int(
                    item.dispatched_quantity or 0
                ),
                "balance": max(
                    int(item.balance_quantity or 0),
                    0,
                ),
                "punched": bool(order.punched),
            })

        # Daily trend: direct expressions for all calculated totals.
        trend_rows = (
            qs.annotate(
                day=TruncDate("crm_order__verified_at")
            )
            .values("day")
            .annotate(
                order_quantity=Coalesce(
                    Sum("quantity"),
                    Value(0),
                    output_field=IntegerField(),
                ),
                dispatched_quantity=Coalesce(
                    Sum(dispatched_expr),
                    Value(0),
                    output_field=IntegerField(),
                ),
                balance_quantity=Coalesce(
                    Sum(balance_expr),
                    Value(0),
                    output_field=IntegerField(),
                ),
                amount=Coalesce(
                    Sum(amount_expr),
                    Value(0),
                    output_field=DecimalField(
                        max_digits=18,
                        decimal_places=2,
                    ),
                ),
            )
            .order_by("day")[:180]
        )

        trend = [
            {
                "date": (
                    row["day"].isoformat()
                    if row["day"] else None
                ),
                "order_quantity": int(
                    row["order_quantity"] or 0
                ),
                "dispatched_quantity": int(
                    row["dispatched_quantity"] or 0
                ),
                "balance_quantity": int(
                    row["balance_quantity"] or 0
                ),
                "amount": str(row["amount"] or 0),
            }
            for row in trend_rows
        ]

        # Party-wise report
        party_rows = (
            qs.values(
                "crm_order__original_order__ss_user__party_name",
                "crm_order__original_order__ss_user__name",
            )
            .annotate(
                order_quantity=Coalesce(
                    Sum("quantity"),
                    Value(0),
                    output_field=IntegerField(),
                ),
                dispatched_quantity=Coalesce(
                    Sum(dispatched_expr),
                    Value(0),
                    output_field=IntegerField(),
                ),
                balance_quantity=Coalesce(
                    Sum(balance_expr),
                    Value(0),
                    output_field=IntegerField(),
                ),
                amount=Coalesce(
                    Sum(amount_expr),
                    Value(0),
                    output_field=DecimalField(
                        max_digits=18,
                        decimal_places=2,
                    ),
                ),
                orders=Count(
                    "crm_order_id",
                    distinct=True,
                ),
            )
            .order_by("-balance_quantity")[:10]
        )

        parties = [
            {
                "party_name": (
                    row[
                        "crm_order__original_order__ss_user__party_name"
                    ]
                    or row[
                        "crm_order__original_order__ss_user__name"
                    ]
                    or "—"
                ),
                "order_quantity": int(
                    row["order_quantity"] or 0
                ),
                "dispatched_quantity": int(
                    row["dispatched_quantity"] or 0
                ),
                "balance_quantity": int(
                    row["balance_quantity"] or 0
                ),
                "amount": str(row["amount"] or 0),
                "orders": int(row["orders"] or 0),
            }
            for row in party_rows
        ]

        return Response({
            "count": total,
            "page": page,
            "page_size": page_size,
            "summary": summary,
            "results": results,
            "trend": trend,
            "parties": parties,
            "has_next": page * page_size < total,
            "has_previous": page > 1,
        })


def _sales_overview_data(request):
    start=parse_date(request.query_params.get('from_date') or '') or timezone.localdate()-timedelta(days=29)
    end=parse_date(request.query_params.get('to_date') or '') or timezone.localdate()
    dispatches=IMSDispatch.objects.filter(dispatch_date__range=(start,end))
    if not is_admin(request.user) and getattr(request.user, 'role', None) == 'CRM':
        dispatches=dispatches.filter(order__original_order__assigned_crm=request.user)
    lines=IMSDispatchItem.objects.filter(dispatch__in=dispatches)
    summary={'dispatch_quantity':lines.aggregate(v=Coalesce(Sum('quantity'),0))['v'],
             'dispatch_lines':lines.count(),'orders':dispatches.values('order_id').distinct().count(),
             'parties':dispatches.values('party_name').distinct().count(),
             'products':lines.values('product_id').distinct().count()}
    products=list(lines.values('product_id','product__product_name').annotate(dispatch_quantity=Sum('quantity'),dispatch_entries=Count('id'),party_count=Count('dispatch__party_name',distinct=True)).order_by('-dispatch_quantity')[:20])
    parties=[{'dispatch__party_name':x['party_name'],'dispatch_quantity':x['dispatch_quantity'],'order_count':x['order_count'],'party_count':x['party_count']} for x in dispatches.values('party_name').annotate(dispatch_quantity=Coalesce(Sum('items__quantity'),0),order_count=Count('order_id',distinct=True),party_count=Count('party_name',distinct=True)).order_by('-dispatch_quantity')[:20]]
    trend=list(lines.values('dispatch__dispatch_date').annotate(dispatch_quantity=Coalesce(Sum('quantity'),0)).order_by('dispatch__dispatch_date'))
    trend=[{'date':x['dispatch__dispatch_date'],'dispatch_quantity':x['dispatch_quantity']} for x in trend]
    return {'summary':summary,'products':products,'parties':parties,'trend':trend}

@api_view(['GET'])
@permission_classes([IsFGIMSUser])
def ims_sales_overview(request):
    return Response(_sales_overview_data(request))

@api_view(['GET'])
@permission_classes([IsFGIMSUser])
def ims_product_analytics(request):
    start=parse_date(request.query_params.get('from_date') or '')
    end=parse_date(request.query_params.get('to_date') or '')
    qs=IMSDispatchItem.objects.all()
    if not is_admin(request.user) and getattr(request.user, 'role', None) == 'CRM':
        qs=qs.filter(dispatch__order__original_order__assigned_crm=request.user)
    if start: qs=qs.filter(dispatch__dispatch_date__gte=start)
    if end: qs=qs.filter(dispatch__dispatch_date__lte=end)
    rows=qs.values('product_id','product__product_name').annotate(dispatch_quantity=Sum('quantity'),dispatch_entries=Count('id'),party_count=Count('dispatch__party_name',distinct=True)).order_by('-dispatch_quantity')
    return Response({'results':list(rows)})

@api_view(['GET'])
@permission_classes([IsFGIMSUser])
def ims_party_analytics(request):
    start=parse_date(request.query_params.get('from_date') or '')
    end=parse_date(request.query_params.get('to_date') or '')
    qs=IMSDispatch.objects.all()
    if not is_admin(request.user) and getattr(request.user, 'role', None) == 'CRM':
        qs=qs.filter(order__original_order__assigned_crm=request.user)
    if start: qs=qs.filter(dispatch_date__gte=start)
    if end: qs=qs.filter(dispatch_date__lte=end)
    rows=qs.values('party_name','order__original_order__ss_user__user_id').annotate(dispatch_quantity=Coalesce(Sum('items__quantity'),0),dispatch_entries=Count('items'),order_count=Count('order_id',distinct=True),product_count=Count('items__product_id',distinct=True)).order_by('-dispatch_quantity')
    return Response({'results':[{'party_name':x['party_name'],'party_id':x['order__original_order__ss_user__user_id'],'dispatch_quantity':x['dispatch_quantity'],'dispatch_entries':x['dispatch_entries'],'order_count':x['order_count'],'product_count':x['product_count']} for x in rows]})

@api_view(['GET'])
@permission_classes([IsFGIMSUser])
def ims_owner_dashboard(request):
    return Response(_sales_overview_data(request))

@api_view(['GET'])
@permission_classes([IsFGIMSUser])
def ims_dispatch_trend(request):
    qs=IMSDispatchItem.objects.all()
    if not is_admin(request.user) and getattr(request.user, 'role', None) == 'CRM':
        qs=qs.filter(dispatch__order__original_order__assigned_crm=request.user)
    start=parse_date(request.query_params.get('from_date') or '')
    end=parse_date(request.query_params.get('to_date') or '')
    if start: qs=qs.filter(dispatch__dispatch_date__gte=start)
    if end: qs=qs.filter(dispatch__dispatch_date__lte=end)
    rows=qs.values('dispatch__dispatch_date').annotate(dispatch_quantity=Coalesce(Sum('quantity'),0)).order_by('dispatch__dispatch_date')
    return Response({'results':[{'date':x['dispatch__dispatch_date'],'dispatch_quantity':x['dispatch_quantity']} for x in rows]})

@api_view(['GET'])
@permission_classes([IsFGIMSUser])
def ims_crm_analytics(request):
    qs=IMSDispatch.objects.all()
    if not is_admin(request.user) and getattr(request.user, 'role', None) == 'CRM':
        qs=qs.filter(order__original_order__assigned_crm=request.user)
    rows=qs.values('order__crm_user_id','order__crm_user__name').annotate(dispatch_quantity=Coalesce(Sum('items__quantity'),0),dispatches=Count('id')).order_by('-dispatch_quantity')
    return Response({'results':[{'id':x['order__crm_user_id'],'crm_user_id':x['order__crm_user_id'],'crm_name':x['order__crm_user__name'],'dispatch_quantity':x['dispatch_quantity'],'dispatches':x['dispatches']} for x in rows]})
