# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""QM-165 4.1.1: Shipped and Cancelled on units created by hand.

A unit from TrulinX gets Shipped and Cancelled only from the sync. A unit created by hand
(Source "Manual") has no sync, so the Production Manager sets those statuses, with the date
and a reason, recorded on the unit.
"""

import frappe
from frappe import _
from frappe.utils import cstr, getdate

from hse.shop_qc.roles import OPERATIONS_ROLES

MANUAL = "Manual"
SHIPPED, CANCELLED = "Shipped", "Cancelled"
SETTER_ROLES = (*OPERATIONS_ROLES, "System Manager")


@frappe.whitelist(methods=["POST"])
def set_manual_unit_status(qc_unit: str, status: str, date: str, reason: str) -> str:
	if not set(frappe.get_roles()) & set(SETTER_ROLES):
		frappe.throw(
			_("Only the Production Manager can set a manual unit to Shipped or Cancelled (QM-165 4.1.1)."),
			frappe.PermissionError,
		)
	frappe.has_permission("QC Unit", "read", qc_unit, throw=True)
	unit = frappe.get_doc("QC Unit", qc_unit)
	if unit.get("sync_source") != MANUAL:
		frappe.throw(_("{0} comes from TrulinX: Shipped and Cancelled are set by the sync.").format(qc_unit))
	if status not in (SHIPPED, CANCELLED):
		frappe.throw(_("Choose Shipped or Cancelled."))
	if unit.status in (SHIPPED, CANCELLED):
		frappe.throw(_("{0} is already {1}.").format(qc_unit, _(unit.status)))
	reason = cstr(reason).strip()
	if not reason or not date:
		frappe.throw(_("Enter the date and a reason."))
	date = getdate(date)
	values = {}
	if status == SHIPPED:
		if unit.status != "Released" and not unit.get("concession_approved"):
			frappe.throw(
				_(
					"{0} is {1}. Only a Released unit, or one with an approved release concession (QM-165 4.3.8), can be marked Shipped."
				).format(qc_unit, _(unit.status))
			)
		values["trulinx_ship_date"] = date
		if unit.status == "Released":
			values["status"] = SHIPPED
		else:
			values["shipped_under_concession"] = 1  # keeps its QC status so the open items can close
	else:
		values["status"] = CANCELLED
	frappe.db.set_value("QC Unit", qc_unit, values)
	unit.reload()
	if unit.status == SHIPPED or values.get("shipped_under_concession"):
		unit.set_post_shipment_review()  # review rows and Feedback Due (QM-165 4.10.1)
		unit.flags.ignore_permissions = True
		unit.save()
	label = _("Shipped under the release concession") if values.get("shipped_under_concession") else _(status)
	unit.add_comment("Info", _("Set to {0} on {1}: {2}").format(label, frappe.format(date, "Date"), reason))
	return unit.status
