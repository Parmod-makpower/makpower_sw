from django.contrib import admin
from .models import (
    Document, DocumentPage, DocumentVersion, DocumentAuditLog,
    DocumentTeamMembership,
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

