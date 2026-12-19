# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Due reminders: renew training before it expires, and finish retraining on time (TRN-700 §4.9, §4.10).

Daily at 06:00, after the matrix refresh:
- Expiring training: an employee whose required, completed training expires within the first
  Remind At point (Training Matrix Settings, default 90, 60, 30 days) is emailed when each point is
  reached. Inside the last point, and after expiry, the reminder repeats weekly until renewed.
- Retraining: an employee on an open Retraining Assignment is emailed at each Retraining Remind At
  point (default 7, 3 days) before its due date, then weekly once overdue with their manager copied.
- With the first reminder the LMS course is reopened (lesson progress cleared) so it can be retaken
  straight away, instead of waiting for the 30-day reopening in lms.reopen_due_refreshers.
  Retraining delivered Read & Acknowledge or Instructor-led is not reopened.
- Training actions on incidents and NCRs whose retraining everyone has finished are completed, and
  corrective action reminders go out (hse.hse.action_reminders).

Mondays at 07:30 the leadership recipients get, by department: training expiring within the first
point or already expired, open retraining, overdue corrective actions, and what was renewed or
retrained in the last 7 days.

The matrix row keeps the date being reminded for, the last point sent and when, so each point is
sent once. Renewing the training moves the due date and starts a new cycle. PSIF IMS Email Settings
switches each email off.
"""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import add_days, date_diff, escape_html, flt, get_url, getdate, today

from hse.hse.email_settings import email_enabled, email_sender
from hse.training_matrix import lms
from hse.training_matrix.matrix import MANAGE_ROLES, retraining_open
from hse.training_matrix.notifications import (
	_link,
	_recipients,
	_table,
	manager_users_only,
	report_recipients,
)

MATRIX = "Employee Training Matrix"
ITEM = "Employee Training Matrix Item"
DEFAULT_THRESHOLDS = (90, 60, 30)
DEFAULT_RETRAINING_THRESHOLDS = (7, 3)
REPEAT_DAYS = 7
RENEWED_DAYS = 7
# LMS Courses page on the Enrolled tab: LMS defaults to Published but reads ?tab= on load.
LMS_ENROLLED = "/lms/courses?tab=enrolled"


# ---------------------------------------------------------------- rules (no database; unit tested)
def parse_thresholds(text) -> list[int]:
	"""'90, 60, 30' -> [90, 60, 30] (largest first). [] for blank or anything not a whole number."""
	parts = [p.strip() for p in str(text or "").replace(";", ",").split(",") if p.strip()]
	try:
		days = {int(p) for p in parts}
	except ValueError:
		return []
	if any(d <= 0 for d in days):
		return []
	return sorted(days, reverse=True)


def reminder_stage(days_left: int, thresholds, last_stage, last_reminded, on_date) -> int | None:
	"""The Remind At point to send today, or None.

	Each point is sent once, the first day days_left is at or under it (a skipped point is not
	sent late: only the nearest one is). At or under the last point the reminder repeats every
	REPEAT_DAYS days, including after expiry.
	"""
	if not thresholds:
		return None
	crossed = [t for t in thresholds if days_left <= t]
	if not crossed:
		return None
	stage = min(crossed)
	if not last_stage or stage < last_stage:
		return stage
	final = stage == min(thresholds)
	if final and (not last_reminded or date_diff(on_date, last_reminded) >= REPEAT_DAYS):
		return stage
	return None


def cycle(row) -> tuple[int | None, object]:
	"""(last point sent, last reminded) for the row's current expiry; a renewal starts afresh."""
	if row.get("expiry_reminder_for") and getdate(row.expiry_reminder_for) == getdate(row.due_date):
		return row.get("expiry_reminder_stage") or None, row.get("expiry_reminded_on")
	return None, None


def renewed(row, on_date) -> bool:
	"""Completed in the last RENEWED_DAYS days after being reminded for an earlier date (an expiry
	or a retraining due date)."""
	if not (row.get("expiry_reminder_for") and row.get("completed_on")):
		return False
	if retraining_open(row):
		return False
	moved = not row.get("due_date") or getdate(row.due_date) > getdate(row.expiry_reminder_for)
	return moved and date_diff(on_date, row.completed_on) < RENEWED_DAYS


