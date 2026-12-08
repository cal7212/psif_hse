# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import frappe
from frappe import _

from hse.shop_qc.utils import cancelled_unit_disposition, unit_is_cancelled, update_unit_status


def validate(doc, method=None):
	"""Closure gate: a QC-inspection Nonconformance Report cannot be resolved until the
	fix is documented, verified, and an Accepted re-inspection exists where its disposition
	closes on one (QM-165 A.6: not for Other, nor Scrap and Remake with a replacement unit)."""
	set_reinspect_stages(doc)
	if doc.status != "Resolved":
		return
	# QM-165 A.1: a cancelled unit's records close on the product's recorded disposition.
	cancelled = unit_is_cancelled(doc.get("qc_unit"))
	before = doc.get_doc_before_save()
	resolving = not before or before.status != "Resolved"
	if cancelled and resolving and not cancelled_unit_disposition(doc.qc_unit):
		frappe.throw(
			_(
				"QC Unit {0} is Cancelled. The Quality Manager records its Cancelled Unit Disposition before this record is resolved."
			).format(frappe.bold(doc.qc_unit)),
			title=_("Resolution Blocked"),
		)
	if not doc.get("qc_inspection"):
		return

	from hse.quality_metrics.dispositions import reinspection_required

	rework = doc.get("record_type") == "Rework"
	reinspect = reinspection_required(doc) and not cancelled  # QM-165 A.6: by disposition
	required = {
		"corrective_action": _("Rework Performed") if rework else _("Correction"),
		"verified_by": _("Inspected By"),
		"verification_date": _("Inspected Date"),
	}
	if reinspect:
		required["qc_reinspection"] = _("QC Re-inspection")
	missing = [label for field, label in required.items() if not doc.get(field)]
	if missing:
		frappe.throw(
			_("Cannot resolve this {0} until these are completed: {1}").format(
				_("Rework") if rework else _("Nonconformance Report"), ", ".join(missing)
			),
			title=_("Resolution Blocked"),
		)

	if not reinspect:
		return
	status, docstatus = frappe.db.get_value(
		"QC Inspection", doc.qc_reinspection, ["status", "docstatus"]
	) or (None, None)
	if docstatus != 1 or status != "Accepted":
		frappe.throw(
			_("Re-inspection {0} must be submitted and Accepted before resolving.").format(
				frappe.bold(doc.qc_reinspection)
			),
			title=_("Resolution Blocked"),
		)


def on_update(doc, method=None):
	if doc.get("qc_unit"):
		update_unit_status(doc.qc_unit)


def set_reinspect_stages(doc) -> None:
	"""QM-165 4.6.8: the Quality Manager lists the Accepted stages a rework disturbs. Their Accepted
	inspections no longer count (as for an approved change order, 4.13.4), so those stages must be
	inspected again before release."""
	from frappe.utils import cstr

	from hse.shop_qc.roles import QUALITY_ROLES
	from hse.shop_qc.utils import get_stages

	stages = list(
		dict.fromkeys(s.strip() for s in cstr(doc.get("reinspect_stages")).splitlines() if s.strip())
	)
	doc.reinspect_stages = "\n".join(stages) or None
	before = None if doc.is_new() else doc.get_doc_before_save()
	old = [s for s in cstr(before.get("reinspect_stages") if before else "").splitlines() if s.strip()]
	if stages == old:
		return
	if not doc.get("qc_unit"):
		frappe.throw(_("Re-inspect Stages needs the QC Unit."))
	if not (frappe.flags.in_install or frappe.flags.in_migrate) and not set(frappe.get_roles()) & set(
		QUALITY_ROLES
	):
		frappe.throw(
			_("Only the Quality Manager selects the stages to re-inspect (QM-165 4.6.8)."),
			frappe.PermissionError,
		)
	unit_stages = {s.name for s in get_stages(doc.qc_unit)}
	unknown = [s for s in stages if s not in unit_stages]
	if unknown:
		frappe.throw(_("{0} is not a QC stage of {1}.").format(", ".join(unknown), doc.qc_unit))
	kept = [
		name
		for name in cstr(before.get("superseded_inspections") if before else "").split()
		if frappe.db.get_value("QC Inspection", name, "stage") in stages
	]
	new_stages = [s for s in stages if s not in old]
	found = (
		frappe.get_all(
			"QC Inspection",
			filters={
				"qc_unit": doc.qc_unit,
				"stage": ("in", new_stages),
				"docstatus": 1,
				"status": "Accepted",
			},
			pluck="name",
		)
		if new_stages
		else []
	)
	doc.superseded_inspections = "\n".join(dict.fromkeys(kept + found)) or None
	if new_stages:
		frappe.msgprint(
			_("{0} must be inspected again.").format(", ".join(new_stages)), indicator="orange", alert=True
		)
