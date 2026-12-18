
from django.conf import settings
from django.db import transaction
from django.db.models import Q, Count, Max, Prefetch
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework import generics, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.pagination import PageNumberPagination

from .models import (
    Document, DocumentPage, DocumentVersion, DocumentAuditLog,
    DocumentTeamMembership,
)
from .permissions import (
    is_admin, is_account_head, is_account_member, active_membership,
    can_view_document, IsDocumentAccountHeadOrAdmin,
)
from .serializers import (
    DocumentSerializer, DocumentListSerializer, DocumentVersionSerializer, DocumentAuditLogSerializer,
    DocumentTeamMembershipSerializer,
)
from .services.r2_storage import create_upload_urls, object_metadata, create_view_url, delete_objects


REQUIRED_VARIANTS = ("webp",)


class DocumentPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100


def _upload_response(document, page):
    """Issue a short-lived direct-to-R2 URL; no database upload-session row."""
    urls = create_upload_urls(document.id, page.page_number, REQUIRED_VARIANTS)
    return {"page_id": page.id, "uploads": urls, "expires_in": 600}


def _uploaded_webp(request, page):
    supplied = request.data.get("keys") or {}
    if not isinstance(supplied, dict) or set(supplied) != {"webp"}:
        return None, None, Response({"detail": "keys must contain only the WebP object key."}, status=400)
    key = supplied.get("webp")
    prefix = f"documents/{page.document_id}/{page.page_number}/"
    if not isinstance(key, str) or not key.startswith(prefix) or not key.endswith("/page.webp"):
        return None, None, Response({"detail": "Invalid WebP object key."}, status=400)
    try:
        metadata = object_metadata(key)
    except Exception:
        return None, None, Response({"detail": "Could not verify uploaded image. Please retry."}, status=503)
    if not metadata:
        return None, None, Response({"detail": "Uploaded image was not found in storage."}, status=400)
    if metadata["content_type"].split(";")[0].strip().lower() != "image/webp":
        return None, None, Response({"detail": "Only optimized WebP images are accepted."}, status=400)
    max_size = getattr(settings, "DOCUMENT_MAX_WEBP_BYTES", 12 * 1024 * 1024)
    if metadata["content_length"] <= 0 or metadata["content_length"] > max_size:
        return None, None, Response({"detail": "Image size is invalid or exceeds the upload limit."}, status=400)
    return key, metadata, None


class DocumentListCreateView(generics.ListCreateAPIView):
    serializer_class = DocumentSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = DocumentPagination

    def get_serializer_class(self):
        if self.request.method == "GET":
            return DocumentListSerializer
        return DocumentSerializer

    def get_queryset(self):
        user = self.request.user
        qs = Document.objects.select_related("uploaded_by").prefetch_related("pages").annotate(
            uploaded_page_count=Count("pages", filter=Q(pages__is_uploaded=True))
        )
        if not (is_admin(user) or is_account_member(user)):
            assigned = list(active_membership(user).exclude(team="ACCOUNT").values_list("team", flat=True))
            qs = qs.filter(team__in=assigned)

        params = self.request.query_params
        for key, field in [("document_type", "document_type"), ("team", "team"), ("status", "status")]:
            value = params.get(key)
            if value:
                qs = qs.filter(**{field: value.upper()})
        if params.get("from_date"):
            parsed_from = parse_date(params["from_date"])
            if not parsed_from:
                raise ValidationError({"from_date": "Use YYYY-MM-DD format."})
            qs = qs.filter(document_date__gte=parsed_from)
        if params.get("to_date"):
            parsed_to = parse_date(params["to_date"])
            if not parsed_to:
                raise ValidationError({"to_date": "Use YYYY-MM-DD format."})
            qs = qs.filter(document_date__lte=parsed_to)
        if params.get("from_date") and params.get("to_date") and parsed_from > parsed_to:
            raise ValidationError({"date_range": "From date must be before or equal to To date."})
        if params.get("search"):
            search = params["search"].strip()[:80]
            search_q = Q(uploaded_by__name__icontains=search) | Q(uploaded_by__mobile__icontains=search)
            if search.isdigit():
                search_q |= Q(id=int(search))
            qs = qs.filter(search_q)
        return qs.order_by("-created_at", "-id")

    def perform_create(self, serializer):
        serializer.save()


