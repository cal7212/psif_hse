# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Sub-assemblies built on their own work order and tested as part of another unit.

A control panel (or any other separately built item) has its own QC Unit and TrulinX work
order. Installed In links it to the HPU unit it goes into. QM-165 4.17.2: the sub-assembly
follows its own stage sequence, including its own electrical and functional test, and is
released on its own Final Release inspection. The HPU's test and final release stages cannot be
completed until each linked sub-assembly is Released.
"""

import frappe
from frappe import _

REPAIR = "Repair"
HOST_DONE = ("Released", "Shipped")


def get_sub_units(qc_unit: str) -> list[dict]:
	if not qc_unit:
		return []
	return frappe.get_all(
		"QC Unit",
		filters={"installed_in": qc_unit, "status": ("!=", "Cancelled")},
		fields=["name", "trulinx_work_order", "model", "serial_no", "product_type", "status"],
		order_by="name asc",
	)


def sub_unit_blockers(qc_unit: str) -> list[str]:
	"""The linked sub-assemblies that are not Released yet (QM-165 4.17.2)."""
	return [
		_("{0} ({1})").format(sub.name, _(sub.status))
		for sub in get_sub_units(qc_unit)
		if sub.status not in HOST_DONE
	]


def check_sub_assemblies(insp) -> None:
	"""Test (All Parts Present) and final release stages need every sub-assembly Released."""
	stage = frappe.get_cached_doc("QC Stage", insp.stage)
	if not (stage.requires_all_parts or stage.is_final_release):
		return
	problems = sub_unit_blockers(insp.qc_unit)
	if problems:
		frappe.throw(
			_("{0} cannot be completed until the sub-assemblies installed in {1} are Released: {2}").format(
				frappe.bold(insp.stage), insp.qc_unit, "; ".join(problems)
			),
			title=_("Sub-Assembly Not Released"),
		)


def validate_installed_in(doc) -> None:
	if not doc.get("installed_in"):
		return
	if doc.installed_in == doc.name:
		frappe.throw(_("A unit cannot be installed in itself."))
	if doc.get("job_type") == REPAIR or doc.get("parent_qc_unit"):
		frappe.throw(_("Installed In is for new-build sub-assemblies on their own work order."))
	host = frappe.db.get_value(
		"QC Unit",
		doc.installed_in,
		["name", "job_type", "parent_qc_unit", "installed_in", "status"],
		as_dict=True,
	)
	if not host:
		frappe.throw(_("QC Unit {0} does not exist.").format(doc.installed_in))
	if host.job_type == REPAIR or host.parent_qc_unit or host.installed_in:
		frappe.throw(
			_(
				"{0} cannot take sub-assemblies: it is a repair, a hose build or itself a sub-assembly."
			).format(host.name)
		)
	if not doc.is_new() and get_sub_units(doc.name):
		frappe.throw(
			_("{0} has its own sub-assemblies and cannot be installed in another unit.").format(doc.name)
		)


@frappe.whitelist(methods=["POST"])
def link_sub_assembly(qc_unit: str, sub_unit: str) -> str:
	"""Link an existing QC Unit (e.g. a control panel) as installed in this unit."""
	frappe.has_permission("QC Unit", "read", qc_unit, throw=True)
	sub = frappe.get_doc("QC Unit", sub_unit)
	sub.check_permission("write")
	sub.installed_in = qc_unit
	sub.save()
	return sub.name


@frappe.whitelist()
def get_sub_assembly_info(qc_unit: str) -> dict:
	frappe.has_permission("QC Unit", "read", qc_unit, throw=True)
	return {"sub_units": get_sub_units(qc_unit), "blockers": sub_unit_blockers(qc_unit)}
