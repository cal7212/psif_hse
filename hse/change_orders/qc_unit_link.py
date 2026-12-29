# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

"""The link between Change Orders and QC Units.

A Change Order lists the QC Units it affects. Each of those units shows a read-only line for it in
its Change Orders table, written from here whenever the Change Order is saved. Nothing about a change
is entered, reviewed or approved on the unit.

Approving a change order sets aside the unit's accepted inspections of the stages it affects, so
those stages are inspected again (QM-165 4.13.4).

Two things on a unit raise an Internal change order by themselves: a QM-144 deviation (hse.shop_qc.rfd)
and a missing part that is not on the BOM (hse.shop_qc.missing_parts). Both use `raise_from_unit`.
"""

import frappe
from frappe import _
from frappe.utils import cstr

from hse.change_orders import review

PARENT, UNIT_ROW, LINE = "Change Order", "Change Order Unit", "QC Change Order"
# How the status shows on the unit: work goes ahead only once a customer accepts.
LINE_STATUS = {"Awaiting Customer": "Pending", "Declined": "Rejected", "Closed": "Approved"}
LINE_FIELDS = (
	"co_date",
	"source",
	"change_type",
	"requested_by",
	"description",
	"from_rev",
	"to_rev",
	"approval_reference",
	"approved_by",
	"approved_on",
	"actions_required",
	"actions_complete",
)
DECIDED = ("Awaiting Customer", "Approved", "Closed")
STOPPED = ("Rejected", "Declined", "Cancelled")


def clean_stages(value) -> str | None:
	return "\n".join(dict.fromkeys(s.strip() for s in cstr(value).splitlines() if s.strip())) or None


def line_values(co) -> dict:
	reference = cstr(co.customer_reference).strip()
	if co.order_type == "Customer":
		order = " ".join(x for x in (co.customer_po, co.customer_co_no) if x)
		reference = " / ".join(x for x in (order, reference) if x)
	return {
		**{f: co.get(f) for f in LINE_FIELDS},
		"co_no": co.co_no,
		"status": LINE_STATUS.get(co.status, co.status),
		"customer_reference": reference or None,
	}


# ---------------------------------------------------------------- Change Order -> QC Unit
def sync_units(co) -> None:
	before = co.get_doc_before_save()
	listed = {r.qc_unit for r in co.units}
	for qc_unit in {r.qc_unit for r in before.units} - listed if before else ():
		frappe.db.delete(LINE, {"parenttype": "QC Unit", "parent": qc_unit, "change_order": co.name})
		touch(qc_unit)
	for row in co.units:
		write_line(co, row)


def write_line(co, row) -> None:
	from hse.shop_qc.utils import get_stages

	stages = cstr(row.affected_stages).splitlines()
	known = {s.name for s in get_stages(row.qc_unit)} if stages else set()
	unknown = [s for s in stages if s not in known]
	if unknown:
		frappe.throw(
			_("{0} is not a QC stage of QC Unit {1}.").format(", ".join(unknown), frappe.bold(row.qc_unit))
		)
	key = {"parenttype": "QC Unit", "parent": row.qc_unit, "change_order": co.name}
	line = frappe.db.get_value(LINE, key, "*", as_dict=True)
	values = {**line_values(co), "affected_stages": row.affected_stages}
	newly_approved = values["status"] == review.APPROVED and not (line and line.status == review.APPROVED)
	if values["status"] != review.APPROVED:
		values["superseded_inspections"] = None
	elif newly_approved:
		values["superseded_inspections"] = "\n".join(accepted_inspections(row.qc_unit, stages)) or None
	else:
		values["superseded_inspections"] = line.superseded_inspections

	if row.superseded_inspections != values["superseded_inspections"]:
		row.db_set("superseded_inspections", values["superseded_inspections"], update_modified=False)
	if line and all(cstr(line.get(f) or "") == cstr(v or "") for f, v in values.items()):
		return
	if line:
		frappe.db.set_value(LINE, line.name, values)
	else:
		last = frappe.db.get_value(
			LINE, {"parenttype": "QC Unit", "parent": row.qc_unit}, "idx", order_by="idx desc"
		)
		frappe.get_doc(
			{"doctype": LINE, "parentfield": "change_orders", "idx": (last or 0) + 1, **key, **values}
		).db_insert()
	touch(row.qc_unit)
	if newly_approved:
		after_approval(co, row, values["superseded_inspections"])


def accepted_inspections(qc_unit: str, stages: list) -> list[str]:
	if not stages:
		return []
	return frappe.get_all(
		"QC Inspection",
		filters={"qc_unit": qc_unit, "stage": ("in", stages), "docstatus": 1, "status": "Accepted"},
		pluck="name",
	)


