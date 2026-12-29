# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""/ims: PSIF IMS for phones and tablets. The page is a shell; hse/public/mobile/ims.js fills it
from hse.mobile.api and hse.mobile.incident."""

import frappe
from frappe.sessions import get_csrf_token

no_cache = 1


def get_context(context):
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/ims"
		raise frappe.Redirect
	boot = {
		"csrf_token": get_csrf_token(),
		"user": frappe.session.user,
		"full_name": frappe.utils.get_fullname(frappe.session.user),
	}
	frappe.db.commit()  # keep a newly made token  # nosemgrep
	# "<" escaped so a name can never close the script tag
	context.boot = frappe.as_json(boot, indent=None).replace("<", "\\u003c")
	context.version = frappe.utils.get_build_version()
	return context
