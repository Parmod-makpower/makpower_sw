from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from .models import (
    Document, DocumentPage, DocumentTeamMembership,
    DocumentVersion,
)
from .permissions import can_view_document
from .views import _can_replace


class DocumentAccessTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(mobile="9000000001", role="EMP", password="test")
        self.other = User.objects.create_user(mobile="9000000002", role="EMP", password="test")
        DocumentTeamMembership.objects.create(user=self.owner, team="SALES")
        self.doc = Document.objects.create(
            document_type="SALES", team="SALES", uploaded_by=self.owner, page_count=1
        )

    def test_employee_can_view_own_document(self):
        self.assertTrue(can_view_document(self.owner, self.doc))

    def test_employee_cannot_view_other_employee_document(self):
        self.assertFalse(can_view_document(self.other, self.doc))

    def test_account_member_can_view_all_documents(self):
        DocumentTeamMembership.objects.create(user=self.other, team="ACCOUNT")
        self.assertTrue(can_view_document(self.other, self.doc))

    def test_employee_can_view_each_assigned_team(self):
        DocumentTeamMembership.objects.create(user=self.owner, team="PURCHASE_FG")
        other_team_doc = Document.objects.create(
            document_type="PURCHASE", team="PURCHASE_FG",
            uploaded_by=self.other, page_count=1,
        )
        self.assertTrue(can_view_document(self.owner, other_team_doc))

    def test_employee_cannot_view_unassigned_team(self):
        other_team_doc = Document.objects.create(
            document_type="PURCHASE", team="PURCHASE_FG",
            uploaded_by=self.other, page_count=1,
        )
        self.assertFalse(can_view_document(self.owner, other_team_doc))


class DocumentReplacementAccessTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(mobile="9000000011", role="EMP", password="test")
        self.account_member = User.objects.create_user(mobile="9000000012", role="EMP", password="test")
        self.account_head = User.objects.create_user(mobile="9000000013", role="EMP", password="test")
        self.admin = User.objects.create_user(mobile="9000000014", role="ADMIN", password="test")
        self.document = Document.objects.create(
            document_type="SALES", team="SALES", uploaded_by=self.owner, page_count=1,
            status="ACTIVE",
        )
        DocumentTeamMembership.objects.create(user=self.account_member, team="ACCOUNT")
        DocumentTeamMembership.objects.create(user=self.account_head, team="ACCOUNT", is_account_head=True)

    def test_regular_employee_cannot_replace(self):
        self.assertFalse(_can_replace(self.owner, self.document))

    def test_account_member_without_head_flag_can_replace(self):
        self.assertTrue(_can_replace(self.account_member, self.document))

    def test_account_head_can_replace(self):
        self.assertTrue(_can_replace(self.account_head, self.document))

    def test_admin_can_replace(self):
        self.assertTrue(_can_replace(self.admin, self.document))


class DocumentDirectUploadTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(mobile="9000000021", role="EMP", password="test")
        DocumentTeamMembership.objects.create(user=self.owner, team="SALES", can_upload=True)
        self.document = Document.objects.create(document_type="SALES", team="SALES", uploaded_by=self.owner, page_count=1)
        self.page = DocumentPage.objects.create(document=self.document, page_number=1)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    @patch("documents.views.create_upload_urls")
    def test_upload_url_does_not_create_session(self, mocked_create_urls):
        mocked_create_urls.return_value = {"webp": {"key": "documents/1/1/token/page.webp", "url": "https://example.test/w", "content_type": "image/webp"}}
        response = self.client.post(reverse("document-page-upload-url", kwargs={"document_id": self.document.id}), {"page_number": 1}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("upload_session_id", response.data)
        self.assertEqual(response.data["page_id"], self.page.id)

    @patch("documents.views.object_metadata")
    def test_confirm_validates_webp_and_activates_document(self, mocked_metadata):
        mocked_metadata.return_value = {"content_length": 1000, "content_type": "image/webp"}
        key = f"documents/{self.document.id}/1/token/page.webp"
        response = self.client.post(reverse("document-page-confirm", kwargs={"document_id": self.document.id, "page_id": self.page.id}), {"keys": {"webp": key}}, format="json")
        self.assertEqual(response.status_code, 200)
        self.page.refresh_from_db()
        self.document.refresh_from_db()
        self.assertTrue(self.page.is_uploaded)
        self.assertEqual(self.page.webp_key, key)
        self.assertEqual(self.document.status, "ACTIVE")

    def test_confirm_rejects_key_outside_document_path(self):
        response = self.client.post(reverse("document-page-confirm", kwargs={"document_id": self.document.id, "page_id": self.page.id}), {"keys": {"webp": "documents/999/1/token/page.webp"}}, format="json")
        self.assertEqual(response.status_code, 400)
