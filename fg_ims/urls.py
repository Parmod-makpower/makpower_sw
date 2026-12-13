from django.urls import path
from .views import (
    LocationListCreateView, StockBalanceListView, StockLedgerListCreateView,
    StockTransferView, PendingOrdersView, DispatchCreateView, DispatchListView,
    SamplingProductListCreateView, sampling_report, StockBulkImportView,
    ims_sales_overview, ims_product_analytics, ims_party_analytics,
    StockSheetExportView, StockImportTemplateView, ims_dispatch_trend, ims_crm_analytics, ims_stock_health, ims_owner_dashboard,
)

urlpatterns = [
    path('locations/', LocationListCreateView.as_view(), name='fgims-locations'),
    path('stock/balances/', StockBalanceListView.as_view(), name='fgims-stock-balances'),
    path('stock/ledger/', StockLedgerListCreateView.as_view(), name='fgims-stock-ledger'),
    path('stock/transfer/', StockTransferView.as_view(), name='fgims-stock-transfer'),
    path('stock/import/', StockBulkImportView.as_view(), name='fgims-stock-import'),
    path('stock/export-sheet/', StockSheetExportView.as_view(), name='fgims-stock-export-sheet'),
    path('stock/import-template/', StockImportTemplateView.as_view(), name='fgims-stock-import-template'),
    path('orders/pending-dispatch/', PendingOrdersView.as_view(), name='fgims-pending-orders'),
    path('dispatches/', DispatchListView.as_view(), name='fgims-dispatch-list'),
    path('dispatches/create/', DispatchCreateView.as_view(), name='fgims-dispatch-create'),
    path('sampling/products/', SamplingProductListCreateView.as_view(), name='fgims-sampling-products'),
    path('sampling/report/', sampling_report, name='fgims-sampling-report'),
    path('reports/overview/', ims_sales_overview, name='fgims-report-overview'),
    path('reports/products/', ims_product_analytics, name='fgims-report-products'),
    path('reports/parties/', ims_party_analytics, name='fgims-report-parties'),
    path('reports/dashboard/', ims_owner_dashboard, name='fgims-owner-dashboard'),
    path('reports/trend/', ims_dispatch_trend, name='fgims-report-trend'),
    path('reports/crms/', ims_crm_analytics, name='fgims-report-crms'),
    path('stock/health/', ims_stock_health, name='fgims-stock-health'),
]
