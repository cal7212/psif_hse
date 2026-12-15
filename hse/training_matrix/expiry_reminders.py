# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Expiry reminders: renew required training before it expires (TRN-700 §4.9).

Daily at 06:00, after the matrix refresh:
- An employee whose required, completed training expires within the first Remind At point
  (Training Matrix Settings, default 90, 60, 30 days) is emailed when each point is reached. Inside
  the last point, and after expiry, the reminder repeats weekly until the training is renewed.
- With the first reminder the LMS course is reopened (lesson progress cleared) so it can be retaken
  straight away, instead of waiting for the 30-day reopening in lms.reopen_due_refreshers.

Mondays at 07:30 the leadership recipients get everything expiring within the first point, or
already expired, broken down by department, with each person's progress and what was renewed in
the last 7 days.

The matrix row keeps the expiry date being reminded for, the last point sent and when, so each point
is sent once. Renewing the training moves the due date and starts a new cycle. Rows under an open
Retraining Assignment are left to that assignment. PSIF IMS Email Settings switches each email off.
"""

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import add_days, date_diff, escape_html, flt, get_url, getdate, today

from hse.hse.email_settings import email_enabled
from hse.training_matrix import lms
from hse.training_matrix.matrix import MANAGE_ROLES, retraining_open
from hse.training_matrix.notifications import _link, _recipients, _table, report_recipients

MATRIX = "Employee Training Matrix"
ITEM = "Employee Training Matrix Item"
DEFAULT_THRESHOLDS = (90, 60, 30)
REPEAT_DAYS = 7
RENEWED_DAYS = 7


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
	"""Completed in the last RENEWED_DAYS days after being reminded for an earlier expiry."""
	if not (row.get("expiry_reminder_for") and row.get("completed_on") and row.get("due_date")):
		return False
	return (
		getdate(row.due_date) > getdate(row.expiry_reminder_for)
		and date_diff(on_date, row.completed_on) < RENEWED_DAYS
	)


def reopened(row) -> bool:
	return bool(row.get("lms_reset_on")) and getdate(row.lms_reset_on) > getdate(row.completed_on)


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
	"expiry_reminder_for",
	"expiry_reminder_stage",
	"expiry_reminded_on",
]


def thresholds() -> list[int]:
	value = frappe.get_cached_doc("Training Matrix Settings").get("expiry_reminder_days")
	return parse_thresholds(value) or list(DEFAULT_THRESHOLDS)


def expiring_rows(on_date, days: int) -> list[frappe._dict]:
	"""Required, completed training expiring within `days` days or already expired."""
	rows = frappe.get_all(
		ITEM,
		filters={
			"parenttype": MATRIX,
			"active": 1,
			"is_required": 1,
			"completed_on": ["is", "set"],
			"due_date": ["<=", add_days(on_date, days)],
		},
		fields=ROW_FIELDS,
		order_by="parent asc, due_date asc",
	)
	return [r for r in rows if not retraining_open(r)]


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
def send_reminders(on_date=None) -> dict:
	"""Returns {"emails": n, "reopened": n, "rows": n} for the run."""
	on_date = getdate(on_date or today())
	points = thresholds()
	due_today: dict[str, list] = defaultdict(list)
	for r in expiring_rows(on_date, max(points)):
		last_stage, last_reminded = cycle(r)
		stage = reminder_stage(date_diff(r.due_date, on_date), points, last_stage, last_reminded, on_date)
		if stage:
			r.stage = stage
			due_today[r.parent].append(r)
	if not due_today:
		return {"emails": 0, "reopened": 0, "rows": 0}

	people = contacts(due_today)
	courses = lms_courses({r.training_requirement for rows in due_today.values() for r in rows})
	send = email_enabled("expiry_reminder_email")
	emails = reopened_count = row_count = 0
	for employee, rows in due_today.items():
		person = people.get(employee)
		if not person:
			continue  # left the company: the matrix goes inactive on the next sync
		for r in rows:
			course = courses.get(r.training_requirement)
			if course and person.user and not reopened(r) and reopen(person.user, course, r, on_date):
				reopened_count += 1
		progress = course_progress([(person.user, courses.get(r.training_requirement)) for r in rows])
		if send and person.email:
			frappe.sendmail(
				recipients=[person.email],
				subject=_subject(rows, on_date),
				message=_reminder_html(rows, person.user, courses, progress, on_date),
				reference_doctype=MATRIX,
				reference_name=employee,
			)
			emails += 1
		elif send:
			frappe.log_error(
				title=_("Training expiry reminder not sent: {0} has no email address").format(employee),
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
	if soonest < 0:
		return _("Action required: your training has expired")
	if len(rows) == 1:
		r = rows[0]
		return _("Reminder: {0} expires in {1} days").format(
			r.course_title or r.training_requirement, soonest
		)
	return _("Reminder: {0} training courses expire soon").format(len(rows))


def _days_left(due_date, on_date) -> str:
	days = date_diff(due_date, on_date)
	return f"<b>{_('Expired {0} days ago').format(-days)}</b>" if days < 0 else str(days)


def _course_cell(r, course) -> str:
	label = escape_html(f"{r.training_requirement} {r.course_title or ''}".strip())
	return f'<a href="{get_url("/lms/courses/" + course)}">{label}</a>' if course else label


def _what_to_do(r, course, progress) -> str:
	if r.in_progress:
		return _("Course done. Your practical evaluation is still needed: ask your supervisor.")
	if not course:
		return _("Not online. The Training Coordinator will schedule it.")
	if progress > 0:
		return _("{0}% done in Learning. Finish the course and pass its quiz again.").format(
			f"{progress:.0f}"
		)
	return _("Take the course in Learning, including its quiz.")


def _reminder_html(rows, user, courses, progress, on_date) -> str:
	name = escape_html(rows[0].employee_name or "")
	table = _table(
		[_("Course"), _("Expires"), _("Days left"), _("What to do")],
		[
			[
				_course_cell(r, courses.get(r.training_requirement)),
				frappe.format(r.due_date, "Date"),
				_days_left(r.due_date, on_date),
				escape_html(
					_what_to_do(
						r,
						courses.get(r.training_requirement),
						progress.get((user, courses.get(r.training_requirement)), 0),
					)
				),
			]
			for r in rows
		],
	)
	return (
		f"<p>{_('Hello {0},').format(name)}</p>"
		f"<p>{escape_html(_('The training below is required for your role and expires soon. Renew it before the expiry date to stay qualified (TRN-700 §4.9). You can start now: online courses have been reopened for you in Learning.'))}</p>"
		+ table
		+ f'<p><a href="{get_url("/my-training")}">{_("Open My Training")}</a></p>'
		+ '<p style="color:#888;font-size:12px">'
		+ escape_html(
			_(
				"Reminders are sent {0} days before expiry, then every week until the training is renewed."
			).format(", ".join(str(t) for t in thresholds()))
		)
		+ "</p>"
	)


def daily(on_date=None) -> None:
	try:
		send_reminders(on_date)
	except Exception:
		frappe.log_error(title=_("Training expiry reminders failed"))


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
	on_date = getdate(on_date or today())
	if not email_enabled("expiry_leadership_email"):
		return False
	recipients = leadership_recipients()
	window = max(thresholds())
	rows = expiring_rows(on_date, window)
	done = renewed_rows(on_date)
	if not recipients or not (rows or done):
		return False
	expired = sum(1 for r in rows if getdate(r.due_date) < on_date)
	frappe.sendmail(
		recipients=recipients,
		subject=_(
			"Expiring training: {0} expiring within {1} days, {2} expired, {3} renewed this week"
		).format(len(rows) - expired, window, expired, len(done)),
		message=_leadership_html(rows, done, window, on_date),
	)
	return True


def _leadership_html(rows, done, window, on_date) -> str:
	people = contacts({r.parent for r in rows})
	courses = lms_courses({r.training_requirement for r in rows})
	progress = course_progress(
		[(people.get(r.parent, frappe._dict()).user, courses.get(r.training_requirement)) for r in rows]
	)
	open_by, done_by = by_department(rows), by_department(done)

	def count(n):
		return f"<b>{n}</b>" if n else "0"

	summary = _table(
		[
			_("Department"),
			_("Expiring within {0} days").format(window),
			_("Expired"),
			_("Renewed last 7 days"),
		],
		[
			[
				escape_html(d),
				str(sum(1 for r in open_by.get(d, []) if getdate(r.due_date) >= on_date)),
				count(sum(1 for r in open_by.get(d, []) if getdate(r.due_date) < on_date)),
				str(len(done_by.get(d, []))),
			]
			for d in sorted(set(open_by) | set(done_by))
		],
	)
	html = [
		f"<p>{escape_html(_('Required training expiring within {0} days or already expired, by department (TRN-700 §4.9). Employees are reminded at {1} days, then weekly.').format(window, ', '.join(str(t) for t in thresholds())))}</p>",
		summary,
	]

	def cells(r):
		person = people.get(r.parent) or frappe._dict()
		course = courses.get(r.training_requirement)
		if cycle(r)[1]:
			reminded = frappe.format(r.expiry_reminded_on, "Date")
		else:
			reminded = _("Not yet") if person.email else _("No email address")
		return [
			_link(r.parent, r.employee_name),
			escape_html(f"{r.training_requirement} {r.course_title or ''}"),
			frappe.format(r.due_date, "Date"),
			_days_left(r.due_date, on_date),
			escape_html(reminded),
			escape_html(_status(r, course, progress.get((person.user, course), 0))),
		]

	for dept, dept_rows in open_by.items():
		html.append(f"<h4>{escape_html(dept)}</h4>")
		html.append(
			_table(
				[_("Employee"), _("Course"), _("Expires"), _("Days left"), _("Last reminded"), _("Status")],
				[cells(r) for r in dept_rows],
			)
		)
	if done:
		html.append(f"<h4>{_('Renewed in the last 7 days')}</h4>")
		html.append(
			_table(
				[_("Department"), _("Employee"), _("Course"), _("Completed"), _("Next expiry")],
				[
					[
						escape_html(dept),
						_link(r.parent, r.employee_name),
						escape_html(f"{r.training_requirement} {r.course_title or ''}"),
						frappe.format(r.completed_on, "Date"),
						frappe.format(r.due_date, "Date"),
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
