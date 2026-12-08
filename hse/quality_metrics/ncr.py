# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""QM-104 Non-Conformance Report (NCR) rules for the Nonconformance Report doctype.

Fills what can be derived from the originating QC unit or inspection, keeps the log numbers
unique, and enforces the form's closure rules.
"""

import frappe
from frappe import _
from frappe.model import no_value_fields, table_fields
from frappe.utils import add_days, cint, cstr, getdate, nowdate

from hse.quality_metrics import dispositions
from hse.shop_qc.roles import OPERATIONS_ROLES

NCR_PRINT_FORMAT = "QM-104 Non-Conformance Report"
# QM-400 5.3 / 8.7.2 d: the roles that decide a nonconformity's disposition and verify it.
QUALITY_ROLES = ("Quality Manager", "System Manager")
# QM-400 Appendix C: days from the NCR date to its target close date, by severity.
DUE_DAYS = {"Critical": 7, "High": 14}
DEFAULT_DUE_DAYS = 30
# Fields only a Quality role may set (QM-400 8.7.2 d, 10.2.1 d).
QUALITY_ONLY_FIELDS = ("auth_quality_manager", "quality_verification", "capa_quality_verification")
# QM-165 2.2.3: the Production Manager (or the Operations Manager, for an NCR raised outside
# production) co-authorizes the disposition in the Operations Manager box of the QM-104 form.
OPERATIONS_AUTH_ROLES = (*OPERATIONS_ROLES, "System Manager")
OPERATIONS_ONLY_FIELDS = ("auth_operations_manager",)
# Fields that stay editable on a Resolved record: the CAPA and SCAR run on after the NCR closes,
# and links written back by re-inspections.
UNLOCKED_ON_RESOLVE = {
	"status",
	"resolved_on",
	"reopen_reason",
	"capa_related_ncrs",
	"qc_reinspection",
	"reinspection",
	"housekeeping_reinspection",
	"escalated_to",
	"repair_ncr",
}
UNLOCKED_PREFIXES = ("capa_", "scar_", "why_")
OTHER = "Other"
CUSTOMER_APPROVAL = ("Use As-Is", "Repair")  # the QM-104 form; product NCRs follow QM-165 A.6
DISPOSITIONS = (
	"Rework to Specification",
	"Use As-Is",
	"Scrap and Remake",
	"Repair",
	"Return to Supplier",
	OTHER,
)
SOURCES = (
	"Receiving Inspection",
	"In-Process Inspection",
	"Final Inspection",
	"Customer",
	"Supplier",
	"Internal Audit",
	"Asset Inspection",
	"Housekeeping Inspection",
	"Calibration",
	OTHER,
)


# ---------------------------------------------------------------- document events
def validate(doc, method=None):
	from hse.quality_metrics import repair, rework

	protect_resolved(doc)  # before anything below fills blanks on an old record
	check_quality_only_fields(doc)
	check_operations_only_fields(doc)
	fill_from_origin(doc)
	set_severity(doc)
	set_due_date(doc)
	rework.validate(doc)
	repair.validate(doc)  # Repair records: RA Number, intake and their own closure rule
	validate_log_number(doc, "ncr_no", _("NCR No."))
	if doc.get("disposition") == OTHER and not cstr(doc.get("disposition_other")).strip():
		frappe.throw(_("Describe the Other disposition."))
	if doc.get("reject_qty") and doc.get("lot_qty") and doc.reject_qty > doc.lot_qty:
		frappe.throw(_("Reject Quantity cannot be more than Lot Quantity."))
	if (
		doc.get("approved_date")
		and doc.get("ncr_date")
		and getdate(doc.approved_date) < getdate(doc.ncr_date)
	):
		frappe.throw(_("Approved Date cannot be before the NCR Date."))
	if (
		doc.status == "Resolved"
		and (doc.is_new() or doc.has_value_changed("status"))
		and not repair.is_repair(doc)
	):
		validate_closure(doc)


def validate_closure(doc) -> None:
	"""QM-104: disposition authorized, customer approval where required, and QA accepts the correction."""
	missing = []
	if not doc.get("disposition"):
		missing.append(_("Disposition"))
	if dispositions.customer_approval_required(doc) and not cstr(doc.get("auth_customer")).strip():
		missing.append(_("Customer (approval required for {0})").format(_(doc.disposition)))
	if doc.get("quality_verification") != "Accept":
		missing.append(_("Quality Verification: Accept"))
	if is_product_ncr(doc):
		missing += product_closure_gaps(doc)
	if missing:
		frappe.throw(
			_("Cannot resolve this {0} until these are completed: {1}").format(
				_("Rework") if doc.get("record_type") == "Rework" else _("NCR"), ", ".join(missing)
			),
			title=_("Resolution Blocked"),
		)


def is_product_ncr(doc) -> bool:
	"""An NCR on product or service conformity (QM-400 8.7), as opposed to a Rework or Repair
	record or an equipment / housekeeping finding raised from the OH&S inspections."""
	return (
		doc.get("record_type") not in ("Rework", "Repair")
		and not doc.get("asset_inspection")
		and not doc.get("housekeeping_inspection")
		and doc.get("source") not in ("Asset Inspection", "Housekeeping Inspection")
	)


def has_quality_role(user: str | None = None) -> bool:
	return bool(set(frappe.get_roles(user)) & set(QUALITY_ROLES))


def set_severity(doc) -> None:
	"""QM-165 4.6.2 (Shop QC records): severity follows the scale - Critical (pressure-containing
	failure, critical line or safety), High (customer requirement or ship date), Medium. The
	module sets it; only the Quality Manager changes it, with a reason."""
	if not doc.get("qc_unit"):
		return
	before = None if doc.is_new() else doc.get_doc_before_save()
	# Raised to High when the record is created, or when the criterion is first ticked; after that
	# the Quality Manager may set any severity, with a reason.
	newly_affected = doc.get("crit_customer_safety") and (
		not before or not before.get("crit_customer_safety")
	)
	if doc.get("record_type") == "NCR" and newly_affected and doc.get("severity") not in ("Critical", "High"):
		doc.severity = "High"
		doc.flags.auto_severity = True
	if not before or cstr(before.get("severity")) == cstr(doc.get("severity")):
		return
	if doc.flags.get("auto_severity") or system_save():
		return
	if not set(frappe.get_roles()) & set(QUALITY_ROLES):
		frappe.throw(
			_("Only the Quality Manager can change the severity (QM-165 4.6.2)."),
			frappe.PermissionError,
			title=_("Not Permitted"),
		)
	reason = cstr(doc.get("severity_change_reason")).strip()
	if not reason or reason == cstr(before.get("severity_change_reason")).strip():
		frappe.throw(
			_("Enter a Severity Change Reason for changing the severity from {0} to {1}.").format(
				before.get("severity") or _("blank"), doc.severity
			),
			title=_("Reason Required"),
		)
	doc.add_comment(
		"Info",
		_("Severity changed from {0} to {1}: {2}").format(before.get("severity"), doc.severity, reason),
	)


def system_save() -> bool:
	return bool(frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_patch)


def employee_user(employee: str | None) -> str | None:
	return frappe.db.get_value("Employee", employee, "user_id") if employee else None


def product_closure_gaps(doc) -> list[str]:
	"""QM-400 8.7.1 c-d and 8.7.2 d: who decided, who was told, and the concession on file."""
	missing = []
	if not doc.get("auth_quality_manager"):
		missing.append(_("Quality Manager authorization of the disposition"))
	# QM-165 A.6: the other authorizations and records each disposition needs.
	missing += [m for m in dispositions.disposition_gaps(doc) if m not in missing]
	if dispositions.customer_approval_required(doc) and not doc.get("customer_concession"):
		missing.append(_("Customer Concession attachment"))
	if (doc.get("source") == "Customer" or doc.get("crit_customer_safety")) and not doc.get(
		"customer_notified_on"
	):
		missing.append(_("Customer Notified On"))
	if doc.get("source") == "Customer" and not doc.get("complaint_acknowledged_on"):
		missing.append(_("Acknowledged On (customer complaint)"))
	verifier = employee_user(doc.get("verified_by"))
	if verifier and verifier == raised_by(doc):
		missing.append(_("an inspector other than the person who raised it to verify the correction"))
	return missing


def raised_by(doc) -> str | None:
	"""QM-165 4.6.9: who raised the nonconformance, for the verifier rule. For an NCR from a
	failed QC inspection (including one escalated from its Rework) it is the inspector who
	submitted that inspection, not the Quality Manager who escalated it. Otherwise the initiator."""
	if doc.get("qc_inspection"):
		inspector = frappe.db.get_value("QC Inspection", doc.qc_inspection, "inspected_by")
		user = employee_user(inspector)
		if user:
			return user
	return doc.get("initiator")


def set_due_date(doc) -> None:
	"""Target close date from the severity, unless someone set it."""
	if doc.get("ncr_due_date") or not doc.get("ncr_date") or doc.get("record_type") in ("Rework", "Repair"):
		return
	doc.ncr_due_date = add_days(doc.ncr_date, DUE_DAYS.get(doc.get("severity"), DEFAULT_DUE_DAYS))


def protect_resolved(doc) -> None:
	"""QM-400 7.5.3: a resolved record is evidence. Only a Quality role may reopen or cancel it,
	with a reason, and its NCR fields cannot be edited while it stays resolved. The CAPA and
	SCAR sections remain open: they run on after the NCR closes."""
	before = None if doc.is_new() else doc.get_doc_before_save()
	if not before or before.status != "Resolved" or system_save():
		return
	if doc.status != "Resolved":
		if not has_quality_role():
			frappe.throw(
				_("Only a Quality Manager can reopen or cancel a resolved record."),
				title=_("Record Locked"),
			)
		if not cstr(doc.get("reopen_reason")).strip() or not doc.has_value_changed("reopen_reason"):
			frappe.throw(_("Enter a new Reopen Reason."), title=_("Reason Required"))
		doc.add_comment(
			"Info",
			_("Changed from Resolved to {0}: {1}").format(_(doc.status), cstr(doc.reopen_reason).strip()),
		)
		return
	changed = [
		df.label or df.fieldname
		for df in doc.meta.fields
		if df.fieldtype not in no_value_fields
		and df.fieldtype not in table_fields
		and df.fieldname not in UNLOCKED_ON_RESOLVE
		and not df.fieldname.startswith(UNLOCKED_PREFIXES)
		and cstr(doc.get(df.fieldname)) != cstr(before.get(df.fieldname))
	]
	if changed and not has_quality_role():
		frappe.throw(
			_("This record is resolved; reopen it to change: {0}").format(", ".join(changed[:5])),
			title=_("Record Locked"),
		)


def check_quality_only_fields(doc) -> None:
	"""Disposition authority and verification of effectiveness belong to Quality (QM-400 5.3)."""
	if system_save() or has_quality_role():
		return
	before = None if doc.is_new() else doc.get_doc_before_save()
	for field in QUALITY_ONLY_FIELDS:
		if field == "quality_verification" and not is_product_ncr(doc):
			continue
		old = before.get(field) if before else None
		if cstr(doc.get(field)) != cstr(old) and doc.get(field):
			frappe.throw(
				_("{0} can only be entered by a Quality Manager.").format(_(doc.meta.get_label(field))),
				title=_("Not Permitted"),
			)


def has_operations_role(user: str | None = None) -> bool:
	return bool(set(frappe.get_roles(user)) & set(OPERATIONS_AUTH_ROLES))


def check_operations_only_fields(doc) -> None:
	"""The Operations authorization of a disposition belongs to Production / Operations (QM-165 2.2.3)."""
	if system_save() or has_operations_role():
		return
	before = None if doc.is_new() else doc.get_doc_before_save()
	for field in OPERATIONS_ONLY_FIELDS:
		old = before.get(field) if before else None
		if cstr(doc.get(field)) != cstr(old) and doc.get(field):
			frappe.throw(
				_("{0} can only be entered by the Production Manager or Operations Manager.").format(
					_(doc.meta.get_label(field))
				),
				title=_("Not Permitted"),
			)


def fill_from_origin(doc) -> None:
	"""Fill blank header fields from the QC unit or inspection that raised the NCR."""
	if not doc.get("ncr_date"):
		doc.ncr_date = getdate(doc.creation) if doc.get("creation") else nowdate()
	if not doc.get("initiator"):
		doc.initiator = doc.owner or frappe.session.user
	if doc.get("initiator") and not doc.get("initiator_name"):
		doc.initiator_name = frappe.db.get_value("User", doc.initiator, "full_name")
	if not doc.get("source"):
		doc.source = guess_source(doc)
	if doc.get("qc_unit"):
		unit = frappe.db.get_value(
			"QC Unit",
			doc.qc_unit,
			[
				"job_type",
				"rga_number",
				"trulinx_work_order",
				"trulinx_sales_order",
				"customer_po",
				"drawing_rev",
				"unit_qty",
			],
			as_dict=True,
		)
		if unit:
			if not doc.get("job_no"):
				doc.job_no = (unit.trulinx_work_order if unit.job_type != "Repair" else None) or doc.qc_unit
			if not doc.get("contract"):
				doc.contract = unit.customer_po or unit.trulinx_sales_order
			if not doc.get("drawing_no"):
				doc.drawing_no = unit.drawing_rev
			if not doc.get("lot_qty") and unit.unit_qty:
				doc.lot_qty = unit.unit_qty


def guess_source(doc) -> str | None:
	if doc.get("qc_inspection"):
		stage = frappe.db.get_value("QC Inspection", doc.qc_inspection, "stage")
		final = stage and frappe.db.get_value("QC Stage", stage, "is_final_release")
		return "Final Inspection" if final else "In-Process Inspection"
	if doc.get("asset_inspection"):
		return "Asset Inspection"
	if doc.get("housekeeping_inspection"):
		return "Housekeeping Inspection"
	return None


def next_log_number(fieldname: str, prefix: str) -> str:
	"""Next PREFIX-NNN (e.g. CAPA-2026-007) after the highest number on any record."""
	used = frappe.get_all(
		"Nonconformance Report", filters={fieldname: ("like", prefix + "%")}, pluck=fieldname
	)
	last = max((cint(u[len(prefix) :]) for u in used if cstr(u)[len(prefix) :].isdigit()), default=0)
	return f"{prefix}{last + 1:03d}"


def validate_log_number(doc, fieldname: str, label: str) -> None:
	"""Log numbers are typed in from the internal log: trim them and keep them unique."""
	value = cstr(doc.get(fieldname)).strip() or None
	doc.set(fieldname, value)
	if not value:
		return
	other = frappe.db.get_value("Nonconformance Report", {fieldname: value, "name": ("!=", doc.name)}, "name")
	if other:
		frappe.throw(_("{0} {1} is already used on {2}.").format(label, value, other))


# Source records that point back to the NCR that they raised. Each NCR also points to its
# source, so without this neither could be deleted.
NCR_SOURCE_LINKS = (
	("QC Inspection", "non_conformance"),
	("QC Hose Test", "non_conformance"),  # child of QC Inspection; docstatus follows the parent
	("Asset Inspection", "non_conformance"),
	("Housekeeping Inspection", "non_conformance"),
	("QC Missing Part", "non_conformance"),  # rows on a QC Unit, and the copies on its checks
	("QC Unit", "repair_record"),  # the QC Unit repair form of a Repair record
	("Nonconformance Report", "raised_from_repair"),  # NCRs raised from a Repair
	("Nonconformance Report", "repair_ncr"),  # the Repair an NCR was raised from
)


def on_trash(doc, method=None):
	"""Deleting an NCR (e.g. test data) clears the link back to it on draft or cancelled source
	records. A submitted source keeps its NCR: cancel it first. Runs before the link check."""
	submitted, to_clear = [], []
	for doctype, field in NCR_SOURCE_LINKS:
		if not frappe.db.has_column(doctype, field):
			continue
		for row in frappe.get_all(doctype, filters={field: doc.name}, fields=["name", "docstatus"]):
			if row.docstatus == 1:
				submitted.append(f"{_(doctype)} {row.name}")
			else:
				to_clear.append((doctype, row.name, field))
	if submitted:
		frappe.throw(
			_("Cancel these submitted records first; they raised NCR {0}: {1}").format(
				frappe.bold(doc.name), ", ".join(submitted)
			),
			title=_("Linked Submitted Records"),
		)
	for doctype, name, field in to_clear:
		frappe.db.set_value(doctype, name, field, None, update_modified=False)


def block_legacy_insert(doc, method=None):
	"""ERPNext's Non Conformance is an archive now; NCRs and Rework are Nonconformance Reports."""
	if frappe.flags.in_install or frappe.flags.in_migrate:
		return
	frappe.throw(
		_("New NCRs and Rework records are created as a Nonconformance Report."),
		title=_("Use Nonconformance Report"),
	)
