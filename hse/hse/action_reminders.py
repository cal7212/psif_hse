# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Corrective action reminders on Injury_Illness Reports and Nonconformance Reports.

Both use the Incident Corrective Action table (incident Corrective Actions; NCR CAPA and SCAR / SPAR
actions). For every open action with an Assigned To user:

- When the report is saved, the user gets one ToDo on it (hse.hse.assignments.assign); once all of
  their actions on it have a Completion Date, that ToDo is closed.
- Daily, the user is emailed at each Remind At point before the Due Date (PSIF IMS Email Settings,
  default 7, 3 days), then weekly once overdue. The first overdue reminder copies the Safety Manager
  (incidents) or the Quality Manager (NCRs); the escalation recipients in Training Matrix Settings
  stand in when nobody holds that role.
- Overdue actions are listed by department in the Monday leadership summary
  (hse.training_matrix.expiry_reminders).

The action row keeps the due date reminded for, the last point sent and when, so each point is sent
once; changing the Due Date starts again.
"""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import date_diff, escape_html, get_url_to_form, getdate, today

from hse.hse.assignments import assign
from hse.hse.email_settings import email_enabled, email_sender
from hse.training_matrix.expiry_reminders import parse_thresholds, reminder_stage

ACTION = "Incident Corrective Action"
DEFAULT_THRESHOLDS = (7, 3)
TODO_PREFIX = "Corrective action"
# Source report -> its action tables and who hears about overdue actions.
SOURCES = {
	"Injury_Illness Report": {
		"tables": ("corrective_actions",),
		"overdue_role": "Safety Manager",
		"label": "Incident",
	},
	"Nonconformance Report": {
		"tables": ("capa_actions", "scar_actions"),
		"overdue_role": "Quality Manager",
		"label": "NCR",
	},
}


# ---------------------------------------------------------------- rules (no database; unit tested)
def cycle(row) -> tuple[int | None, object]:
	"""(last point sent, last reminded) for the action's current due date."""
	if row.get("reminder_for") and getdate(row.reminder_for) == getdate(row.date_due):
		return row.get("reminder_stage") or None, row.get("reminded_on")
	return None, None


def first_overdue(row, on_date) -> bool:
	"""Overdue, and not yet reminded since it went overdue."""
	if date_diff(row.date_due, on_date) >= 0:
		return False
	_stage, last = cycle(row)
	return not last or getdate(last) <= getdate(row.date_due)


def thresholds() -> list[int]:
	value = frappe.get_cached_doc("PSIF IMS Email Settings").get("action_reminder_days")
	return parse_thresholds(value) or list(DEFAULT_THRESHOLDS)


# ---------------------------------------------------------------- ToDos when assigned (doc_events)
def on_update(doc, method=None):
	"""Injury_Illness Report / Nonconformance Report saved: ToDo each Assigned To user with open
	actions; close the ToDo of anyone whose actions are all complete."""
	source = SOURCES.get(doc.doctype)
	if not source or doc.docstatus == 2 or doc.get("status") == "Cancelled":
		return
	rows = [r for table in source["tables"] for r in doc.get(table) or []]
	open_by_user: dict[str, list] = defaultdict(list)
	for r in rows:
		if r.assigned_to and not r.date_done:
			open_by_user[r.assigned_to].append(r)
	for user, items in open_by_user.items():
		assign(
			[user],
			doc.doctype,
			doc.name,
			_("{0} on {1} {2}: {3}. Due {4}.").format(
				_(TODO_PREFIX),
				_(source["label"]),
				doc.name,
				"; ".join(r.title or _(r.action_type or "") for r in items),
				", ".join(
					sorted({frappe.format(r.date_due, "Date") for r in items if r.date_due}) or [_("not set")]
				),
			),
		)
	close_todos(doc.doctype, doc.name, keep=set(open_by_user))


def on_cancel(doc, method=None):
	close_todos(doc.doctype, doc.name, keep=set())


def close_todos(doctype: str, name: str, keep: set[str]) -> None:
	for todo in frappe.get_all(
		"ToDo",
		filters={
			"reference_type": doctype,
			"reference_name": name,
			"status": "Open",
			"description": ["like", f"%{_(TODO_PREFIX)}%"],
		},
		fields=["name", "allocated_to"],
	):
		if todo.allocated_to not in keep:
			frappe.db.set_value("ToDo", todo.name, "status", "Closed")


# ---------------------------------------------------------------- data
FIELDS = [
	"name",
	"parent",
	"parenttype",
	"parentfield",
	"title",
	"action_type",
	"assigned_to",
	"responsible_party",
	"date_due",
	"reminder_for",
	"reminder_stage",
	"reminded_on",
]


def open_actions() -> list[frappe._dict]:
	"""Open actions with a due date on reports that are not cancelled."""
	rows = []
	for doctype, source in SOURCES.items():
		found = frappe.get_all(
			ACTION,
			filters={
				"parenttype": doctype,
				"parentfield": ["in", source["tables"]],
				"date_done": ["is", "not set"],
				"date_due": ["is", "set"],
			},
			fields=FIELDS,
		)
		parents = {r.parent for r in found}
		if not parents:
			continue
		filters = {"name": ["in", list(parents)], "docstatus": ["<", 2]}
		if frappe.get_meta(doctype).has_field("status") and doctype == "Nonconformance Report":
			filters["status"] = ["!=", "Cancelled"]
		live = set(frappe.get_all(doctype, filters=filters, pluck="name"))
		rows += [r for r in found if r.parent in live]
	return rows