def after_approval(co, row, superseded: str | None) -> None:
	from hse.shop_qc.unit_stages import create_draft_inspections
	from hse.shop_qc.utils import update_unit_status

	if superseded:
		# Give each stage sent back a new draft inspection.
		create_draft_inspections(frappe.get_doc("QC Unit", row.qc_unit))
		update_unit_status(row.qc_unit)
		frappe.msgprint(
			_("QC Unit {0}: {1} must be inspected again.").format(
				frappe.bold(row.qc_unit), ", ".join(cstr(row.affected_stages).splitlines())
			),
			indicator="orange",
			alert=True,
		)
	drawing_rev = cstr(frappe.db.get_value("QC Unit", row.qc_unit, "drawing_rev"))
	if co.to_rev and drawing_rev and cstr(co.to_rev).strip() not in drawing_rev:
		frappe.msgprint(
			_(
				"Change order {0} moves the drawing to Rev {1}, but Drawing / Rev on QC Unit {2} is still {3}. Update it in TrulinX."
			).format(frappe.bold(co.co_no), co.to_rev, row.qc_unit, drawing_rev),
			indicator="orange",
			alert=True,
		)


def touch(qc_unit: str) -> None:
	"""Move the unit's modified, so an open form cannot save over the new lines."""
	frappe.db.set_value("QC Unit", qc_unit, "modified_by", frappe.session.user)


def other_units_prompt(co) -> None:
	"""Units of the same order that the review says are affected but are not on the change order."""
	from hse.shop_qc.multi_unit import get_order_units

	listed = {r.qc_unit for r in co.units}
	others = set()
	for name in listed:
		units = get_order_units(frappe.get_doc("QC Unit", name))
		others |= {u.name for u in units if u.status != "Cancelled"}
	if others - listed:
		frappe.msgprint(
			_(
				"Change order {0} affects other units. These units of the same order are not on it: {1}"
			).format(frappe.bold(co.co_no), ", ".join(sorted(others - listed))),
			indicator="orange",
			alert=True,
		)


# ---------------------------------------------------------------- QC Unit
def guard_lines(unit) -> None:
	"""The lines on a unit are written from the Change Order only."""
	before = unit.get_doc_before_save()
	old = before.get("change_orders") if before else []
	if {r.name for r in old} != {r.name for r in unit.get("change_orders")}:
		frappe.throw(
			_(
				"Change orders are not added to or removed from the QC Unit. Open Change Orders, and list this unit on the change order."
			),
			title=_("Use Change Orders"),
		)
	unit.set("change_orders", old)


def refresh_lines(unit) -> None:
	"""Show the lines written during this save on the document being returned to the form."""
	fresh = frappe.get_doc("QC Unit", unit.name)
	unit.set("change_orders", fresh.change_orders)
	unit.modified = fresh.modified


def raise_from_unit(qc_unit: str, raised_from: str, number: str, values: dict):
	co = frappe.new_doc(PARENT)
	co.update({"order_type": "Internal", **values, "raised_from": raised_from, "original_co_no": number})
	co.append("units", {"qc_unit": qc_unit})
	co.flags.system_action = True
	return co.insert(ignore_permissions=True)


def add_to_unit_copies(source, new) -> None:
	"""Units copied from one of the same order are on the same change orders."""
	for line in source.get("change_orders"):
		if not line.change_order:
			continue
		co = frappe.get_doc(PARENT, line.change_order)
		if co.status in STOPPED:
			continue
		co.append("units", {"qc_unit": new.name, "affected_stages": line.affected_stages})
		co.flags.system_add = True
		co.save(ignore_permissions=True)


def on_trash_unit(unit) -> None:
	"""Open change orders let go of a deleted unit; a decided one keeps it, which blocks the delete."""
	for r in frappe.get_all(UNIT_ROW, filters={"qc_unit": unit.name}, fields=["name", "parent"]):
		if frappe.db.get_value(PARENT, r.parent, "status") not in DECIDED:
			frappe.db.delete(UNIT_ROW, {"name": r.name})


# ---------------------------------------------------------------- final release
def open_change_orders(qc_unit: str) -> list[str]:
	"""Change orders that stop final release: not decided yet, or approved with actions outstanding."""
	names = frappe.get_all(UNIT_ROW, filters={"parenttype": PARENT, "qc_unit": qc_unit}, pluck="parent")
	blocked = []
	for name in sorted(set(names)):
		co = frappe.db.get_value(
			PARENT, name, ("original_co_no", "status", "actions_required", "actions_complete"), as_dict=True
		)
		number = co.original_co_no or name
		if co.status == "Pending":
			blocked.append(_("{0} (pending approval)").format(number))
		elif co.status == "Awaiting Customer":
			blocked.append(_("{0} (awaiting customer acceptance)").format(number))
		elif co.status == "Approved" and cstr(co.actions_required).strip() and not co.actions_complete:
			blocked.append(_("{0} (actions not complete)").format(number))
	return blocked


def check_release(qc_unit: str) -> None:
	blocked = open_change_orders(qc_unit)
	if blocked:
		frappe.throw(
			_("QC Unit {0} has open change orders. Close them before final release: {1}").format(
				frappe.bold(qc_unit), ", ".join(blocked)
			),
			title=_("Release Blocked"),
		)
