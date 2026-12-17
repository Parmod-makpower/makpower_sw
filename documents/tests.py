from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from django.urls import reverse
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from .models import (
    Document, DocumentPage, DocumentTeamMembership,
    DocumentUploadSession, DocumentVersion,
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


class DocumentUploadSessionTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(mobile="9000000021", role="EMP", password="test")
        DocumentTeamMembership.objects.create(user=self.owner, team="SALES", can_upload=True)
        self.document = Document.objects.create(
            document_type="SALES", team="SALES", uploaded_by=self.owner, page_count=1
        )
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    @patch("documents.views.create_upload_urls")
    def test_initial_upload_creates_server_side_session(self, mocked_create_urls):
        mocked_create_urls.return_value = {
            "webp": {"key": "documents/1/1/token/page.webp", "url": "https://example.test/w", "content_type": "image/webp"},
        }
        response = self.client.post(
            reverse("document-page-upload-url", kwargs={"document_id": self.document.id}),
            {"page_number": 1}, format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data.get("upload_session_id"))
        session = DocumentUploadSession.objects.get(pk=response.data["upload_session_id"])
        self.assertEqual(session.created_by, self.owner)
        self.assertEqual(session.purpose, "INITIAL")
        self.assertEqual(session.status, "PENDING")
        self.assertEqual(session.object_keys, {"webp": mocked_create_urls.return_value["webp"]["key"]})
        self.assertEqual(mocked_create_urls.call_args.args[2], ("webp",))

    @patch("documents.views.object_metadata")
    def test_confirmation_rejects_keys_not_bound_to_session(self, mocked_metadata):
        page = DocumentPage.objects.create(document=self.document, page_number=1)
        session = DocumentUploadSession.objects.create(
            page=page, created_by=self.owner, purpose="INITIAL",
            object_keys={"webp": "documents/1/1/t1/page.webp"},
            expires_at=timezone.now() + timedelta(minutes=5),
        )
        response = self.client.post(
            reverse("document-page-confirm", kwargs={"document_id": self.document.id, "page_id": page.id}),
            {
                "upload_session_id": session.id,
                "keys": {"webp": "documents/1/1/attacker/page.webp"},
            },
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        mocked_metadata.assert_not_called()
        session.refresh_from_db()
        self.assertEqual(session.status, "PENDING")

    @patch("documents.views.object_metadata")
    def test_confirmed_upload_marks_session_and_document_active(self, mocked_metadata):
        page = DocumentPage.objects.create(document=self.document, page_number=1)
        keys = {"webp": "documents/1/1/t2/page.webp"}
        session = DocumentUploadSession.objects.create(
            page=page, created_by=self.owner, purpose="INITIAL",
            object_keys=keys, expires_at=timezone.now() + timedelta(minutes=5),
        )
        mocked_metadata.return_value = {"content_length": 1000, "content_type": "image/jpeg"}
        def metadata_for_key(key):
            return {
                "content_length": 1000,
                "content_type": "image/jpeg" if key.endswith(".jpg") else "image/webp",
            }
        mocked_metadata.side_effect = metadata_for_key
        response = self.client.post(
            reverse("document-page-confirm", kwargs={"document_id": self.document.id, "page_id": page.id}),
            {"upload_session_id": session.id, "keys": keys},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        page.refresh_from_db()
        session.refresh_from_db()
        self.document.refresh_from_db()
        self.assertTrue(page.is_uploaded)
        self.assertEqual(page.webp_key, keys["webp"])
        self.assertEqual(page.original_key, "")
        self.assertEqual(page.thumbnail_key, "")
        self.assertEqual(session.status, "COMPLETED")
        self.assertEqual(self.document.status, "ACTIVE")

    def test_expired_session_is_rejected(self):
        page = DocumentPage.objects.create(document=self.document, page_number=1)
        session = DocumentUploadSession.objects.create(
            page=page, created_by=self.owner, purpose="INITIAL",
            object_keys={"webp": "b"},
            expires_at=timezone.now() - timedelta(minutes=1),
        )
        response = self.client.post(
            reverse("document-page-confirm", kwargs={"document_id": self.document.id, "page_id": page.id}),
            {
                "upload_session_id": session.id,
                "keys": session.object_keys,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 410)
        session.refresh_from_db()
        self.assertEqual(session.status, "EXPIRED")
