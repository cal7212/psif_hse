# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Corrective / preventive actions on the Nonconformance Report move into action tables.

The SCAR tab's Corrective Action, C/A Assignee and C/A Assignee Date, and the CAPA tab's
Corrective Action and Preventive Action, become rows of the SCAR / SPAR Actions and CAPA Actions
tables (the Incident Corrective Action rows used by the Injury_Illness Report). A record that
already has rows in a table is left alone; a CAPA's Correction Completed date becomes its rows'
Completion Date. The old columns stay in the database (Frappe does
not drop them) and are read directly here.
"""

import frappe
from frappe.utils import cstr

from hse.quality_metrics.actions import (
	ACTION_DOCTYPE,
	CORRECTIVE_ACTION,
	PREVENTIVE_ACTION,
	action_row,
)

PARENT = "Nonconformance Report"
PREVENTIVE_TYPE = "Preventive (SPAR)"


def execute():
	scar = move(
		"scar_actions",
		("scar_corrective_action", "scar_assignee", "scar_assignee_date", "scar_type"),
		scar_rows,
	)
	capa = move(
		"capa_actions",
		("capa_corrective_action", "capa_preventive_action", "capa_assigned_to", "capa_correction_done"),
		capa_rows,
	)
	if scar or capa:
		print(f"Moved actions into tables on {scar} SCAR(s) and {capa} CAPA(s).")


def move(table: str, columns: tuple, make_rows) -> int:
	present = [c for c in columns if frappe.db.has_column(PARENT, c)]
	if not present or not any(c.endswith("_action") for c in present):
		return 0
	have_rows = set(
		frappe.get_all(
			ACTION_DOCTYPE,
			filters={"parenttype": PARENT, "parentfield": table},
			pluck="parent",
			distinct=True,
		)
	)
	cols = ", ".join(f"`{c}`" for c in present)
	moved = 0
	for old in frappe.db.sql(f"select name, {cols} from `tab{PARENT}`", as_dict=True):
		if old.name in have_rows:
			continue
		rows = [r for r in make_rows(old) if r]
		for idx, values in enumerate(rows, start=1):
			frappe.get_doc(
				{
					"doctype": ACTION_DOCTYPE,
					"parent": old.name,
					"parenttype": PARENT,
					"parentfield": table,
					"idx": idx,
					**values,
				}
			).db_insert()
		moved += bool(rows)
	return moved


def scar_rows(old) -> list:
	kind = PREVENTIVE_ACTION if old.get("scar_type") == PREVENTIVE_TYPE else CORRECTIVE_ACTION
	return [
		action_row(
			old.get("scar_corrective_action"),
			kind,
			responsible_party=cstr(old.get("scar_assignee")).strip() or None,
			date_start=old.get("scar_assignee_date"),
		)
	]


def capa_rows(old) -> list:
	user = (
		frappe.db.get_value("Employee", old.capa_assigned_to, "user_id")
		if old.get("capa_assigned_to")
		else None
	)
	# The CAPA's Correction Completed date is when its actions were done.
	done = old.get("capa_correction_done")
	return [
		action_row(old.get("capa_corrective_action"), CORRECTIVE_ACTION, assigned_to=user, date_done=done),
		action_row(old.get("capa_preventive_action"), PREVENTIVE_ACTION, assigned_to=user, date_done=done),
	]
