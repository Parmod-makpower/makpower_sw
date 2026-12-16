# import pandas as pd
# import openpyxl
# from openpyxl.utils import get_column_letter
# from rest_framework import viewsets
# from rest_framework.views import APIView
# from rest_framework.pagination import PageNumberPagination
# from rest_framework import status
# from rest_framework.response import Response
# from django.http import HttpResponse
# from rest_framework.decorators import api_view
# from django.db import transaction
# from rest_framework.permissions import IsAuthenticated
# from accounts.permissions import IsCRMOrAdmin
# from django.db import transaction
# from django.db.models import Q

# from rest_framework.decorators import action
# from rest_framework.parsers import MultiPartParser
# from orders.models import  PendingOrderItemSnapshot, CRMVerifiedOrderItem
# from .models import (
#     Product,
#     SaleName,
#     Scheme,
#     ProductPriceHistory,
# )

# from .serializers import (
#     ProductSerializer,
#     SaleNameSerializer,
#     SchemeSerializer,
#     ProductWithSaleNameSerializer,
#     BulkPriceUpdateSerializer,
#     ProductPriceHistorySerializer,
# )



# class ProductViewSet(viewsets.ModelViewSet):
#     queryset = Product.objects.all().order_by('product_id')
#     serializer_class = ProductSerializer
#     lookup_field = 'product_id'

#     @action(detail=True, methods=['post'], parser_classes=[MultiPartParser])
#     def upload_image(self, request, product_id=None):
#         product = self.get_object()
#         image_file = request.FILES.get('image')
#         if not image_file:
#             return Response({"error": "No image provided"}, status=400)
#         product.image = image_file
#         product.save()
#         return Response({'status': 'image uploaded', 'url': product.image.url})

#     @action(detail=True, methods=['post'], parser_classes=[MultiPartParser])
#     def upload_image2(self, request, product_id=None):
#         product = self.get_object()
#         image_file = request.FILES.get('image2')
#         if not image_file:
#             return Response({"error": "No image2 provided"}, status=400)
#         product.image2 = image_file
#         product.save()
#         return Response({'status': 'image2 uploaded', 'url': product.image2.url})


# class ProductBulkTemplateDownload(APIView):
#     def get(self, request):
#         # Template columns
#         columns = ["product_id", "product_name", "sub_category", "cartoon_size", "guarantee", "mah", "product_type", "price", "ds_price","dlr_price", "moq", "quantity_type", "rack_no"]
#         df = pd.DataFrame(columns=columns)

#         # Excel response
#         response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
#         response['Content-Disposition'] = 'attachment; filename="product_template.xlsx"'
#         df.to_excel(response, index=False)
#         return response

# class ProductBulkUpload(APIView):
#     parser_classes = [MultiPartParser]

#     def post(self, request):
#         file = request.FILES.get("file")
#         if not file:
#             return Response({"error": "No file uploaded"}, status=status.HTTP_400_BAD_REQUEST)

#         try:
#             df = pd.read_excel(file)

#             # product_id always required
#             if "product_id" not in df.columns:
#                 return Response({"error": "product_id is required"}, status=400)

#             # allowed fields to update
#             updatable_fields = {
#                 "product_name",
#                 "sub_category",
#                 "cartoon_size",
#                 "guarantee",
#                 "mah",
#                 "product_type",
#                 "price",
#                 "ds_price",
#                 "dlr_price",
#                 "moq",
#                 "quantity_type",
#                 "rack_no",
#             }

#             created_count = 0
#             updated_count = 0

#             for _, row in df.iterrows():
#                 pid = row["product_id"]

#                 # check product
#                 try:
#                     product = Product.objects.get(product_id=pid)
#                     created = False
#                 except Product.DoesNotExist:
#                     product = Product(product_id=pid)
#                     created = True

#                 # LOOP ONLY COLUMNS PRESENT IN EXCEL
#                 for col in df.columns:
#                     if col == "product_id":
#                         continue

#                     if col not in updatable_fields:
#                         continue

#                     value = row[col]

#                     # cartoon_size special cleaning
#                     if col == "cartoon_size":
#                         if pd.notnull(value):
#                             if isinstance(value, float) and value.is_integer():
#                                 value = str(int(value))
#                             else:
#                                 value = str(value)
#                         else:
#                             value = None

#                     # price → convert to string always
#                     elif col == "price":
#                         value = str(value) if pd.notnull(value) else None

#                     # moq → int if number
#                     elif col == "moq":
#                         value = int(value) if pd.notnull(value) else None

#                     # normal fields → ignore NaN
#                     elif pd.isna(value):
#                         value = None

#                     setattr(product, col, value)

#                 product.save()

#                 if created:
#                     created_count += 1
#                 else:
#                     updated_count += 1

#             return Response({
#                 "message": "Bulk upload completed",
#                 "created": created_count,
#                 "updated": updated_count
#             })

#         except Exception as e:
#             return Response({"error": str(e)}, status=400)


# # =========================================================
# # PRICE MANAGEMENT - BULK PRICE UPDATE
# # =========================================================

# # =========================================================
# # PRICE MANAGEMENT - BULK PRICE UPDATE
# # =========================================================

# class BulkPriceUpdateView(APIView):
#     permission_classes = [IsAuthenticated, IsCRMOrAdmin]

#     def post(self, request):
#         serializer = BulkPriceUpdateSerializer(
#             data=request.data
#         )

