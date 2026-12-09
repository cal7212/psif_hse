# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""QM-400 controls on the QC Unit that sit around the build and its release.

- 8.5.1 Build package release: Operations releases the drawings and BOM to the floor before
  stages flagged Requires Build Package Release can be completed.
- 8.6 Cross-functional release: on shops with Cross-Functional Release, a new-build system unit
  is Released only when the final release inspection is accepted (Quality) and Project
  Management / Sales, Operations and Accounting have each confirmed. QM-165 4.3.5: Operations
  confirms last, as the final approval, and is Released By.
- QM-165 4.3.8 Release concession: a unit that must ship before it is Released ships only with
  the Quality Manager's and the Production Manager's approval (two different people), and the
  customer's written approval when an open item affects a customer requirement.
- 4.2.1 / 7.2 / 8.5.2 Welding, in two tiers set by the unit's Welding Standard:
  a code required by design or the customer brings full material and filler-metal
  traceability (Material Test Reports required) and code-qualified welders; PSIF workmanship
  (no code) needs only welders holding the in-house welding authorization, per material group
  and process where the shop defines them (hse.shop_qc.welding).
"""

import frappe
from frappe import _
from frappe.utils import cstr, get_datetime, getdate, now_datetime

from hse.shop_qc.roles import OPERATIONS_ROLES, QUALITY_ROLES

PM_SALES, OPERATIONS, ACCOUNTING = "Project Management / Sales", "Operations / Production", "Accounting"
RELEASE_FUNCTIONS = (PM_SALES, OPERATIONS, ACCOUNTING)
# Roles that may confirm for each function. System Manager is the administrator's way in.
CONFIRM_ROLES = {
	PM_SALES: ("Projects Manager", "Projects User", "Sales Manager", "Sales User", "System Manager"),
	OPERATIONS: (*OPERATIONS_ROLES, "System Manager"),
	ACCOUNTING: ("Accounts Manager", "Accounts User", "System Manager"),
}
# QM-165 4.12.1: the Production Manager or the Project Manager releases the build package.
BUILD_PACKAGE_ROLES = (*OPERATIONS_ROLES, "Projects Manager", "System Manager")
CONFIRMATION_FIELDS = ("function", "confirmed_by", "confirmed_by_name", "confirmed_on", "note")
MTR_DOCUMENT = "Material Test Reports"
NO_WELDING, WORKMANSHIP = "No Welding", "PSIF Workmanship (no code)"
CODE_STANDARDS = ("Required by Design", "Required by Customer")
# Old free-text Welding Code values that mean "no code".
NO_CODE_VALUES = {"", "n/a", "na", "none", "no", "-", "psif", "psif standard", "company standard", "standard"}


def code_required(unit) -> bool:
	return unit.get("welding_standard") in CODE_STANDARDS


def welder_skills(unit) -> tuple[str, ...]:
	"""Skills that qualify a welder for this unit: the code skill for code work; the workmanship
	skill, or the code skill, for PSIF workmanship."""
	stages = frappe.get_all(
		"QC Stage", filters={"weld_record": 1}, fields=["welder_skill", "workmanship_welder_skill"]
	)
	code = [s.welder_skill for s in stages if s.welder_skill]
	if code_required(unit):
		return tuple(dict.fromkeys(code))
	shop = [s.workmanship_welder_skill for s in stages if s.workmanship_welder_skill]
	return tuple(dict.fromkeys(shop + code))


def system_save() -> bool:
	return bool(frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_patch)


def needs_cross_functional_release(unit) -> bool:
	from hse.shop_qc.doctype.qc_unit.qc_unit import SYSTEM_TYPES

	return bool(
		unit.get("shop")
		and frappe.get_cached_value("Build Shop", unit.shop, "cross_functional_release")
		and unit.get("job_type") != "Repair"
		and unit.get("product_type") in SYSTEM_TYPES
		and not unit.get("installed_in")
	)


# ---------------------------------------------------------------- QC Unit validate
def validate_unit(doc) -> None:
	stamp_build_package(doc)
	set_release_confirmations(doc)
	validate_concession(doc)
	validate_weld_traceability(doc)
	warn_missing_group_flow(doc)


def stamp_build_package(doc) -> None:
	if not doc.get("build_package_released"):
		doc.build_package_released_by = doc.build_package_released_on = None
		return
	before = None if doc.is_new() else doc.get_doc_before_save()
	newly = not before or not before.get("build_package_released")
	changed = newly or any(
		cstr(doc.get(f)) != cstr(before.get(f))
		for f in ("build_package_drawing_rev", "build_package_bom_rev")
	)
	if not changed:
		return
	if not system_save() and not set(frappe.get_roles()) & set(BUILD_PACKAGE_ROLES):
		frappe.throw(
			_("Only the Production Manager or the Project Manager can release the build package."),
			title=_("Not Permitted"),
		)
	doc.build_package_drawing_rev = cstr(doc.build_package_drawing_rev).strip() or doc.drawing_rev
	doc.build_package_bom_rev = cstr(doc.build_package_bom_rev).strip() or doc.get("bom_rev")
	doc.build_package_released_by = frappe.session.user
	doc.build_package_released_on = now_datetime()


def set_release_confirmations(doc) -> None:
	"""Seed one row per function on units that need them, and keep the rows read-only except
	through confirm_release / withdraw_release_confirmation."""
	before = None if doc.is_new() else doc.get_doc_before_save()
	if (
		before
		and before.get("release_confirmations")
		and not doc.flags.release_confirmation_change
		and not system_save()
	):
		old = [
			tuple(cstr(r.get(f)) for f in CONFIRMATION_FIELDS) for r in before.get("release_confirmations")
		]
		new = [tuple(cstr(r.get(f)) for f in CONFIRMATION_FIELDS) for r in doc.get("release_confirmations")]
		if old != new:
			frappe.throw(
				_("Release confirmations are changed with the Confirm Release button only."),
				title=_("Release Confirmations"),
			)
	if needs_cross_functional_release(doc) and not doc.get("release_confirmations"):
		for function in RELEASE_FUNCTIONS:
			doc.append("release_confirmations", {"function": function})


def confirmation_rows(qc_unit: str) -> dict:
	"""{function: row} of the confirmed functions on a unit."""
	rows = frappe.get_all(
		"QC Release Confirmation",
		filters={"parenttype": "QC Unit", "parent": qc_unit},
		fields=["function", "confirmed_by", "confirmed_on"],
	)
	return {r.function: r for r in rows if r.confirmed_on}


def confirmations_complete(qc_unit: str) -> tuple[bool, list[str], object]:
	"""(complete, functions still to confirm, latest confirmation time).

	QM-165 4.3.5-4.3.6: Operations gives the final approval, so the confirmations are complete
	only when Operations confirmed after PM / Sales and Accounting. If it did not, Operations is
	reported as still to confirm."""
	unit = frappe.db.get_value(
		"QC Unit", qc_unit, ["shop", "job_type", "product_type", "installed_in"], as_dict=True
	)
	if not unit or not needs_cross_functional_release(unit):
		return True, [], None
	done = confirmation_rows(qc_unit)
	missing = [f for f in RELEASE_FUNCTIONS if f not in done]
	if not missing and not operations_confirmed_last(done):
		missing = [OPERATIONS]
	latest = max((get_datetime(r.confirmed_on) for r in done.values()), default=None)
	return not missing, missing, latest


def operations_confirmed_last(done: dict) -> bool:
	ops = done.get(OPERATIONS)
	if not ops:
		return False
	others = [get_datetime(r.confirmed_on) for f, r in done.items() if f != OPERATIONS]
	return all(get_datetime(ops.confirmed_on) >= t for t in others)


def release_authority(qc_unit: str, final_inspection) -> tuple[bool, str | None, object]:
	"""(released, Released By, Released On) for a unit whose final release inspection is accepted.

	QM-165 4.3.6: on a unit that needs cross-functional release, the Operations confirmation is
	the final approval. It must come after the accepted final release inspection and the other
	two confirmations, and its confirmer is Released By. Other units are released by the
	accepted final release inspection."""
	confirmed, _missing, _latest = confirmations_complete(qc_unit)
	if not confirmed:
		return False, None, None
	ops = confirmation_rows(qc_unit).get(OPERATIONS)
	if not ops:
		return True, None, None  # no cross-functional release on this unit
	if final_inspection.get("inspection_date") and get_datetime(ops.confirmed_on) < get_datetime(
		final_inspection.inspection_date
	):
		return False, None, None  # Operations confirmed before the final release inspection
	return True, ops.confirmed_by, ops.confirmed_on


def final_release_accepted(qc_unit: str):
	"""The unit's accepted final release inspection, or None."""
	from hse.shop_qc.utils import get_accepted_by_stage, get_final_stage, get_stages

	final = get_final_stage(get_stages(qc_unit))
	return get_accepted_by_stage(qc_unit).get(final.name) if final else None


