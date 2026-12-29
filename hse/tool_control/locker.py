# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""The tool locker screen (/tool-locker): scan a badge, then scan tools out and in.

A badge is the Employee's Attendance Device ID, in any letter case. Every call carries the badge that
was scanned and the server looks the person up again; the screen never decides who someone is or
whether a tool may go out. Refusals that a person at the locker has to act on come back as
{"ok": False, "message": ...}, so failed PIN tries are saved.
"""

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, cstr, get_datetime, getdate, now_datetime

from hse.mobile.api import split_code
from hse.tool_control import pin as pins
from hse.tool_control.install import KIOSK_ROLE

TOOL = "Controlled Tool"
LOCKER = "Tool Locker"
LOG = "Tool Transaction"
INSTRUMENT = "Measuring Instrument"
AVAILABLE, OUT, DAMAGED, LOST, RETIRED = "Available", "Checked Out", "Damaged", "Lost", "Retired"
PIN_OFF, PIN_ALL = "Off", "Every Tool"
READ_BY = ("Scanner", "Camera", "Typed")
# A tool scanned twice by mistake must not go straight back in.
REPEAT_SECONDS = 5
# How long after a return the same person can report the tool damaged from the locker screen.
DAMAGE_MINUTES = 15
PIN_SECONDS = 300
# ERPNext asset statuses that mean the tool cannot be used.
ASSET_BLOCKED = ("Out of Order", "In Maintenance", "Scrapped", "Sold", "Cancelled")
# Status set in the desk -> the action logged
STATUS_ACTIONS = {
	AVAILABLE: "Returned to Service",
	DAMAGED: "Damaged",
	LOST: "Lost",
	RETIRED: "Retired",
}


# --------------------------------------------------------------------------- access
def can_use_locker() -> bool:
	return KIOSK_ROLE in frappe.get_roles() or bool(frappe.has_permission(TOOL, "write"))


def check_access():
	if not can_use_locker():
		frappe.throw(_("This account cannot open the tool locker screen."), frappe.PermissionError)


def get_locker(name: str) -> frappe._dict:
	row = frappe.db.get_value(LOCKER, name, ["name", "disabled", "pin_rule", "loan_hours"], as_dict=True)
	if not row or row.disabled:
		frappe.throw(_("Pick a locker that is in use."))
	return row


def refuse(message: str, **values) -> dict:
	return {"ok": False, "message": message, **values}


# --------------------------------------------------------------------------- people
def find_employee(badge: str) -> frappe._dict | None:
	badge = cstr(badge).strip()
	if not badge:
		return None
	# The database compares without letter case, so CJOHNSTON finds CJohnston.
	rows = frappe.get_all(
		"Employee",
		filters={"attendance_device_id": badge, "status": "Active"},
		fields=["name", "employee_name"],
		limit=2,
	)
	return rows[0] if len(rows) == 1 else None


def tools_out(employee: str) -> list[dict]:
	return [
		tool_row(t)
		for t in frappe.get_all(
			TOOL,
			filters={"holder": employee, "status": OUT},
			fields=["name", "tool_name", "holder_name", "checked_out_on", "due_back"],
			order_by="checked_out_on asc",
		)
	]


def tool_row(t) -> dict:
	return {
		"tool": t.name,
		"tool_name": t.tool_name,
		"holder_name": t.holder_name,
		"since": cstr(t.checked_out_on),
		"overdue": bool(t.due_back and get_datetime(t.due_back) < now_datetime()),
	}


# --------------------------------------------------------------------------- tools
def find_tool(code: str) -> str | None:
	"""The tool a label points to: its own label, or the label of its instrument or asset."""
	doctype, bare = split_code(code)
	if doctype == TOOL:
		return frappe.db.get_value(TOOL, bare, "name")
	if doctype == INSTRUMENT:
		return frappe.db.get_value(TOOL, {"measuring_instrument": bare}, "name")
	if doctype == "Asset":
		return frappe.db.get_value(TOOL, {"asset": bare}, "name")
	if doctype:
		return None
	for field in ("name", "measuring_instrument", "asset"):
		name = frappe.db.get_value(TOOL, {field: bare}, "name")
		if name:
			return name
	return None


def instrument_problem(instrument: str) -> str | None:
	row = frappe.db.get_value(
		INSTRUMENT, instrument, ["status", "calibration_required", "calibration_due"], as_dict=True
	)
	if row.status != "Active":
		return _("{0} is marked {1}.").format(instrument, _(row.status))
	if not cint(row.calibration_required):
		return None
	if not row.calibration_due:
		return _("{0} has no calibration due date on record.").format(instrument)
	if getdate(row.calibration_due) < getdate():
		return _("Calibration of {0} was due {1}.").format(
			instrument, frappe.format(row.calibration_due, {"fieldtype": "Date"})
		)
	return None


def checkout_problem(tool, employee: str) -> str | None:
	"""Why this person cannot take this tool now, or None."""
	from hse.shop_qc.doctype.qc_inspection.qc_inspection import active_authorization

	if tool.status != AVAILABLE:
		return _("This tool is marked {0}.").format(_(tool.status))
	if tool.measuring_instrument:
		problem = instrument_problem(tool.measuring_instrument)
		if problem:
			return problem
	if tool.asset:
		status = frappe.db.get_value("Asset", tool.asset, "status")
		if status in ASSET_BLOCKED:
			return _("Asset {0} is marked {1}.").format(tool.asset, _(status))
	if tool.required_skill and not active_authorization(employee, tool.required_skill):
		return _("You need a current authorization for {0}.").format(tool.required_skill)
	return None


def pin_needed(tool, locker) -> bool:
	if locker.pin_rule == PIN_OFF:
		return False
	return locker.pin_rule == PIN_ALL or bool(cint(tool.pin_required))


def log(tool, action: str, **values):
	return frappe.get_doc(
		{
			"doctype": LOG,
			"tool": tool.name,
			"tool_name": tool.tool_name,
			"action": action,
			"transaction_time": now_datetime(),
			"recorded_by": frappe.session.user,
			**values,
		}
	).insert(ignore_permissions=True)


def set_status(tool, status: str, **values):
	"""The only way a tool's status or holder changes."""
	tool.update(
		{
			"status": status,
			"holder": None,
			"holder_name": None,
			"checked_out_on": None,
			"due_back": None,
			**values,
		}
	)
	tool.flags.status_logged = True
	tool.save(ignore_permissions=True)


