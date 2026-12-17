from datetime import timedelta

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
    DocumentTeamMembership, DocumentUploadSession,
)
from .permissions import (
    is_admin, is_account_head, is_account_member, active_membership,
    can_view_document, IsDocumentAccountHeadOrAdmin, primary_assigned_team,
)
from .serializers import (
    DocumentSerializer, DocumentListSerializer, DocumentVersionSerializer, DocumentAuditLogSerializer,
    DocumentTeamMembershipSerializer,
)
from .services.r2_storage import create_upload_urls, object_metadata, create_view_url, delete_objects


REQUIRED_VARIANTS = ("webp",)
UPLOAD_SESSION_MINUTES = 10


class DocumentPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100


def _upload_response(document, page, request_user, purpose):
    """Create and persist the exact keys authorized for this upload session."""
    urls = create_upload_urls(document.id, page.page_number, REQUIRED_VARIANTS)
    keys = {name: value["key"] for name, value in urls.items()}
    session = DocumentUploadSession.objects.create(
        page=page,
        created_by=request_user,
        purpose=purpose,
        object_keys=keys,
        expires_at=timezone.now() + timedelta(minutes=UPLOAD_SESSION_MINUTES),
    )
    return {
        "page_id": page.id,
        "upload_session_id": session.id,
        "expires_at": session.expires_at,
        "uploads": urls,
    }


