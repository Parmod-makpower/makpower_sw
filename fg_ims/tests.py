from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from orders.models import CRMVerifiedOrder, CRMVerifiedOrderItem, SSOrder
from products.models import Product

from .models import IMSDispatchItem, IMSLocation, IMSStockBalance, IMSStockLedger
from .permissions import CanDispatch, CanViewSamplingReport
from .services.stock import post_location_transfer, post_stock_movement
from .views import DispatchCreateView, sampling_report

User = get_user_model()


class FGIMSTestBase(TestCase):
    def make_user(self, mobile, role, **extra):
        return User.objects.create_user(
            mobile=mobile,
            role=role,
            password="test-pass-123",
            **extra,
        )


class StockLedgerTests(FGIMSTestBase):
    def setUp(self):
        self.admin = self.make_user("9000000001", "ADMIN")
        self.product = Product.objects.create(
            product_id=987654,
            product_name="FG IMS Test Product",
        )
        self.location = IMSLocation.objects.create(
            name="FG IMS Test Location",
            created_by=self.admin,
        )

    def test_negative_stock_is_allowed_and_later_in_reconciles(self):
        post_stock_movement(
            product=self.product, location=self.location,
            direction=IMSStockLedger.Direction.IN, quantity=40,
            source=IMSStockLedger.Source.OPENING, user=self.admin,
        )
        post_stock_movement(
            product=self.product, location=self.location,
            direction=IMSStockLedger.Direction.OUT, quantity=100,
            source=IMSStockLedger.Source.DISPATCH, user=self.admin,
        )
        balance = IMSStockBalance.objects.get(
            product=self.product, location=self.location
        )
        self.assertEqual(balance.quantity, -60)

        post_stock_movement(
            product=self.product, location=self.location,
            direction=IMSStockLedger.Direction.IN, quantity=100,
            source=IMSStockLedger.Source.PURCHASE, user=self.admin,
        )
        balance.refresh_from_db()
        self.assertEqual(balance.quantity, 40)

    def test_external_id_is_idempotent(self):
        first, created_first = post_stock_movement(
            product=self.product, location=self.location,
            direction=IMSStockLedger.Direction.IN, quantity=10,
            source=IMSStockLedger.Source.PURCHASE,
            external_id="TEST-UNIQUE-1", user=self.admin,
        )
        second, created_second = post_stock_movement(
            product=self.product, location=self.location,
            direction=IMSStockLedger.Direction.IN, quantity=10,
            source=IMSStockLedger.Source.PURCHASE,
            external_id="TEST-UNIQUE-1", user=self.admin,
        )
        self.assertTrue(created_first)
        self.assertFalse(created_second)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(
            IMSStockBalance.objects.get(
                product=self.product, location=self.location
            ).quantity,
            10,
        )

    def test_external_id_cannot_be_reused_for_different_movement(self):
        post_stock_movement(
            product=self.product, location=self.location,
            direction=IMSStockLedger.Direction.IN, quantity=10,
            source=IMSStockLedger.Source.PURCHASE,
            external_id="TEST-MISMATCH-1", user=self.admin,
        )
        with self.assertRaises(ValueError):
            post_stock_movement(
                product=self.product, location=self.location,
                direction=IMSStockLedger.Direction.OUT, quantity=10,
                source=IMSStockLedger.Source.PURCHASE,
                external_id="TEST-MISMATCH-1", user=self.admin,
            )

    def test_fractional_quantity_is_rejected(self):
        with self.assertRaises(ValueError):
            post_stock_movement(
                product=self.product, location=self.location,
                direction=IMSStockLedger.Direction.IN, quantity=1.5,
                source=IMSStockLedger.Source.PURCHASE, user=self.admin,
            )

    def test_transfer_creates_balanced_out_and_in(self):
        target = IMSLocation.objects.create(
            name="FG IMS Target Location", created_by=self.admin
        )
        out_row, in_row = post_location_transfer(
            product=self.product,
            from_location=self.location,
            to_location=target,
            quantity=7,
            user=self.admin,
        )
        self.assertEqual(out_row.direction, IMSStockLedger.Direction.OUT)
        self.assertEqual(in_row.direction, IMSStockLedger.Direction.IN)
        self.assertEqual(out_row.transfer_id, in_row.transfer_id)
        self.assertEqual(
            IMSStockBalance.objects.get(
                product=self.product, location=self.location
            ).quantity,
            -7,
        )
        self.assertEqual(
            IMSStockBalance.objects.get(
                product=self.product, location=target
            ).quantity,
            7,
        )


