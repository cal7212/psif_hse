# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Retraining (TRN-700 Rev 1 §4.10).

Every trigger (incident or near miss, NCR / CAPA, audit finding, document revision, return from
absence, manager observation) is recorded as a submitted Retraining Assignment: which employees
must redo which courses, from when and by when, and why. On each listed course the employee's
matrix row gets retrain_from / retrain_due, so training completed before retrain_from no longer
counts: the row is Due until the retraining is done, and Overdue (Not Qualified) after the due date.

apply_retraining() rebuilds those fields from every submitted assignment, so submitting and
cancelling are both safe to repeat.
"""

import json

import frappe
from frappe import _
from frappe.utils import add_days, date_diff, getdate

from hse.training_matrix import status as st
from hse.training_matrix.evidence import needs_evaluation
from hse.training_matrix.lookups import matrix_name

ASSIGNMENT = "Retraining Assignment"
MATRIX = "Employee Training Matrix"
# Besides the employees' own manager (Reports To), these roles may assign retraining.
ASSIGNER_ROLES = ("System Manager", "HR Manager", "Training Coordinator", "Quality Manager")


def can_assign(employee: str, user: str | None = None) -> bool:
	user = user or frappe.session.user
	if user == "Administrator" or set(frappe.get_roles(user)) & set(ASSIGNER_ROLES):
		return True
	manager = frappe.db.get_value("Employee", employee, "reports_to")
	return bool(manager and frappe.db.get_value("Employee", manager, "user_id") == user)


def latest_assignments(employee: str) -> dict[str, frappe._dict]:
	"""{course: the latest submitted assignment covering it} for one employee."""
	parents = frappe.get_all(
		"Retraining Assignment Employee",
		filters={"employee": employee, "parenttype": ASSIGNMENT},
		pluck="parent",
	)
	if not parents:
		return {}
	active = {
		a.name: a
		for a in frappe.get_all(
			ASSIGNMENT,
			filters={"name": ["in", parents], "docstatus": 1},
			fields=["name", "effective_date", "due_date"],
		)
	}
	latest: dict[str, frappe._dict] = {}
	for c in frappe.get_all(
		"Retraining Assignment Course",
		filters={"parent": ["in", list(active) or [""]], "parenttype": ASSIGNMENT},
		fields=["parent", "training_requirement"],
	):
		a = active[c.parent]
		key = (getdate(a.effective_date), getdate(a.due_date), a.name)
		cur = latest.get(c.training_requirement)
		if not cur or key > (getdate(cur.effective_date), getdate(cur.due_date), cur.name):
			latest[c.training_requirement] = a
	return latest


def apply_retraining(employee: str) -> None:
	name = matrix_name(employee)
	if not name:
		return
	matrix = frappe.get_doc(MATRIX, name)
	latest = latest_assignments(employee)
	rows = {r.training_requirement: r for r in matrix.items}
	for course, a in latest.items():
		row = rows.get(course)
		if not row:  # retraining on a course the role doesn't otherwise need
			row = matrix.append(
				"items",
				{
					"training_requirement": course,
					"requirement_code": st.REQUIRED,
					"assigned_on": a.effective_date,
				},
			)
		row.update(
			{"retrain_from": a.effective_date, "retrain_due": a.due_date, "retraining_assignment": a.name}
		)
	for row in matrix.items:
		if row.retraining_assignment and row.training_requirement not in latest:
			row.update({"retrain_from": None, "retrain_due": None, "retraining_assignment": None})
	matrix.flags.ignore_permissions = True
	matrix.save()
	# re-sync so retraining rows outside the role are labelled, and dropped again once closed
	from hse.training_matrix.matrix import sync_matrix

	sync_matrix(employee)


def create_assignment(
	reason_type: str,
	employees: list[str],
	courses: list[str],
	effective_date,
	due_date,
	reason: str,
	reference_doctype: str | None = None,
	reference_name: str | None = None,
	delivery: str = "As Per Course",
	notify: bool = True,
) -> str:
	doc = frappe.get_doc(
		{
			"doctype": ASSIGNMENT,
			"reason_type": reason_type,
			"reference_doctype": reference_doctype,
			"reference_name": reference_name,
			"effective_date": effective_date,
			"due_date": due_date,
			"delivery": delivery,
			"reason": reason,
			"employees": [{"employee": e} for e in employees],
			"courses": [{"training_requirement": c} for c in courses],
		}
	)
	doc.flags.ignore_permissions = True
	doc.flags.skip_notify = not notify
	doc.insert()
	doc.submit()
	return doc.name


# ---------------------------------------------------------------- Return from Absence
def absence_courses(employee: str) -> list[str]:
	"""High-hazard courses and courses verified by a practical evaluation that the employee needs."""
	rows = frappe.get_all(
		"Employee Training Matrix Item",
		filters={"parent": matrix_name(employee) or employee, "parenttype": MATRIX, "is_required": 1},
		fields=["training_requirement", "high_hazard"],
	)
	if not rows:
		return []
	verification = {
		r.name: r.verification_method
		for r in frappe.get_all(
			"Training Requirement",
			filters={"name": ["in", [r.training_requirement for r in rows]]},
			fields=["name", "verification_method"],
		)
	}
	return sorted(
		r.training_requirement
		for r in rows
		if r.high_hazard or needs_evaluation(verification.get(r.training_requirement))
	)


@frappe.whitelist()
def record_return_from_absence(
	employee: str, absence_from: str, return_date: str, extra_courses: str | list | None = None
) -> str | None:
	"""Manager or HR records a return after an extended absence (absences are not in Frappe HR)."""
	if not can_assign(employee):
		frappe.throw(_("Only the employee's manager, HR or Quality can record this."), frappe.PermissionError)
	if getdate(return_date) < getdate(absence_from):
		frappe.throw(_("The return date cannot be before the absence started."))
	settings = frappe.get_cached_doc("Training Matrix Settings")
	threshold = settings.absence_days or 90
	days = date_diff(return_date, absence_from)
	if days < threshold:
		frappe.msgprint(
			_("{0} days away is under the {1}-day threshold, so no retraining is required.").format(
				days, threshold
			)
		)
		return None
	extras = json.loads(extra_courses) if isinstance(extra_courses, str) else (extra_courses or [])
	courses = sorted(set(absence_courses(employee)) | set(extras))
	if not courses:
		frappe.msgprint(_("No high-hazard or practically evaluated courses are on this employee's matrix."))
		return None
	name = create_assignment(
		"Return from Absence",
		[employee],
		courses,
		return_date,
		add_days(return_date, settings.absence_due_days or 0),
		_("Returned on {0} after {1} days away (TRN-700 §4.10).").format(
			frappe.format(return_date, "Date"), days
		),
		reference_doctype="Employee",
		reference_name=employee,
	)
	frappe.msgprint(_("Retraining assigned for {0} course(s): {1}").format(len(courses), name))
	return name


# ---------------------------------------------------------------- Get Employees (many at once)
BACKGROUND_AT = 20  # more employees than this: matrix updates run in the background
BASES = ("All Active Employees", "Department", "Training Role", "Designation", "Trained on the Courses")


@frappe.whitelist()
def get_employees(basis: str, value: str | None = None, courses: str | list | None = None) -> list[dict]:
	"""Employees for the Get Employees button on a Retraining Assignment.

	Managers without an assigner role only get their own direct reports, as in validate().
	"""
	if basis not in BASES:
		frappe.throw(_("Choose how to select employees."))
	if basis not in (BASES[0], BASES[4]) and not value:
		frappe.throw(_("Choose the {0}.").format(_(basis)))
	filters = {"status": "Active"}
	names = None
	if basis == "Department":
		filters["department"] = value
	elif basis == "Designation":
		filters["designation"] = value
	elif basis == "Training Role":
		names = frappe.get_all(
			"Employee Training Matrix Role",
			filters={"parenttype": MATRIX, "training_role": value},
			pluck="parent",
			distinct=True,
		)
	elif basis == "Trained on the Courses":
		from hse.document_control.doctype.document_revision.document_revision import trained_employees

		courses = json.loads(courses) if isinstance(courses, str) else (courses or [])
		if not courses:
			frappe.throw(_("Add the courses first."))
		names = sorted({e for c in courses for e in trained_employees(c)})
	if names is not None:
		filters["name"] = ["in", names or [""]]
	user = frappe.session.user
	if user != "Administrator" and not set(frappe.get_roles(user)) & set(ASSIGNER_ROLES):
		me = frappe.db.get_value("Employee", {"user_id": user}, "name")
		filters["reports_to"] = me or ""
	return frappe.get_all(
		"Employee",
		filters=filters,
		fields=["name as employee", "employee_name"],
		order_by="employee_name asc",
	)


def apply_many(employees: list[str]) -> None:
	for employee in employees:
		try:
			apply_retraining(employee)
		except Exception:
			frappe.log_error(
				title=_("Retraining could not be applied to {0}").format(employee),
				reference_doctype=MATRIX,
				reference_name=employee,
			)


def apply_to(employees: list[str], assignment: str) -> bool:
	"""Update each matrix now, or in the background for a long list. True when queued."""
	if len(employees) <= BACKGROUND_AT:
		for employee in employees:
			apply_retraining(employee)
		return False
	frappe.enqueue(
		"hse.training_matrix.retraining.apply_many",
		queue="long",
		timeout=1800,
		job_id=f"hse_retraining_{assignment}",
		deduplicate=True,
		enqueue_after_commit=True,
		employees=employees,
	)
	return True


# ---------------------------------------------------------------- Training actions on incidents / NCRs
# Source report -> the corrective action table a retraining is tracked on.
ACTION_TABLES = {"Injury_Illness Report": "corrective_actions", "Nonconformance Report": "capa_actions"}
ACTION = "Incident Corrective Action"
TRAINING_ACTION = "Training"


def progress(assignment) -> tuple[int, int, object]:
	"""(employees done, employees listed, last completion) for a submitted assignment.

	Done means every listed course was completed on or after the effective date.
	"""
	# someone who has left can't retrain, so they don't hold the action open
	employees = frappe.get_all(
		"Employee",
		filters={"name": ["in", [r.employee for r in assignment.employees] or [""]], "status": "Active"},
		pluck="name",
	)
	courses = [r.training_requirement for r in assignment.courses]
	if not employees or not courses:
		return 0, len(employees), None
	rows = frappe.get_all(
		"Employee Training Matrix Item",
		filters={
			"parenttype": MATRIX,
			"parent": ["in", employees],
			"training_requirement": ["in", courses],
			"completed_on": [">=", assignment.effective_date],
		},
		fields=["parent", "training_requirement", "completed_on"],
	)
	done_courses: dict[str, set] = {}
	last = None
	for r in rows:
		done_courses.setdefault(r.parent, set()).add(r.training_requirement)
		last = max(last, getdate(r.completed_on)) if last else getdate(r.completed_on)
	done = [e for e in employees if done_courses.get(e, set()) >= set(courses)]
	return len(done), len(employees), last


def link_corrective_action(assignment) -> str | None:
	"""On submit: tie the retraining to a Training action on its incident / NCR, adding one if none
	was chosen. Returns the action row name."""
	table = ACTION_TABLES.get(assignment.reference_doctype)
	if not table or not assignment.reference_name:
		return None
	parent = assignment.reference_doctype, assignment.reference_name
	row = None
	if assignment.corrective_action:
		row = frappe.db.get_value(
			ACTION,
			{"name": assignment.corrective_action, "parenttype": parent[0], "parent": parent[1]},
			"name",
		)
	courses = ", ".join(r.training_requirement for r in assignment.courses)
	if row:
		frappe.db.set_value(ACTION, row, "retraining_assignment", assignment.name)
		if not frappe.db.get_value(ACTION, row, "date_due"):
			frappe.db.set_value(ACTION, row, "date_due", assignment.due_date)
	else:
		idx = frappe.db.count(ACTION, {"parenttype": parent[0], "parent": parent[1], "parentfield": table})
		doc = frappe.get_doc(
			{
				"doctype": ACTION,
				"parenttype": parent[0],
				"parent": parent[1],
				"parentfield": table,
				"idx": idx + 1,
				"title": _("Retraining: {0}").format(courses)[:140],
				"action_type": TRAINING_ACTION,
				"priority": "Medium",
				"assigned_to": assignment.owner if assignment.owner != "Administrator" else None,
				"date_start": assignment.effective_date,
				"date_due": assignment.due_date,
				"task_description": _("{0} employee(s) retrain on {1} ({2}).").format(
					len(assignment.employees), courses, assignment.name
				),
				"retraining_assignment": assignment.name,
			}
		)
		doc.db_insert()
		row = doc.name
	refresh_action_summary(*parent)
	assignment.db_set("corrective_action", row, update_modified=False)
	from hse.hse.action_reminders import on_update as assign_actions

	assign_actions(frappe.get_doc(*parent))  # ToDo for whoever the Training action is assigned to
	return row


def unlink_corrective_action(assignment) -> None:
	frappe.db.set_value(ACTION, {"retraining_assignment": assignment.name}, "retraining_assignment", None)


def refresh_action_summary(doctype: str, name: str) -> None:
	"""Next Action Due / All Actions Completed on an Injury_Illness Report after a row changes."""
	if doctype != "Injury_Illness Report":
		return
	from hse.hse.doctype.injury_illness_report.injury_illness_report import corrective_action_summary

	rows = frappe.get_all(
		ACTION,
		filters={"parenttype": doctype, "parent": name, "parentfield": ACTION_TABLES[doctype]},
		fields=["date_due", "date_done"],
	)
	due, done = corrective_action_summary(rows)
	frappe.db.set_value(doctype, name, {"date_due": due, "date_done": done}, update_modified=False)


def complete_training_actions() -> list[str]:
	"""Daily: a Training action whose retraining everyone has finished gets its Completion Date."""
	completed = []
	for row in frappe.get_all(
		ACTION,
		filters={"retraining_assignment": ["is", "set"], "date_done": ["is", "not set"]},
		fields=["name", "parent", "parenttype", "retraining_assignment"],
	):
		assignment = frappe.get_doc(ASSIGNMENT, row.retraining_assignment)
		if assignment.docstatus != 1:
			continue
		done, total, last = progress(assignment)
		if total and done == total:
			frappe.db.set_value(ACTION, row.name, "date_done", last or getdate(), update_modified=False)
			refresh_action_summary(row.parenttype, row.parent)
			completed.append(row.name)
	return completed