def _validate_upload_session(request, page, purpose):
    session_id = request.data.get("upload_session_id")
    if not session_id:
        return None, Response(
            {"detail": "upload_session_id is required."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    session = DocumentUploadSession.objects.filter(
        pk=session_id,
        page=page,
        created_by=request.user,
        purpose=purpose,
    ).first()
    if not session:
        return None, Response(
            {"detail": "Upload session was not found for this user/page."},
            status=status.HTTP_404_NOT_FOUND,
        )
    if session.status == "COMPLETED":
        return None, Response(
            {"detail": "This upload session has already been completed."},
            status=status.HTTP_409_CONFLICT,
        )
    if session.status != "PENDING" or session.expires_at <= timezone.now():
        if session.status == "PENDING":
            session.status = "EXPIRED"
            session.save(update_fields=["status"])
        return None, Response(
            {"detail": "Upload session has expired. Request new upload URLs."},
            status=status.HTTP_410_GONE,
        )

    supplied = request.data.get("keys") or {}
    if not isinstance(supplied, dict) or set(supplied.keys()) != set(REQUIRED_VARIANTS):
        return None, Response(
            {"detail": "keys must contain exactly the single webp object."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if supplied != session.object_keys:
        return None, Response(
            {"detail": "Object keys do not match this upload session."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    expected_types = {"webp": "image/webp"}
    max_sizes = {"webp": getattr(settings, "DOCUMENT_MAX_WEBP_BYTES", 12 * 1024 * 1024)}
    metadata = {}
    try:
        for variant in REQUIRED_VARIANTS:
            item = object_metadata(session.object_keys[variant])
            if not item:
                return None, Response(
                    {"detail": f"Uploaded {variant} object was not found in R2."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if item["content_type"].split(";")[0].strip().lower() != expected_types[variant]:
                return None, Response(
                    {"detail": f"Invalid content type for {variant}."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if item["content_length"] <= 0 or item["content_length"] > max_sizes[variant]:
                return None, Response(
                    {"detail": f"Invalid file size for {variant}."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            metadata[variant] = item
    except Exception:
        return None, Response(
            {"detail": "Could not verify uploaded objects in storage. Please retry shortly."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    return (session, metadata), None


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
            assigned = primary_assigned_team(user)
            qs = qs.filter(team=assigned)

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
            assigned = primary_assigned_team(user)
            qs = qs.filter(team=assigned)
        return qs


class PageUploadURLView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, document_id):
        document = get_object_or_404(Document, pk=document_id)
        if not can_view_document(request.user, document):
            return Response({"detail": "You do not have access to this document."}, status=403)
        if document.status != "DRAFT":
            return Response({"detail": "Only draft documents accept initial page uploads."}, status=400)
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
            payload = _upload_response(document, page, request.user, "INITIAL")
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
        if document.status != "DRAFT" or page.is_uploaded:
            return Response({"detail": "This draft page is already uploaded or unavailable."}, status=409)

        validated, error = _validate_upload_session(request, page, "INITIAL")
        if error:
            return error
        session, metadata = validated

        with transaction.atomic():
            locked_session = DocumentUploadSession.objects.select_for_update().get(pk=session.pk)
            locked_page = DocumentPage.objects.select_for_update().get(pk=page.pk)
            locked_document = Document.objects.select_for_update().get(pk=document.pk)
            if locked_session.status != "PENDING" or locked_page.is_uploaded or locked_document.status != "DRAFT":
                return Response({"detail": "Upload has already been confirmed or document state changed."}, status=409)

            keys = locked_session.object_keys
            locked_page.original_key = ""
            locked_page.webp_key = keys["webp"]
            locked_page.thumbnail_key = ""
            locked_page.original_size = metadata["webp"]["content_length"]
            locked_page.optimized_size = metadata["webp"]["content_length"]
            locked_page.is_uploaded = True
            locked_page.save()
            locked_session.status = "COMPLETED"
            locked_session.completed_at = timezone.now()
            locked_session.save(update_fields=["status", "completed_at"])
            DocumentAuditLog.objects.create(
                document=locked_document, page=locked_page, user=request.user,
                action="PAGE_UPLOADED", details={"page_number": locked_page.page_number},
            )
        # Check completion after this transaction commits. With parallel page
        # uploads, doing the count inside each transaction can miss other
        # pages that are still uncommitted at that moment.
        uploaded_count = DocumentPage.objects.filter(
            document_id=document.id, is_uploaded=True
        ).count()
        if uploaded_count == document.page_count:
            Document.objects.filter(pk=document.pk, status="DRAFT").update(
                status="ACTIVE", updated_at=timezone.now()
            )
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
            payload = _upload_response(document, page, request.user, "REPLACEMENT")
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

        validated, error = _validate_upload_session(request, page, "REPLACEMENT")
        if error:
            return error
        session, metadata = validated

        with transaction.atomic():
            locked_session = DocumentUploadSession.objects.select_for_update().get(pk=session.pk)
            locked_page = DocumentPage.objects.select_for_update().get(pk=page.pk)
            locked_document = Document.objects.select_for_update().get(pk=document.pk)
            if locked_session.status != "PENDING" or not locked_page.is_uploaded or locked_document.status != "ACTIVE":
                return Response({"detail": "Replacement session is no longer valid."}, status=409)
            latest_version = locked_page.versions.aggregate(value=Max("version_number"))["value"] or 0
            keys = locked_session.object_keys
            DocumentVersion.objects.create(
                page=locked_page,
                version_number=latest_version + 1,
                original_key=locked_page.original_key,
                webp_key=locked_page.webp_key,
                thumbnail_key=locked_page.thumbnail_key,
                replaced_by=request.user,
                replacement_reason=reason,
            )
            locked_page.original_key = ""
            locked_page.webp_key = keys["webp"]
            locked_page.thumbnail_key = ""
            locked_page.original_size = metadata["webp"]["content_length"]
            locked_page.optimized_size = metadata["webp"]["content_length"]
            locked_page.save(update_fields=[
                "original_key", "webp_key", "thumbnail_key",
                "original_size", "optimized_size",
            ])
            locked_session.status = "COMPLETED"
            locked_session.completed_at = timezone.now()
            locked_session.save(update_fields=["status", "completed_at"])
            DocumentAuditLog.objects.create(
                document=locked_document, page=locked_page, user=request.user,
                action="REPLACED",
                details={"reason": reason, "version": latest_version + 1},
            )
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
            assigned = primary_assigned_team(user)
            qs = qs.filter(team=assigned)
        today = timezone.localdate()
        by_type = list(qs.values("team").annotate(count=Count("id")).order_by("team"))
        return Response({
            "total_documents": qs.count(),
            "today_uploads": qs.filter(created_at__date=today).count(),
            "draft_documents": qs.filter(status="DRAFT").count(),
            "archived_documents": qs.filter(status="ARCHIVED").count(),
            "by_type": by_type,
            "is_admin": is_admin(user),
            "is_account_member": is_account_member(user),
            "is_account_head": active_membership(user, "ACCOUNT").filter(is_account_head=True).exists(),
            "can_manage_settings": is_admin(user) or active_membership(user, "ACCOUNT").filter(is_account_head=True).exists(),
            "assigned_teams": (
                [choice[0] for choice in DocumentTeamMembership.TEAM_CHOICES if choice[0] != "ACCOUNT"]
                if is_admin(user) or is_account_member(user)
                else ([primary_assigned_team(user)] if primary_assigned_team(user) else [])
            ),
            "upload_teams": (
                [choice[0] for choice in DocumentTeamMembership.TEAM_CHOICES if choice[0] != "ACCOUNT"]
                if is_admin(user) or is_account_member(user)
                else ([primary_assigned_team(user)] if primary_assigned_team(user) and active_membership(user, primary_assigned_team(user)).filter(can_upload=True).exists() else [])
            ),
            "can_upload_documents": is_admin(user) or is_account_member(user) or bool(primary_assigned_team(user) and active_membership(user, primary_assigned_team(user)).filter(can_upload=True).exists()),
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