#         if not serializer.is_valid():
#             return Response(
#                 serializer.errors,
#                 status=status.HTTP_400_BAD_REQUEST
#             )

#         validated_data = serializer.validated_data

#         items = validated_data["items"]
#         applicable_from = validated_data["applicable_from"]
#         reason = validated_data.get("reason")

#         product_ids = [
#             item["product_id"]
#             for item in items
#         ]

#         updated_products = []
#         history_created = 0
#         unchanged_products = []

#         try:
#             with transaction.atomic():

#                 products = (
#                     Product.objects
#                     .select_for_update()
#                     .filter(
#                         product_id__in=product_ids
#                     )
#                 )

#                 product_map = {
#                     product.product_id: product
#                     for product in products
#                 }

#                 missing_ids = [
#                     product_id
#                     for product_id in product_ids
#                     if product_id not in product_map
#                 ]

#                 if missing_ids:
#                     return Response(
#                         {
#                             "error": (
#                                 "Some products were not found."
#                             ),
#                             "missing_product_ids": missing_ids,
#                         },
#                         status=status.HTTP_400_BAD_REQUEST
#                     )

#                 # -------------------------------------------------
#                 # UPDATE EACH PRODUCT
#                 # -------------------------------------------------

#                 for item in items:

#                     product_id = item["product_id"]

#                     product = product_map[
#                         product_id
#                     ]

#                     old_price = product.price
#                     old_ds_price = product.ds_price
#                     old_dlr_price = product.dlr_price

#                     # -------------------------------------------------
#                     # KEEP OLD VALUE IF FIELD NOT PROVIDED
#                     # -------------------------------------------------

#                     new_price = (
#                         item["new_price"]
#                         if "new_price" in item
#                         else old_price
#                     )

#                     new_ds_price = (
#                         item["new_ds_price"]
#                         if "new_ds_price" in item
#                         else old_ds_price
#                     )

#                     new_dlr_price = (
#                         item["new_dlr_price"]
#                         if "new_dlr_price" in item
#                         else old_dlr_price
#                     )

#                     # -------------------------------------------------
#                     # BLANK → NONE
#                     # -------------------------------------------------

#                     if new_price == "":
#                         new_price = None

#                     if new_ds_price == "":
#                         new_ds_price = None

#                     if new_dlr_price == "":
#                         new_dlr_price = None

#                     # -------------------------------------------------
#                     # NO ACTUAL CHANGE
#                     # -------------------------------------------------

#                     if (
#                         old_price == new_price
#                         and
#                         old_ds_price == new_ds_price
#                         and
#                         old_dlr_price == new_dlr_price
#                     ):
#                         unchanged_products.append(
#                             product_id
#                         )
#                         continue

#                     # -------------------------------------------------
#                     # CREATE PRICE HISTORY
#                     # -------------------------------------------------

#                     ProductPriceHistory.objects.create(
#                         product=product,

#                         old_price=old_price,
#                         new_price=new_price,

#                         old_ds_price=old_ds_price,
#                         new_ds_price=new_ds_price,

#                         old_dlr_price=old_dlr_price,
#                         new_dlr_price=new_dlr_price,

#                         changed_by=request.user,

#                         applicable_from=applicable_from,

#                         reason=reason,
#                     )

#                     # -------------------------------------------------
#                     # UPDATE LIVE PRODUCT
#                     # -------------------------------------------------

#                     product.price = new_price
#                     product.ds_price = new_ds_price
#                     product.dlr_price = new_dlr_price

#                     product.save(
#                         update_fields=[
#                             "price",
#                             "ds_price",
#                             "dlr_price",
#                         ]
#                     )

#                     # -------------------------------------------------
#                     # RESPONSE DATA
#                     # -------------------------------------------------

#                     updated_products.append(
#                         {
#                             "product_id":
#                                 product.product_id,

#                             "old_price":
#                                 old_price,

#                             "new_price":
#                                 new_price,

#                             "old_ds_price":
#                                 old_ds_price,

#                             "new_ds_price":
#                                 new_ds_price,

#                             "old_dlr_price":
#                                 old_dlr_price,

#                             "new_dlr_price":
#                                 new_dlr_price,
#                         }
#                     )

#                     history_created += 1

#             # =========================================================
#             # SUCCESS RESPONSE
#             # =========================================================

#             return Response(
#                 {
#                     "message": (
#                         "Price update completed successfully."
#                     ),

#                     "updated_count":
#                         len(updated_products),

#                     "history_created":
#                         history_created,

#                     "unchanged_count":
#                         len(unchanged_products),

#                     "updated_products":
#                         updated_products,

#                     "unchanged_product_ids":
#                         unchanged_products,

#                     "applicable_from":
#                         applicable_from,

#                     "changed_by":
#                         request.user.user_id,
#                 },
#                 status=status.HTTP_200_OK
#             )

#         except Exception as e:

#             return Response(
#                 {
#                     "error":
#                         "Price update failed.",

#                     "detail":
#                         str(e),
#                 },
#                 status=status.HTTP_400_BAD_REQUEST
#             )

# # =========================================================
# # PRICE HISTORY
# # =========================================================

# class ProductPriceHistoryListView(APIView):
#     permission_classes = [IsAuthenticated, IsCRMOrAdmin]

#     def get(self, request):

#         product_id = request.query_params.get(
#             "product_id"
#         )

#         search = request.query_params.get(
#             "search",
#             ""
#         ).strip()

