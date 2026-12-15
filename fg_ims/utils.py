CRM_MAPPING = {
    "ankita dhingra": "AD-AP",
    "prince gupta": "PG-AP",
    "ajit mishra": "AM-AP",
    "harish sharma": "HS-AP",
    "simran khanna": "SK-AP",
    "rahul kumar": "RK-AP",
    "vivek sharma": "VS-AP",
    "aarti singh": "AS-AP",
    "kritika jha": "KJ-AP",
}


def crm_code(user):
    name = (getattr(user, "name", "") or "").strip().casefold()
    return CRM_MAPPING.get(name, "CRM-AP")


def order_number(order):
    return f"{crm_code(order.crm_user)}{order.pk}"
