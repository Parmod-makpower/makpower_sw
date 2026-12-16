from django.contrib import admin
from .models import (DispatchInboxOrder, DispatchInboxItem, IMSDispatch,
                     IMSDispatchItem, IMSSamplingProduct, ReceivedFromOption, IMSInOutEntry, LegacyDispatchImportJob)

class DispatchInboxItemInline(admin.TabularInline):
    model = DispatchInboxItem
    extra = 0

@admin.register(DispatchInboxOrder)
class DispatchInboxOrderAdmin(admin.ModelAdmin):
    list_display=('id','crm_order','created_at')
    search_fields=('crm_order__id','crm_order__original_order__order_id')
    inlines=(DispatchInboxItemInline,)

class IMSDispatchItemInline(admin.TabularInline):
    model=IMSDispatchItem
    extra=0

@admin.register(IMSDispatch)
class IMSDispatchAdmin(admin.ModelAdmin):
    list_display=('id','dispatch_date','order','location','party_name','created_by','sheet_synced_at')
    readonly_fields=('crm_remarks','sheet_synced_at','sheet_sync_error')
    list_filter=('location','dispatch_date')
    search_fields=('party_name','order__original_order__order_id')
    inlines=(IMSDispatchItemInline,)
    def crm_remarks(self,obj): return obj.order.remarks or ''
    crm_remarks.short_description='CRM remarks (read only)'

@admin.register(IMSDispatchItem)
class IMSDispatchItemAdmin(admin.ModelAdmin):
    list_display=('id','dispatch','crm_order_item','product','quantity','sampling')
    list_filter=('sampling','dispatch__location')
    search_fields=('product__product_name','dispatch__party_name')

@admin.register(IMSSamplingProduct)
class IMSSamplingProductAdmin(admin.ModelAdmin):
    list_display=('product','is_active','added_by','created_at')
    list_filter=('is_active',)
    search_fields=('product__product_name',)

@admin.register(ReceivedFromOption)
class ReceivedFromOptionAdmin(admin.ModelAdmin):
    list_display=('name','is_active','created_by','created_at')
    list_filter=('is_active',)
    search_fields=('name',)

@admin.register(IMSInOutEntry)
class IMSInOutEntryAdmin(admin.ModelAdmin):
    list_display=('id','transaction_date','product','direction','quantity','received_from','created_by')
    list_filter=('direction','transaction_date')
    search_fields=('product__product_name','received_from__name')
    readonly_fields=('sheet_synced_at','sheet_sync_error','created_at')


@admin.register(LegacyDispatchImportJob)
class LegacyDispatchImportJobAdmin(admin.ModelAdmin):
    list_display = ('id', 'status', 'rows_read', 'created_count', 'updated_count', 'skipped_count', 'created_by', 'created_at')
    list_filter = ('status', 'created_at')
    readonly_fields = ('status', 'rows_read', 'valid_rows', 'created_count', 'updated_count', 'unchanged_count', 'skipped_count', 'error_report', 'error_message', 'created_at', 'started_at', 'finished_at')