#         history = (
#             ProductPriceHistory.objects
#             .select_related(
#                 "product",
#                 "changed_by"
#             )
#             .order_by("-changed_at")
#         )

#         # -------------------------------------------------
#         # PRODUCT FILTER
#         # -------------------------------------------------

#         if product_id:
#             history = history.filter(
#                 product__product_id=product_id
#             )

#         # -------------------------------------------------
#         # SEARCH
#         # -------------------------------------------------

#         if search:
#             history = history.filter(
#                 Q(
#                     product__product_name__icontains=search
#                 )
#                 |
#                 Q(
#                     product__product_id__icontains=search
#                 )
#                 |
#                 Q(
#                     changed_by__user_id__icontains=search
#                 )
#                 |
#                 Q(
#                     changed_by__name__icontains=search
#                 )
#             )

#         serializer = ProductPriceHistorySerializer(
#             history,
#             many=True
#         )

#         return Response(
#             serializer.data,
#             status=status.HTTP_200_OK
#         )

# class SaleNamePagination(PageNumberPagination):
#     page_size = 10  # default
#     page_size_query_param = 'page_size'


# class SaleNameViewSet(viewsets.ModelViewSet):
#     queryset = SaleName.objects.select_related('product').all().order_by('product_id')
#     serializer_class = SaleNameSerializer
#     pagination_class = SaleNamePagination

#     def get_queryset(self):
#         queryset = super().get_queryset()
#         product_id = self.request.query_params.get('product_id')  # ← छोटा bug था '-product_id'
#         if product_id:
#             queryset = queryset.filter(product__product_id=product_id)
#         return queryset

#     @action(detail=False, methods=['delete'], url_path='delete-by-product/(?P<product_id>[^/.]+)')
#     def delete_by_product(self, request, product_id=None):
#         count, _ = SaleName.objects.filter(product__product_id=product_id).delete()
#         return Response({"message": f"{count} sale names deleted successfully."}, status=status.HTTP_200_OK)

#     # 🆕 Delete All SaleNames
#     @action(detail=False, methods=['delete'], url_path='delete-all')
#     def delete_all(self, request):
#         count, _ = SaleName.objects.all().delete()
#         return Response({"message": f"{count} sale names deleted successfully."}, status=status.HTTP_200_OK)


# class SaleNameBulkUploadView(APIView):
#     def post(self, request):
#         file = request.FILES.get("file")
#         if not file:
#             return Response({"error": "No file uploaded."}, status=400)

#         try:
#             df = pd.read_excel(file) if file.name.endswith(".xlsx") else pd.read_csv(file)
#             if not {"product_id", "sale_name"}.issubset(df.columns):
#                 return Response({"error": "File must contain 'product_id' and 'sale_name' columns"}, status=400)

#             skipped_ids = []
#             saved_count = 0

#             with transaction.atomic():
#                 for _, row in df.iterrows():
#                     product_id = row.get("product_id")
#                     sale_name = row.get("sale_name")

#                     if pd.isna(product_id) or str(product_id).strip() == "":
#                         skipped_ids.append("Missing")
#                         continue

#                     product = Product.objects.filter(product_id=product_id).first()
#                     if product:
#                         SaleName.objects.create(product=product, sale_name=sale_name)
#                         saved_count += 1
#                     else:
#                         skipped_ids.append(str(product_id))

#             return Response({
#                 "message": f"{saved_count} sale names uploaded successfully.",
#                 "skipped_ids": skipped_ids,
#                 "skipped_count": len(skipped_ids)
#             }, status=201)

#         except Exception as e:
#             return Response({"error": str(e)}, status=500)


# class SchemeViewSet(viewsets.ModelViewSet):
#     queryset = Scheme.objects.all().order_by('-id')
#     serializer_class = SchemeSerializer
#     permission_classes = [IsAuthenticated]


# @api_view(['GET'])
# def get_all_products_with_salenames(request):
#     products = Product.objects.prefetch_related('sale_names').order_by('product_id')
    
#     serializer = ProductWithSaleNameSerializer(products, many=True, context={"request": request})
    
#     return Response(serializer.data)


# @api_view(['GET'])
# def get_virtual_stock(request):
#     products = Product.objects.values("product_id", "virtual_stock")
#     return Response(products)

# @api_view(['GET'])
# def get_mumbai_stock(request):
#     products = Product.objects.values("product_id", "mumbai_stock")
#     return Response(products)

# @api_view(['GET'])
# def get_inactive_products(request):
#     products = Product.objects.filter(is_active=False).prefetch_related('sale_names').order_by('product_id')
#     serializer = ProductWithSaleNameSerializer(products, many=True)
#     return Response(serializer.data)


# @api_view(["GET"])
# def export_products_excel(request):
#     # ✅ Workbook create
#     wb = openpyxl.Workbook()
#     ws = wb.active
#     ws.title = "Products"

#     # ✅ Columns (same order you requested)
#     columns = [
#         "Product_id",
#         "Sub_category",
#         "Product_name",
#         "Cartoon",
#         "Guarantee",
#         "Price",
#         "ds_price",
#         "MAH",
#         "MOQ",
#         "quantity_type",
#         "Rack",
#         "Active"
#     ]

#     ws.append(columns)

#     # ✅ Add product rows
#     for p in Product.objects.all().order_by("product_id"):
#         ws.append([
#             p.product_id,
#             p.sub_category or "",
#             p.product_name,
#             p.cartoon_size or "",
#             p.guarantee or "",
#             p.price or "",
#             p.ds_price or "",
#             p.mah or "",
#             p.moq or "",
#             p.quantity_type or "",
#             p.rack_no or "",
#             "Yes" if p.is_active else "No",
#         ])

