# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Permissions the phone page (/ims) relies on.

Set once: on install, and by hse.patches.mobile_permissions on an existing site. Not repeated on
every migrate, so a later change in Role Permission Manager is kept.
"""

import frappe
from frappe.permissions import add_permission, update_permission_property

# DocType -> (role, rights). Rights are only ever added here, never taken away.
GRANTS = {
	# Safety Managers review and classify reports sent from a phone. Submit, cancel and delete stay
	# with System Manager.
	"Injury_Illness Report": ("Safety Manager", ("read", "write", "report", "print")),
	# Inspectors find an asset by search or label. They could already pick one in a form (select).
	"Asset": ("Manufacturing User", ("read",)),
}


def grant_permissions():
	for doctype, (role, rights) in GRANTS.items():
		if not frappe.db.exists("Role", role) or not frappe.db.exists("DocType", doctype):
			continue
		rule = {"parent": doctype, "role": role, "permlevel": 0, "if_owner": 0}
		if not frappe.db.exists("Custom DocPerm", rule):
			add_permission(doctype, role, 0)
		for right in rights:
			update_permission_property(doctype, role, 0, right, 1, validate=False)
		frappe.clear_cache(doctype=doctype)


def after_install():
	grant_permissions()
