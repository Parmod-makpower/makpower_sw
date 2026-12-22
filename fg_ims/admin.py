from django.contrib import admin
from .models import DispatchInboxOrder, FGTransaction, IMSSamplingProduct, IMSSamplingResult, ReceivedFromOption, BalanceRefreshJob, LegacyImportJob

@admin.register(FGTransaction)
class FGTransactionAdmin(admin.ModelAdmin):
    list_display = ("id", "external_id", "kind", "transaction_date", "product", "signed_quantity", "party_name", "source")
    list_filter = ("kind", "source", "transaction_date")
    search_fields = ("external_id", "party_name", "product__product_name")
    readonly_fields = ("created_at", "updated_at")
    list_per_page = 100

@admin.register(DispatchInboxOrder)
class DispatchInboxOrderAdmin(admin.ModelAdmin):
    list_display = ("crm_order", "created_at")
    search_fields = ("crm_order__id", "crm_order__original_order__order_id")

admin.site.register(IMSSamplingProduct)
admin.site.register(IMSSamplingResult)
admin.site.register(ReceivedFromOption)
admin.site.register(BalanceRefreshJob)
admin.site.register(LegacyImportJob)
