# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import frappe

# For the shared account signed in on the locker tablet. It opens /tool-locker and nothing else.
KIOSK_ROLE = "Tool Locker Kiosk"


def make_roles():
	if not frappe.db.exists("Role", KIOSK_ROLE):
		frappe.get_doc({"doctype": "Role", "role_name": KIOSK_ROLE, "desk_access": 0}).insert(
			ignore_permissions=True
		)


def after_install():
	make_roles()


def after_migrate():
	make_roles()
