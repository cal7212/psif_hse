# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""PSIF IMS on a phone (/ims): home page icons, search, barcode lookup and the unit page.

Everything here only reads, and only what the signed-in user may read in the desk. What /ims writes
is in hse.mobile.incident (incident reports) and hse.mobile.change_order.

Labels carry the record ID with a one-letter prefix (U:90018253), not a web address, so they
still work when the site's address changes. A bare number works too.
"""

import json
from urllib.parse import quote, urlencode

import frappe
from frappe import _
from frappe.utils import cstr, get_datetime

from hse.hse.page.hse_home.hse_home import _can, _safe
from hse.training_matrix.portal import own_employee

UNIT = "QC Unit"
INSP = "QC Inspection"
SUPERVISOR_ROLES = {
	"System Manager",
	"Quality Manager",
	"Production Manager",
	"Operations Manager",
	"Manufacturing Manager",
}
# Label prefix -> DocType. Printed labels depend on these letters: add to them, never change them.
PREFIXES = {
	"U": UNIT,
	"A": "Asset",
	"G": "Measuring Instrument",
	"H": "Housekeeping Area",
	"T": "Controlled Tool",
	"C": "Change Order",
}
MIN_SEARCH = 2
PER_KIND = 8

# DocType -> (kind shown, fields searched, fields read, base filters)
SOURCES = {
	UNIT: (
		"Unit",
		(
			"name",
			"trulinx_work_order",
			"parent_work_order",
			"installed_in_work_order",
			"rga_number",
			"serial_no",
			"model",
		),
		("name", "model", "status"),
		{},
	),
	"Asset": (
		"Asset",
		("name", "asset_name"),
		("name", "asset_name", "location"),
		{"docstatus": ["<", 2]},
	),
	"Measuring Instrument": (
		"Gauge",
		("name", "serial_no", "description"),
		("name", "instrument_type", "status", "calibration_due"),
		{},
	),
	"Housekeeping Area": (
		"Area",
		("name", "location"),
		("name", "location", "schedule_status"),
		{"disabled": 0},
	),
	"Controlled Tool": (
		"Tool",
		("name", "tool_name", "serial_no"),
		("name", "tool_name", "status", "holder_name"),
		{},
	),
	"Change Order": (
		"Change",
		("name", "original_co_no", "customer_po", "customer_name", "trulinx_sales_order"),
		("name", "description", "status", "order_type"),
		{},
	),
}


# --------------------------------------------------------------------------- links
def slug(doctype: str) -> str:
	return doctype.lower().replace(" ", "-")


def form_url(doctype: str, name: str) -> str:
	return f"/desk/{slug(doctype)}/{quote(cstr(name), safe='')}"


def new_url(doctype: str, **values) -> str:
	query = urlencode({k: v for k, v in values.items() if v})
	return f"/desk/{slug(doctype)}/new" + (f"?{query}" if query else "")


def list_url(doctype: str, filters: dict | None = None) -> str:
	"""Desk list with the filters in the address; ["in", [...]] style values go as JSON."""
	query = urlencode(
		{k: json.dumps(v) if isinstance(v, list | tuple) else v for k, v in (filters or {}).items()}
	)
	return f"/desk/{slug(doctype)}" + (f"?{query}" if query else "")


def can_create(doctype: str) -> bool:
	return bool(frappe.db.exists("DocType", doctype)) and bool(frappe.has_permission(doctype, "create"))


# --------------------------------------------------------------------------- home
def is_supervisor() -> bool:
	return bool(SUPERVISOR_ROLES & set(frappe.get_roles()))


def tiles(supervisor: bool) -> list[dict]:
	"""Home page icons this user can actually use, in display order."""

	def t(key, label, tone, url, show=True):
		return {"key": key, "label": label, "tone": tone, "url": url} if show else None

	ncr = "Nonconformance Report"
	qc = t("qc", _("QC Inspection"), "inspect", new_url(INSP), can_create(INSP))
	asset = t(
		"asset",
		_("Asset Inspection"),
		"inspect",
		new_url("Asset Inspection"),
		can_create("Asset Inspection"),
	)
	house = t(
		"housekeeping",
		_("Housekeeping"),
		"inspect",
		new_url("Housekeeping Inspection"),
		can_create("Housekeeping Inspection"),
	)
	rework = t("rework", _("Log Rework"), "problem", new_url(ncr, record_type="Rework"), can_create(ncr))
	raise_ncr = t("ncr", _("Raise NCR"), "problem", new_url(ncr, record_type="NCR"), can_create(ncr))
	report = t("incident", _("Report Injury or Incident"), "problem", "#/report", can_report())
	change = t("change", _("Change Orders"), "inspect", "#/changes", _can("Change Order"))
	drafts = t("drafts", _("Draft Inspections"), "info", list_url(INSP, {"docstatus": 0}), _can(INSP))
	instruments = t(
		"instruments",
		_("Instruments"),
		"info",
		list_url("Measuring Instrument"),
		_can("Measuring Instrument"),
	)
	sds = t("sds", _("SDS"), "info", "/desk/query-report/SDS%20Inventory", _can("SDS"))
	supplies = t("supplies", _("Issue Supplies"), "info", list_url("Stock Entry"), can_create("Stock Entry"))
	training = t("training", _("My Training"), "info", "/my-training")
	pin = t("pin", _("Tool Locker PIN"), "info", "#/pin", bool(own_employee()))
	if supervisor:
		status = t(
			"status",
			_("Build Status"),
			"inspect",
			"/desk/query-report/QC%20Unit%20Build%20Status",
			_can(UNIT),
		)
		team = t(
			"team",
			_("Team Training"),
			"info",
			"/desk/training-dashboard",
			_can("Employee Training Matrix"),
		)
		order = [
			status,
			qc,
			change,
			house,
			asset,
			raise_ncr,
			report,
			rework,
			instruments,
			team,
			sds,
			training,
			pin,
		]
	else:
		find = t("find", _("Find Work Order"), "info", "#/search", _can(UNIT))
		order = [
			qc,
			asset,
			house,
			rework,
			raise_ncr,
			report,
			change,
			find,
			drafts,
			supplies,
			instruments,
			sds,
			training,
			pin,
		]
	return [x for x in order if x]


def can_report() -> bool:
	"""Any signed-in person who is an active employee, or who can create the report in the desk."""
	from hse.mobile.incident import INJURY

	return bool(own_employee()) or can_create(INJURY)


def my_open_inspections() -> list[dict]:
	"""Drafts this user worked on last. Drafts made automatically with the unit and never touched
	have the same created and modified time, so they are left out."""
	if not _can(INSP):
		return []
	rows = frappe.get_list(
		INSP,
		filters={"docstatus": 0, "modified_by": frappe.session.user},
		fields=["name", "qc_unit", "stage", "creation", "modified"],
		order_by="modified desc",
		limit_page_length=20,
	)
	worked_on = [
		r for r in rows if (get_datetime(r.modified) - get_datetime(r.creation)).total_seconds() > 60
	]
	return [
		{"name": r.name, "unit": r.qc_unit, "stage": r.stage, "url": form_url(INSP, r.name)}
		for r in worked_on[:3]
	]


def attention() -> list[dict]:
	"""The Shop QC Home attention list, as links."""
	from hse.shop_qc.page.shop_qc_home.shop_qc_home import ATTENTION

	out = []
	for fn in ATTENTION:
		a = _safe(fn, None)
		if a:
			out.append(
				{
					"label": a["label"],
					"count": a["count"],
					"level": a["level"],
					"url": a.get("route") or list_url(a["doctype"], a["route_options"]),
				}
			)
	rank = {"danger": 0, "warning": 1}
	return sorted(out, key=lambda a: rank.get(a["level"], 2))


@frappe.whitelist()
def get_home() -> dict:
	from hse.mobile.change_order import waiting_count

	supervisor = is_supervisor()
	return {
		"supervisor": supervisor,
		"tiles": tiles(supervisor),
		"drafts": _safe(my_open_inspections) or [],
		"changes": _safe(waiting_count) or 0,
		"attention": (_safe(attention) or []) if supervisor else [],
	}


# --------------------------------------------------------------------------- search and scan
def _result(doctype: str, row) -> dict:
	name = row.name
	if doctype == UNIT:
		title, sub, url = name, [row.model, row.status], "#/unit/" + quote(name, safe="")
	elif doctype == "Asset":
		title, sub = row.asset_name or name, [name if row.asset_name else None, row.location]
		url = (
			new_url("Asset Inspection", asset=name)
			if can_create("Asset Inspection")
			else form_url(doctype, name)
		)
	elif doctype == "Measuring Instrument":
		due = frappe.format(row.calibration_due, {"fieldtype": "Date"}) if row.calibration_due else None
		title = name
		sub = [row.instrument_type, row.status, _("Calibration due {0}").format(due) if due else None]
		url = form_url(doctype, name)
	elif doctype == "Change Order":
		title, sub, url = name, [row.status, row.description], "#/change/" + quote(name, safe="")
	elif doctype == "Controlled Tool":
		title, sub = row.tool_name, [name, row.status, row.holder_name]
		url = form_url(doctype, name)
	else:
		title, sub = name, [row.location, row.schedule_status]
		url = (
			new_url("Housekeeping Inspection", housekeeping_area=name)
			if can_create("Housekeeping Inspection")
			else form_url(doctype, name)
		)
	return {
		"kind": _(SOURCES[doctype][0]),
		"id": name,
		"title": title,
		"sub": ", ".join(cstr(s) for s in sub if s),
		"url": url,
	}


def _find(doctype: str, text: str, exact: bool = False) -> list[dict]:
	if not _can(doctype):
		return []
	_kind, search_in, fields, filters = SOURCES[doctype]
	value = text if exact else f"%{text}%"
	rows = frappe.get_list(
		doctype,
		filters=filters,
		or_filters=[[doctype, f, "=" if exact else "like", value] for f in search_in],
		fields=list(fields),
		order_by="modified desc",
		limit_page_length=PER_KIND,
	)
	# An exact ID first, whatever was changed last.
	rows.sort(key=lambda r: cstr(r.name).lower() != text.lower())
	return [_result(doctype, r) for r in rows]


@frappe.whitelist()
def search(text: str) -> list[dict]:
	"""Units, assets, gauges, housekeeping areas, tools and change orders matching what was typed."""
	text = cstr(text).strip()
	if len(text) < MIN_SEARCH:
		return []
	_doctype, bare = split_code(text)
	return [r for doctype in SOURCES for r in _find(doctype, bare)]


def split_code(code: str) -> tuple[str | None, str]:
	"""("QC Unit", "90018253") for U:90018253; (None, code) when there is no known prefix."""
	code = cstr(code).strip()
	prefix, sep, rest = code.partition(":")
	doctype = PREFIXES.get(prefix.strip().upper()) if sep else None
	return (doctype, rest.strip()) if doctype and rest.strip() else (None, code)


@frappe.whitelist()
def lookup(code: str) -> dict:
	"""What a scanned code points to. `match` when it is one record, else `results` to pick from
	(one work order can have several units)."""
	doctype, bare = split_code(code)
	if not bare:
		return {"code": "", "match": None, "results": []}
	found = [r for d in ([doctype] if doctype else list(SOURCES)) for r in _find(d, bare, exact=True)]
	if doctype:
		found = [r for r in found if r["id"].lower() == bare.lower()] or found
	if not found and not doctype:
		found = search(bare)
	return {"code": bare, "match": found[0] if len(found) == 1 else None, "results": found}


# --------------------------------------------------------------------------- unit
@frappe.whitelist()
def get_unit(name: str) -> dict:
	"""A unit's stages and what to do next. A draft for the next stage is opened, not duplicated."""
	from hse.mobile.change_order import for_unit
	from hse.shop_qc.utils import get_accepted_by_stage, get_stages

	doc = frappe.get_doc(UNIT, name)
	doc.check_permission("read")
	accepted = get_accepted_by_stage(name)
	stages = [
		{"name": s.name, "accepted": s.name in accepted, "hold_point": bool(s.get("hold_point"))}
		for s in get_stages(name)
	]
	following = next((s for s in stages if not s["accepted"]), None)
	action = None
	if following and doc.status not in ("Shipped", "Cancelled"):
		draft = frappe.get_list(
			INSP,
			filters={"qc_unit": name, "stage": following["name"], "docstatus": 0},
			pluck="name",
			order_by="modified desc",
			limit_page_length=1,
		)
		if draft:
			action = {"label": _("Open {0}").format(draft[0]), "url": form_url(INSP, draft[0])}
		elif can_create(INSP):
			action = {"label": _("Start inspection"), "url": new_url(INSP, qc_unit=name)}
	ncr = "Nonconformance Report"
	return {
		"name": doc.name,
		"model": doc.model,
		"serial_no": doc.serial_no,
		"shop": doc.shop,
		"status": doc.status,
		"stages": stages,
		"next": following,
		"action": action,
		"unit_url": form_url(UNIT, name),
		"changes": for_unit(name),
		"change_url": "#/change-new/" + quote(name, safe="") if can_create("Change Order") else None,
		"rework_url": new_url(ncr, record_type="Rework", qc_unit=name) if can_create(ncr) else None,
	}


# --------------------------------------------------------------------------- labels
def get_ims_label_data(doctype: str, name: str) -> dict:
	"""Jinja helper for the IMS Label 2x4 print formats."""
	from hse.hse.supplies import qr_png_data_uri

	letter = next(k for k, v in PREFIXES.items() if v == doctype)
	code = f"{letter}:{name}"
	return {"code": code, "qr": qr_png_data_uri(code)}