class DocumentDetailView(generics.RetrieveAPIView):
    serializer_class = DocumentSerializer
    permission_classes = [IsAuthenticated]

    def get_serializer_context(self):
        context = super().get_serializer_context()
        user = self.request.user
        context["doc_upload_memberships"] = {
            team: can_upload for team, can_upload in active_membership(user).values_list("team", "can_upload")
        }
        return context

    def get_queryset(self):
        user = self.request.user
        qs = Document.objects.select_related("uploaded_by").prefetch_related(
            Prefetch("pages", queryset=DocumentPage.objects.select_related("document"))
        )
        if not (is_admin(user) or is_account_member(user)):
            assigned = list(active_membership(user).exclude(team="ACCOUNT").values_list("team", flat=True))
            qs = qs.filter(team__in=assigned)
        return qs


class PageUploadURLView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, document_id):
        document = get_object_or_404(Document, pk=document_id)
        if not can_view_document(request.user, document):
            return Response({"detail": "You do not have access to this document."}, status=403)
        if document.status != "UPLOADING":
            return Response({"detail": "Only documents being uploaded accept initial page uploads."}, status=400)
        if not (is_admin(request.user) or is_account_member(request.user)) and not active_membership(request.user, document.team).filter(can_upload=True).exists():
            return Response({"detail": "You do not have upload permission for this team."}, status=403)
        try:
            page_number = int(request.data.get("page_number"))
            if page_number < 1 or page_number > document.page_count:
                raise ValueError
        except (TypeError, ValueError):
            return Response({"detail": "Invalid page_number."}, status=400)

        page, _ = DocumentPage.objects.get_or_create(document=document, page_number=page_number)
        if page.is_uploaded:
            return Response({"detail": "This page has already been uploaded."}, status=409)
        try:
            payload = _upload_response(document, page)
        except Exception:
            return Response({"detail": "Storage is unavailable or not configured."}, status=503)
        return Response(payload, status=200)


class ConfirmPageUploadView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, document_id, page_id):
        document = get_object_or_404(Document, pk=document_id)
        page = get_object_or_404(DocumentPage, pk=page_id, document=document)
        if not can_view_document(request.user, document):
            return Response({"detail": "You do not have access."}, status=403)
        if document.status != "UPLOADING" or page.is_uploaded:
            return Response({"detail": "This page is already uploaded or unavailable."}, status=409)
        if not (is_admin(request.user) or is_account_member(request.user)) and not active_membership(request.user, document.team).filter(can_upload=True).exists():
            return Response({"detail": "You do not have upload permission."}, status=403)
        key, metadata, error = _uploaded_webp(request, page)
        if error:
            return error
        with transaction.atomic():
            locked_page = DocumentPage.objects.select_for_update().get(pk=page.pk)
            if locked_page.is_uploaded:
                return Response({"detail": "This page was already confirmed."}, status=409)
            locked_page.original_key = ""
            locked_page.webp_key = key
            locked_page.thumbnail_key = ""
            locked_page.original_size = metadata["content_length"]
            locked_page.optimized_size = metadata["content_length"]
            locked_page.is_uploaded = True
            locked_page.save()
            DocumentAuditLog.objects.create(document=document, page=locked_page, user=request.user, action="PAGE_UPLOADED", details={"page_number": locked_page.page_number})
        uploaded_count = DocumentPage.objects.filter(document_id=document.id, is_uploaded=True).count()
        if uploaded_count == document.page_count:
            Document.objects.filter(pk=document.pk, status="UPLOADING").update(status="ACTIVE", updated_at=timezone.now())
        document.refresh_from_db(fields=["status"])
        return Response({"message": "Page upload confirmed.", "document_status": document.status})


