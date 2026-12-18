from rest_framework import serializers
from .permissions import is_admin, is_account_head, is_account_member, active_membership
from .services.r2_storage import create_view_url
from .models import (
    Document, DocumentPage, DocumentVersion, DocumentAuditLog,
    DocumentTeamMembership,
)


class DocumentPageSerializer(serializers.ModelSerializer):
    can_replace = serializers.SerializerMethodField()
    webp_url = serializers.SerializerMethodField()
    thumbnail_url = serializers.SerializerMethodField()

    def _view_url(self, obj):
        key = obj.webp_key or obj.original_key
        if not key:
            return None
        try:
            return create_view_url(key, expires=900)
        except Exception:
            return None

    def get_webp_url(self, obj):
        return self._view_url(obj) if obj.is_uploaded else None

    def get_thumbnail_url(self, obj):
        return self._view_url(obj) if obj.is_uploaded else None

    def get_can_replace(self, obj):
        request = self.context.get("request")
        if not request or not request.user.is_authenticated or not obj.is_uploaded:
            return False
        user = request.user
        document = obj.document
        return bool(is_admin(user) or is_account_member(user))

    class Meta:
        model = DocumentPage
        fields = [
            "id", "page_number", "original_size", "optimized_size",
            "is_uploaded", "created_at", "can_replace", "webp_url", "thumbnail_url",
        ]
        read_only_fields = fields


class DocumentListSerializer(serializers.ModelSerializer):
    uploaded_by_name = serializers.CharField(source="uploaded_by.name", read_only=True)
    uploaded_page_count = serializers.IntegerField(read_only=True)
    preview_url = serializers.SerializerMethodField()

    def get_preview_url(self, obj):
        page = next((p for p in obj.pages.all() if p.is_uploaded), None)
        if not page:
            return None
        key = page.webp_key or page.thumbnail_key or page.original_key
        if not key:
            return None
        try:
            return create_view_url(key, expires=900)
        except Exception:
            return None

    class Meta:
        model = Document
        fields = [
            "id", "document_type", "team", "document_date", "status",
            "page_count", "uploaded_page_count", "preview_url", "uploaded_by",
            "uploaded_by_name", "created_at", "updated_at",
        ]
        read_only_fields = fields


class DocumentSerializer(serializers.ModelSerializer):
    pages = DocumentPageSerializer(many=True, read_only=True)
    uploaded_by_name = serializers.CharField(source="uploaded_by.name", read_only=True)

    class Meta:
        model = Document
        fields = [
            "id", "document_type", "team", "document_date", "status",
            "page_count", "uploaded_by", "uploaded_by_name", "created_at",
            "updated_at", "pages",
        ]
        read_only_fields = ["id", "status", "uploaded_by", "created_at", "updated_at", "pages", "uploaded_by_name"]

    def validate(self, attrs):
        request = self.context["request"]
        team = attrs.get("team")
        if team == "ACCOUNT":
            raise serializers.ValidationError({"team": "ACCOUNT is reserved for account staff."})
        if not (is_admin(request.user) or is_account_member(request.user)):
            if not team or not active_membership(request.user, team).filter(can_upload=True).exists():
                raise serializers.ValidationError({"team": "You do not have upload permission for this department."})

        # Team is the detailed access/department category. Document Type stays
        # the broader reporting category and is derived to prevent mismatches.
        type_by_team = {
            "PURCHASE_FG": "PURCHASE",
            "PURCHASE_STORE": "PURCHASE",
            "RM_STORE": "PURCHASE",
            "RM_SALE": "SALES",
            "FG_SALE": "SALES",
            "REWORK_SALE": "SALES",
            "SALES": "SALES",
            "REWORK": "REWORK",
            "VENDOR_REJECTION": "REJECTION",
            "CUSTOMER_REJECTION": "REJECTION",
            "PRODUCTION": "OTHER",
        }
        if team in type_by_team:
            attrs["document_type"] = type_by_team[team]
        return attrs

    def create(self, validated_data):
        request = self.context["request"]
        document = Document.objects.create(uploaded_by=request.user, **validated_data)
        DocumentAuditLog.objects.create(
            document=document, user=request.user, action="CREATED",
            details={"document_type": document.document_type, "page_count": document.page_count},
        )
        return document


class DocumentVersionSerializer(serializers.ModelSerializer):
    replaced_by_name = serializers.CharField(source="replaced_by.name", read_only=True)
    page_number = serializers.IntegerField(source="page.page_number", read_only=True)
    image_url = serializers.SerializerMethodField()

    def get_image_url(self, obj):
        key = obj.webp_key or obj.thumbnail_key or obj.original_key
        if not key:
            return None
        try:
            return create_view_url(key, expires=900)
        except Exception:
            return None

    class Meta:
        model = DocumentVersion
        fields = ["id", "page_number", "version_number", "replaced_by", "replaced_by_name", "replacement_reason", "created_at", "image_url"]
        read_only_fields = fields


class DocumentAuditLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = DocumentAuditLog
        fields = ["id", "page", "user", "action", "details", "created_at"]
        read_only_fields = fields


class DocumentTeamMembershipSerializer(serializers.ModelSerializer):
    user_name = serializers.CharField(source="user.name", read_only=True)

    class Meta:
        model = DocumentTeamMembership
        fields = ["id", "user", "user_name", "team", "is_account_head", "can_upload", "is_active"]

    def validate(self, attrs):
        team = attrs.get("team", getattr(self.instance, "team", None))
        is_head = attrs.get("is_account_head", getattr(self.instance, "is_account_head", False))
        if is_head and team != "ACCOUNT":
            raise serializers.ValidationError({
                "is_account_head": "Account Head must belong to the ACCOUNT team."
            })
        if team != "ACCOUNT" and is_head:
            raise serializers.ValidationError({"team": "Only ACCOUNT membership can be an Account Head."})
        return attrs