def check_operations_last(doc) -> None:
	"""QM-165 4.3.5: Operations confirms only after the final release inspection is accepted and
	PM / Sales and Accounting have confirmed."""
	if not needs_cross_functional_release(doc):
		return
	waiting = []
	if not final_release_accepted(doc.name):
		waiting.append(_("the Final Release inspection is Accepted"))
	done = {r.function for r in doc.release_confirmations if r.confirmed_on}
	waiting += [_("{0} has confirmed").format(_(f)) for f in (PM_SALES, ACCOUNTING) if f not in done]
	if waiting:
		frappe.throw(
			_("Operations release is the final approval (QM-165 4.3.5). Confirm it after {0}.").format(
				_(" and ").join(waiting)
			),
			title=_("Not Ready for Operations Release"),
		)


@frappe.whitelist(methods=["POST"])
def confirm_release(qc_unit: str, function: str, note: str | None = None) -> dict:
	"""Confirm one function's part of the cross-functional release (QM-400 8.6)."""
	if function not in RELEASE_FUNCTIONS:
		frappe.throw(_("Unknown release function {0}.").format(function))
	frappe.has_permission("QC Unit", "read", qc_unit, throw=True)
	if not set(frappe.get_roles()) & set(CONFIRM_ROLES[function]):
		frappe.throw(_("You cannot confirm release for {0}.").format(_(function)), frappe.PermissionError)
	doc = frappe.get_doc("QC Unit", qc_unit)
	if doc.status in ("Shipped", "Cancelled"):
		frappe.throw(_("QC Unit {0} is {1}.").format(qc_unit, doc.status))
	if function == OPERATIONS:
		check_operations_last(doc)
	row = next((r for r in doc.release_confirmations if r.function == function), None)
	if not row:
		row = doc.append("release_confirmations", {"function": function})
	comment = _("{0} confirmed release").format(_(function))
	if function != OPERATIONS:
		comment += clear_operations_confirmation(doc, _("{0} confirmed after it").format(_(function)))
	row.update(
		{
			"confirmed_by": frappe.session.user,
			"confirmed_by_name": frappe.utils.get_fullname(frappe.session.user),
			"confirmed_on": now_datetime(),
			"note": cstr(note).strip() or None,
		}
	)
	return save_confirmations(doc, comment)


