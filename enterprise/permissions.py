from rest_framework.permissions import BasePermission, IsAuthenticated


def is_enterprise_admin(user):
    return bool(
        user
        and user.is_authenticated
        and (getattr(user, "is_superuser", False) or getattr(user, "role", None) == "ADMIN")
    )


def is_enterprise_crm(user):
    return bool(
        user
        and user.is_authenticated
        and getattr(user, "role", None) == "CRM"
    )


class IsEnterpriseUser(IsAuthenticated, BasePermission):
    """Allows only Owner/Admin and CRM roles into Enterprise reporting."""

    def has_permission(self, request, view):
        return bool(
            super().has_permission(request, view)
            and (is_enterprise_admin(request.user) or is_enterprise_crm(request.user))
        )


class IsEnterpriseAdmin(IsAuthenticated, BasePermission):
    """Owner-only access for integration settings, sync controls and alerts."""

    def has_permission(self, request, view):
        return bool(super().has_permission(request, view) and is_enterprise_admin(request.user))
