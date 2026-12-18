from rest_framework.permissions import BasePermission


def is_admin(user):
    return bool(user and user.is_authenticated and (
        getattr(user, "role", None) == "ADMIN" or user.is_superuser
    ))


def active_membership(user, team=None):
    from .models import DocumentTeamMembership
    qs = DocumentTeamMembership.objects.filter(user=user, is_active=True)
    if team:
        qs = qs.filter(team=team)
    return qs


def is_account_member(user):
    return active_membership(user, "ACCOUNT").exists()


def is_account_head(user):
    return active_membership(user, "ACCOUNT").filter(is_account_head=True).exists()


def can_view_document(user, document):
    if is_admin(user) or is_account_member(user):
        return True
    return active_membership(user, document.team).exists()


class IsDocumentAccountHeadOrAdmin(BasePermission):
    def has_permission(self, request, view):
        return is_admin(request.user) or is_account_head(request.user)