def reopened(row) -> bool:
	"""The LMS course was reopened since it was last completed (never completed: nothing to clear)."""
	if not row.get("completed_on"):
		return True
	return bool(row.get("lms_reset_on")) and getdate(row.lms_reset_on) > getdate(row.completed_on)


def is_retraining(row) -> bool:
	return bool(row.get("retraining_assignment")) and retraining_open(row)


# ---------------------------------------------------------------- data
ROW_FIELDS = [
	"name",
	"parent",
	"employee_name",
	"department",
	"training_requirement",
	"course_title",
	"status",
	"due_date",
	"completed_on",
	"in_progress",
	"lms_reset_on",
	"retrain_from",
	"retrain_due",
	"retraining_assignment",
	"expiry_reminder_for",
	"expiry_reminder_stage",
	"expiry_reminded_on",
]


def thresholds() -> list[int]:
	value = frappe.get_cached_doc("Training Matrix Settings").get("expiry_reminder_days")
	return parse_thresholds(value) or list(DEFAULT_THRESHOLDS)


def retraining_thresholds() -> list[int]:
	value = frappe.get_cached_doc("Training Matrix Settings").get("retraining_reminder_days")
	return parse_thresholds(value) or list(DEFAULT_RETRAINING_THRESHOLDS)


def retraining_rows() -> list[frappe._dict]:
	"""Courses on an open Retraining Assignment (due_date is the retraining due date)."""
	rows = frappe.get_all(
		ITEM,
		filters={"parenttype": MATRIX, "active": 1, "retraining_assignment": ["is", "set"]},
		fields=ROW_FIELDS,
		order_by="parent asc, due_date asc",
	)
	return [r for r in rows if is_retraining(r) and r.due_date]


def assignments(names) -> dict[str, frappe._dict]:
	return {
		a.name: a
		for a in frappe.get_all(
			"Retraining Assignment",
			filters={"name": ["in", list(names) or [""]]},
			fields=["name", "reason_type", "reason", "reference_doctype", "reference_name", "delivery"],
		)
	}


def expiring_rows(on_date, days: int) -> list[frappe._dict]:
	"""Required, completed training expiring within `days` days or already expired.

	One-time courses have no due date once done. Frappe compares an empty date as the earliest
	date, so "due_date <= X" alone picked them up as long expired: they were emailed and their
	LMS course reopened. Rows without a due date are left out, in the query and here.
	"""
	rows = frappe.get_all(
		ITEM,
		filters=[
			["parenttype", "=", MATRIX],
			["active", "=", 1],
			["is_required", "=", 1],
			["completed_on", "is", "set"],
			["due_date", "is", "set"],
			["due_date", "<=", add_days(on_date, days)],
		],
		fields=ROW_FIELDS,
		order_by="parent asc, due_date asc",
	)
	return [r for r in rows if r.due_date and not retraining_open(r)]


def renewed_rows(on_date) -> list[frappe._dict]:
	rows = frappe.get_all(
		ITEM,
		filters={
			"parenttype": MATRIX,
			"active": 1,
			"expiry_reminder_for": ["is", "set"],
			"completed_on": [">", add_days(on_date, -RENEWED_DAYS)],
		},
		fields=ROW_FIELDS,
	)
	return [r for r in rows if renewed(r, on_date)]


def contacts(employees) -> dict[str, frappe._dict]:
	"""{employee: {user, email}} for active employees. The email falls back to the HR address."""
	out = {}
	for e in frappe.get_all(
		"Employee",
		filters={"name": ["in", list(employees) or [""]], "status": "Active"},
		fields=["name", "user_id", "company_email", "prefered_email", "personal_email"],
	):
		out[e.name] = frappe._dict(
			user=e.user_id, email=e.user_id or e.prefered_email or e.company_email or e.personal_email
		)
	return out


def course_progress(pairs) -> dict[tuple[str, str], float]:
	"""{(user, course): LMS progress %}."""
	users = list({u for u, _c in pairs if u})
	if not users or not lms.installed():
		return {}
	return {
		(e.member, e.course): flt(e.progress)
		for e in frappe.get_all(
			"LMS Enrollment",
			filters={"member": ["in", users]},
			fields=["member", "course", "progress"],
		)
	}


