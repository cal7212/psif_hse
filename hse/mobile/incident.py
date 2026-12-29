# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Report an injury or incident from a phone (/ims).

Only System Managers and Safety Managers can open Injury_Illness Reports in the desk, because they
hold medical details. So a report from the phone is one way: any active employee can send one, and gets its
number back, but gains no access to it or to anyone else's. It arrives as a Draft with Status
To-Do, and the Safety Manager gets a ToDo.

The reporter describes what happened. Whether a case is OSHA recordable, and its classification,
are left for the Safety Manager: is_recordable, medical_treatment and classification are never set
here.
"""

import json
import re
from io import BytesIO

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import cstr, escape_html, get_time, getdate, now_datetime

from hse.training_matrix.portal import own_employee

INJURY = "Injury_Illness Report"
# What the reporter picks -> fields set on the report
KINDS = {
	"injury": {"label": "Injury or illness", "values": {}},
	"near_miss": {"label": "Near miss", "values": {"near_miss": 1}},
	"hazard": {
		"label": "Unsafe condition",
		"values": {"observation": 1, "type_of_incident": "Safety Observation - General"},
	},
	"damage": {"label": "Property or equipment damage", "values": {"type_of_incident": "Property Damage"}},
}
# Care given so far. "urgent" ones can start an OSHA reporting clock (29 CFR 1904.39).
CARE = {
	"none": {"label": "No treatment", "values": {}},
	"first_aid": {"label": "First aid only", "values": {"first_aid_only": 1}},
	"clinic": {"label": "Doctor or clinic", "values": {}},
	"er": {"label": "Emergency room", "values": {"er": 1}},
	"hospital": {"label": "Admitted to hospital", "values": {"overnight_hospitilization": 1}},
}
URGENT_CARE = ("er", "hospital")
MAX_PHOTOS = 6
MAX_PHOTO_BYTES = 8 * 1024 * 1024
KEY = re.compile(r"^[A-Za-z0-9-]{16,64}$")


def check_reporter() -> str | None:
	"""The reporter's Employee ID. Refuses guests and logins that are neither an active employee
	nor allowed to create the report in the desk."""
	employee = own_employee()
	if not employee and not frappe.has_permission(INJURY, "create"):
		frappe.throw(
			_("Your login is not linked to an active employee record. Tell the Safety Manager directly."),
			frappe.PermissionError,
		)
	return employee


def _options(fieldname: str) -> list[str]:
	field = frappe.get_meta(INJURY).get_field(fieldname)
	return [o for o in cstr(field.options if field else "").split("\n") if o]


@frappe.whitelist()
def get_form() -> dict:
	employee = check_reporter()
	return {
		"has_employee": bool(employee),
		"kinds": [{"key": k, "label": _(v["label"])} for k, v in KINDS.items()],
		"care": [{"key": k, "label": _(v["label"]), "urgent": k in URGENT_CARE} for k, v in CARE.items()],
		"body_parts": _options("body_part_affected"),
		"injury_types": _options("injury_type"),
		"locations": frappe.get_all(
			"Location", filters={"is_group": 0}, pluck="name", order_by="name asc", limit_page_length=0
		),
		"max_photos": MAX_PHOTOS,
	}


@frappe.whitelist()
@rate_limit(limit=120, seconds=60 * 60, user_based=True)
def find_people(text: str) -> list[dict]:
	"""Active employees by name, to say who was hurt. Name and department only."""
	check_reporter()
	text = cstr(text).strip()
	if len(text) < 2:
		return []
	return frappe.get_all(
		"Employee",
		filters={"status": "Active", "employee_name": ["like", f"%{text}%"]},
		fields=["name", "employee_name", "department"],
		order_by="employee_name asc",
		limit_page_length=8,
	)


def _when(data) -> tuple:
	"""(date, time). Not in the future."""
	try:
		day = getdate(data.date)
		at = get_time(data.time) if data.time else None
	except Exception:
		frappe.throw(_("Check the date and time."))
	now = now_datetime()
	if not data.date:
		frappe.throw(_("Enter the date it happened."))
	if day > now.date():
		frappe.throw(_("The date cannot be in the future."))
	return day, at


def build_values(data, reporter: str | None) -> dict:
	"""Report fields from what was entered on the phone. Raises on anything missing or unknown."""
	kind = KINDS.get(data.kind)
	if not kind:
		frappe.throw(_("Choose what you are reporting."))
	text = cstr(data.what_happened).strip()
	if not text:
		frappe.throw(_("Describe what happened."))
	day, at = _when(data)

	values = {
		"doctype": INJURY,
		"status": "To-Do",
		"incident_date": day,
		"incident_time": str(at) if at else None,
		"reported_by": reporter,
		"short_description": f"{text[:137]}..." if len(text) > 140 else text,
		"what_happened": "<p>" + escape_html(text).replace("\n", "<br>") + "</p>",
		"witnesses": cstr(data.witnesses).strip() or None,
		**kind["values"],
	}
	if data.location:
		if not frappe.db.exists("Location", data.location):
			frappe.throw(_("Choose the location from the list."))
		values["incident_location"] = data.location

	if data.who == "other":
		values["non_employee_name"] = cstr(data.person_name).strip() or None
		person = None
	else:
		person = reporter if data.who == "me" else data.employee
	if person:
		row = frappe.db.get_value(
			"Employee",
			{"name": person, "status": "Active"},
			["name", "department", "reports_to"],
			as_dict=True,
		)
		if not row:
			frappe.throw(_("Choose the person from the list."))
		values["employee_name"] = row.name
		values["managers_name"] = row.reports_to
		# "Systems - PSIF" -> "Systems", when the report has that choice
		department = cstr(row.department).rsplit(" - ", 1)[0]
		if department in _options("employee_department"):
			values["employee_department"] = department

	if data.kind == "injury":
		if not values.get("employee_name") and not values.get("non_employee_name"):
			frappe.throw(_("Say who was hurt."))
		care = CARE.get(data.care)
		if not care:
			frappe.throw(_("Choose the treatment given so far."))
		values.update(care["values"])
		values["what_happened"] += f"<p>{_('Treatment when reported')}: {_(care['label'])}</p>"
		for field, value in (("body_part_affected", data.body_part), ("injury_type", data.injury_type)):
			if value:
				if value not in _options(field):
					frappe.throw(_("{0} is not a choice.").format(escape_html(cstr(value))))
				values[field] = value
	return values


def _by_key(request_id: str):
	return frappe.db.get_value(INJURY, {"mobile_request_id": request_id}, ["name", "owner"], as_dict=True)


def check_key(value) -> str:
	value = cstr(value)
	if not KEY.match(value):
		frappe.throw(_("Close this page, open it again and resend."))
	return value


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=20, seconds=60 * 60, user_based=True)
def report(data: str | dict) -> dict:
	"""Create the report. Sending the same one again (a retry on a weak signal) returns the first."""
	reporter = check_reporter()
	data = frappe._dict(json.loads(data) if isinstance(data, str) else data)
	key = check_key(data.request_id)
	existing = _by_key(key)
	if existing:
		if existing.owner != frappe.session.user:
			frappe.throw(_("Not permitted"), frappe.PermissionError)
		return {"name": existing.name}
	values = build_values(data, reporter)
	doc = frappe.get_doc({**values, "mobile_request_id": key})
	doc.flags.people_named = values
	doc.insert(ignore_permissions=True)  # one way: the reporter gets the number, not access
	notify(doc, data)
	return {"name": doc.name}


def notify(doc, data) -> None:
	"""ToDo for the Safety Manager. It names the kind of report only, no person or medical detail,
	because it is also emailed. A failure here must not lose the report."""
	from hse.hse.assignments import assign
	from hse.training_matrix.notifications import escalation_recipients, users_with_roles

	urgent = data.kind == "injury" and data.care in URGENT_CARE
	text = _("New report from a phone: {0}. Review and classify.").format(_(KINDS[data.kind]["label"]))
	if urgent:
		text += " " + _(
			"The person went to hospital or an emergency room: check today whether OSHA must be told"
			" (29 CFR 1904.39: 24 hours for a hospital admission, amputation or eye loss; 8 hours for a death)."
		)
	frappe.db.savepoint("ims_incident_notify")
	try:
		users = sorted(users_with_roles(["Safety Manager"])) or escalation_recipients()
		assign(users, INJURY, doc.name, text, priority="High" if urgent else "Medium")
	except Exception:
		frappe.db.rollback(save_point="ims_incident_notify")
		frappe.log_error(title="Incident report from a phone: Safety Manager not notified")


def image_extension(content: bytes) -> str | None:
	"""jpg / png by what the file contains, not what it is called. None if it is damaged or is not
	a photo."""
	from PIL import Image

	try:
		with Image.open(BytesIO(content), formats=("JPEG", "PNG")) as image:
			image.load()
			return {"JPEG": "jpg", "PNG": "png"}[image.format]
	except Exception:
		return None


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=120, seconds=60 * 60, user_based=True)
def add_photo(request_id: str, photo_id: str) -> dict:
	"""Attach one photo (private) to a draft report this user sent. A retry does not attach twice."""
	check_reporter()
	row = _by_key(check_key(request_id))
	if not row or row.owner != frappe.session.user:
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	if frappe.db.get_value(INJURY, row.name, "docstatus") != 0:
		frappe.throw(_("This report is already completed. Give the photo to the Safety Manager."))
	return save_photo(INJURY, row.name, f"incident-{check_key(photo_id)}")


def save_photo(doctype: str, name: str, stem: str) -> dict:
	"""Attach the uploaded photo (private) to a record the caller has checked. `stem` names the photo,
	so a retry does not attach it twice."""
	attached = frappe.get_all(
		"File", filters={"attached_to_doctype": doctype, "attached_to_name": name}, pluck="file_name"
	)
	if any(cstr(f).startswith(stem) for f in attached):
		return {"ok": True}
	if len(attached) >= MAX_PHOTOS:
		frappe.throw(_("No more than {0} photos can be added.").format(MAX_PHOTOS))
	upload = frappe.request.files.get("file")
	content = upload.stream.read(MAX_PHOTO_BYTES + 1) if upload else b""
	if len(content) > MAX_PHOTO_BYTES:
		frappe.throw(_("That photo is too large."))
	extension = image_extension(content)
	if not extension:
		frappe.throw(_("Only photos can be added."))
	frappe.get_doc(
		{
			"doctype": "File",
			"file_name": f"{stem}.{extension}",
			"attached_to_doctype": doctype,
			"attached_to_name": name,
			"is_private": 1,
			"content": content,
		}
	).insert(ignore_permissions=True)
	return {"ok": True}
