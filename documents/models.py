from django.conf import settings
from django.core.validators import MinValueValidator, MaxValueValidator
from django.db import models
from django.utils import timezone


class DocumentTeamMembership(models.Model):
    TEAM_CHOICES = [
        ("PURCHASE_FG", "Purchase FG"),
        ("PURCHASE_STORE", "Purchase Store"),
        ("REWORK", "Rework"),
        ("VENDOR_REJECTION", "Vender Rejection"),
        ("CUSTOMER_REJECTION", "Customer Rejection"),
        ("PRODUCTION", "Production"),
        ("SALES", "Sales"),
        ("ACCOUNT", "Account"),
    ]
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="document_team_memberships")
    team = models.CharField(max_length=20, choices=TEAM_CHOICES, db_index=True)
    is_account_head = models.BooleanField(default=False)
    can_upload = models.BooleanField(default=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "team"], name="uniq_document_user_team")
        ]
        indexes = [models.Index(fields=["team", "is_active"])]

    def __str__(self):
        return f"{self.user} - {self.team}"


class DocumentUploadSession(models.Model):
    PURPOSE_CHOICES = [
        ("INITIAL", "Initial page upload"),
        ("REPLACEMENT", "Page replacement"),
    ]
    STATUS_CHOICES = [
        ("PENDING", "Pending"),
        ("COMPLETED", "Completed"),
        ("EXPIRED", "Expired"),
    ]

    page = models.ForeignKey("DocumentPage", on_delete=models.CASCADE, related_name="upload_sessions")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="document_upload_sessions")
    purpose = models.CharField(max_length=12, choices=PURPOSE_CHOICES)
    object_keys = models.JSONField(default=dict)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="PENDING", db_index=True)
    expires_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["page", "purpose", "status"], name="doc_upload_page_purp_idx"),
            models.Index(fields=["created_by", "created_at"], name="doc_upload_user_date_idx"),
        ]

    def __str__(self):
        return f"Upload session {self.pk} - {self.purpose} - {self.status}"


class Document(models.Model):
    TYPE_CHOICES = [
        ("SALES", "Sales"),
        ("PURCHASE", "Purchase"),
        ("REWORK", "Rework"),
        ("REJECTION", "Rejection"),
        ("RETURN", "Return"),
        ("OTHER", "Other"),
    ]
    STATUS_CHOICES = [
        ("DRAFT", "Draft"),
        ("ACTIVE", "Active"),
        ("ARCHIVED", "Archived"),
    ]
    document_type = models.CharField(max_length=20, choices=TYPE_CHOICES, db_index=True)
    team = models.CharField(max_length=20, choices=DocumentTeamMembership.TEAM_CHOICES, db_index=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="uploaded_documents")
    document_date = models.DateField(null=True, blank=True, db_index=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="DRAFT", db_index=True)
    page_count = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1), MaxValueValidator(50)])
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["uploaded_by", "-created_at"]),
            models.Index(fields=["team", "document_type", "-created_at"]),
            models.Index(fields=["status", "-created_at"]),
        ]

    def __str__(self):
        return f"DOC-{self.pk or 'NEW'} ({self.document_type})"


class DocumentPage(models.Model):
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="pages")
    page_number = models.PositiveSmallIntegerField()
    original_key = models.CharField(max_length=500, blank=True)
    webp_key = models.CharField(max_length=500, blank=True)
    thumbnail_key = models.CharField(max_length=500, blank=True)
    original_size = models.PositiveBigIntegerField(default=0)
    optimized_size = models.PositiveBigIntegerField(default=0)
    is_uploaded = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["page_number"]
        constraints = [
            models.UniqueConstraint(fields=["document", "page_number"], name="uniq_document_page_number")
        ]

    def __str__(self):
        return f"Document {self.document_id} - Page {self.page_number}"


class DocumentVersion(models.Model):
    page = models.ForeignKey(DocumentPage, on_delete=models.PROTECT, related_name="versions")
    version_number = models.PositiveIntegerField()
    original_key = models.CharField(max_length=500, blank=True, default="")
    webp_key = models.CharField(max_length=500, blank=True, default="")
    thumbnail_key = models.CharField(max_length=500, blank=True, default="")
    replaced_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    replacement_reason = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-version_number"]
        constraints = [
            models.UniqueConstraint(fields=["page", "version_number"], name="uniq_document_page_version")
        ]


class DocumentAuditLog(models.Model):
    ACTION_CHOICES = [
        ("CREATED", "Created"),
        ("PAGE_UPLOADED", "Page Uploaded"),
        ("REPLACED", "Image Replaced"),
        ("PAGE_DELETED", "Page Deleted"),
        ("ARCHIVED", "Archived"),
        ("RESTORED", "Restored"),
        ("POLICY_CHANGED", "Replacement Policy Changed"),
    ]
    document = models.ForeignKey(Document, on_delete=models.PROTECT, related_name="audit_logs")
    page = models.ForeignKey(DocumentPage, null=True, blank=True, on_delete=models.SET_NULL)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    action = models.CharField(max_length=24, choices=ACTION_CHOICES, db_index=True)
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["document", "-created_at"])]