@frappe.whitelist(methods=["POST"])
def withdraw_release_confirmation(qc_unit: str, function: str, reason: str) -> dict:
	if not cstr(reason).strip():
		frappe.throw(_("Give a reason for withdrawing the confirmation."))
	if function not in RELEASE_FUNCTIONS or not set(frappe.get_roles()) & set(CONFIRM_ROLES[function]):
		frappe.throw(_("You cannot withdraw release for {0}.").format(_(function)), frappe.PermissionError)
	doc = frappe.get_doc("QC Unit", qc_unit)
	if doc.status in ("Shipped", "Cancelled"):
		frappe.throw(_("QC Unit {0} is {1}.").format(qc_unit, doc.status))
	for row in doc.release_confirmations:
		if row.function == function:
			row.update({"confirmed_by": None, "confirmed_by_name": None, "confirmed_on": None, "note": None})
	comment = _("{0} withdrew release: {1}").format(_(function), reason)
	if function != OPERATIONS:
		comment += clear_operations_confirmation(doc, _("{0} withdrew").format(_(function)))
	return save_confirmations(doc, comment)


def clear_operations_confirmation(doc, why: str) -> str:
	"""QM-165 4.3.5: Operations must confirm last. When another function confirms or withdraws
	after Operations has confirmed, the Operations confirmation is withdrawn so that Operations
	confirms again. Returns text for the unit's comment."""
	for row in doc.release_confirmations:
		if row.function == OPERATIONS and row.confirmed_on:
			row.update({"confirmed_by": None, "confirmed_by_name": None, "confirmed_on": None, "note": None})
			return " " + _("Operations release withdrawn ({0}); Operations confirms again last.").format(why)
	return ""