#     # ✅ Set column width auto-adjust (optional but professional)
#     for column_cells in ws.columns:
#         length = max(len(str(cell.value)) for cell in column_cells)
#         ws.column_dimensions[get_column_letter(column_cells[0].column)].width = length + 2

#     # ✅ Prepare response
#     response = HttpResponse(
#         content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
#     )
#     response["Content-Disposition"] = 'attachment; filename="products.xlsx"'

#     wb.save(response)
#     return response



# class ProductUsageReportView(APIView):
#     def get(self, request, product_id):
#         try:
#             product = Product.objects.get(product_id=product_id)

#             # ============================================================
#             # STOCK
#             # ============================================================

#             live_stock = product.live_stock or 0
#             virtual_stock = product.virtual_stock or 0

#             # ============================================================
#             # PENDING ORDERS
#             # ALL PendingOrderItemSnapshot records
#             # ============================================================

#             pending_items = (
#                 PendingOrderItemSnapshot.objects
#                 .filter(product=product)
#                 .select_related(
#                     "order",
#                     "order__ss_user",
#                 )
#                 .order_by("-created_at", "-id")
#             )

#             pending_list = [
#                 {
#                     "order_id": item.order.order_id,
#                     "party": getattr(
#                         item.order.ss_user,
#                         "party_name",
#                         "",
#                     ),
#                     "quantity": item.quantity,
#                     "order_date": item.order.created_at,
#                 }
#                 for item in pending_items
#             ]

#             # ============================================================
#             # CRM VERIFICATION HISTORY
#             # ONLY LATEST 10
#             # ============================================================

#             crm_items = (
#                 CRMVerifiedOrderItem.objects
#                 .filter(product=product)
#                 .select_related(
#                     "crm_order",
#                     "crm_order__original_order",
#                     "crm_order__crm_user",
#                 )
#                 .order_by(
#                     "-crm_order__verified_at",
#                     "-id",
#                 )[:10]
#             )

#             crm_history = [
#                 {
#                     "order_id": item.crm_order.original_order.order_id,
#                     "crm_status": item.crm_order.status,
#                     "approved_qty": item.quantity,
#                     "is_rejected": item.is_rejected,
#                     "verified_by": (
#                         getattr(
#                             item.crm_order.crm_user,
#                             "name",
#                             None,
#                         )
#                         or getattr(
#                             item.crm_order.crm_user,
#                             "username",
#                             "",
#                         )
#                         or ""
#                     ),
#                     "verified_at": item.crm_order.verified_at,
#                 }
#                 for item in crm_items
#             ]

#             # ============================================================
#             # RESPONSE
#             # ============================================================

#             return Response(
#                 {
#                     "product_name": product.product_name,
#                     "product_id": product.product_id,
#                     "live_stock": live_stock,
#                     "virtual_stock": virtual_stock,

#                     # ALL pending records
#                     "pending_orders": pending_list,

#                     # ONLY latest 10 CRM records
#                     "crm_history": crm_history,
#                 },
#                 status=status.HTTP_200_OK,
#             )

#         except Product.DoesNotExist:
#             return Response(
#                 {
#                     "error": "Product not found",
#                 },
#                 status=status.HTTP_404_NOT_FOUND,
#             )









import pandas as pd
import openpyxl
from openpyxl.utils import get_column_letter
from rest_framework import viewsets
from rest_framework.views import APIView
from rest_framework.pagination import PageNumberPagination
from rest_framework import status
from rest_framework.response import Response
from django.http import HttpResponse
from rest_framework.decorators import api_view, permission_classes
from django.db import transaction
from rest_framework.permissions import IsAuthenticated
from rest_framework.exceptions import PermissionDenied
from accounts.permissions import IsCRMOrAdmin
from django.db import transaction
from django.db.models import Q

from rest_framework.decorators import action
from rest_framework.parsers import MultiPartParser
from orders.models import  PendingOrderItemSnapshot, CRMVerifiedOrderItem
from .models import (
    Product,
    SaleName,
    Scheme,
    ProductPriceHistory,
    ProductAuditLog,
)

from .permissions import IsMakpowerAdmin

from .serializers import (
    ProductSerializer,
    SaleNameSerializer,
    SchemeSerializer,
    ProductWithSaleNameSerializer,
    BulkPriceUpdateSerializer,
    ProductPriceHistorySerializer,
    ProductAuditLogSerializer,
)



