from django.contrib import admin
from .models import (
    Document, DocumentPage, DocumentVersion, DocumentAuditLog,
    DocumentTeamMembership, DocumentReplacementPolicy, DocumentUploadSession,
)


class DocumentPageInline(admin.TabularInline):
    model = DocumentPage
    extra = 0
    readonly_fields = ("original_key", "webp_key", "thumbnail_key", "is_uploaded")


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = ("id", "document_type", "team", "uploaded_by", "status", "page_count", "created_at")
    list_filter = ("document_type", "team", "status", "created_at")
    search_fields = ("id", "uploaded_by__name", "uploaded_by__user_id")
    inlines = [DocumentPageInline]


admin.site.register(DocumentVersion)
admin.site.register(DocumentAuditLog)
admin.site.register(DocumentTeamMembership)
admin.site.register(DocumentReplacementPolicy)


@admin.register(DocumentUploadSession)
class DocumentUploadSessionAdmin(admin.ModelAdmin):
    list_display = ("id", "page", "created_by", "purpose", "status", "expires_at", "created_at")
    list_filter = ("purpose", "status", "created_at")
    search_fields = ("id", "page__document__id", "created_by__user_id", "created_by__mobile")
    readonly_fields = ("object_keys", "created_at", "completed_at")
