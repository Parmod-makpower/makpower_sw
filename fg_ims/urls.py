from django.urls import path
from .views import (
    PendingOrdersView, PendingTimelineView, DispatchCreateView, DispatchListView,
    TransactionListCreateView, TransactionDetailView, TransactionBulkDeleteView, TransactionBulkDeleteJobStatusView,
    ReceivedFromView, SamplingProductListCreateView, SamplingRecalculateView,
    SamplingReportView, LegacyDispatchImportView, DashboardView, TransactionExportView, TransactionImportTemplateView,
    BalanceRefreshView, BalanceRefreshRetryView,
)
from .legacy_import_jobs import LegacyDispatchImportQueueView, LegacyDispatchImportJobStatusView

urlpatterns = [
    path("orders/pending-dispatch/", PendingOrdersView.as_view(), name="fgims-pending-orders"),
    path("orders/timeline/", PendingTimelineView.as_view(), name="fgims-pending-timeline"),
    path("dispatches/", DispatchListView.as_view(), name="fgims-dispatch-list"),
    path("dispatches/create/", DispatchCreateView.as_view(), name="fgims-dispatch-create"),
    path("dispatches/legacy-import/", LegacyDispatchImportQueueView.as_view(), name="fgims-legacy-import"),
    path("dispatches/legacy-import/<int:job_id>/", LegacyDispatchImportJobStatusView.as_view(), name="fgims-legacy-import-status"),
    path("transactions/<int:pk>/", TransactionDetailView.as_view(), name="fgims-transaction-detail"),
    path("transactions/bulk-delete/", TransactionBulkDeleteView.as_view(), name="fgims-transaction-bulk-delete"),
    path("transactions/bulk-delete/<int:job_id>/", TransactionBulkDeleteJobStatusView.as_view(), name="fgims-transaction-bulk-delete-status"),
    path("inout/", TransactionListCreateView.as_view(), name="fgims-inout"),
    path("received-from/", ReceivedFromView.as_view(), name="fgims-received-from"),
    path("sampling/products/", SamplingProductListCreateView.as_view(), name="fgims-sampling-products"),
    path("sampling/recalculate/", SamplingRecalculateView.as_view(), name="fgims-sampling-recalculate"),
    path("sampling/report/", SamplingReportView.as_view(), name="fgims-sampling-report"),
    path("reports/dashboard/", DashboardView.as_view(), name="fgims-dashboard"),
    path("settings/refresh-balances/", BalanceRefreshView.as_view(), name="fgims-refresh-balances"),
    path("settings/refresh-balances/<int:job_id>/retry/", BalanceRefreshRetryView.as_view(), name="fgims-refresh-balances-retry"),
    path("transactions/import-template/", TransactionImportTemplateView.as_view(), name="fgims-transaction-import-template"),
    path("transactions/export/", TransactionExportView.as_view(), name="fgims-transaction-export"),
]