class ProductViewSet(viewsets.ModelViewSet):
    queryset = Product.objects.all().order_by('product_id')
    serializer_class = ProductSerializer
    lookup_field = 'product_id'
    permission_classes = [IsAuthenticated, IsMakpowerAdmin]

    AUDIT_FIELDS = (
        "product_name", "sub_category", "cartoon_size", "mah",
        "product_type", "guarantee", "price", "ds_price", "dlr_price",
        "moq", "live_stock", "virtual_stock", "mumbai_stock",
        "quantity_type", "rack_no", "is_active",
        "show_to_ss", "show_to_ds", "show_to_dlr", "image", "image2",
    )

    def _snapshot(self, product):
        snapshot = {field: getattr(product, field) for field in self.AUDIT_FIELDS}
        for image_field in ("image", "image2"):
            value = snapshot.get(image_field)
            snapshot[image_field] = str(value) if value else None
        return snapshot

    def perform_create(self, serializer):
        product = serializer.save()
        after = self._snapshot(product)
        ProductAuditLog.objects.create(
            product=product, action="CREATED",
            changed_fields=list(after.keys()), before_data={},
            after_data=after, changed_by=self.request.user,
        )

    def perform_update(self, serializer):
        instance = self.get_object()
        before = self._snapshot(instance)
        product = serializer.save()
        after = self._snapshot(product)
        changed = [key for key in self.AUDIT_FIELDS if before.get(key) != after.get(key)]
        if changed:
            ProductAuditLog.objects.create(
                product=product, action="UPDATED", changed_fields=changed,
                before_data={key: before[key] for key in changed},
                after_data={key: after[key] for key in changed},
                changed_by=self.request.user,
            )

    def perform_destroy(self, instance):
        # Never physically delete products: order/report foreign keys must remain valid.
        if instance.is_active:
            before = self._snapshot(instance)
            instance.is_active = False
            instance.save(update_fields=["is_active"])
            ProductAuditLog.objects.create(
                product=instance, action="DISCONTINUED",
                changed_fields=["is_active"],
                before_data={"is_active": before["is_active"]},
                after_data={"is_active": False},
                changed_by=self.request.user,
            )

    @action(detail=True, methods=["get"], url_path="history")
    def history(self, request, product_id=None):
        product = self.get_object()
        logs = (ProductAuditLog.objects
                .filter(product=product)
                .select_related("changed_by")[:100])
        return Response(ProductAuditLogSerializer(logs, many=True).data)

    @action(detail=True, methods=['post'], parser_classes=[MultiPartParser])
    def upload_image(self, request, product_id=None):
        product = self.get_object()
        image_file = request.FILES.get('image')
        if not image_file:
            return Response({"error": "No image provided"}, status=400)
        old_value = str(product.image) if product.image else None
        product.image = image_file
        product.save(update_fields=["image"])
        ProductAuditLog.objects.create(
            product=product, action="IMAGE_UPDATED",
            changed_fields=["image"], before_data={"image": old_value},
            after_data={"image": str(product.image)}, changed_by=request.user,
        )
        return Response({'status': 'image uploaded', 'url': product.image.url})

    @action(detail=True, methods=['post'], parser_classes=[MultiPartParser])
    def upload_image2(self, request, product_id=None):
        product = self.get_object()
        image_file = request.FILES.get('image2')
        if not image_file:
            return Response({"error": "No image2 provided"}, status=400)
        old_value = str(product.image2) if product.image2 else None
        product.image2 = image_file
        product.save(update_fields=["image2"])
        ProductAuditLog.objects.create(
            product=product, action="IMAGE_UPDATED",
            changed_fields=["image2"], before_data={"image2": old_value},
            after_data={"image2": str(product.image2)}, changed_by=request.user,
        )
        return Response({'status': 'image2 uploaded', 'url': product.image2.url})


class ProductBulkTemplateDownload(APIView):
    permission_classes = [IsAuthenticated, IsMakpowerAdmin]
    def get(self, request):
        # Template columns
        columns = ["product_id", "product_name", "sub_category", "cartoon_size", "guarantee", "mah", "product_type", "price", "ds_price", "dlr_price", "moq", "quantity_type", "rack_no", "show_to_ss", "show_to_ds", "show_to_dlr"]
        df = pd.DataFrame(columns=columns)

        # Excel response
        response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response['Content-Disposition'] = 'attachment; filename="product_template.xlsx"'
        df.to_excel(response, index=False)
        return response

class ProductBulkUpload(APIView):
    permission_classes = [IsAuthenticated, IsMakpowerAdmin]
    parser_classes = [MultiPartParser]

    def post(self, request):
        file = request.FILES.get("file")
        if not file:
            return Response({"error": "No file uploaded"}, status=status.HTTP_400_BAD_REQUEST)

        try:
            df = pd.read_excel(file)

            # product_id always required
            if "product_id" not in df.columns:
                return Response({"error": "product_id is required"}, status=400)

            # allowed fields to update
            updatable_fields = {
                "product_name",
                "sub_category",
                "cartoon_size",
                "guarantee",
                "mah",
                "product_type",
                "price",
                "ds_price",
                "dlr_price",
                "moq",
                "quantity_type",
                "rack_no",
                "show_to_ss",
                "show_to_ds",
                "show_to_dlr",
            }

            created_count = 0
            updated_count = 0

            for _, row in df.iterrows():
                pid = row["product_id"]

                # check product
                try:
                    product = Product.objects.get(product_id=pid)
                    created = False
                except Product.DoesNotExist:
                    product = Product(product_id=pid)
                    created = True

                audit_fields = [
                    "product_name", "sub_category", "cartoon_size", "guarantee",
                    "mah", "product_type", "price", "ds_price", "dlr_price",
                    "moq", "quantity_type", "rack_no", "show_to_ss",
                    "show_to_ds", "show_to_dlr",
                ]
                before_data = (
                    {field: getattr(product, field) for field in audit_fields}
                    if not created else {}
                )

                # LOOP ONLY COLUMNS PRESENT IN EXCEL
                for col in df.columns:
                    if col == "product_id":
                        continue

                    if col not in updatable_fields:
                        continue

                    value = row[col]

                    # cartoon_size special cleaning
                    if col == "cartoon_size":
                        if pd.notnull(value):
                            if isinstance(value, float) and value.is_integer():
                                value = str(int(value))
                            else:
                                value = str(value)
                        else:
                            value = None

                    # price → convert to string always
                    elif col == "price":
                        value = str(value) if pd.notnull(value) else None

                    # moq → int if number
                    elif col == "moq":
                        value = int(value) if pd.notnull(value) else None

                    elif col in {"show_to_ss", "show_to_ds", "show_to_dlr"}:
                        if pd.isna(value):
                            continue
                        if isinstance(value, str):
                            value = value.strip().lower() in {"1", "true", "yes", "y", "on"}
                        else:
                            value = bool(value)

                    # normal fields → ignore NaN
                    elif pd.isna(value):
                        continue

                    setattr(product, col, value)

                product.save()
                after_data = {field: getattr(product, field) for field in audit_fields}
                changed_fields = (
                    list(after_data.keys()) if created else
                    [field for field in audit_fields if before_data.get(field) != after_data.get(field)]
                )
                if changed_fields:
                    ProductAuditLog.objects.create(
                        product=product,
                        action="CREATED" if created else "BULK_UPDATED",
                        changed_fields=changed_fields,
                        before_data={field: before_data.get(field) for field in changed_fields},
                        after_data={field: after_data.get(field) for field in changed_fields},
                        changed_by=request.user,
                    )

                if created:
                    created_count += 1
                else:
                    updated_count += 1

            return Response({
                "message": "Bulk upload completed",
                "created": created_count,
                "updated": updated_count
            })

        except Exception as e:
            return Response({"error": str(e)}, status=400)