class ReplacePageUploadURLView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, page_id):
        page = get_object_or_404(DocumentPage.objects.select_related("document"), pk=page_id)
        document = page.document
        if not can_view_document(request.user, document):
            return Response({"detail": "You do not have access."}, status=403)
        if not page.is_uploaded or document.status != "ACTIVE":
            return Response({"detail": "Only uploaded pages in active documents can be replaced."}, status=400)
        if not _can_replace(request.user, document):
            return Response({"detail": "Replacement window has expired or permission is unavailable."}, status=403)
        try:
            payload = _upload_response(document, page)
        except Exception:
            return Response({"detail": "Storage is unavailable or not configured."}, status=503)
        return Response(payload, status=200)


class ReplacePageConfirmView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, page_id):
        page = get_object_or_404(DocumentPage.objects.select_related("document"), pk=page_id)
        document = page.document
        if not can_view_document(request.user, document) or not _can_replace(request.user, document):
            return Response({"detail": "Replacement is not permitted."}, status=403)
        if not page.is_uploaded or document.status != "ACTIVE":
            return Response({"detail": "Only uploaded pages in active documents can be replaced."}, status=400)
        reason = str(request.data.get("reason") or "").strip()[:500]
        if not reason:
            return Response({"detail": "Replacement reason is required."}, status=400)
        key, metadata, error = _uploaded_webp(request, page)
        if error:
            return error
        with transaction.atomic():
            locked_page = DocumentPage.objects.select_for_update().get(pk=page.pk)
            latest_version = locked_page.versions.aggregate(value=Max("version_number"))["value"] or 0
            DocumentVersion.objects.create(page=locked_page, version_number=latest_version + 1,
                original_key=locked_page.original_key, webp_key=locked_page.webp_key,
                thumbnail_key=locked_page.thumbnail_key, replaced_by=request.user, replacement_reason=reason)
            locked_page.original_key = ""
            locked_page.webp_key = key
            locked_page.thumbnail_key = ""
            locked_page.original_size = metadata["content_length"]
            locked_page.optimized_size = metadata["content_length"]
            locked_page.save(update_fields=["original_key", "webp_key", "thumbnail_key", "original_size", "optimized_size"])
            DocumentAuditLog.objects.create(document=document, page=locked_page, user=request.user, action="REPLACED", details={"reason": reason, "version": latest_version + 1})
        return Response({"message": "Page replaced. Previous version preserved."})


def _can_replace(user, document):
    # Every active Account member, Account Head and Admin can replace pages.
    return bool(is_admin(user) or is_account_member(user))


class DocumentPageViewURLView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, page_id):
        page = get_object_or_404(DocumentPage.objects.select_related("document"), pk=page_id, is_uploaded=True)
        if not can_view_document(request.user, page.document):
            return Response({"detail": "You do not have access."}, status=403)
        try:
            return Response({
                "original_url": create_view_url(page.original_key or page.webp_key, expires=900),
                "webp_url": create_view_url(page.webp_key or page.original_key, expires=900),
                "thumbnail_url": create_view_url(page.thumbnail_key or page.webp_key or page.original_key, expires=900),
                "expires_in": 900,
            })
        except Exception:
            return Response({"detail": "Storage is unavailable."}, status=503)


class DocumentHistoryView(generics.ListAPIView):
    serializer_class = DocumentVersionSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        page = get_object_or_404(DocumentPage.objects.select_related("document"), pk=self.kwargs["page_id"])
        if not can_view_document(self.request.user, page.document):
            raise PermissionDenied("You do not have access to this document.")
        return page.versions.select_related("replaced_by")


class DocumentAuditView(generics.ListAPIView):
    serializer_class = DocumentAuditLogSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        document = get_object_or_404(Document, pk=self.kwargs["document_id"])
        if not can_view_document(self.request.user, document):
            raise PermissionDenied("You do not have access to this document.")
        return document.audit_logs.select_related("user", "page")