def lms_courses(requirements) -> dict[str, str]:
	return lms._lms_courses(set(requirements)) if lms.installed() else {}


# ---------------------------------------------------------------- daily: employee reminders + reopening
def due_reminders(on_date) -> dict[str, list]:
	"""{employee: rows to remind today}, expiring training and open retraining together."""
	due_today: dict[str, list] = defaultdict(list)
	points = thresholds()
	candidates = [(r, points) for r in expiring_rows(on_date, max(points))]
	candidates += [(r, retraining_thresholds()) for r in retraining_rows()]
	for r, row_points in candidates:
		last_stage, last_reminded = cycle(r)
		stage = reminder_stage(date_diff(r.due_date, on_date), row_points, last_stage, last_reminded, on_date)
		if stage:
			r.stage = stage
			due_today[r.parent].append(r)
	return due_today


def send_reminders(on_date=None) -> dict:
	"""Returns {"emails": n, "reopened": n, "rows": n} for the run."""
	on_date = getdate(on_date or today())
	due_today = due_reminders(on_date)
	if not due_today:
		return {"emails": 0, "reopened": 0, "rows": 0}

	all_rows = [r for rows in due_today.values() for r in rows]
	people = contacts(due_today)
	courses = lms_courses({r.training_requirement for r in all_rows})
	info = assignments({r.retraining_assignment for r in all_rows if is_retraining(r)})
	send_expiry = email_enabled("expiry_reminder_email")
	send_retraining = email_enabled("retraining_reminder_email")
	emails = reopened_count = row_count = 0
	for employee, rows in due_today.items():
		person = people.get(employee)
		if not person:
			continue  # left the company: the matrix goes inactive on the next sync
		for r in rows:
			course = courses.get(r.training_requirement)
			if not course or not person.user or reopened(r):
				continue
			a = info.get(r.retraining_assignment) if is_retraining(r) else None
			if a and a.delivery != "As Per Course":
				continue  # read & acknowledge or instructor-led: nothing to retake online
			if reopen(person.user, course, r, on_date):
				reopened_count += 1
		emailed = [r for r in rows if (send_retraining if is_retraining(r) else send_expiry)]
		if emailed and person.email:
			progress = course_progress([(person.user, courses.get(r.training_requirement)) for r in emailed])
			overdue_retraining = [
				r for r in emailed if is_retraining(r) and date_diff(r.due_date, on_date) < 0
			]
			cc = [u for u in manager_users_only(employee) if u != person.email] if overdue_retraining else []
			# one email per person: from the expiry account if it has any expiry rows
			only_retraining = all(is_retraining(r) for r in emailed)
			frappe.sendmail(
				sender=email_sender(
					"retraining_reminder_email" if only_retraining else "expiry_reminder_email"
				),
				recipients=[person.email],
				cc=cc,
				subject=_subject(emailed, on_date),
				message=_reminder_html(emailed, person.user, courses, progress, info, on_date),
				reference_doctype=MATRIX,
				reference_name=employee,
			)
			emails += 1
		elif emailed:
			frappe.log_error(
				title=_("Training reminder not sent: {0} has no email address").format(employee),
				reference_doctype=MATRIX,
				reference_name=employee,
			)
		for r in rows:
			frappe.db.set_value(
				ITEM,
				r.name,
				{
					"expiry_reminder_for": r.due_date,
					"expiry_reminder_stage": r.stage,
					"expiry_reminded_on": on_date,
				},
				update_modified=False,
			)
			row_count += 1
	return {"emails": emails, "reopened": reopened_count, "rows": row_count}


def reopen(user: str, course: str, row, on_date) -> bool:
	"""Clear the LMS lesson progress so the course can be retaken; a failure is logged, not raised."""
	savepoint = "hse_expiry_reopen"
	frappe.db.savepoint(savepoint)
	try:
		lms.reopen_course(user, course, row.name, on_date)
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		frappe.log_error(
			title=_("Reopening {0} for {1} failed").format(course, row.parent),
			reference_doctype=MATRIX,
			reference_name=row.parent,
		)
		return False
	row.lms_reset_on = on_date
	return True


