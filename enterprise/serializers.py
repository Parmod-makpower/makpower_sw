from rest_framework import serializers

from .models import (
    IMSIntegration,
    IMSSyncRun,
    DispatchRecord,
    DispatchRevision,
    DashboardDailySummary,
    BusinessAlert,
    IMSRawRecord,
)


class IMSIntegrationSerializer(serializers.ModelSerializer):
    class Meta:
        model = IMSIntegration
        fields = (
            "id", "name", "spreadsheet_id", "worksheet_name", "header_row",
            "column_mapping", "is_active", "sync_interval_minutes",
            "last_synced_at", "last_sync_status", "created_at", "updated_at",
        )
        read_only_fields = ("last_synced_at", "last_sync_status", "created_at", "updated_at")

    def validate_header_row(self, value):
        if value < 1:
            raise serializers.ValidationError("Header row must be 1 or greater.")
        return value

    def validate_sync_interval_minutes(self, value):
        if value < 1:
            raise serializers.ValidationError("Sync interval must be at least 1 minute.")
        return value

    def validate_column_mapping(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("Column mapping must be a JSON object.")
        if any(not isinstance(k, str) or not isinstance(v, str) or not v.strip() for k, v in value.items()):
            raise serializers.ValidationError("Column mapping keys and values must be non-empty strings.")
        return value


class IMSSyncRunSerializer(serializers.ModelSerializer):
    integration_name = serializers.CharField(source="integration.name", read_only=True)

    class Meta:
        model = IMSSyncRun
        fields = (
            "id", "integration", "integration_name", "status", "rows_fetched",
            "rows_created", "rows_updated", "rows_unchanged", "rows_failed",
            "started_at", "completed_at", "error_message",
        )
        read_only_fields = fields


class DispatchRevisionSerializer(serializers.ModelSerializer):
    crm_order_id = serializers.IntegerField(source="dispatch_record.crm_order_id", read_only=True)
    dispatch_record_id = serializers.IntegerField(read_only=True)

    class Meta:
        model = DispatchRevision
        fields = (
            "id", "dispatch_record", "dispatch_record_id", "crm_order_id",
            "sync_run", "old_quantity", "new_quantity", "old_hash",
            "new_hash", "changed_at",
        )
        read_only_fields = fields


class DispatchRecordSerializer(serializers.ModelSerializer):
    crm_order_item_id = serializers.IntegerField(read_only=True)
    crm_order_item_quantity = serializers.IntegerField(source="crm_order_item.quantity", read_only=True)
    crm_order_status = serializers.CharField(source="crm_order_item.crm_order.status", read_only=True)
    original_order_id = serializers.IntegerField(source="crm_order_item.crm_order.original_order_id", read_only=True)
    ss_user_id = serializers.IntegerField(source="crm_order_item.crm_order.original_order.ss_user_id", read_only=True)
    ss_user_name = serializers.CharField(source="crm_order_item.crm_order.original_order.ss_user.name", read_only=True, allow_null=True)
    ss_party_name = serializers.CharField(source="crm_order_item.crm_order.original_order.ss_user.party_name", read_only=True, allow_null=True)
    ss_name = serializers.SerializerMethodField()
    crm_user_id = serializers.IntegerField(source="crm_order_item.crm_order.original_order.assigned_crm_id", read_only=True)
    product_id = serializers.IntegerField(source="crm_order_item.product_id", read_only=True)
    status = serializers.SerializerMethodField()
    revisions = DispatchRevisionSerializer(many=True, read_only=True)

    def get_status(self, obj):
        return "Processed"

    def get_ss_name(self, obj):
        ss_user = obj.crm_order_item.crm_order.original_order.ss_user
        return (getattr(ss_user, "name", None) or getattr(ss_user, "user_id", "") or "")

    class Meta:
        model = DispatchRecord
        fields = (
            "id", "integration", "crm_order_item_id", "crm_order_item_quantity",
            "crm_order_id", "crm_order_status", "original_order_id", "ss_user_id",
            "ss_user_name", "ss_party_name", "crm_user_id", "product_id", "status",
            "dispatch_date", "dispatch_quantity", "party_name", "product_name",
            "ss_name", "source_entry_id", "last_synced_at", "created_at", "revisions",
        )
        read_only_fields = fields


class DispatchRecordListSerializer(DispatchRecordSerializer):
    """Lean register serializer; revision history is fetched from its own endpoint."""

    class Meta(DispatchRecordSerializer.Meta):
        fields = tuple(
            field for field in DispatchRecordSerializer.Meta.fields
            if field != "revisions"
        )


class DashboardDailySummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = DashboardDailySummary
        fields = "__all__"
        read_only_fields = fields


class BusinessAlertSerializer(serializers.ModelSerializer):
    class Meta:
        model = BusinessAlert
        fields = "__all__"
        read_only_fields = ("integration", "alert_type", "severity", "title", "message", "entity_type", "entity_id", "created_at")


class IMSRawRecordSerializer(serializers.ModelSerializer):
    class Meta:
        model = IMSRawRecord
        fields = "__all__"
        read_only_fields = (
            "id",
            "integration",
            "source_entry_id",
            "raw_data",
            "row_hash",
            "is_processed",
            "processing_error",
            "imported_at",
            "updated_at",
        )