# =========================================================
# PRICE MANAGEMENT - BULK PRICE UPDATE
# =========================================================

# =========================================================
# PRICE MANAGEMENT - BULK PRICE UPDATE
# =========================================================

class BulkPriceUpdateView(APIView):
    permission_classes = [IsAuthenticated, IsCRMOrAdmin]

    def post(self, request):
        serializer = BulkPriceUpdateSerializer(
            data=request.data
        )

        if not serializer.is_valid():
            return Response(
                serializer.errors,
                status=status.HTTP_400_BAD_REQUEST
            )

        validated_data = serializer.validated_data

        items = validated_data["items"]
        applicable_from = validated_data["applicable_from"]
        reason = validated_data.get("reason")

        product_ids = [
            item["product_id"]
            for item in items
        ]

        updated_products = []
        history_created = 0
        unchanged_products = []

        try:
            with transaction.atomic():

                products = (
                    Product.objects
                    .select_for_update()
                    .filter(
                        product_id__in=product_ids
                    )
                )

                product_map = {
                    product.product_id: product
                    for product in products
                }

                missing_ids = [
                    product_id
                    for product_id in product_ids
                    if product_id not in product_map
                ]

                if missing_ids:
                    return Response(
                        {
                            "error": (
                                "Some products were not found."
                            ),
                            "missing_product_ids": missing_ids,
                        },
                        status=status.HTTP_400_BAD_REQUEST
                    )

                # -------------------------------------------------
                # UPDATE EACH PRODUCT
                # -------------------------------------------------

                for item in items:

                    product_id = item["product_id"]

                    product = product_map[
                        product_id
                    ]

                    old_price = product.price
                    old_ds_price = product.ds_price
                    old_dlr_price = product.dlr_price

                    # -------------------------------------------------
                    # KEEP OLD VALUE IF FIELD NOT PROVIDED
                    # -------------------------------------------------

                    new_price = (
                        item["new_price"]
                        if "new_price" in item
                        else old_price
                    )

                    new_ds_price = (
                        item["new_ds_price"]
                        if "new_ds_price" in item
                        else old_ds_price
                    )

                    new_dlr_price = (
                        item["new_dlr_price"]
                        if "new_dlr_price" in item
                        else old_dlr_price
                    )

                    # -------------------------------------------------
                    # BLANK → NONE
                    # -------------------------------------------------

                    if new_price == "":
                        new_price = None

                    if new_ds_price == "":
                        new_ds_price = None

                    if new_dlr_price == "":
                        new_dlr_price = None

                    # -------------------------------------------------
                    # NO ACTUAL CHANGE
                    # -------------------------------------------------

                    if (
                        old_price == new_price
                        and
                        old_ds_price == new_ds_price
                        and
                        old_dlr_price == new_dlr_price
                    ):
                        unchanged_products.append(
                            product_id
                        )
                        continue

                    # -------------------------------------------------
                    # CREATE PRICE HISTORY
                    # -------------------------------------------------

                    ProductPriceHistory.objects.create(
                        product=product,

                        old_price=old_price,
                        new_price=new_price,

                        old_ds_price=old_ds_price,
                        new_ds_price=new_ds_price,

                        old_dlr_price=old_dlr_price,
                        new_dlr_price=new_dlr_price,

                        changed_by=request.user,

                        applicable_from=applicable_from,

                        reason=reason,
                    )

                    # -------------------------------------------------
                    # UPDATE LIVE PRODUCT
                    # -------------------------------------------------

                    product.price = new_price
                    product.ds_price = new_ds_price
                    product.dlr_price = new_dlr_price

                    product.save(
                        update_fields=[
                            "price",
                            "ds_price",
                            "dlr_price",
                        ]
                    )

                    price_changed_fields = []
                    before_price_data = {}
                    after_price_data = {}
                    for field, old_value, new_value in (
                        ("price", old_price, new_price),
                        ("ds_price", old_ds_price, new_ds_price),
                        ("dlr_price", old_dlr_price, new_dlr_price),
                    ):
                        if old_value != new_value:
                            price_changed_fields.append(field)
                            before_price_data[field] = old_value
                            after_price_data[field] = new_value

                    ProductAuditLog.objects.create(
                        product=product, action="PRICE_UPDATED",
                        changed_fields=price_changed_fields,
                        before_data=before_price_data,
                        after_data=after_price_data,
                        changed_by=request.user,
                    )

                    # -------------------------------------------------
                    # RESPONSE DATA
                    # -------------------------------------------------

                    updated_products.append(
                        {
                            "product_id":
                                product.product_id,

                            "old_price":
                                old_price,

                            "new_price":
                                new_price,

                            "old_ds_price":
                                old_ds_price,

                            "new_ds_price":
                                new_ds_price,

                            "old_dlr_price":
                                old_dlr_price,

                            "new_dlr_price":
                                new_dlr_price,
                        }
                    )

                    history_created += 1

            # =========================================================
            # SUCCESS RESPONSE
            # =========================================================

            return Response(
                {
                    "message": (
                        "Price update completed successfully."
                    ),

                    "updated_count":
                        len(updated_products),

                    "history_created":
                        history_created,

                    "unchanged_count":
                        len(unchanged_products),

                    "updated_products":
                        updated_products,

                    "unchanged_product_ids":
                        unchanged_products,

                    "applicable_from":
                        applicable_from,

                    "changed_by":
                        request.user.user_id,
                },
                status=status.HTTP_200_OK
            )

        except Exception as e:

            return Response(
                {
                    "error":
                        "Price update failed.",

                    "detail":
                        str(e),
                },
                status=status.HTTP_400_BAD_REQUEST
            )

