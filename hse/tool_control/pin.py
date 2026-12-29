# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Tool locker PINs.

The PIN is kept as a one-way hash in Frappe's own password store, never on the record, so nobody can
look one up; a forgotten PIN is replaced. Five wrong tries lock it for 15 minutes.
"""

import re
from itertools import pairwise

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, cstr, get_datetime, now_datetime
from frappe.utils.password import check_password, update_password

from hse.training_matrix.portal import own_employee

PIN = "Tool Locker PIN"
FIELD = "pin"
MAX_TRIES = 5
LOCK_MINUTES = 15


def check_format(pin: str) -> str:
	pin = cstr(pin).strip()
	if not re.fullmatch(r"[0-9]{4,8}", pin):
		frappe.throw(_("The PIN must be 4 to 8 digits."))
	steps = {int(b) - int(a) for a, b in pairwise(pin)}
	if steps in ({0}, {1}, {-1}):
		frappe.throw(_("Choose a PIN that is harder to guess, not 1111 or 1234."))
	return pin


def can_set_for_others() -> bool:
	"""The people who manage the tools can set or replace anyone's PIN."""
	return bool(frappe.has_permission("Controlled Tool", "write"))


@frappe.whitelist(methods=["POST"])
def set_pin(pin: str, employee: str | None = None) -> dict:
	"""Set your own PIN, or someone else's if you manage the tools."""
	mine = own_employee()
	employee = employee or mine
	if not employee:
		frappe.throw(_("Your login is not linked to an active employee."))
	if employee != mine and not can_set_for_others():
		frappe.throw(_("You can only set your own PIN."), frappe.PermissionError)
	row = frappe.db.get_value("Employee", employee, ["employee_name", "status"], as_dict=True)
	if not row or row.status != "Active":
		frappe.throw(_("Pick an active employee."))
	pin = check_format(pin)
	exists = frappe.db.exists(PIN, employee)
	doc = frappe.get_doc(PIN, employee) if exists else frappe.new_doc(PIN)
	doc.update(
		{
			"employee": employee,
			"employee_name": row.employee_name,
			"set_on": now_datetime(),
			"set_by": frappe.session.user,
			"failed_attempts": 0,
			"locked_until": None,
		}
	)
	doc.save(ignore_permissions=True)
	update_password(employee, pin, doctype=PIN, fieldname=FIELD)
	return {"employee": employee, "employee_name": row.employee_name}


def has_pin(employee: str) -> bool:
	return bool(frappe.db.exists(PIN, employee))


def verify(employee: str, pin: str) -> str | None:
	"""None when the PIN is right, else the message to show. It returns instead of raising so the
	failed-try count is saved."""
	row = frappe.db.get_value(
		PIN, employee, ["failed_attempts", "locked_until"], as_dict=True, for_update=True
	)
	if not row:
		return _("No PIN is set for this badge. Set one in PSIF IMS on your phone, or see a supervisor.")
	if row.locked_until and get_datetime(row.locked_until) > now_datetime():
		return _("Too many wrong PINs. Try again after {0}, or see a supervisor.").format(
			get_datetime(row.locked_until).strftime("%I:%M %p").lstrip("0")
		)
	try:
		check_password(employee, cstr(pin), doctype=PIN, fieldname=FIELD, delete_tracker_cache=False)
	except frappe.AuthenticationError:
		tries = cint(row.failed_attempts) + 1
		locked = tries >= MAX_TRIES
		values = {
			"failed_attempts": 0 if locked else tries,
			"locked_until": add_to_date(now_datetime(), minutes=LOCK_MINUTES) if locked else None,
		}
		frappe.db.set_value(PIN, employee, values, update_modified=False)
		if locked:
			return _("Too many wrong PINs. Try again in {0} minutes, or see a supervisor.").format(
				LOCK_MINUTES
			)
		return _("Wrong PIN. {0} tries left.").format(MAX_TRIES - tries)
	frappe.db.set_value(PIN, employee, {"failed_attempts": 0, "locked_until": None}, update_modified=False)
	return None
