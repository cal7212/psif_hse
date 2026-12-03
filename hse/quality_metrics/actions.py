# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Corrective / preventive action tables on the Nonconformance Report SCAR / SPAR and CAPA tabs.

Both tabs use the Incident Corrective Action child table of the Injury_Illness Report, so an
action reads the same everywhere: what will be done, its type, who is responsible (Person
Responsible, or Assigned To for a PSIF user), and its due, start, completion and verification
dates.
"""

import frappe
from frappe import _
from frappe.utils import cstr, getdate, nowdate, strip_html

ACTION_DOCTYPE = "Incident Corrective Action"
CORRECTIVE_ACTION, PREVENTIVE_ACTION = "Corrective Action", "Preventive Action"


def prepare_actions(rows, default_type: str, label: str) -> None:
	"""Blank types take the default; dates must be in order and completion not in the future."""
	today = getdate(nowdate())
	for row in rows or []:
		row.title = cstr(row.title).strip()
		if not row.action_type:
			row.action_type = default_type
		tag = _("{0} row {1}").format(label, row.idx)
		done = getdate(row.date_done) if row.date_done else None
		if done and done > today:
			frappe.throw(_("{0}: Completion Date cannot be in the future.").format(tag))
		if row.date_start and row.date_due and getdate(row.date_due) < getdate(row.date_start):
			frappe.throw(_("{0}: Due Date cannot be before the Start Date.").format(tag))
		if row.date_verify and not done:
			frappe.throw(_("{0}: enter the Completion Date before the Verification Date.").format(tag))
		if row.date_verify and done and getdate(row.date_verify) < done:
			frappe.throw(_("{0}: Verification Date cannot be before the Completion Date.").format(tag))


def unassigned(rows) -> list:
	return [r for r in rows or [] if not r.assigned_to and not cstr(r.responsible_party).strip()]


def open_actions(rows) -> list:
	return [r for r in rows or [] if not r.date_done]


def has_action(rows, action_type: str | None = None) -> bool:
	return any(r.title and (action_type is None or r.action_type == action_type) for r in rows or [])


def action_row(text, action_type: str, **values) -> dict | None:
	"""An action row from a free-text action (HTML allowed): its first line is the title."""
	plain = strip_html(cstr(text).replace("</p>", "\n").replace("<br>", "\n")).strip()
	if not plain:
		return None
	title = plain.splitlines()[0].strip()[:140]
	return {
		"title": title,
		"action_type": action_type,
		"task_description": plain if plain != title else None,
		**{k: v for k, v in values.items() if v},
	}
