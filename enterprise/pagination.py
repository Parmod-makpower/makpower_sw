from rest_framework.pagination import PageNumberPagination


class EnterprisePageNumberPagination(PageNumberPagination):
    """Consistent bounded pagination for Enterprise list/report endpoints."""

    page_size = 50
    page_size_query_param = "page_size"
    page_query_param = "page"
    max_page_size = 200
