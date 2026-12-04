
from django.contrib import admin

from .models import (
    IMSIntegration,
    IMSSyncRun,
    IMSRawRecord,
    DispatchRecord,
    DispatchRevision,
    DashboardDailySummary,
    BusinessAlert,
)


@admin.register(IMSIntegration)
class IMSIntegrationAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "worksheet_name",
        "is_active",
        "last_sync_status",
        "last_synced_at",
    )

    list_filter = ("is_active", "last_sync_status")
    search_fields = ("name", "spreadsheet_id")


@admin.register(IMSSyncRun)
class IMSSyncRunAdmin(admin.ModelAdmin):
    list_display = (
        "integration",
        "status",
        "rows_fetched",
        "rows_created",
        "rows_updated",
        "rows_failed",
        "started_at",
    )

    list_filter = ("status",)
    readonly_fields = (
        "started_at",
        "completed_at",
    )


@admin.register(DispatchRecord)
class DispatchRecordAdmin(admin.ModelAdmin):
    list_display = (
        "crm_order_id",
        "crm_order_item",
        "dispatch_date",
        "dispatch_quantity",
        "party_name",
        "ss_name",
    )

    list_filter = ("dispatch_date",)
    search_fields = (
        "crm_order_id",
        "party_name",
        "product_name",
        "ss_name",
    )


@admin.register(DispatchRevision)
class DispatchRevisionAdmin(admin.ModelAdmin):
    list_display = (
        "dispatch_record",
        "old_quantity",
        "new_quantity",
        "changed_at",
    )


@admin.register(DashboardDailySummary)
class DashboardDailySummaryAdmin(admin.ModelAdmin):
    list_display = (
        "summary_date",
        "ss_id",
        "party_id",
        "product_id",
        "dispatch_quantity",
    )


@admin.register(IMSRawRecord)
class IMSRawRecordAdmin(admin.ModelAdmin):
    list_display = (
        "source_entry_id",
        "is_processed",
        "imported_at",
    )

    list_filter = ("is_processed",)


@admin.register(BusinessAlert)
class BusinessAlertAdmin(admin.ModelAdmin):
    list_display = (
        "title",
        "severity",
        "is_read",
        "created_at",
    )

    list_filter = ("severity", "is_read")