def _subject(rows, on_date) -> str:
	soonest = min(date_diff(r.due_date, on_date) for r in rows)
	retraining = any(is_retraining(r) for r in rows)
	if soonest < 0:
		if retraining:
			return _("Action required: your retraining is overdue")
		return _("Action required: your training has expired")
	if retraining:
		return _("Reminder: retraining due in {0} days").format(soonest)
	if len(rows) == 1:
		r = rows[0]
		return _("Reminder: {0} expires in {1} days").format(
			r.course_title or r.training_requirement, soonest
		)
	return _("Reminder: {0} training courses expire soon").format(len(rows))


def _days_left(due_date, on_date) -> str:
	days = date_diff(due_date, on_date)
	return f"<b>{_('{0} days late').format(-days)}</b>" if days < 0 else str(days)


def _course_cell(r, course) -> str:
	label = escape_html(f"{r.training_requirement} {r.course_title or ''}".strip())
	return f'<a href="{get_url("/lms/courses/" + course)}">{label}</a>' if course else label


def _what_to_do(r, course, progress, assignment=None) -> str:
	if r.in_progress:
		return _("Course done. Your practical evaluation is still needed: ask your supervisor.")
	if assignment and assignment.delivery == "Read & Acknowledge":
		return _("Read the document and acknowledge it on My Training.")
	if assignment and assignment.delivery == "Instructor-led":
		return _("Attend the session your manager or the Training Coordinator arranges.")
	if not course:
		return _("Not online. The Training Coordinator will schedule it.")
	if progress > 0:
		return _("{0}% done in Learning. Finish the course and pass its quiz again.").format(
			f"{progress:.0f}"
		)
	return _("Take the course in Learning, including its quiz.")


def _why(assignment) -> str:
	if not assignment:
		return ""
	parts = [_(assignment.reason_type or "")]
	if assignment.reference_name:
		parts.append(f"{_(assignment.reference_doctype)} {assignment.reference_name}")
	return " · ".join(p for p in parts if p)


def _reminder_html(rows, user, courses, progress, info, on_date) -> str:
	name = escape_html(rows[0].employee_name or "")
	html = [f"<p>{_('Hello {0},').format(name)}</p>"]
	retraining = [r for r in rows if is_retraining(r)]
	expiring = [r for r in rows if not is_retraining(r)]

	def cells(r, with_reason=False):
		course = courses.get(r.training_requirement)
		a = info.get(r.retraining_assignment) if with_reason else None
		row = [
			_course_cell(r, course),
			frappe.format(r.due_date, "Date"),
			_days_left(r.due_date, on_date),
		]
		if with_reason:
			row.append(escape_html(_why(a)))
		row.append(escape_html(_what_to_do(r, course, progress.get((user, course), 0), a)))
		return row

	if retraining:
		html.append(
			f"<p>{escape_html(_('You have been assigned retraining. Complete it by the due date (TRN-700 §4.10).'))}</p>"
		)
		html.append(
			_table(
				[_("Course"), _("Due"), _("Days left"), _("Why"), _("What to do")],
				[cells(r, True) for r in retraining],
			)
		)
		reasons = {
			info[r.retraining_assignment].reason
			for r in retraining
			if info.get(r.retraining_assignment) and info[r.retraining_assignment].reason
		}
		for reason in sorted(reasons):
			html.append(f'<p style="color:#555">{escape_html(reason)}</p>')
	if expiring:
		html.append(
			f"<p>{escape_html(_('The training below is required for your role and expires soon. Renew it before the expiry date to stay qualified (TRN-700 §4.9). You can start now: online courses have been reopened for you in Learning.'))}</p>"
		)
		html.append(
			_table(
				[_("Course"), _("Expires"), _("Days left"), _("What to do")],
				[cells(r) for r in expiring],
			)
		)
	html.append(
		f'<p><a href="{get_url(LMS_ENROLLED)}">{_("Open my courses in Learning")}</a>'
		f' &middot; <a href="{get_url("/my-training")}">{_("Open My Training")}</a></p>'
	)
	html.append(
		'<p style="color:#888;font-size:12px">'
		+ escape_html(
			_(
				"You will be reminded before each due date and every week once it has passed, until the training is done."
			)
		)
		+ "</p>"
	)
	return "".join(html)