class DocumentTeamMembershipView(generics.ListCreateAPIView):
    serializer_class = DocumentTeamMembershipSerializer
    permission_classes = [IsAuthenticated, IsDocumentAccountHeadOrAdmin]
    queryset = DocumentTeamMembership.objects.select_related("user").all()

    def perform_create(self, serializer):
        serializer.save()


class DocumentTeamMembershipDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = DocumentTeamMembershipSerializer
    permission_classes = [IsAuthenticated, IsDocumentAccountHeadOrAdmin]
    queryset = DocumentTeamMembership.objects.select_related("user").all()


class DocumentPageDeleteView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, document_id):
        document = get_object_or_404(Document.objects.prefetch_related("pages"), pk=document_id)
        if not is_admin(request.user):
            return Response({"detail": "Only Admin can delete document images."}, status=403)
        page_ids = request.data.get("page_ids")
        if not isinstance(page_ids, list) or not page_ids or len(page_ids) != len(set(page_ids)):
            return Response({"detail": "page_ids must be a non-empty list of unique page IDs."}, status=400)
        pages = list(document.pages.filter(id__in=page_ids, is_uploaded=True))
        if len(pages) != len(set(page_ids)):
            return Response({"detail": "One or more selected pages are invalid."}, status=400)
        keys = []
        for page in pages:
            keys.extend([page.original_key, page.webp_key, page.thumbnail_key])
            for version in page.versions.all():
                keys.extend([version.original_key, version.webp_key, version.thumbnail_key])
        try:
            delete_objects([key for key in keys if key])
        except Exception:
            return Response({"detail": "Storage delete failed. No database records were removed."}, status=503)
        with transaction.atomic():
            for page in pages:
                DocumentAuditLog.objects.create(
                    document=document, page=page, user=request.user,
                    action="PAGE_DELETED", details={"page_number": page.page_number}
                )
                page.versions.all().delete()
                page.delete()
            remaining_pages = list(document.pages.order_by("page_number"))
            # Move to temporary numbers first to avoid unique(document, page_number) collisions.
            for index, page in enumerate(remaining_pages, start=1):
                DocumentPage.objects.filter(pk=page.pk).update(page_number=1000 + index)
            for index, page in enumerate(remaining_pages, start=1):
                DocumentPage.objects.filter(pk=page.pk).update(page_number=index)
            document.page_count = len(remaining_pages)
            if not remaining_pages:
                document.status = "ARCHIVED"
            document.save(update_fields=["page_count", "status", "updated_at"])
        return Response({"message": f"Deleted {len(pages)} image(s).", "deleted_count": len(pages)})


class DocumentPageReorderView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, document_id):
        document = get_object_or_404(Document, pk=document_id)
        if not can_view_document(request.user, document):
            return Response({"detail": "You do not have access."}, status=403)
        page_ids = request.data.get("page_ids")
        if not isinstance(page_ids, list) or len(page_ids) != document.page_count:
            return Response({"detail": "page_ids must contain every page ID in this document."}, status=400)
        pages = list(document.pages.all())
        if set(page_ids) != {page.id for page in pages}:
            return Response({"detail": "Invalid page ID list."}, status=400)
        with transaction.atomic():
            page_map = {page.id: page for page in pages}
            for index, page_id in enumerate(page_ids, start=1):
                page = page_map[page_id]
                page.page_number = 1000 + index
                page.save(update_fields=["page_number"])
            for index, page_id in enumerate(page_ids, start=1):
                page = page_map[page_id]
                page.page_number = index
                page.save(update_fields=["page_number"])
        return Response({"message": "Page order updated."})


