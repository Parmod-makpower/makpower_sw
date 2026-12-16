from rest_framework import serializers
from .models import IMSDispatch, IMSDispatchItem, IMSSamplingProduct, IMSInOutEntry, ReceivedFromOption
from .utils import order_number

class DispatchItemReadSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source='product.product_name', read_only=True)
    order_quantity = serializers.IntegerField(source='crm_order_item.quantity', read_only=True)
    class Meta:
        model = IMSDispatchItem
        fields = ('id','crm_order_item','product','product_name','order_quantity','quantity','sampling','source_timestamp')

class DispatchReadSerializer(serializers.ModelSerializer):
    items = DispatchItemReadSerializer(many=True, read_only=True)
    location_name = serializers.CharField(source='get_location_display', read_only=True)
    remarks = serializers.CharField(source='order.remarks', read_only=True)
    crm_name = serializers.CharField(source='order.crm_user.name', read_only=True)
    crm_user_id = serializers.IntegerField(source='order.crm_user_id', read_only=True)
    order_id = serializers.SerializerMethodField()
    source_order_id = serializers.CharField(source='order.original_order.order_id', read_only=True)

    def get_order_id(self, obj):
        return order_number(obj.order)
    class Meta:
        model = IMSDispatch
        fields = ('id','dispatch_no','dispatch_date','location','location_name','order','order_id','source_order_id','party_name','remarks','created_by','created_at','crm_name','crm_user_id','sheet_synced_at','sheet_sync_error','items')

class SamplingProductSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source='product.product_name', read_only=True)
    class Meta:
        model = IMSSamplingProduct
        fields = ('id','product','product_name','is_active','created_at')

class ReceivedFromSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReceivedFromOption
        fields = ('id','name','is_active','created_at')
        read_only_fields = ('id','created_at')
    def validate_name(self, value):
        value = value.strip()
        if not value: raise serializers.ValidationError('Name is required.')
        return value

class InOutSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source='product.product_name', read_only=True)
    received_from_name = serializers.CharField(source='received_from.name', read_only=True)
    class Meta:
        model = IMSInOutEntry
        fields = ('id','product','product_name','direction','quantity','transaction_date','received_from','received_from_name','remarks','sheet_synced_at','sheet_sync_error','created_by','created_at')
        read_only_fields = ('id','sheet_synced_at','sheet_sync_error','created_by','created_at')
