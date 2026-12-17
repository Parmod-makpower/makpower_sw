from django.urls import path
from .views import (
    DocumentListCreateView, DocumentDetailView, PageUploadURLView,
    ConfirmPageUploadView, ReplacePageUploadURLView, ReplacePageConfirmView,
    DocumentPageViewURLView, DocumentHistoryView, DocumentAuditView,
    DocumentTeamMembershipView, DocumentTeamMembershipDetailView, DocumentArchiveView,
    DocumentDashboardView, DocumentPageReorderView, DocumentRestoreView, DocumentPageDeleteView, DocumentBulkDeleteView,
)

urlpatterns = [
    path("", DocumentListCreateView.as_view(), name="document-list-create"),
    path("dashboard/", DocumentDashboardView.as_view(), name="document-dashboard"),
    path("bulk-delete/", DocumentBulkDeleteView.as_view(), name="document-bulk-delete"),
    path("<int:pk>/", DocumentDetailView.as_view(), name="document-detail"),
    path("<int:document_id>/pages/upload-url/", PageUploadURLView.as_view(), name="document-page-upload-url"),
    path("<int:document_id>/pages/<int:page_id>/confirm/", ConfirmPageUploadView.as_view(), name="document-page-confirm"),
    path("pages/<int:page_id>/replace/upload-url/", ReplacePageUploadURLView.as_view(), name="document-page-replace-url"),
    path("pages/<int:page_id>/replace/confirm/", ReplacePageConfirmView.as_view(), name="document-page-replace-confirm"),
    path("pages/<int:page_id>/view-urls/", DocumentPageViewURLView.as_view(), name="document-page-view-urls"),
    path("pages/<int:page_id>/history/", DocumentHistoryView.as_view(), name="document-page-history"),
    path("<int:document_id>/audit/", DocumentAuditView.as_view(), name="document-audit"),
    path("settings/team-memberships/", DocumentTeamMembershipView.as_view(), name="document-team-memberships"),
    path("settings/team-memberships/<int:pk>/", DocumentTeamMembershipDetailView.as_view(), name="document-team-membership-detail"),
    path("<int:document_id>/pages/reorder/", DocumentPageReorderView.as_view(), name="document-page-reorder"),
    path("<int:document_id>/pages/delete/", DocumentPageDeleteView.as_view(), name="document-page-delete"),
    path("<int:document_id>/archive/", DocumentArchiveView.as_view(), name="document-archive"),
    path("<int:document_id>/restore/", DocumentRestoreView.as_view(), name="document-restore"),
]
