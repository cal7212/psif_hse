# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""PSIF Welding Workmanship Standard rules on the weld record (C. Vickers review, patch 0017).

- Section 2 / 8 records: each welder row on the QC Unit records the material group, process and
  filler metal welded.
- Section 2 qualification: one shop test per material group and process. A Skill Definition tagged
  with a Welding Material Group and Welding Process is that qualification. Under PSIF Workmanship,
  a welder needs an active authorization for a tagged skill that matches the row, when the shop has
  tagged one; otherwise the stage's workmanship welder skill still applies.
- Section 2 lapse: the authorization stops counting once the welder has no accepted weld-stage
  inspection in that material group and process for the skill's lapse period (6 months by default),
  unless it was granted inside the period.
- Section 2 / 8 independent inspection: the inspector at a weld stage is not one of the unit's welders.

Code work (Required by Design / by Customer) keeps the code welder skill on the stage: the code's
own qualification replaces the shop test.
"""

import frappe
from frappe import _
from frappe.utils import add_months, cint, getdate

CARBON, STAINLESS, ALUMINUM, CARBON_TO_STAINLESS = (
	"Carbon Steel",
	"Stainless Steel",
	"Aluminum",
	"Carbon to Stainless",
)
MATERIAL_GROUPS = (CARBON, STAINLESS, ALUMINUM, CARBON_TO_STAINLESS)
PROCESSES = ("GMAW (MIG)", "GTAW (TIG)", "FCAW", "SMAW (Stick)")
DEFAULT_LAPSE_MONTHS = 6


def qualification_group(material_group: str | None) -> str | None:
	"""The shop-test material group that covers a row: carbon to stainless (ER309L) is welded by a
	stainless-qualified welder."""
	return STAINLESS if material_group == CARBON_TO_STAINLESS else material_group


def row_groups(group: str | None) -> tuple[str, ...]:
	"""Welder-row material groups that count as welding in a qualification group."""
	return (STAINLESS, CARBON_TO_STAINLESS) if group == STAINLESS else (group,)


def qualifying_skills(material_group: str | None, process: str | None) -> list[dict]:
	"""Enabled Skill Definitions tagged with this material group and process."""
	group = qualification_group(material_group)
	if not group or not process:
		return []
	return frappe.get_all(
		"Skill Definition",
		filters={"disabled": 0, "welding_material_group": group, "welding_process": process},
		fields=["name", "welding_lapse_months"],
	)


def last_weld_date(employee: str, material_group: str, process: str, on_date=None):
	"""Date of the welder's latest accepted weld-stage inspection in this material group and process."""
	on = getdate(on_date) if on_date else getdate()
	groups = row_groups(qualification_group(material_group))
	rows = frappe.db.sql(
		"""
		select max(i.inspection_date)
		from `tabQC Inspection` i
		join `tabQC Stage` s on s.name = i.stage
		join `tabQC Unit Welder` w on w.parent = i.qc_unit and w.parenttype = 'QC Unit'
		where i.docstatus = 1 and i.status = 'Accepted' and s.weld_record = 1
			and w.employee = %(employee)s and w.welding_process = %(process)s
			and w.material_group in %(groups)s and i.inspection_date <= %(on)s
		""",
		{"employee": employee, "process": process, "groups": groups, "on": on},
	)
	return rows[0][0] if rows and rows[0][0] else None


def lapsed(
	authorization: str, employee: str, material_group: str, process: str, lapse_months: int, on_date=None
) -> bool:
	"""True when the authorization is older than the lapse period and the welder has not welded this
	material group and process within it."""
	months = DEFAULT_LAPSE_MONTHS if lapse_months is None else cint(lapse_months)
	if months <= 0:
		return False
	on = getdate(on_date) if on_date else getdate()
	start = getdate(add_months(on, -months))
	granted = frappe.db.get_value("Skill Authorization", authorization, "authorization_date")
	if granted and getdate(granted) >= start:
		return False
	last = last_weld_date(employee, material_group, process, on)
	return not (last and getdate(last) >= start)


def authorization_for(employee: str, material_group: str | None, process: str | None, on_date=None):
	"""(tagged skills exist, the welder's active and unlapsed authorization or None)."""
	from hse.shop_qc.doctype.qc_inspection.qc_inspection import active_authorization

	skills = qualifying_skills(material_group, process)
	for skill in skills:
		name = active_authorization(employee, skill.name, on_date)
		if name and not lapsed(name, employee, material_group, process, skill.welding_lapse_months, on_date):
			return True, name
	return bool(skills), None


def row_errors(row, workmanship: bool, on_date) -> list[str]:
	"""Record and qualification problems on one welder row."""
	who = row.employee_name or row.employee
	missing = [
		label
		for field, label in (
			("material_group", _("material group")),
			("welding_process", _("process")),
			("filler_metal", _("filler metal")),
		)
		if not row.get(field)
	]
	if missing:
		return [_("{0}: enter the {1} welded.").format(who, ", ".join(missing))]
	if not workmanship:
		return []
	tagged, name = authorization_for(row.employee, row.material_group, row.welding_process, on_date)
	if tagged and not name:
		return [
			_(
				"{0} has no active {1} {2} welding qualification, or it lapsed with no weld in that material and process within its lapse period (Welding Workmanship Standard, Section 2)."
			).format(who, qualification_group(row.material_group), row.welding_process)
		]
	return []


def inspector_is_welder(unit, inspected_by: str | None) -> bool:
	"""The independent inspection is made by someone who did not weld on the unit."""
	return bool(inspected_by) and any(r.employee == inspected_by for r in unit.get("welders") or [])