# =========================================================
# PRICE HISTORY
# =========================================================

class ProductPriceHistoryListView(APIView):
    permission_classes = [IsAuthenticated, IsCRMOrAdmin]

    def get(self, request):

        product_id = request.query_params.get(
            "product_id"
        )

        search = request.query_params.get(
            "search",
            ""
        ).strip()

        history = (
            ProductPriceHistory.objects
            .select_related(
                "product",
                "changed_by"
            )
            .order_by("-changed_at")
        )

        # -------------------------------------------------
        # PRODUCT FILTER
        # -------------------------------------------------

        if product_id:
            history = history.filter(
                product__product_id=product_id
            )

        # -------------------------------------------------
        # SEARCH
        # -------------------------------------------------

        if search:
            history = history.filter(
                Q(
                    product__product_name__icontains=search
                )
                |
                Q(
                    product__product_id__icontains=search
                )
                |
                Q(
                    changed_by__user_id__icontains=search
                )
                |
                Q(
                    changed_by__name__icontains=search
                )
            )

        serializer = ProductPriceHistorySerializer(
            history,
            many=True
        )

        return Response(
            serializer.data,
            status=status.HTTP_200_OK
        )

class SaleNamePagination(PageNumberPagination):
    page_size = 10  # default
    page_size_query_param = 'page_size'


class SaleNameViewSet(viewsets.ModelViewSet):
    queryset = SaleName.objects.select_related('product').all().order_by('product_id')
    serializer_class = SaleNameSerializer
    pagination_class = SaleNamePagination

    def get_queryset(self):
        queryset = super().get_queryset()
        product_id = self.request.query_params.get('product_id')  # ← छोटा bug था '-product_id'
        if product_id:
            queryset = queryset.filter(product__product_id=product_id)
        return queryset

    @action(detail=False, methods=['delete'], url_path='delete-by-product/(?P<product_id>[^/.]+)')
    def delete_by_product(self, request, product_id=None):
        count, _ = SaleName.objects.filter(product__product_id=product_id).delete()
        return Response({"message": f"{count} sale names deleted successfully."}, status=status.HTTP_200_OK)

    # 🆕 Delete All SaleNames
    @action(detail=False, methods=['delete'], url_path='delete-all')
    def delete_all(self, request):
        count, _ = SaleName.objects.all().delete()
        return Response({"message": f"{count} sale names deleted successfully."}, status=status.HTTP_200_OK)


class SaleNameBulkUploadView(APIView):
    def post(self, request):
        file = request.FILES.get("file")
        if not file:
            return Response({"error": "No file uploaded."}, status=400)

        try:
            df = pd.read_excel(file) if file.name.endswith(".xlsx") else pd.read_csv(file)
            if not {"product_id", "sale_name"}.issubset(df.columns):
                return Response({"error": "File must contain 'product_id' and 'sale_name' columns"}, status=400)

            skipped_ids = []
            saved_count = 0

            with transaction.atomic():
                for _, row in df.iterrows():
                    product_id = row.get("product_id")
                    sale_name = row.get("sale_name")

                    if pd.isna(product_id) or str(product_id).strip() == "":
                        skipped_ids.append("Missing")
                        continue

                    product = Product.objects.filter(product_id=product_id).first()
                    if product:
                        SaleName.objects.create(product=product, sale_name=sale_name)
                        saved_count += 1
                    else:
                        skipped_ids.append(str(product_id))

            return Response({
                "message": f"{saved_count} sale names uploaded successfully.",
                "skipped_ids": skipped_ids,
                "skipped_count": len(skipped_ids)
            }, status=201)

        except Exception as e:
            return Response({"error": str(e)}, status=500)


