from rest_framework.permissions import BasePermission, IsAuthenticated

ADMIN_ROLES = {"ADMIN"}
DISPATCH_ROLES = {"DIS", "ADMIN"}
REPORT_ROLES = {"ADMIN", "CRM", "DIS", "AC", "PUR", "RW", "REJ"}


def is_admin(user):
    return bool(
        user
        and user.is_authenticated
        and (user.is_superuser or user.role in ADMIN_ROLES)
    )


class IsFGIMSUser(IsAuthenticated, BasePermission):
    """Authenticated roles permitted to use the FG IMS module."""

    def has_permission(self, request, view):
        return bool(
            super().has_permission(request, view)
            and (
                is_admin(request.user)
                or getattr(request.user, "role", None) in REPORT_ROLES
            )
        )


class IsFGIMSAdmin(IsAuthenticated, BasePermission):
    def has_permission(self, request, view):
        return bool(super().has_permission(request, view) and is_admin(request.user))


class CanDispatch(IsAuthenticated, BasePermission):
    """Only DIS and ADMIN may access pending orders or create dispatches."""

    def has_permission(self, request, view):
        return bool(
            super().has_permission(request, view)
            and (
                is_admin(request.user)
                or getattr(request.user, "role", None) in DISPATCH_ROLES
            )
        )


class CanViewSamplingReport(IsAuthenticated, BasePermission):
    """Sampling report is visible only to ADMIN and CRM."""

    def has_permission(self, request, view):
        return bool(
            super().has_permission(request, view)
            and (
                is_admin(request.user)
                or getattr(request.user, "role", None) == "CRM"
            )
        )