def save_confirmations(doc, comment: str) -> dict:
	from hse.shop_qc.utils import update_unit_status

	doc.flags.release_confirmation_change = True
	doc.flags.ignore_permissions = True
	doc.save()
	doc.add_comment("Info", comment)
	status = update_unit_status(doc.name)
	return {"status": status}


# ---------------------------------------------------------------- release concession
CONCESSION_QUALITY, CONCESSION_OPERATIONS = "Quality", "Operations"
CONCESSION_ROLES = {
	CONCESSION_QUALITY: QUALITY_ROLES,
	CONCESSION_OPERATIONS: (*OPERATIONS_ROLES, "System Manager"),
}
CONCESSION_FIELDS = (
	"concession_open_items",
	"concession_customer_approval_needed",
	"concession_customer_approval",
)
CONCESSION_APPROVAL_FIELDS = (
	"concession_quality_by",
	"concession_quality_on",
	"concession_operations_by",
	"concession_operations_on",
)
CONCESSION_CLOSED = ("Released", "Shipped", "Cancelled")


def concession_complete(doc) -> bool:
	return bool(
		cstr(doc.get("concession_open_items")).strip()
		and doc.get("concession_quality_by")
		and doc.get("concession_operations_by")
		and (not doc.get("concession_customer_approval_needed") or doc.get("concession_customer_approval"))
	)


def validate_concession(doc) -> None:
	"""Approvals change only through the Release Concession buttons, and are cleared when the
	open items or the customer approval change after they were given."""
	before = None if doc.is_new() else doc.get_doc_before_save()
	if before and not doc.flags.concession_change and not system_save():
		if any(cstr(doc.get(f)) != cstr(before.get(f)) for f in CONCESSION_APPROVAL_FIELDS):
			frappe.throw(
				_("Release concession approvals are given with the Release Concession buttons only."),
				title=_("Release Concession"),
			)
		approved = before.get("concession_quality_by") or before.get("concession_operations_by")
		if approved and any(cstr(doc.get(f)) != cstr(before.get(f)) for f in CONCESSION_FIELDS):
			for f in CONCESSION_APPROVAL_FIELDS:
				doc.set(f, None)
			frappe.msgprint(
				_("The release concession changed, so its approvals were cleared. Approve it again."),
				indicator="orange",
				alert=True,
			)
	if doc.is_new():
		for f in CONCESSION_APPROVAL_FIELDS:
			doc.set(f, None)
	doc.concession_approved = 1 if concession_complete(doc) else 0


@frappe.whitelist(methods=["POST"])
def approve_release_concession(qc_unit: str, function: str) -> dict:
	"""QM-165 4.3.8: the Quality Manager and the Production Manager each approve shipping a unit
	before it is Released."""
	if function not in CONCESSION_ROLES:
		frappe.throw(_("Unknown approval {0}.").format(function))
	frappe.has_permission("QC Unit", "read", qc_unit, throw=True)
	if not set(frappe.get_roles()) & set(CONCESSION_ROLES[function]):
		frappe.throw(
			_("You cannot give the {0} approval of a release concession.").format(_(function)),
			frappe.PermissionError,
		)
	doc = frappe.get_doc("QC Unit", qc_unit)
	if doc.status in CONCESSION_CLOSED:
		frappe.throw(_("QC Unit {0} is {1}: no release concession is needed.").format(qc_unit, doc.status))
	if not cstr(doc.get("concession_open_items")).strip():
		frappe.throw(_("List the Open Items and save the unit before approving the concession."))
	key = "quality" if function == CONCESSION_QUALITY else "operations"
	other = "operations" if key == "quality" else "quality"
	if doc.get(f"concession_{other}_by") == frappe.session.user:
		frappe.throw(
			_(
				"The Quality and Operations approvals of a release concession must be given by two different people."
			),
			title=_("Release Concession"),
		)
	doc.set(f"concession_{key}_by", frappe.session.user)
	doc.set(f"concession_{key}_on", now_datetime())
	return save_concession(doc, _("{0} approved the release concession.").format(_(function)))


