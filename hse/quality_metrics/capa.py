# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""QM-128 Corrective Action & Preventative Action (CAPA) on the Nonconformance Report doctype.

A CAPA tab on the NCR holds the QM-128 report fields and a 5 Whys root-cause analysis.
Ticking CAPA Required numbers it CAPA-YEAR-NNN (by the year initiated) unless a number was
typed, stamps who and when, and fills blanks from the NCR;
due dates follow the QM-128 rule (containment 7 days, correction 30, closure 60, unless an
approved extension moves correction and closure). The corrective and preventive
actions are rows of the CAPA Actions table, each with its own assignee and dates. Closing the
CAPA needs a root cause, at least one Corrective Action, every action assigned and completed, an
Effective verification made once the action has had time to work
(QM-400 10.2.1 d), lessons learned (7.1.6) and a risk review (10.2.1 e).
"""

import frappe
from frappe import _
from frappe.utils import add_days, cstr, getdate, nowdate, strip_html

from hse.quality_metrics.actions import (
	CORRECTIVE_ACTION,
	PREVENTIVE_ACTION,
	action_row,
	has_action,
	open_actions,
	prepare_actions,
	unassigned,
)

CAPA_PRINT_FORMAT = "QM-128 CAPA Report"
CAPA_STATUSES = (
	"Open",
	"Containment",
	"Investigation",
	"Corrective Action",
	"Verification",
	"Closed",
	"Cancelled",
)
CAPA_SOURCES = (
	"NCR",
	"NCR Trend",
	"Customer Complaint",
	"Internal Audit",
	"External Audit",
	"Supplier",
	"Management Review",
	"Other",
)
CONTAINMENT_DAYS, CORRECTION_DAYS, CLOSURE_DAYS = 7, 30, 60
EFFECTIVENESS_DAYS = 30  # after Correction Completed, before effectiveness can be judged
WHYS = 5


# ---------------------------------------------------------------- document events
def validate(doc, method=None):
	if not doc.get("capa_required"):
		return
	start_capa(doc)
	fill_from_ncr(doc)
	prepare_actions(doc.get("capa_actions"), CORRECTIVE_ACTION, _("CAPA Actions"))
	set_due_dates(doc)
	validate_dates(doc)
	apply_completion(doc)
	set_effectiveness_due(doc)
	related = [r.non_conformance for r in doc.get("capa_related_ncrs") or []]
	if doc.name in related:
		frappe.throw(_("Related NCRs cannot include this NCR."))
	if doc.capa_status == "Closed" and (doc.is_new() or doc.has_value_changed("capa_status")):
		validate_capa_closure(doc)


def start_capa(doc) -> None:
	from hse.quality_metrics.ncr import next_log_number, validate_log_number

	if not doc.get("capa_initiated_date"):
		doc.capa_initiated_date = nowdate()
	if not cstr(doc.get("capa_no")).strip():
		doc.capa_no = next_log_number("capa_no", capa_number_prefix(doc.capa_initiated_date))
		frappe.msgprint(_("CAPA # {0} assigned.").format(frappe.bold(doc.capa_no)), alert=True)
	validate_log_number(doc, "capa_no", _("CAPA #"))
	if not doc.get("capa_status"):
		doc.capa_status = "Open"
	if not doc.get("capa_initiated_by"):
		doc.capa_initiated_by = frappe.session.user
	if doc.get("capa_initiated_by") and not doc.get("capa_initiated_by_name"):
		doc.capa_initiated_by_name = frappe.db.get_value("User", doc.capa_initiated_by, "full_name")
	if not doc.get("capa_source"):
		doc.capa_source = "NCR Trend" if doc.get("capa_related_ncrs") else "NCR"
	if not doc.get("capa_scar_reference"):
		doc.capa_scar_reference = doc.capa_no


def capa_number_prefix(initiated) -> str:
	return f"CAPA-{getdate(initiated or nowdate()).year}-"


def fill_from_ncr(doc) -> None:
	"""Blank CAPA fields start from what the NCR already records."""
	for target, source in (
		("capa_finding", "details"),
		("capa_containment", "corrective_action"),
	):
		if is_blank(doc.get(target)) and not is_blank(doc.get(source)):
			doc.set(target, doc.get(source))
	# Once, when the CAPA starts: the NCR's preventive action becomes the first action row.
	if not doc.get("capa_actions") and (doc.is_new() or doc.has_value_changed("capa_required")):
		row = action_row(doc.get("preventive_action"), PREVENTIVE_ACTION)
		if row:
			doc.append("capa_actions", row)
	if not cstr(doc.get("why_problem")).strip() and doc.get("subject"):
		doc.why_problem = doc.subject
	if is_blank(doc.get("capa_root_cause")):
		last = last_why(doc)
		if last:
			doc.capa_root_cause = last
	if not doc.get("capa_part_description") and doc.get("qc_unit"):
		unit = frappe.db.get_value(
			"QC Unit", doc.qc_unit, ["item_code", "model", "description"], as_dict=True
		)
		if unit:
			doc.capa_part_description = " - ".join(
				x for x in (unit.item_code or unit.model, unit.description) if x
			)[:140]


def last_why(doc) -> str | None:
	for n in range(WHYS, 0, -1):
		answer = cstr(doc.get(f"why_{n}")).strip()
		if answer:
			return answer
	return None


def set_due_dates(doc) -> None:
	"""QM-128: containment 7 days, correction 30, closure 60; an approved extension moves correction and closure."""
	if not doc.get("capa_initiated_date"):
		return
	start = getdate(doc.capa_initiated_date)
	doc.capa_containment_due = add_days(start, CONTAINMENT_DAYS)
	correction = add_days(start, CORRECTION_DAYS)
	closure = add_days(start, CLOSURE_DAYS)
	if doc.get("capa_extended_until"):
		extended = getdate(doc.capa_extended_until)
		correction, closure = max(correction, extended), max(closure, extended)
	doc.capa_correction_due = correction
	doc.capa_closure_due = closure


def set_effectiveness_due(doc) -> None:
	"""Default the effectiveness check to EFFECTIVENESS_DAYS after the correction is done, and
	refuse a verification dated before it."""
	if doc.get("capa_correction_done") and not doc.get("capa_effectiveness_due"):
		doc.capa_effectiveness_due = add_days(doc.capa_correction_done, EFFECTIVENESS_DAYS)
	if (
		doc.get("capa_verification_date")
		and doc.get("capa_effectiveness_due")
		and doc.get("capa_quality_verification")
		and getdate(doc.capa_verification_date) < getdate(doc.capa_effectiveness_due)
	):
		frappe.throw(
			_("Effectiveness can be verified from {0}, once the corrective action has run.").format(
				frappe.format(doc.capa_effectiveness_due, "Date")
			),
			title=_("Too Early to Verify"),
		)


def validate_dates(doc) -> None:
	start = getdate(doc.capa_initiated_date) if doc.get("capa_initiated_date") else None
	if doc.get("capa_extended_until"):
		if not doc.get("capa_extension_approved_by"):
			frappe.throw(_("An extended due date needs the Extension Approval (Management Representative)."))
		if not cstr(doc.get("capa_extension_justification")).strip():
			frappe.throw(_("Enter the Justification for Extension."))
		if start and getdate(doc.capa_extended_until) <= start:
			frappe.throw(_("Due Date Extended Until must be after the Initiated Date."))
	for field, label in (
		("capa_assigned_date", _("Assigned Date")),
		("capa_verification_date", _("Verification Date")),
		("capa_closure_date", _("Closure Date")),
		("capa_containment_done", _("Containment Completed")),
		("capa_correction_done", _("Correction Completed")),
	):
		if start and doc.get(field) and getdate(doc.get(field)) < start:
			frappe.throw(_("{0} cannot be before the Initiated Date.").format(label))


# CAPA Status that each completion date moves the CAPA to, and the statuses it moves it from
CONTAINMENT_DONE_STATUS, CORRECTION_DONE_STATUS = "Investigation", "Verification"
BEFORE_CONTAINMENT_DONE = ("Open", "Containment")
BEFORE_CORRECTION_DONE = ("Open", "Containment", "Investigation", "Corrective Action")


def apply_completion(doc) -> None:
	"""Containment and correction completion dates: checked, then they move the CAPA status forward.

	A date never moves the status backwards, and clearing a date leaves the status alone."""
	today = getdate(nowdate())
	containment = getdate(doc.capa_containment_done) if doc.get("capa_containment_done") else None
	correction = getdate(doc.capa_correction_done) if doc.get("capa_correction_done") else None
	for value, label in ((containment, _("Containment Completed")), (correction, _("Correction Completed"))):
		if value and value > today:
			frappe.throw(_("{0} cannot be in the future.").format(label))
	if correction and not containment:
		frappe.throw(
			_("Enter Containment Completed before Correction Completed."), title=_("Containment First")
		)
	if containment and correction and correction < containment:
		frappe.throw(_("Correction Completed cannot be before Containment Completed."))
	if not doc.get("capa_containment_done"):
		doc.capa_containment_done_by = None
	if not doc.get("capa_correction_done"):
		doc.capa_correction_done_by = None
	if correction and doc.capa_status in BEFORE_CORRECTION_DONE:
		doc.capa_status = CORRECTION_DONE_STATUS
	elif containment and doc.capa_status in BEFORE_CONTAINMENT_DONE:
		doc.capa_status = CONTAINMENT_DONE_STATUS


def containment_late(row, today) -> bool:
	"""Past the containment due date with no completion date (status still Open or Containment)."""
	return bool(
		not row.get("capa_containment_done")
		and row.get("capa_status") in BEFORE_CONTAINMENT_DONE
		and row.get("capa_containment_due")
		and getdate(row.capa_containment_due) < today
	)


def correction_late(row, today) -> bool:
	"""Past the correction due date with no completion date (status before Verification)."""
	return bool(
		not row.get("capa_correction_done")
		and row.get("capa_status") in BEFORE_CORRECTION_DONE
		and row.get("capa_correction_due")
		and getdate(row.capa_correction_due) < today
	)


def validate_capa_closure(doc) -> None:
	if not doc.get("capa_closure_date"):
		doc.capa_closure_date = nowdate()
	missing = []
	if not doc.get("capa_containment_done"):
		missing.append(_("Containment Completed"))
	if not doc.get("capa_correction_done"):
		missing.append(_("Correction Completed"))
	if not last_why(doc):
		missing.append(_("at least one Why"))
	if is_blank(doc.get("capa_root_cause")):
		missing.append(_("Root Cause"))
	actions = doc.get("capa_actions")
	if not has_action(actions, CORRECTIVE_ACTION):
		missing.append(_("at least one Corrective Action"))
	idle = unassigned(actions)
	if idle:
		missing.append(_("Assigned To on action row(s) {0}").format(", ".join(str(r.idx) for r in idle)))
	pending = open_actions(actions)
	if pending:
		missing.append(
			_("Completion Date on action row(s) {0}").format(", ".join(str(r.idx) for r in pending))
		)
	if doc.get("capa_quality_verification") != "Effective":
		missing.append(_("Quality Verification: Effective"))
	if not doc.get("capa_verified_by"):
		missing.append(_("Verified By"))
	if not doc.get("capa_verification_date"):
		missing.append(_("Verification Date"))
	if not doc.get("capa_closed_by"):
		missing.append(_("Closed By"))
	if is_blank(doc.get("capa_lessons_learned")):
		missing.append(_("Lessons Learned"))
	if not doc.get("capa_risk_assessment") and not cstr(doc.get("capa_risk_review_note")).strip():
		missing.append(_("Risk Assessment Updated, or a Risk Review Note saying why none is needed"))
	if missing:
		frappe.throw(
			_("Cannot close this CAPA until these are completed: {0}").format(", ".join(missing)),
			title=_("CAPA Closure Blocked"),
		)


def is_blank(value) -> bool:
	return not strip_html(cstr(value)).strip()