class DocumentDashboardView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        qs = Document.objects.all()
        if not (is_admin(user) or is_account_member(user)):
            assigned = list(active_membership(user).exclude(team="ACCOUNT").values_list("team", flat=True))
            qs = qs.filter(team__in=assigned)
        today = timezone.localdate()
        by_type = list(qs.values("team").annotate(count=Count("id")).order_by("team"))
        return Response({
            "total_documents": qs.count(),
            "today_uploads": qs.filter(created_at__date=today).count(),
            "archived_documents": qs.filter(status="ARCHIVED").count(),
            "by_type": by_type,
            "is_admin": is_admin(user),
            "is_account_member": is_account_member(user),
            "is_account_head": active_membership(user, "ACCOUNT").filter(is_account_head=True).exists(),
            "can_manage_settings": is_admin(user) or active_membership(user, "ACCOUNT").filter(is_account_head=True).exists(),
            "assigned_teams": (
                [choice[0] for choice in DocumentTeamMembership.TEAM_CHOICES if choice[0] != "ACCOUNT"]
                if is_admin(user) or is_account_member(user)
                else list(active_membership(user).exclude(team="ACCOUNT").values_list("team", flat=True))
            ),
            "upload_teams": (
                [choice[0] for choice in DocumentTeamMembership.TEAM_CHOICES if choice[0] != "ACCOUNT"]
                if is_admin(user) or is_account_member(user)
                else list(active_membership(user).exclude(team="ACCOUNT").filter(can_upload=True).values_list("team", flat=True))
            ),
            "can_upload_documents": is_admin(user) or is_account_member(user) or active_membership(user).exclude(team="ACCOUNT").filter(can_upload=True).exists(),
        })


class DocumentRestoreView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, document_id):
        document = get_object_or_404(Document, pk=document_id)
        if not (is_admin(request.user) or is_account_member(request.user)):
            return Response({"detail": "Only Account Team or Admin can restore."}, status=403)
        if document.status != "ARCHIVED":
            return Response({"detail": "Only archived documents can be restored."}, status=400)
        if document.page_count < 1 or not document.pages.filter(is_uploaded=True).count() == document.page_count:
            return Response({"detail": "Document does not have all pages uploaded."}, status=400)
        document.status = "ACTIVE"
        document.save(update_fields=["status", "updated_at"])
        DocumentAuditLog.objects.create(document=document, user=request.user, action="RESTORED")
        return Response({"message": "Document restored."})


class DocumentArchiveView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, document_id):
        document = get_object_or_404(Document, pk=document_id)
        if not (is_admin(request.user) or is_account_member(request.user)):
            return Response({"detail": "Only Account Team or Admin can archive."}, status=403)
        if document.status == "ARCHIVED":
            return Response({"detail": "Document is already archived."}, status=400)
        document.status = "ARCHIVED"
        document.save(update_fields=["status", "updated_at"])
        DocumentAuditLog.objects.create(document=document, user=request.user, action="ARCHIVED")
        return Response({"message": "Document archived."})


class DocumentBulkDeleteView(APIView):
    """Permanently delete selected albums, their pages and replacement versions."""
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if not is_admin(request.user):
            return Response({"detail": "Only Admin can permanently delete albums."}, status=403)
        document_ids = request.data.get("document_ids")
        if not isinstance(document_ids, list) or not document_ids or len(document_ids) != len(set(document_ids)):
            return Response({"detail": "document_ids must be a non-empty list of unique IDs."}, status=400)
        documents = list(Document.objects.filter(id__in=document_ids).prefetch_related("pages__versions"))
        if len(documents) != len(document_ids):
            return Response({"detail": "One or more selected albums were not found."}, status=404)
        keys = []
        for document in documents:
            for page in document.pages.all():
                keys.extend([page.original_key, page.webp_key, page.thumbnail_key])
                for version in page.versions.all():
                    keys.extend([version.original_key, version.webp_key, version.thumbnail_key])
        try:
            delete_objects(keys)
        except Exception:
            return Response({"detail": "Storage deletion failed. No album records were removed."}, status=503)
        with transaction.atomic():
            for document in documents:
                pages = list(document.pages.all())
                for page in pages:
                    page.versions.all().delete()
                document.audit_logs.all().delete()
                for page in pages:
                    page.delete()
                document.delete()
        return Response({"message": f"Deleted {len(documents)} album(s) and all their images.", "deleted_count": len(documents)})