@frappe.whitelist(methods=["POST"])
def withdraw_release_concession(qc_unit: str, reason: str) -> dict:
	if not cstr(reason).strip():
		frappe.throw(_("Give a reason for withdrawing the concession."))
	roles = set(frappe.get_roles())
	if not roles & (set(CONCESSION_ROLES[CONCESSION_QUALITY]) | set(CONCESSION_ROLES[CONCESSION_OPERATIONS])):
		frappe.throw(_("You cannot withdraw a release concession."), frappe.PermissionError)
	doc = frappe.get_doc("QC Unit", qc_unit)
	for f in CONCESSION_APPROVAL_FIELDS:
		doc.set(f, None)
	return save_concession(doc, _("Release concession withdrawn: {0}").format(reason))


def save_concession(doc, comment: str) -> dict:
	doc.flags.concession_change = True
	doc.flags.ignore_permissions = True
	doc.save()
	doc.add_comment("Info", comment)
	return {"concession_approved": doc.concession_approved}


# ---------------------------------------------------------------- weld traceability
def validate_weld_traceability(doc) -> None:
	doc.weld_performance_code = cstr(doc.get("weld_performance_code")).strip() or None
	if code_required(doc) and not doc.weld_performance_code:
		frappe.throw(
			_("Enter the Welding Code required by {0}.").format(
				_("design") if doc.welding_standard == "Required by Design" else _("the customer")
			),
			title=_("Welding Code Required"),
		)
	if not code_required(doc) and doc.weld_performance_code:
		frappe.throw(
			_(
				"Welding Code {0} is entered, but Welding Standard is {1}. Choose who requires the code, or clear it."
			).format(frappe.bold(doc.weld_performance_code), _(doc.welding_standard or "not set")),
			title=_("Welding Standard"),
		)
	names = {}
	for row in doc.get("welders") or []:
		if row.employee not in names:
			names[row.employee] = frappe.db.get_value("Employee", row.employee, "employee_name")
		row.employee_name = names[row.employee]
		row.skill_authorization, row.qualification_expires = welder_qualification(doc, row)
	if not code_required(doc):
		return
	for row in doc.get("quality_documents") or []:
		if row.document == MTR_DOCUMENT and row.required != "Yes":
			row.required = "Yes"
	names = {}
	for row in doc.get("welders") or []:
		if row.employee not in names:
			names[row.employee] = frappe.db.get_value("Employee", row.employee, "employee_name")
		row.employee_name = names[row.employee]
		row.skill_authorization, row.qualification_expires = welder_qualification(doc, row)
	for row in doc.get("material_traceability") or []:
		row.heat_lot_no = cstr(row.heat_lot_no).strip().upper()


def welder_qualification(doc, row) -> tuple:
	"""The welder's current authorization that fits the unit's welding tier. Under PSIF workmanship,
	the shop test for the row's material group and process when one is defined, not lapsed
	(Welding Workmanship Standard Section 2)."""
	from hse.shop_qc import welding
	from hse.shop_qc.doctype.qc_inspection.qc_inspection import active_authorization

	employee = row.employee
	if not code_required(doc):
		tagged, name = welding.authorization_for(
			employee, row.get("material_group"), row.get("welding_process")
		)
		if tagged:
			expires = frappe.db.get_value("Skill Authorization", name, "expires_on") if name else None
			return name, expires
	for skill in welder_skills(doc):
		name = active_authorization(employee, skill, getdate())
		if name:
			return name, frappe.db.get_value("Skill Authorization", name, "expires_on")
	return None, None


def warn_missing_group_flow(doc) -> None:
	"""P2: on a multi-group power unit each group needs its own design flow for the test limits."""
	groups = doc.get("pump_motor_groups") or []
	if doc.get("job_type") == "Repair" or len(groups) < 2:
		return
	missing = [g.pmg_tag for g in groups if not g.design_flow_gpm]
	if missing:
		frappe.msgprint(
			_("{0}: no design flow, so the pressure & function test will have no flow limits.").format(
				", ".join(missing)
			),
			indicator="orange",
			alert=True,
		)
