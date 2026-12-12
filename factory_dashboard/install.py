"""Install checks and default dashboard configuration."""
import json
import frappe
from factory_dashboard.i18n import message

DEVICE_CONFIG_LIST_FIELDS = [
    {"fieldname": "device", "label": "Factory Device"},
    {"fieldname": "display_mode", "label": "Display Mode"},
    {"fieldname": "left_line", "label": "Production Line"},
    {"fieldname": "left_group", "label": "Line Group"},
    {"fieldname": "right_line", "label": "Production Line"},
    {"fieldname": "right_group", "label": "Line Group"},
    {"fieldname": "updated_at", "label": "Updated At"},
]


def before_install():
    for doctype in ("Factory Device", "Production Line", "Line Group", "Productivity Report", "QC Inspection Event"):
        if not frappe.db.exists("DocType", doctype):
            frappe.throw(message("error.missing_doctype", doctype=doctype))
    if not frappe.db.exists("Role", "Productivity Dashboard Manager"):
        frappe.get_doc({"doctype": "Role", "role_name": "Productivity Dashboard Manager", "desk_access": 1}).insert(ignore_permissions=True)


def ensure_default_list_view_settings():
    doctype = "Productivity Dashboard Device Config"
    if not frappe.db.exists("DocType", "List View Settings"):
        return
    if frappe.db.exists("List View Settings", doctype):
        return
    frappe.get_doc({
        "doctype": "List View Settings",
        "name": doctype,
        "total_fields": str(len(DEVICE_CONFIG_LIST_FIELDS)),
        "fields": json.dumps(DEVICE_CONFIG_LIST_FIELDS),
    }).insert(ignore_permissions=True)


def after_migrate():
    if not frappe.db.exists("Productivity Dashboard Settings", "GLOBAL"):
        frappe.get_doc({"doctype": "Productivity Dashboard Settings", "settings_key": "GLOBAL", "defect_rate_mode": "qc_input"}).insert(ignore_permissions=True)
    ensure_default_list_view_settings()
    frappe.clear_cache()