class FGIMSPermissionTests(FGIMSTestBase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.admin = self.make_user("9000000011", "ADMIN")
        self.crm = self.make_user("9000000012", "CRM")
        self.dispatcher = self.make_user("9000000013", "DIS")
        self.account = self.make_user("9000000014", "AC")

    def permission_request(self, user):
        request = self.factory.get("/")
        request.user = user
        return request

    def test_only_dispatch_and_admin_can_dispatch(self):
        permission = CanDispatch()
        self.assertTrue(permission.has_permission(
            self.permission_request(self.admin), None
        ))
        self.assertTrue(permission.has_permission(
            self.permission_request(self.dispatcher), None
        ))
        self.assertFalse(permission.has_permission(
            self.permission_request(self.crm), None
        ))
        self.assertFalse(permission.has_permission(
            self.permission_request(self.account), None
        ))

    def test_sampling_report_only_admin_and_crm(self):
        permission = CanViewSamplingReport()
        self.assertTrue(permission.has_permission(
            self.permission_request(self.admin), None
        ))
        self.assertTrue(permission.has_permission(
            self.permission_request(self.crm), None
        ))
        self.assertFalse(permission.has_permission(
            self.permission_request(self.dispatcher), None
        ))
        self.assertFalse(permission.has_permission(
            self.permission_request(self.account), None
        ))


class DispatchWorkflowTests(FGIMSTestBase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.admin = self.make_user("9000000021", "ADMIN")
        self.crm = self.make_user("9000000022", "CRM", name="Test CRM")
        self.dispatcher = self.make_user("9000000023", "DIS", name="Dispatch User")
        self.ss = self.make_user(
            "9000000024", "SS", name="Test SS", party_name="Test Party"
        )
        self.product = Product.objects.create(
            product_id=987655,
            product_name="Dispatch Test Product",
        )
        self.location = IMSLocation.objects.create(
            name="Dispatch Test Location",
            created_by=self.admin,
        )
        self.ss_order = SSOrder.objects.create(
            ss_user=self.ss,
            assigned_crm=self.crm,
        )
        self.verified_order = CRMVerifiedOrder.objects.create(
            original_order=self.ss_order,
            crm_user=self.crm,
            status="APPROVED",
            punched=True,
        )
        self.item = CRMVerifiedOrderItem.objects.create(
            crm_order=self.verified_order,
            product=self.product,
            quantity=10,
        )

    def dispatch_payload(self, quantity=4):
        return {
            "crm_order_id": self.verified_order.pk,
            "location_id": self.location.pk,
            "items": [
                {
                    "crm_order_item_id": self.item.pk,
                    "quantity": quantity,
                }
            ],
        }

    def test_crm_cannot_create_dispatch(self):
        request = self.factory.post(
            "/api/fg-ims/dispatches/create/",
            self.dispatch_payload(),
            format="json",
        )
        force_authenticate(request, user=self.crm)
        response = DispatchCreateView.as_view()(request)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(IMSDispatchItem.objects.count(), 0)

    def test_dispatch_user_selects_location_and_partial_dispatch_is_supported(self):
        request = self.factory.post(
            "/api/fg-ims/dispatches/create/",
            self.dispatch_payload(quantity=4),
            format="json",
        )
        force_authenticate(request, user=self.dispatcher)
        response = DispatchCreateView.as_view()(request)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["location"], self.location.pk)
        self.assertEqual(IMSDispatchItem.objects.get().quantity, 4)

        balance = IMSStockBalance.objects.get(
            product=self.product, location=self.location
        )
        self.assertEqual(balance.quantity, -4)

    def test_dispatch_rejects_quantity_above_pending(self):
        request = self.factory.post(
            "/api/fg-ims/dispatches/create/",
            self.dispatch_payload(quantity=11),
            format="json",
        )
        force_authenticate(request, user=self.dispatcher)
        response = DispatchCreateView.as_view()(request)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(IMSDispatchItem.objects.count(), 0)

    def test_sampling_report_denies_dispatch_role(self):
        request = self.factory.get("/api/fg-ims/sampling/report/")
        force_authenticate(request, user=self.dispatcher)
        response = sampling_report(request)
        self.assertEqual(response.status_code, 403)