class SchemeViewSet(viewsets.ModelViewSet):
    queryset = Scheme.objects.all().order_by('-id')
    serializer_class = SchemeSerializer
    permission_classes = [IsAuthenticated]



@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_all_products_with_salenames(request):
    role = getattr(request.user, "role", None)

    # CRM can see ALL products, including discontinued products.
    if role in ["CRM", "ADMIN"]:
        products = Product.objects.all()

    # Other roles see only active products.
    else:
        products = Product.objects.filter(is_active=True)

        if role == "SS":
            products = products.filter(show_to_ss=True)
        elif role == "DS":
            products = products.filter(show_to_ds=True)
        elif role == "ASM":
            products = products.filter(show_to_ss=True)
        elif role == "DLR":
            products = products.filter(show_to_dlr=True)

    products = products.prefetch_related(
        'sale_names'
    ).order_by('product_id')

    serializer = ProductWithSaleNameSerializer(
        products,
        many=True,
        context={"request": request}
    )

    return Response(serializer.data)



@api_view(['GET'])
def get_virtual_stock(request):
    products = Product.objects.values("product_id", "virtual_stock")
    return Response(products)

@api_view(['GET'])
def get_mumbai_stock(request):
    products = Product.objects.values("product_id", "mumbai_stock")
    return Response(products)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_inactive_products(request):
    role = getattr(request.user, "role", None)

    if not (
        request.user.is_superuser or
        role in ["ADMIN", "CRM"]
    ):
        return Response(
            {"error": "You do not have permission to view discontinued products."},
            status=403
        )

    products = Product.objects.filter(
        is_active=False
    ).prefetch_related(
        'sale_names'
    ).order_by('product_id')

    serializer = ProductWithSaleNameSerializer(
        products,
        many=True,
        context={"request": request}
    )

    return Response(serializer.data)



@api_view(["GET"])
def export_products_excel(request):
    # ✅ Workbook create
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Products"

    # ✅ Columns (same order you requested)
    columns = [
        "Product_id",
        "Sub_category",
        "Product_name",
        "Cartoon",
        "Guarantee",
        "Price",
        "ds_price",
        "MAH",
        "MOQ",
        "quantity_type",
        "Rack",
        "Active"
    ]

    ws.append(columns)

    # ✅ Add product rows
    for p in Product.objects.all().order_by("product_id"):
        ws.append([
            p.product_id,
            p.sub_category or "",
            p.product_name,
            p.cartoon_size or "",
            p.guarantee or "",
            p.price or "",
            p.ds_price or "",
            p.mah or "",
            p.moq or "",
            p.quantity_type or "",
            p.rack_no or "",
            "Yes" if p.is_active else "No",
        ])

    # ✅ Set column width auto-adjust (optional but professional)
    for column_cells in ws.columns:
        length = max(len(str(cell.value)) for cell in column_cells)
        ws.column_dimensions[get_column_letter(column_cells[0].column)].width = length + 2

    # ✅ Prepare response
    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    response["Content-Disposition"] = 'attachment; filename="products.xlsx"'

    wb.save(response)
    return response



class ProductUsageReportView(APIView):
    def get(self, request, product_id):
        try:
            product = Product.objects.get(product_id=product_id)

            # ============================================================
            # STOCK
            # ============================================================

            live_stock = product.live_stock or 0
            virtual_stock = product.virtual_stock or 0

            # ============================================================
            # PENDING ORDERS
            # ALL PendingOrderItemSnapshot records
            # ============================================================

            pending_items = (
                PendingOrderItemSnapshot.objects
                .filter(product=product)
                .select_related(
                    "order",
                    "order__ss_user",
                )
                .order_by("-created_at", "-id")
            )

            pending_list = [
                {
                    "order_id": item.order.order_id,
                    "party": getattr(
                        item.order.ss_user,
                        "party_name",
                        "",
                    ),
                    "quantity": item.quantity,
                    "order_date": item.order.created_at,
                }
                for item in pending_items
            ]

            # ============================================================
            # CRM VERIFICATION HISTORY
            # ONLY LATEST 10
            # ============================================================

            crm_items = (
                CRMVerifiedOrderItem.objects
                .filter(product=product)
                .select_related(
                    "crm_order",
                    "crm_order__original_order",
                    "crm_order__crm_user",
                )
                .order_by(
                    "-crm_order__verified_at",
                    "-id",
                )[:10]
            )

            crm_history = [
                {
                    "order_id": item.crm_order.original_order.order_id,
                    "crm_status": item.crm_order.status,
                    "approved_qty": item.quantity,
                    "is_rejected": item.is_rejected,
                    "verified_by": (
                        getattr(
                            item.crm_order.crm_user,
                            "name",
                            None,
                        )
                        or getattr(
                            item.crm_order.crm_user,
                            "username",
                            "",
                        )
                        or ""
                    ),
                    "verified_at": item.crm_order.verified_at,
                }
                for item in crm_items
            ]

            # ============================================================
            # RESPONSE
            # ============================================================

            return Response(
                {
                    "product_name": product.product_name,
                    "product_id": product.product_id,
                    "live_stock": live_stock,
                    "virtual_stock": virtual_stock,

                    # ALL pending records
                    "pending_orders": pending_list,

                    # ONLY latest 10 CRM records
                    "crm_history": crm_history,
                },
                status=status.HTTP_200_OK,
            )

        except Product.DoesNotExist:
            return Response(
                {
                    "error": "Product not found",
                },
                status=status.HTTP_404_NOT_FOUND,
            )

        