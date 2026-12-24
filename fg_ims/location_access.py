"""FG IMS user access configuration.

Add or change Dispatch user assignments here. User IDs not listed here do not
receive Dispatch access. ADMIN and the two authorized CRM users can choose both
locations.
"""

DISPATCH_USER_LOCATIONS = {
    "DIS0001": "Delhi",
    "DIS0002": "Mumbai",
}

DISPATCH_LOCATIONS = ("Delhi", "Mumbai")
DISPATCH_CRM_USER_IDS = {"CRM0001", "CRM0004"}
IN_ONLY_USER_IDS = {"DIS0001", "PUR0001"}


def user_id_of(user):
    return str(getattr(user, "user_id", "") or "").strip().upper()


def dispatch_locations_for(user):
    role = str(getattr(user, "role", "") or "").upper()
    if getattr(user, "is_superuser", False) or role == "ADMIN":
        return list(DISPATCH_LOCATIONS)
    if role == "CRM" and user_id_of(user) in DISPATCH_CRM_USER_IDS:
        return list(DISPATCH_LOCATIONS)
    assigned = DISPATCH_USER_LOCATIONS.get(user_id_of(user))
    return [assigned] if assigned else []


def assigned_dispatch_location(user):
    locations = dispatch_locations_for(user)
    return locations[0] if len(locations) == 1 else ""


def can_manage_dispatch(user):
    role = str(getattr(user, "role", "") or "").upper()
    if getattr(user, "is_superuser", False) or role == "ADMIN":
        return True
    return role == "CRM" and user_id_of(user) in DISPATCH_CRM_USER_IDS or (
        role == "DIS" and bool(dispatch_locations_for(user))
    )


def can_create_out(user):
    role = str(getattr(user, "role", "") or "").upper()
    if getattr(user, "is_superuser", False) or role in {"ADMIN", "CRM"}:
        return True
    return user_id_of(user) not in IN_ONLY_USER_IDS