# --------------------------------------------------------------------------- PIN pass
def _pass_key(token: str) -> str:
	return f"tool_locker_pin:{token}"


def pin_pass_ok(token: str | None, employee: str) -> bool:
	return bool(token) and frappe.cache.get_value(_pass_key(cstr(token)), expires=True) == employee


@frappe.whitelist(methods=["POST"])
def check_pin(badge: str, pin: str) -> dict:
	"""A right PIN gives a short pass, so several tools need only one PIN."""
	check_access()
	employee = find_employee(badge)
	if not employee:
		return refuse(_("Badge not recognized."))
	message = pins.verify(employee.name, pin)
	if message:
		return refuse(message)
	token = frappe.generate_hash(length=32)
	frappe.cache.set_value(_pass_key(token), employee.name, expires_in_sec=PIN_SECONDS)
	return {"ok": True, "pin_pass": token}


# --------------------------------------------------------------------------- screen
@frappe.whitelist(methods=["POST"])
def get_lockers() -> list[str]:
	check_access()
	return frappe.get_all(LOCKER, filters={"disabled": 0}, pluck="name", order_by="name asc")


@frappe.whitelist(methods=["POST"])
def get_board(locker: str) -> dict:
	"""The waiting screen: which of this locker's tools are out, and who has them."""
	check_access()
	get_locker(locker)
	rows = frappe.get_all(
		TOOL,
		filters={"home_locker": locker, "status": OUT},
		fields=["name", "tool_name", "holder_name", "checked_out_on", "due_back"],
		order_by="checked_out_on asc",
	)
	return {
		"out": [tool_row(t) for t in rows],
		"available": frappe.db.count(TOOL, {"home_locker": locker, "status": AVAILABLE}),
	}


@frappe.whitelist(methods=["POST"])
def scan(
	code: str,
	locker: str,
	badge: str | None = None,
	entry_method: str | None = None,
	pin_pass: str | None = None,
	qc_unit: str | None = None,
) -> dict:
	"""One scan at the locker. A badge starts a turn; a tool goes out or comes back; a unit label
	puts the job on the tools that follow."""
	check_access()
	place = get_locker(locker)
	code = cstr(code).strip()
	doctype, bare = split_code(code)
	if doctype == "QC Unit":
		unit = frappe.db.get_value("QC Unit", bare, "name")
		return {"ok": True, "kind": "unit", "qc_unit": unit} if unit else refuse(_("Unit not found."))

	tool_name = find_tool(code)
	if not tool_name:
		person = None if doctype else find_employee(code)
		if person:
			return {
				"ok": True,
				"kind": "badge",
				"employee_name": person.employee_name,
				"out": tools_out(person.name),
			}
		if doctype:
			return refuse(_("{0} is not set up as a controlled tool.").format(bare))
		return refuse(_("Not recognized: {0}").format(code[:60]))

	person = find_employee(badge)
	if not person:
		return refuse(_("Scan your badge first."))
	if qc_unit and not frappe.db.exists("QC Unit", qc_unit):
		qc_unit = None
	# Locks the tool, so two screens cannot hand it out at the same moment.
	tool = frappe.get_doc(TOOL, tool_name, for_update=True)
	who = {
		"employee": person.name,
		"employee_name": person.employee_name,
		"locker": place.name,
		"entry_method": entry_method if entry_method in READ_BY else None,
	}
	last = last_transaction(tool.name)
	if (
		last
		and last.employee == person.name
		and last.action in ("Check Out", "Check In")
		and (now_datetime() - get_datetime(last.transaction_time)).total_seconds() < REPEAT_SECONDS
	):
		return refuse(_("{0} was just scanned.").format(tool.tool_name), repeat=True)
	if tool.status == OUT:
		return check_in(tool, person, who)
	return check_out(tool, person, who, place, pin_pass, qc_unit)


