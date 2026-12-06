from rest_framework.permissions import BasePermission


class IsMakpowerAdmin(BasePermission):
    """Allow product-master mutations only to authenticated ADMIN users."""

    def has_permission(self, request, view):
        user = request.user
        return bool(
            user and user.is_authenticated and
            (user.is_superuser or getattr(user, "role", None) == "ADMIN")
        )
