# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Required QC per unit: which stages a unit needs, and draft inspections for them.

A unit with Required QC rows uses only its ticked stages (all required); a unit without
rows (created before this table existed) uses every applicable stage as before.

QM-165 4.1.5: unticking a stage that is Required for Release needs the Quality Manager and a
Removal Reason; who approved it and when are stamped on the row and noted on the unit.
"""

import frappe
from frappe import _
from frappe.utils import cint, cstr, now_datetime

from hse.shop_qc.roles import QUALITY_ROLES
from hse.shop_qc.utils import STAGE_FIELDS, get_default_template, stage_applies


def applicable_stage_rows(shop: str | None, job_type: str | None) -> list[dict]:
	stages = frappe.get_all(
		"QC Stage", filters={"disabled": 0}, fields=STAGE_FIELDS, order_by="sequence asc, name asc"
	)
	return [
		{"stage": s.name, "sequence": s.sequence, "required": 1}
		for s in stages
		if stage_applies(s, shop, job_type)
	]


def set_qc_stages(doc) -> None:
	"""New units start with every applicable stage ticked; rows must suit the unit's shop."""
	if doc.is_new() and not doc.get("qc_stages") and doc.shop and not frappe.flags.skip_required_qc:
		doc.set("qc_stages", applicable_stage_rows(doc.shop, doc.job_type))
	seen = set()
	for row in doc.get("qc_stages"):
		if row.stage in seen:
			frappe.throw(_("Required QC row {0}: stage {1} is listed twice.").format(row.idx, row.stage))
		seen.add(row.stage)
		stage = frappe.get_cached_doc("QC Stage", row.stage)
		if not stage_applies(stage, doc.shop, doc.job_type):
			frappe.throw(
				_(
					"Required QC row {0}: stage {1} does not apply to {2} {3} units. Clear the Required QC table and use Load QC Stages."
				).format(row.idx, row.stage, doc.shop or "", (doc.job_type or "").lower())
			)
		row.sequence = stage.sequence
		if stage.is_final_release:
			row.required = 1
	check_stage_removals(doc)


def system_save() -> bool:
	return bool(frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_patch)


def check_stage_removals(doc) -> None:
	"""QM-165 4.1.5: only the Quality Manager removes a stage that is Required for Release from
	a unit's Required QC, and only with a reason. A stage that is ticked again loses its removal
	record. A ticked stage that still applies cannot be deleted from the table: untick it."""
	before = None if doc.is_new() else doc.get_doc_before_save()
	was = {r.stage: r for r in before.get("qc_stages")} if before else {}
	copied = doc.is_new() and doc.flags.get("required_qc_copied_from")
	removed = []
	for row in doc.get("qc_stages"):
		if cint(row.required):
			row.removal_reason = row.removed_by = row.removed_on = None
			continue
		if not cint(frappe.get_cached_value("QC Stage", row.stage, "is_required")):
			continue  # an optional stage (for example, Light Assembly Electrical & Controls)
		old = was.get(row.stage)
		if old is not None and not cint(old.required):
			# Removed earlier: keep the approval, and the reason cannot be changed afterwards.
			row.removal_reason, row.removed_by, row.removed_on = (
				old.get("removal_reason"),
				old.get("removed_by"),
				old.get("removed_on"),
			)
			continue
		if copied and row.get("removed_by") and cstr(row.get("removal_reason")).strip():
			continue  # copied from another unit of the order, where it was approved
		removed.append(row)

	if before and not system_save():
		current = {r.stage for r in doc.get("qc_stages")}
		for stage, old in was.items():
			if stage in current or not cint(old.required):
				continue
			s = frappe.get_cached_doc("QC Stage", stage)
			if cint(s.is_required) and stage_applies(s, doc.shop, doc.job_type):
				frappe.throw(
					_(
						"Required QC: stage {0} was deleted from the table. Untick it instead and give a Removal Reason (QM-165 4.1.5)."
					).format(frappe.bold(stage)),
					title=_("Stage Removal"),
				)

	# skip_required_qc only stops new units filling their Required QC rows; it is not a bypass.
	if not removed or system_save():
		return
	if not set(frappe.get_roles()) & set(QUALITY_ROLES):
		frappe.throw(
			_(
				"Only the Quality Manager can remove {0} from Required QC (QM-165 4.1.5). Ask the Quality Manager to untick it."
			).format(", ".join(frappe.bold(r.stage) for r in removed)),
			frappe.PermissionError,
			title=_("Not Permitted"),
		)
	missing = [r.stage for r in removed if not cstr(r.get("removal_reason")).strip()]
	if missing:
		frappe.throw(
			_("Enter a Removal Reason for {0} on the Required QC table (QM-165 4.1.5).").format(
				", ".join(frappe.bold(s) for s in missing)
			),
			title=_("Removal Reason Required"),
		)
	for row in removed:
		row.removal_reason = cstr(row.removal_reason).strip()
		row.removed_by = frappe.session.user
		row.removed_on = now_datetime()
		doc.flags.required_qc_removals = [*doc.flags.get("required_qc_removals", []), row.stage]