def daily(on_date=None) -> None:
	from hse.training_matrix.retraining import complete_training_actions

	for step in (send_reminders, lambda _d: complete_training_actions()):
		try:
			step(on_date)
			frappe.db.commit()  # each step stands alone
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=_("Daily training reminders failed"))
	try:
		from hse.hse.action_reminders import send_action_reminders

		send_action_reminders(on_date)
	except Exception:
		frappe.log_error(title=_("Corrective action reminders failed"))


# ---------------------------------------------------------------- weekly: leadership by department
def leadership_recipients() -> list[str]:
	s = frappe.get_cached_doc("Training Matrix Settings")
	return _recipients(s.get("expiry_report_roles"), s.get("expiry_report_users")) or report_recipients()


def by_department(rows) -> dict[str, list]:
	out: dict[str, list] = defaultdict(list)
	for r in rows:
		out[r.get("department") or _("No Department")].append(r)
	return {
		d: sorted(out[d], key=lambda r: (r.employee_name or "", getdate(r.due_date))) for d in sorted(out)
	}


def _status(r, course, progress) -> str:
	if r.in_progress:
		return _("Awaiting evaluation")
	if not course:
		return _("No LMS course: schedule")
	if reopened(r) and progress > 0:
		return _("{0}% in Learning").format(f"{progress:.0f}")
	return _("Not started")


def send_leadership_summary(on_date=None) -> bool:
	from hse.hse.action_reminders import overdue_actions

	on_date = getdate(on_date or today())
	if not email_enabled("expiry_leadership_email"):
		return False
	recipients = leadership_recipients()
	window = max(thresholds())
	rows = expiring_rows(on_date, window)
	retraining = retraining_rows()
	actions = overdue_actions(on_date)
	done = renewed_rows(on_date)
	if not recipients or not (rows or retraining or actions or done):
		return False
	expired = sum(1 for r in rows if getdate(r.due_date) < on_date)
	late = sum(1 for r in retraining if getdate(r.due_date) < on_date)
	frappe.sendmail(
		sender=email_sender("expiry_leadership_email"),
		recipients=recipients,
		subject=_(
			"Training and actions: {0} expiring, {1} expired, {2} retraining open ({3} late), {4} actions overdue"
		).format(len(rows) - expired, expired, len(retraining), late, len(actions)),
		message=_leadership_html(rows, retraining, actions, done, window, on_date),
	)
	return True


