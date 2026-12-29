# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""/tool-locker: the scan screen on the tablet at a tool locker. The page is a shell;
hse/public/mobile/tool_locker.js fills it from hse.tool_control.locker."""

import frappe
from frappe import _
from frappe.sessions import get_csrf_token

from hse.tool_control.locker import can_use_locker

no_cache = 1


def get_context(context):
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/tool-locker"
		raise frappe.Redirect
	if not can_use_locker():
		frappe.throw(_("This account cannot open the tool locker screen."), frappe.PermissionError)
	boot = {"csrf_token": get_csrf_token()}
	frappe.db.commit()  # keep a newly made token  # nosemgrep
	# "<" escaped so a value can never close the script tag
	context.boot = frappe.as_json(boot, indent=None).replace("<", "\\u003c")
	context.version = frappe.utils.get_build_version()
	return context