def note_stage_removals(doc) -> None:
	"""Unit timeline: which stages the Quality Manager removed from Required QC, and why."""
	for row in doc.get("qc_stages"):
		if row.stage in (doc.flags.get("required_qc_removals") or []):
			doc.add_comment(
				"Info",
				_("{0} removed from Required QC: {1}").format(
					row.stage, frappe.utils.escape_html(row.removal_reason)
				),
			)
	doc.flags.required_qc_removals = []


def get_unit_stage_selection(qc_unit: str | None) -> set | None:
	"""Ticked stages of the unit, or None when the unit has no Required QC rows."""
	if not qc_unit:
		return None
	rows = frappe.get_all(
		"QC Unit Stage",
		filters={"parent": qc_unit, "parenttype": "QC Unit", "parentfield": "qc_stages"},
		fields=["stage", "required"],
	)
	if not rows:
		return None
	return {r.stage for r in rows if cint(r.required)}


def create_draft_inspections(unit) -> list[str]:
	"""A draft QC Inspection for each ticked stage that has none yet (drafts or submitted)."""
	from hse.shop_qc.utils import superseded_inspections

	skip = superseded_inspections(unit.name)
	existing = {
		r.stage
		for r in frappe.get_all(
			"QC Inspection", filters={"qc_unit": unit.name, "docstatus": ("<", 2)}, fields=["name", "stage"]
		)
		if r.name not in skip
	}
	created, skipped = [], []
	for row in unit.get("qc_stages"):
		if not cint(row.required) or row.stage in existing:
			continue
		template = get_default_template(row.stage, unit.model, unit.product_type)
		if not template:
			skipped.append(_("{0} (no inspection template)").format(row.stage))
			continue
		frappe.db.savepoint("qc_draft_inspection")
		try:
			insp = frappe.get_doc(
				{
					"doctype": "QC Inspection",
					"qc_unit": unit.name,
					"stage": row.stage,
					"template": template,
					"inspection_date": now_datetime(),
				}
			).insert()
		except Exception:
			frappe.db.rollback(save_point="qc_draft_inspection")
			frappe.log_error(title=f"QC draft inspection: {unit.name} {row.stage}")
			skipped.append(_("{0} (could not be created, see Error Log)").format(row.stage))
			continue
		frappe.db.set_value("QC Unit Stage", row.name, "inspection", insp.name, update_modified=False)
		row.inspection = insp.name
		created.append(insp.name)
	if created:
		frappe.msgprint(
			_("Draft inspections created: {0}").format(", ".join(created)), indicator="green", alert=True
		)
	if skipped:
		frappe.msgprint(_("No draft inspection for: {0}").format(", ".join(skipped)), indicator="orange")
	return created


@frappe.whitelist(methods=["POST"])
def make_draft_inspections(qc_unit: str) -> list[str]:
	frappe.has_permission("QC Inspection", "create", throw=True)
	unit = frappe.get_doc("QC Unit", qc_unit)
	unit.check_permission("read")
	if not unit.get("qc_stages"):
		frappe.throw(_("Fill the Required QC table first (Load QC Stages)."))
	created = create_draft_inspections(unit)
	if not created:
		frappe.msgprint(_("Every ticked stage already has an inspection."))
	return created


@frappe.whitelist()
def get_qc_stage_rows(shop: str, job_type: str | None = None) -> list[dict]:
	frappe.has_permission("QC Unit", "read", throw=True)
	return applicable_stage_rows(shop, job_type)