def _leadership_html(rows, retraining, actions, done, window, on_date) -> str:
	from hse.hse.action_reminders import action_link

	people = contacts({r.parent for r in rows + retraining})
	courses = lms_courses({r.training_requirement for r in rows + retraining})
	progress = course_progress(
		[
			(people.get(r.parent, frappe._dict()).user, courses.get(r.training_requirement))
			for r in rows + retraining
		]
	)
	info = assignments({r.retraining_assignment for r in retraining})
	open_by, retrain_by, done_by = by_department(rows), by_department(retraining), by_department(done)
	action_by: dict[str, list] = defaultdict(list)
	for a in actions:
		action_by[a.department or _("No Department")].append(a)

	def count(n):
		return f"<b>{n}</b>" if n else "0"

	def late(dept_rows):
		return sum(1 for r in dept_rows if getdate(r.due_date) < on_date)

	departments = sorted(set(open_by) | set(retrain_by) | set(done_by) | set(action_by))
	summary = _table(
		[
			_("Department"),
			_("Expiring within {0} days").format(window),
			_("Expired"),
			_("Retraining open"),
			_("Retraining late"),
			_("Actions overdue"),
			_("Done last 7 days"),
		],
		[
			[
				escape_html(d),
				str(len(open_by.get(d, [])) - late(open_by.get(d, []))),
				count(late(open_by.get(d, []))),
				str(len(retrain_by.get(d, []))),
				count(late(retrain_by.get(d, []))),
				count(len(action_by.get(d, []))),
				str(len(done_by.get(d, []))),
			]
			for d in departments
		],
	)
	html = [
		f"<p>{escape_html(_('Expiring training (within {0} days or expired), open retraining and overdue corrective actions, by department (TRN-700 §4.9, §4.10). Employees are reminded before each due date, then weekly.').format(window))}</p>",
		summary,
	]

	def reminded(r):
		if cycle(r)[1]:
			return frappe.format(r.expiry_reminded_on, "Date")
		return _("Not yet") if people.get(r.parent, frappe._dict()).email else _("No email address")

	def status(r):
		person = people.get(r.parent) or frappe._dict()
		course = courses.get(r.training_requirement)
		return _status(r, course, progress.get((person.user, course), 0))

	def course_label(r):
		return escape_html(f"{r.training_requirement} {r.course_title or ''}")

	for dept in departments:
		html.append(f"<h3>{escape_html(dept)}</h3>")
		if retrain_by.get(dept):
			html.append(f"<h4>{_('Open retraining')}</h4>")
			html.append(
				_table(
					[
						_("Employee"),
						_("Course"),
						_("Assignment"),
						_("Why"),
						_("Due"),
						_("Days left"),
						_("Status"),
					],
					[
						[
							_link(r.parent, r.employee_name),
							course_label(r),
							f'<a href="{get_url("/app/retraining-assignment/" + r.retraining_assignment)}">{escape_html(r.retraining_assignment)}</a>',
							escape_html(_why(info.get(r.retraining_assignment))),
							frappe.format(r.due_date, "Date"),
							_days_left(r.due_date, on_date),
							escape_html(status(r)),
						]
						for r in retrain_by[dept]
					],
				)
			)
		if open_by.get(dept):
			html.append(f"<h4>{_('Expiring training')}</h4>")
			html.append(
				_table(
					[
						_("Employee"),
						_("Course"),
						_("Expires"),
						_("Days left"),
						_("Last reminded"),
						_("Status"),
					],
					[
						[
							_link(r.parent, r.employee_name),
							course_label(r),
							frappe.format(r.due_date, "Date"),
							_days_left(r.due_date, on_date),
							escape_html(reminded(r)),
							escape_html(status(r)),
						]
						for r in open_by[dept]
					],
				)
			)
		if action_by.get(dept):
			html.append(f"<h4>{_('Overdue corrective actions')}</h4>")
			html.append(
				_table(
					[_("Action"), _("Type"), _("Assigned To"), _("Source"), _("Due"), _("Days late")],
					[
						[
							escape_html(a.title or ""),
							escape_html(_(a.action_type or "")),
							escape_html(a.assignee_name or a.assigned_to or ""),
							action_link(a.parenttype, a.parent),
							frappe.format(a.date_due, "Date"),
							f"<b>{date_diff(on_date, a.date_due)}</b>",
						]
						for a in action_by[dept]
					],
				)
			)
	if done:
		html.append(f"<h4>{_('Renewed or retrained in the last 7 days')}</h4>")
		html.append(
			_table(
				[_("Department"), _("Employee"), _("Course"), _("Completed"), _("Next due")],
				[
					[
						escape_html(dept),
						_link(r.parent, r.employee_name),
						course_label(r),
						frappe.format(r.completed_on, "Date"),
						frappe.format(r.due_date, "Date") if r.due_date else _("One-time"),
					]
					for dept, dept_rows in done_by.items()
					for r in dept_rows
				],
			)
		)
	return "".join(html)


def weekly_leadership_summary(on_date=None) -> None:
	try:
		send_leadership_summary(on_date)
	except Exception:
		frappe.log_error(title=_("Weekly expiring training summary failed"))


# ---------------------------------------------------------------- buttons on Training Matrix Settings
@frappe.whitelist()
def run_reminders_now() -> dict:
	frappe.only_for(MANAGE_ROLES)
	return send_reminders()


@frappe.whitelist()
def send_summary_now() -> bool:
	frappe.only_for(MANAGE_ROLES)
	return send_leadership_summary()
