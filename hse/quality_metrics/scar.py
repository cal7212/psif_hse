# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""QM-134 Supplier Corrective / Preventive Action Report on the Nonconformance Report doctype.

One SCAR / SPAR tab on NCR and Rework records holds the QM-134 fields. Its Type says which it is:

- Corrective (SCAR): the supplier's product or process has already failed. Immediate
  Containment / Disposition of the affected stock is required, and the supplier's analysis is a
  root cause analysis (5 Whys, Fishbone, 8D, Fault Tree).
- Preventive (SPAR): the failure has not happened yet (a trend, risk, survey or audit finding).
  Containment is N/A, as no nonconforming product exists, and the analysis is a risk or trend
  analysis (FMEA, Process Capability Review, Trend Analysis).

Ticking SCAR / SPAR Required numbers the report TYPE-YEAR-NNN (SCAR-2026-001, SPAR-2026-001: a
separate sequence per type and year issued), needs the supplier, links the QM-145 Approved
Supplier, stamps the issue date, and fills blanks from the NCR or Rework.
The supplier's corrective / preventive actions are rows of the SCAR / SPAR Actions table, each
with its own Person Responsible and dates. Rejecting the supplier's response needs a reason;
approving it needs the analysis, at least one action with someone responsible for each, and
containment on a SCAR.
"""

import frappe
from frappe import _
from frappe.utils import cint, cstr, getdate, nowdate

from hse.quality_metrics.actions import (
	CORRECTIVE_ACTION,
	PREVENTIVE_ACTION,
	has_action,
	prepare_actions,
	unassigned,
)
from hse.quality_metrics.capa import is_blank

SCAR_PRINT_FORMAT = "QM-134 SCAR Report"
ISSUED, RESPONSE_RECEIVED, REJECTED, APPROVED, CANCELLED = (
	"Issued",
	"Response Received",
	"Rejected",
	"Approved",
	"Cancelled",
)
SCAR_STATUSES = (ISSUED, RESPONSE_RECEIVED, REJECTED, APPROVED, CANCELLED)

CORRECTIVE, PREVENTIVE = "Corrective (SCAR)", "Preventive (SPAR)"
VERIFIED_COMPLETE, NOT_APPLICABLE = "Verified Complete", "N/A"
CONTAINMENT_CHECKS = ("scar_quarantine", "scar_sort", "scar_return", "scar_rework")
OTHER_METHOD = "Other"
# Analysis methods that fit each type; Other fits both.
ANALYSIS_METHODS = {
	CORRECTIVE: ("5 Whys", "Fishbone (Ishikawa)", "8D", "Fault Tree", OTHER_METHOD),
	PREVENTIVE: ("FMEA", "Process Capability Review", "Trend Analysis", OTHER_METHOD),
}

# SCAR field -> (NCR field, Rework field) it starts from when blank.
FILL_FROM = {
	"scar_qty_received": ("lot_qty", "rw_lot_qty"),
	"scar_qty_rejected": ("reject_qty", "rw_reject_qty"),
	"scar_drawing_rev": ("drawing_no", "rw_drawing_no"),
	"scar_discrepancy": ("details", "rw_requirement"),
}


def validate(doc, method=None):
	if not doc.get("scar_required"):
		return
	from hse.quality_metrics.supplier_links import link_approved_supplier

	if not doc.get("scar_type"):
		doc.scar_type = CORRECTIVE
	link_approved_supplier(doc, "scar")
	start_scar(doc)
	fill_from_ncr(doc)
	apply_type(doc)
	prepare_actions(
		doc.get("scar_actions"),
		PREVENTIVE_ACTION if is_preventive(doc) else CORRECTIVE_ACTION,
		_("{0} Actions").format(report_label(doc)),
	)
	validate_scar(doc)


def is_preventive(doc) -> bool:
	return doc.get("scar_type") == PREVENTIVE


def action_label(doc) -> str:
	return _("Preventive Action") if is_preventive(doc) else _("Corrective Action")


def report_label(doc) -> str:
	return _("SPAR") if is_preventive(doc) else _("SCAR")


def start_scar(doc) -> None:
	from hse.quality_metrics.ncr import validate_log_number

	if not doc.get("scar_issued_date"):
		doc.scar_issued_date = nowdate()
	set_scar_number(doc)
	validate_log_number(doc, "scar_no", _("SCAR / SPAR Number"))
	if not cstr(doc.get("scar_supplier_name")).strip():
		frappe.throw(
			_("Select the Approved Supplier, or enter the Supplier Name."),
			title=_("Supplier Required"),
		)
	if not doc.get("scar_status"):
		doc.scar_status = ISSUED


def number_prefix(scar_type: str | None, issued) -> str:
	label = "SPAR" if scar_type == PREVENTIVE else "SCAR"
	return f"{label}-{getdate(issued or nowdate()).year}-"


def set_scar_number(doc) -> None:
	"""A blank number gets the next TYPE-YEAR-NNN; a typed one (e.g. an old log number) is kept.
	SCARs and SPARs are numbered separately, so changing the Type of an auto-numbered report
	gives it the next number of its new type."""
	from hse.quality_metrics.ncr import next_log_number

	number = cstr(doc.get("scar_no")).strip()
	other_label = number_prefix(CORRECTIVE if is_preventive(doc) else PREVENTIVE, None)[:5]
	if number.startswith(other_label) and not doc.is_new() and doc.has_value_changed("scar_type"):
		doc.add_comment(
			"Info", _("{0} renumbered when its Type changed to {1}.").format(number, _(doc.scar_type))
		)
		number = ""
	if not number:
		number = next_log_number("scar_no", number_prefix(doc.scar_type, doc.scar_issued_date))
		frappe.msgprint(
			_("{0} Number {1} assigned.").format(report_label(doc), frappe.bold(number)), alert=True
		)
	doc.scar_no = number


def fill_from_ncr(doc) -> None:
	"""Blank SCAR fields start from what the NCR or Rework already records."""
	rework = doc.get("record_type") == "Rework"
	for target, (ncr_field, rework_field) in FILL_FROM.items():
		if target == "scar_qty_rejected" and is_preventive(doc):
			continue  # no nonconforming product on a SPAR
		source = rework_field if rework else ncr_field
		value = doc.get(source) or doc.get(ncr_field)
		if is_empty(doc.get(target)) and not is_empty(value):
			doc.set(target, value)
	if not doc.get("scar_part_description") and doc.get("capa_part_description"):
		doc.scar_part_description = doc.capa_part_description


def apply_type(doc) -> None:
	"""A SPAR has no product to contain: containment is N/A and its disposition is cleared.
	The analysis method must fit the type."""
	if is_preventive(doc):
		doc.scar_containment = NOT_APPLICABLE
		for field in CONTAINMENT_CHECKS:
			doc.set(field, 0)
		doc.scar_containment_actions = None
	method = doc.get("scar_analysis_method")
	if method and method not in ANALYSIS_METHODS[doc.scar_type]:
		frappe.throw(
			_("{0} does not fit a {1}. Use one of: {2}.").format(
				_(method),
				report_label(doc),
				", ".join(_(m) for m in ANALYSIS_METHODS[doc.scar_type]),
			),
			title=_("Analysis Method"),
		)
	if method != OTHER_METHOD:
		doc.scar_analysis_other = None


def is_empty(value) -> bool:
	"""Zero quantities count as blank; text is blank when it has no visible content."""
	return not value or (isinstance(value, str) and is_blank(value))


def validate_scar(doc) -> None:
	if doc.get("scar_qty_rejected") and doc.get("scar_qty_received"):
		if doc.scar_qty_rejected > doc.scar_qty_received:
			frappe.throw(_("Qty Rejected cannot be more than Qty Received."))
	issued = getdate(doc.scar_issued_date) if doc.get("scar_issued_date") else None
	for field, label in (
		("scar_response_due", _("Date Supplier Response Required")),
		("scar_response_received", _("Response Received On")),
		("scar_rejected_date", _("Rejected Date")),
		("scar_approved_date", _("Approved Date")),
	):
		if issued and doc.get(field) and getdate(doc.get(field)) < issued:
			frappe.throw(_("{0} cannot be before the Date Issued.").format(label))
	if (
		not is_preventive(doc)
		and doc.get("scar_containment") == VERIFIED_COMPLETE
		and not cstr(doc.get("scar_containment_actions")).strip()
	):
		frappe.throw(
			_(
				"Describe the Containment / Disposition Actions taken before marking containment Verified Complete."
			),
			title=_("Containment"),
		)

	status = doc.get("scar_status")
	if status == RESPONSE_RECEIVED and not doc.get("scar_response_received"):
		doc.scar_response_received = nowdate()
	if status == REJECTED:
		if not doc.get("scar_rejected_date"):
			doc.scar_rejected_date = nowdate()
		missing = []
		if not cstr(doc.get("scar_rejection_reason")).strip():
			missing.append(_("Reason {0} Rejected").format(action_label(doc)))
		if not doc.get("scar_rejected_by"):
			missing.append(_("{0} Rejected By").format(action_label(doc)))
		if missing:
			frappe.throw(
				_("Cannot reject this {0} until these are completed: {1}").format(
					report_label(doc), ", ".join(missing)
				),
				title=_("{0} Rejection Blocked").format(report_label(doc)),
			)
	if status == APPROVED and (doc.is_new() or doc.has_value_changed("scar_status")):
		validate_approval(doc)


def validate_approval(doc) -> None:
	if not doc.get("scar_approved_date"):
		doc.scar_approved_date = nowdate()
	if not doc.get("scar_response_received"):
		doc.scar_response_received = doc.scar_approved_date
	preventive = is_preventive(doc)
	missing = []
	if not doc.get("scar_analysis_method"):
		missing.append(_("Analysis Method"))
	if is_blank(doc.get("scar_root_cause")):
		missing.append(_("Risk / Trend Analysis") if preventive else _("Root Cause"))
	if not preventive and doc.get("scar_containment") != VERIFIED_COMPLETE:
		missing.append(_("Containment Verified Complete"))
	if not has_action(doc.get("scar_actions")):
		missing.append(_("at least one {0}").format(action_label(doc)))
	idle = unassigned(doc.get("scar_actions"))
	if idle:
		missing.append(
			_("Person Responsible on action row(s) {0}").format(", ".join(str(r.idx) for r in idle))
		)
	if not doc.get("scar_approved_by"):
		missing.append(_("{0} Approved By").format(action_label(doc)))
	if missing:
		frappe.throw(
			_("Cannot approve this {0} until these are completed: {1}").format(
				report_label(doc), ", ".join(missing)
			),
			title=_("{0} Approval Blocked").format(report_label(doc)),
		)
