# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""QM-165 4.6.14: a nonconformance found outside an inspection.

A failed QC Inspection raises its own Rework. Damage found during the build, a defective
purchased part found at assembly, or a problem reported on a shipped unit has no inspection
to start from, so the Quality Manager raises the Rework or NCR on the QC Unit directly. It puts
the unit on QC Hold like any other. A shipped unit stays Shipped (TrulinX owns that status);
its NCR is a customer-found NCR, so only an NCR can be raised there, not a Rework.
"""

import frappe
from frappe import _
from frappe.utils import cstr, escape_html, nowdate

from hse.shop_qc.roles import QUALITY_ROLES

NCR, REWORK = "NCR", "Rework"
SEVERITIES = ("Low", "Medium", "High", "Critical")
SOURCES = ("In-Process Inspection", "Final Inspection", "Customer", "Supplier", "Other")
INTERIM_CONTROL = {
	"Critical": "Unit on QC Hold; do not pressurize, install or ship until resolved, except for a "
	"controlled re-test directed by the Quality Manager.",
	"Other": "Unit on QC Hold pending corrective action.",
}


@frappe.whitelist(methods=["POST"])
def raise_on_unit(
	qc_unit: str,
	record_type: str,
	description: str,
	severity: str = "Medium",
	source: str | None = None,
) -> str:
	"""Raise a Rework or NCR on a QC Unit without an inspection (QM-165 4.6.14). Quality Manager only."""
	if not set(frappe.get_roles()) & set(QUALITY_ROLES):
		frappe.throw(
			_("Only the Quality Manager can raise a Rework or NCR on a unit (QM-165 4.6.14)."),
			frappe.PermissionError,
			title=_("Not Permitted"),
		)
	frappe.has_permission("Nonconformance Report", "create", throw=True)
	unit = frappe.db.get_value("QC Unit", qc_unit, ["name", "status", "shop"], as_dict=True)
	if not unit:
		frappe.throw(_("QC Unit {0} not found.").format(qc_unit))
	if unit.status == "Cancelled":
		frappe.throw(_("QC Unit {0} is Cancelled.").format(qc_unit))
	if record_type not in (NCR, REWORK):
		frappe.throw(_("Choose Rework or NCR."))
	shipped = unit.status == "Shipped"
	if shipped and record_type == REWORK:
		frappe.throw(
			_("QC Unit {0} has shipped. A problem found after shipment is raised as an NCR.").format(qc_unit),
			title=_("NCR Required"),
		)
	description = cstr(description).strip()
	if not description:
		frappe.throw(_("Describe the nonconformance."))
	if severity not in SEVERITIES:
		severity = "Medium"
	if record_type == NCR:
		source = source if source in SOURCES else ("Customer" if shipped else "In-Process Inspection")
	elif source not in SOURCES:
		source = None

	details = "<p>{0}</p><p>{1}</p>".format(
		escape_html(description).replace("\n", "<br>"),
		_("Found outside a QC inspection (QM-165 4.6.14).")
		+ (" " + _("Reported after shipment.") if shipped else ""),
	)
	interim = _(INTERIM_CONTROL["Critical" if severity == "Critical" else "Other"])
	interim += " " + (_("Red QC Hold/Quarantine Tag.") if record_type == NCR else _("Yellow QC Rework Tag."))
	if shipped:
		interim = _("Unit has shipped: contain at the customer as agreed with them.")
	values = {
		"doctype": "Nonconformance Report",
		"record_type": record_type,
		"status": "Open",
		"subject": _("{0} {1} - {2} (found outside inspection)").format(
			unit.shop or _("QC"), _("rework") if record_type == REWORK else _("NCR"), qc_unit
		),
		"qc_unit": qc_unit,
		"severity": severity,
		"interim_control": interim,
		"ncr_date": nowdate(),
		"initiator": frappe.session.user,
		"details": details,
		"source": source,
	}
	if record_type == REWORK:
		values["rw_requirement"] = details
		if source:
			values["rw_source"] = source
	if unit.shop:
		values["procedure"] = frappe.db.get_value("Build Shop", unit.shop, "quality_procedure")
	nc = frappe.get_doc({k: v for k, v in values.items() if v is not None})
	nc.insert()  # on_update puts the unit on QC Hold (a Shipped unit keeps its status)
	frappe.get_doc("QC Unit", qc_unit).add_comment(
		"Info",
		_("{0} {1} raised outside a QC inspection.").format(
			_("Rework") if record_type == REWORK else _("NCR"), nc.name
		),
	)
	return nc.name