def users_info(users) -> dict[str, frappe._dict]:
	"""{user: {full_name, department}} for assignees, the department from their Employee record."""
	users = [u for u in set(users) if u]
	if not users:
		return {}
	departments = {
		e.user_id: e.department
		for e in frappe.get_all(
			"Employee",
			filters={"user_id": ["in", users], "status": "Active"},
			fields=["user_id", "department"],
		)
	}
	return {
		u.name: frappe._dict(full_name=u.full_name, department=departments.get(u.name), enabled=u.enabled)
		for u in frappe.get_all(
			"User", filters={"name": ["in", users]}, fields=["name", "full_name", "enabled"]
		)
	}


def overdue_actions(on_date=None) -> list[frappe._dict]:
	"""For the leadership summary: open actions past their due date, with the assignee's department."""
	on_date = getdate(on_date or today())
	rows = [r for r in open_actions() if getdate(r.date_due) < on_date]
	info = users_info(r.assigned_to for r in rows)
	for r in rows:
		user = info.get(r.assigned_to) or frappe._dict()
		r.department = user.department
		r.assignee_name = user.full_name or r.responsible_party
	return sorted(rows, key=lambda r: getdate(r.date_due))


def overdue_recipients(doctype: str) -> list[str]:
	from hse.training_matrix.notifications import escalation_recipients, users_with_roles

	return sorted(users_with_roles([SOURCES[doctype]["overdue_role"]])) or escalation_recipients()


# ---------------------------------------------------------------- daily reminders
def send_action_reminders(on_date=None) -> dict:
	"""One email per assignee for the actions at a reminder point today. Returns counts."""
	on_date = getdate(on_date or today())
	points = thresholds()
	due_by_user: dict[str, list] = defaultdict(list)
	for r in open_actions():
		if not r.assigned_to:
			continue
		last_stage, last_reminded = cycle(r)
		stage = reminder_stage(date_diff(r.date_due, on_date), points, last_stage, last_reminded, on_date)
		if stage:
			r.stage = stage
			r.first_overdue = first_overdue(r, on_date)
			due_by_user[r.assigned_to].append(r)
	if not due_by_user:
		return {"emails": 0, "rows": 0}
	info = users_info(due_by_user)
	send = email_enabled("action_reminder_email")
	sender = email_sender("action_reminder_email")
	emails = rows_done = 0
	for user, items in due_by_user.items():
		person = info.get(user)
		if send and person and person.enabled:
			escalate = {r.parenttype for r in items if r.first_overdue}
			cc = sorted({u for d in escalate for u in overdue_recipients(d)} - {user})
			frappe.sendmail(
				sender=sender,
				recipients=[user],
				cc=cc,
				subject=_subject(items, on_date),
				message=_html(items, person, on_date),
			)
			emails += 1
		for r in items:
			frappe.db.set_value(
				ACTION,
				r.name,
				{"reminder_for": r.date_due, "reminder_stage": r.stage, "reminded_on": on_date},
				update_modified=False,
			)
			rows_done += 1
	return {"emails": emails, "rows": rows_done}


def action_link(doctype: str, name: str) -> str:
	label = "{} {}".format(_(SOURCES.get(doctype, {}).get("label", doctype)), name)
	return f'<a href="{get_url_to_form(doctype, name)}">{escape_html(label)}</a>'


def _subject(items, on_date) -> str:
	soonest = min(date_diff(r.date_due, on_date) for r in items)
	if soonest < 0:
		return _("Overdue: {0} corrective action(s) past their due date").format(
			sum(1 for r in items if date_diff(r.date_due, on_date) < 0)
		)
	return _("Reminder: {0} corrective action(s) due in {1} days").format(len(items), soonest)


def _html(items, person, on_date) -> str:
	from hse.training_matrix.notifications import _table

	def days(r):
		d = date_diff(r.date_due, on_date)
		return f"<b>{_('{0} days late').format(-d)}</b>" if d < 0 else str(d)

	table = _table(
		[_("Action"), _("Type"), _("Report"), _("Due"), _("Days left")],
		[
			[
				escape_html(r.title or ""),
				escape_html(_(r.action_type or "")),
				action_link(r.parenttype, r.parent),
				frappe.format(r.date_due, "Date"),
				days(r),
			]
			for r in sorted(items, key=lambda r: getdate(r.date_due))
		],
	)
	return (
		f"<p>{_('Hello {0},').format(escape_html(person.full_name or ''))}</p>"
		f"<p>{escape_html(_('These corrective actions are assigned to you. Complete each one by its due date and enter the Completion Date on the report.'))}</p>"
		+ table
		+ '<p style="color:#888;font-size:12px">'
		+ escape_html(
			_(
				"Training actions linked to a Retraining Assignment are completed automatically once everyone has retrained."
			)
		)
		+ "</p>"
	)
