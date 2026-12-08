from datetime import timedelta
from django.utils import timezone
from rest_framework import serializers
from .permissions import is_admin, is_account_member, active_membership
from .services.r2_storage import create_view_url
from .models import (
    Document, DocumentPage, DocumentVersion, DocumentAuditLog,
    DocumentReplacementPolicy, DocumentTeamMembership,
)


class DocumentPageSerializer(serializers.ModelSerializer):
    can_replace = serializers.SerializerMethodField()

    def get_can_replace(self, obj):
        request = self.context.get("request")
        if not request or not request.user.is_authenticated or not obj.is_uploaded:
            return False
        user = request.user
        document = obj.document
        context = self.context
        if context.get("doc_is_admin") or context.get("doc_is_account_member"):
            return True
        if document.uploaded_by_id != user.id:
            return False
        memberships = context.get("doc_upload_memberships")
        if memberships is None:
            allowed_upload = active_membership(user, document.team).filter(can_upload=True).exists()
        else:
            allowed_upload = memberships.get(document.team, False)
        if not allowed_upload:
            return False
        policies = context.get("doc_replacement_policies")
        if policies is None:
            policy = DocumentReplacementPolicy.objects.filter(team=document.team, user=user).first()
            if policy is None:
                policy = DocumentReplacementPolicy.objects.filter(team=document.team, user__isnull=True).first()
        else:
            policy = policies.get((document.team, user.id)) or policies.get((document.team, None))
        allowed_hours = policy.allowed_hours if policy else 24
        enabled = policy.employee_can_replace if policy else True
        return bool(enabled and allowed_hours > 0 and timezone.now() <= document.created_at + timedelta(hours=allowed_hours))

    class Meta:
        model = DocumentPage
        fields = [
            "id", "page_number", "original_size", "optimized_size",
            "is_uploaded", "created_at", "can_replace",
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
        doc_type = attrs.get("document_type")
        if team == "ACCOUNT":
            raise serializers.ValidationError({"team": "ACCOUNT is reserved for account staff."})
        if team != doc_type:
            raise serializers.ValidationError({"team": "Team must match document type."})
        if not (is_admin(request.user) or is_account_member(request.user)) and not active_membership(request.user, team).filter(can_upload=True).exists():
            raise serializers.ValidationError("You are not assigned to upload for this team.")
        return attrs

    def create(self, validated_data):
        request = self.context["request"]
        document = Document.objects.create(uploaded_by=request.user, **validated_data)
        DocumentAuditLog.objects.create(
            document=document, user=request.user, action="CREATED",
            details={"document_type": document.document_type, "page_count": document.page_count},
        )
        return document


class DocumentReplacementPolicySerializer(serializers.ModelSerializer):
    user_name = serializers.CharField(source="user.name", read_only=True)

    class Meta:
        model = DocumentReplacementPolicy
        fields = ["id", "team", "user", "user_name", "allowed_hours", "employee_can_replace", "updated_at"]
        read_only_fields = ["id", "updated_at", "user_name"]

    def validate(self, attrs):
        team = attrs.get("team", getattr(self.instance, "team", None))
        user = attrs.get("user", getattr(self.instance, "user", None))
        if team == "ACCOUNT":
            raise serializers.ValidationError({"team": "ACCOUNT cannot have employee replacement policies."})
        if user and not DocumentTeamMembership.objects.filter(
            user=user, team=team, is_active=True
        ).exists():
            raise serializers.ValidationError({
                "user": "The selected user must have an active membership in this team."
            })
        return attrs


class DocumentVersionSerializer(serializers.ModelSerializer):
    class Meta:
        model = DocumentVersion
        fields = ["id", "version_number", "replaced_by", "replacement_reason", "created_at"]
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
