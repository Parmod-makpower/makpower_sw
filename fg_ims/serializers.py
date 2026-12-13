from decimal import Decimal, InvalidOperation

from rest_framework import serializers

from fg_ims.models import (
    IMSDispatch,
    IMSDispatchItem,
    IMSImportBatch,
    IMSLocation,
    IMSSamplingProduct,
    IMSStockBalance,
    IMSStockLedger,
)


class WholeNumberField(serializers.Field):
    """A strict integer field that never truncates values such as 1.5."""

    default_error_messages = {
        "invalid": "A whole number is required.",
        "min_value": "Ensure this value is greater than or equal to {min_value}.",
    }

    def __init__(self, *, min_value=None, **kwargs):
        self.min_value = min_value
        super().__init__(**kwargs)

    def to_internal_value(self, data):
        if isinstance(data, bool) or data in (None, ""):
            self.fail("invalid")
        try:
            number = Decimal(str(data).strip())
        except (InvalidOperation, TypeError, ValueError, AttributeError):
            self.fail("invalid")
        if not number.is_finite() or number != number.to_integral_value():
            self.fail("invalid")
        value = int(number)
        if self.min_value is not None and value < self.min_value:
            self.fail("min_value", min_value=self.min_value)
        return value

    def to_representation(self, value):
        return int(value)


class LocationSerializer(serializers.ModelSerializer):
    class Meta:
        model = IMSLocation
        fields = ("id", "name", "is_active", "created_at")
        read_only_fields = ("id", "created_at")

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Location name is required.")
        return value


class StockBalanceSerializer(serializers.ModelSerializer):
    product_id = serializers.IntegerField(source="product.product_id", read_only=True)
    product_name = serializers.CharField(source="product.product_name", read_only=True)
    location_name = serializers.CharField(source="location.name", read_only=True)

    class Meta:
        model = IMSStockBalance
        fields = (
            "id", "product_id", "product_name", "location",
            "location_name", "quantity", "updated_at",
        )


class StockLedgerSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source="product.product_name", read_only=True)
    location_name = serializers.CharField(source="location.name", read_only=True)
    signed_quantity = serializers.IntegerField(read_only=True)
    quantity = WholeNumberField(min_value=1)
    external_id = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, max_length=160
    )

    class Meta:
        model = IMSStockLedger
        fields = (
            "id", "product", "product_name", "location", "location_name",
            "direction", "quantity", "signed_quantity", "transaction_date",
            "source", "party_name", "reference", "external_id", "transfer_id",
            "remarks", "sheet_id", "sheet_date_value", "sheet_synced_at", "sheet_sync_error", "created_by", "created_at",
        )
        read_only_fields = (
            "id", "signed_quantity", "sheet_id", "sheet_date_value", "sheet_synced_at", "sheet_sync_error", "created_by", "created_at", "transfer_id",
        )


class DispatchItemInputSerializer(serializers.Serializer):
    crm_order_item_id = WholeNumberField(min_value=1)
    quantity = WholeNumberField(min_value=1)


class DispatchCreateSerializer(serializers.Serializer):
    crm_order_id = WholeNumberField(min_value=1)
    dispatch_date = serializers.DateField(required=False)
    remarks = serializers.CharField(required=False, allow_blank=True)
    items = DispatchItemInputSerializer(many=True, allow_empty=False)


class DispatchItemSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source="product.product_name", read_only=True)
    order_quantity = serializers.IntegerField(
        source="crm_order_item.quantity", read_only=True
    )

    class Meta:
        model = IMSDispatchItem
        fields = (
            "id", "crm_order_item", "product", "product_name",
            "order_quantity", "quantity", "sampling", "stock_ledger",
        )


class DispatchSerializer(serializers.ModelSerializer):
    items = DispatchItemSerializer(many=True, read_only=True)
    location_name = serializers.CharField(source="location.name", read_only=True)
    crm_user_id = serializers.IntegerField(source="order.crm_user_id", read_only=True)
    crm_name = serializers.CharField(source="order.crm_user.name", read_only=True)

    class Meta:
        model = IMSDispatch
        fields = (
            "id", "dispatch_no", "dispatch_date", "location",
            "location_name", "order", "party_name", "remarks",
            "created_by", "created_at", "crm_user_id", "crm_name", "items",
        )


class SamplingProductSerializer(serializers.ModelSerializer):
    product_name = serializers.CharField(source="product.product_name", read_only=True)

    class Meta:
        model = IMSSamplingProduct
        fields = ("id", "product", "product_name", "is_active", "created_at")
        read_only_fields = ("id", "created_at")


class ImportBatchSerializer(serializers.ModelSerializer):
    class Meta:
        model = IMSImportBatch
        fields = "__all__"
        read_only_fields = (
            "id", "status", "total_rows", "imported_rows", "skipped_rows",
            "error_rows", "errors", "created_by", "created_at", "completed_at",
        )
