from django.contrib import admin

from .models import (
    IMSDispatch,
    IMSDispatchItem,
    IMSImportBatch,
    IMSLocation,
    IMSSamplingProduct,
    IMSStockAudit,
    IMSStockBalance,
    IMSStockLedger,
)


@admin.register(IMSLocation)
class IMSLocationAdmin(admin.ModelAdmin):
    list_display = ("name", "is_active", "created_at")
    search_fields = ("name",)
    list_filter = ("is_active",)


@admin.register(IMSStockLedger)
class IMSStockLedgerAdmin(admin.ModelAdmin):
    list_display = (
        "id", "transaction_date", "product", "location", "direction",
        "quantity", "source", "party_name", "created_by",
    )
    list_filter = ("direction", "source", "location", "transaction_date")
    search_fields = ("product__product_name", "party_name", "reference", "external_id")
    readonly_fields = tuple(field.name for field in IMSStockLedger._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(IMSStockBalance)
class IMSStockBalanceAdmin(admin.ModelAdmin):
    list_display = ("product", "location", "quantity", "updated_at")
    list_filter = ("location",)
    search_fields = ("product__product_name",)
    readonly_fields = tuple(field.name for field in IMSStockBalance._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(IMSDispatch)
class IMSDispatchAdmin(admin.ModelAdmin):
    list_display = ("id", "dispatch_date", "order", "location", "party_name", "created_by")
    list_filter = ("dispatch_date", "location")
    search_fields = ("party_name",)
    readonly_fields = tuple(field.name for field in IMSDispatch._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(IMSDispatchItem)
class IMSDispatchItemAdmin(admin.ModelAdmin):
    list_display = ("id", "dispatch", "crm_order_item", "product", "quantity", "sampling")
    list_filter = ("sampling",)
    readonly_fields = tuple(field.name for field in IMSDispatchItem._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(IMSSamplingProduct)
class IMSSamplingProductAdmin(admin.ModelAdmin):
    list_display = ("product", "is_active", "added_by", "created_at")
    list_filter = ("is_active",)
    search_fields = ("product__product_name",)


@admin.register(IMSStockAudit)
class IMSStockAuditAdmin(admin.ModelAdmin):
    list_display = ("id", "ledger", "action", "actor", "created_at")
    readonly_fields = tuple(field.name for field in IMSStockAudit._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(IMSImportBatch)
class IMSImportBatchAdmin(admin.ModelAdmin):
    list_display = (
        "id", "file_name", "status", "total_rows",
        "imported_rows", "error_rows", "created_at",
    )
    readonly_fields = tuple(field.name for field in IMSImportBatch._meta.fields)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