def last_transaction(tool: str) -> frappe._dict | None:
	rows = frappe.get_all(
		LOG,
		filters={"tool": tool},
		fields=["name", "employee", "action", "transaction_time"],
		order_by="transaction_time desc, name desc",
		limit=1,
	)
	return rows[0] if rows else None


def check_out(tool, person, who, place, pin_pass, qc_unit) -> dict:
	problem = checkout_problem(tool, person.name)
	if problem:
		return refuse(problem, tool=tool.name, tool_name=tool.tool_name)
	needs_pin = pin_needed(tool, place)
	if needs_pin and not pin_pass_ok(pin_pass, person.name):
		if not pins.has_pin(person.name):
			return refuse(
				_("{0} needs a PIN and none is set for you. See a supervisor.").format(tool.tool_name),
				tool=tool.name,
				tool_name=tool.tool_name,
			)
		return refuse(_("Enter your PIN"), pin_needed=True, tool=tool.name, tool_name=tool.tool_name)
	now = now_datetime()
	due = add_to_date(now, hours=cint(place.loan_hours)) if cint(place.loan_hours) > 0 else None
	set_status(
		tool,
		OUT,
		holder=person.name,
		holder_name=person.employee_name,
		checked_out_on=now,
		due_back=due,
	)
	log(tool, "Check Out", **who, pin_verified=cint(needs_pin), qc_unit=qc_unit, due_back=due)
	return result("Check Out", tool, due_back=cstr(due) if due else None)


def check_in(tool, person, who) -> dict:
	"""Anyone can bring a tool back; the log keeps who had it."""
	holder, holder_name = tool.holder, tool.holder_name
	other = holder != person.name
	set_status(tool, AVAILABLE)
	log(tool, "Check In", **who, returned_for=holder if other else None)
	return result(
		"Check In",
		tool,
		returned_for=holder_name if other else None,
		belongs_in=tool.home_locker if tool.home_locker != who["locker"] else None,
	)


def result(action: str, tool, **values) -> dict:
	return {
		"ok": True,
		"kind": "tool",
		"action": action,
		"tool": tool.name,
		"tool_name": tool.tool_name,
		**values,
	}


@frappe.whitelist(methods=["POST"])
def report_damage(tool: str, badge: str, locker: str, note: str | None = None) -> dict:
	"""From the locker screen, right after returning the tool."""
	check_access()
	place = get_locker(locker)
	person = find_employee(badge)
	if not person:
		return refuse(_("Scan your badge first."))
	doc = frappe.get_doc(TOOL, tool, for_update=True)
	last = last_transaction(doc.name)
	recent = last and get_datetime(last.transaction_time) > add_to_date(
		now_datetime(), minutes=-DAMAGE_MINUTES
	)
	if doc.status != AVAILABLE or not recent or last.action != "Check In" or last.employee != person.name:
		return refuse(_("Return the tool first, then report the damage."))
	set_status(doc, DAMAGED)
	log(
		doc,
		"Damaged",
		employee=person.name,
		employee_name=person.employee_name,
		locker=place.name,
		note=cstr(note).strip()[:500] or None,
	)
	return result("Damaged", doc)


# --------------------------------------------------------------------------- desk
@frappe.whitelist(methods=["POST"])
def change_status(tool: str, status: str, note: str) -> str:
	"""Tool managers: mark a tool damaged, lost or retired, or put it back in service."""
	doc = frappe.get_doc(TOOL, tool, for_update=True)
	doc.check_permission("write")
	if status not in STATUS_ACTIONS:
		frappe.throw(_("Pick a status."))
	if doc.status == status:
		frappe.throw(_("The tool is already marked {0}.").format(_(status)))
	note = cstr(note).strip()
	if not note:
		frappe.throw(_("Enter a note."))
	holder = doc.holder
	set_status(doc, status)
	log(doc, STATUS_ACTIONS[status], returned_for=holder, locker=doc.home_locker, note=note)
	return status
