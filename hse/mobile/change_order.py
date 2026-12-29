# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Change Orders on a phone (/ims): what is waiting for this person, one change order, approve or
reject it, and raise a new one with photos.

Who may see, raise and approve is the same as in the desk: every action here goes through
hse.change_orders. The review, pricing, customer response and closeout are filled in on the full
record.
"""

import json

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import cstr, flt

from hse.change_orders import review
from hse.change_orders.doctype.change_order import change_order as co_api
from hse.hse.page.hse_home.hse_home import _can
from hse.mobile.incident import MAX_PHOTOS, check_key, save_photo

CO = "Change Order"
OPEN = (co_api.PENDING, co_api.AWAITING, co_api.APPROVED)
# Anyone who could have something to do on a change order. Others are not checked one by one.
ACTING_ROLES = {
	*review.APPROVER_ROLES,
	review.DESIGN_TEAM,
	*co_api.APPROVAL_ROLES[co_api.PROJECT_MANAGER],
	*co_api.FINANCE_ROLES,
}
LIST_LIMIT = 50


def gaps(doc) -> list[str]:
	"""What still has to be filled in on the full record before anyone can approve it."""
	if doc.status != co_api.PENDING:
		return []
	if doc.order_type == co_api.INTERNAL:
		return review.approval_gaps(doc)
	finance = _("Finance review")
	return [g for g in doc.approval_gaps() if g != finance]  # that one is a step, not a field


def steps(doc) -> list[dict]:
	"""What this person can do on the change order now, in the order it is done."""
	roles, user = set(frappe.get_roles()), frappe.session.user
	out = []

	def add(key, label):
		out.append({"key": key, "label": label})

	ready = not gaps(doc)
	approver = bool(roles & set(review.approver_roles(doc)))
	design = review.needs_design_signoff(doc)
	if design:
		signed = {doc.get(f) for f in review.SIGNOFF_FIELDS}
		approver = user not in signed and any(
			not doc.get(f) and roles & set(signers) for f, signers, _label in review.SIGNOFFS
		)
	if doc.status == co_api.PENDING and doc.order_type == co_api.INTERNAL:
		if ready and approver:
			add("approve", _("Sign off") if design else _("Approve"))
	elif doc.status == co_api.PENDING:
		finance_due = doc.finance_required and not doc.finance_reviewed_by
		if finance_due and roles & set(co_api.FINANCE_ROLES):
			add("finance", _("Finance reviewed"))
		if ready and not finance_due:
			level = doc.approval_level or co_api.SENIOR
			if not doc.commercial_approved_by and roles & set(co_api.APPROVAL_ROLES[level]):
				add("commercial", _("Commercial approval"))
			if doc.needs_technical_approval() and not doc.technical_approved_by and approver:
				add(
					"technical", _("Design change sign-off") if design else _("Quality / Production approval")
				)
	elif (
		doc.status == co_api.APPROVED
		and cstr(doc.actions_required).strip()
		and not doc.actions_complete
		and review.is_approver()
	):
		add("actions_done", _("Actions complete"))
	return out


def can_reject(doc) -> bool:
	allowed = set(review.approver_roles(doc))
	if doc.order_type == co_api.CUSTOMER:
		allowed |= set(co_api.APPROVAL_ROLES[co_api.PROJECT_MANAGER])
	return doc.status in (co_api.PENDING, co_api.AWAITING) and bool(allowed & set(frappe.get_roles()))


def _row(doc) -> dict:
	return {
		"name": doc.name,
		"number": doc.co_no,
		"type": _(doc.order_type),
		"status": _(doc.status),
		"text": cstr(doc.description),
		"customer": doc.customer_name,
	}


def open_orders() -> list:
	names = frappe.get_list(
		CO,
		filters={"status": ["in", OPEN]},
		pluck="name",
		order_by="co_date desc, name desc",
		limit_page_length=LIST_LIMIT,
	)
	return [frappe.get_doc(CO, n) for n in names]


def waiting_count() -> int:
	"""For the home page: open change orders this person can act on now."""
	if not _can(CO) or not ACTING_ROLES & set(frappe.get_roles()):
		return 0
	return sum(1 for doc in open_orders() if steps(doc))


@frappe.whitelist()
def get_list() -> dict:
	frappe.has_permission(CO, "read", throw=True)
	mine, others = [], []
	for doc in open_orders():
		(mine if steps(doc) else others).append(_row(doc))
	return {
		"waiting": mine,
		"open": others,
		"can_create": bool(frappe.has_permission(CO, "create")),
		"limited": len(mine) + len(others) >= LIST_LIMIT,
	}


@frappe.whitelist()
def get(name: str) -> dict:
	doc = frappe.get_doc(CO, name)
	doc.check_permission("read")

	def label(f):
		return _(doc.meta.get_label(f))

	def shown(*fields):
		rows = []
		for f in fields:
			if doc.get(f):
				value = (
					doc.get_formatted(f) if doc.meta.get_field(f).fieldtype != "Small Text" else doc.get(f)
				)
				rows.append({"label": label(f), "value": cstr(value)})
		return rows

	customer = doc.order_type == co_api.CUSTOMER
	price = shown("current_ship_date", "revised_ship_date", "schedule_effect", "payment_effect")
	if customer and not doc.administrative:
		value = frappe.format(flt(doc.change_value), {"fieldtype": "Currency"})
		price.insert(0, {"label": label("change_value"), "value": frappe.utils.strip_html(cstr(value))})
	return {
		**_row(doc),
		"modified": cstr(doc.modified),
		"about": shown(
			"co_date",
			"source",
			"requested_by",
			"customer_po",
			"customer_co_no",
			"trulinx_sales_order",
			"from_rev",
			"to_rev",
			"raised_from",
		),
		"units": [
			{"name": r.qc_unit, "model": r.model, "stages": cstr(r.affected_stages).splitlines()}
			for r in doc.units
		],
		"impacts": [label(f) for f in review.IMPACT_FIELDS if doc.get(f)],
		"review": shown("review_results", "actions_required", "approval_reference", "risk_rating"),
		"price": price if customer else [],
		"signed": [
			{
				"label": label(f),
				"value": cstr(frappe.db.get_value("User", doc.get(f), "full_name") or doc.get(f)),
			}
			for f in (
				"finance_reviewed_by",
				"commercial_approved_by",
				"technical_approved_by",
				*review.SIGNOFF_FIELDS,
				"approved_by",
				"actions_verified_by",
			)
			if doc.get(f)
		],
		"photos": photos(doc.name),
		"gaps": gaps(doc),
		"steps": steps(doc),
		"can_reject": can_reject(doc),
		"url": f"/desk/change-order/{doc.name}",
	}


def photos(name: str) -> list[str]:
	files = frappe.get_all(
		"File", filters={"attached_to_doctype": CO, "attached_to_name": name}, pluck="file_url"
	)
	return [f for f in files if cstr(f).lower().endswith((".jpg", ".jpeg", ".png"))]


@frappe.whitelist(methods=["POST"])
def act(name: str, step: str, modified: str, reason: str | None = None) -> dict:
	"""One step from the phone. `modified` is the version the person was looking at, so nobody
	approves a change order that was edited after they opened it."""
	doc = frappe.get_doc(CO, name)
	doc.check_permission("read")
	if cstr(doc.modified) != cstr(modified):
		frappe.throw(_("This change order changed since you opened it. Open it again and check it."))
	if step == "approve":
		co_api.approve(name)
	elif step == "finance":
		co_api.finance_review(name)
	elif step == "commercial":
		co_api.approve(name, "Commercial")
	elif step == "technical":
		co_api.approve(name, "Technical")
	elif step == "reject":
		co_api.stop(name, co_api.REJECTED, reason or "")
	elif step == "actions_done":
		if doc.status != co_api.APPROVED:
			frappe.throw(_("Change order {0} is {1}.").format(doc.co_no, _(doc.status)))
		doc.actions_complete = 1
		doc.save()
	else:
		frappe.throw(_("Unknown step."))
	return get(name)


# --------------------------------------------------------------------------- a new one
@frappe.whitelist()
def get_form() -> dict:
	frappe.has_permission(CO, "create", throw=True)
	meta = frappe.get_meta(CO)

	def options(fieldname):
		return [o for o in cstr(meta.get_field(fieldname).options).split("\n") if o]

	return {
		"sources": [o for o in options("source") if o != co_api.CUSTOMER],
		"methods": options("request_method"),
		"max_photos": MAX_PHOTOS,
	}


@frappe.whitelist()
def find_units(text: str) -> list[dict]:
	from hse.mobile.api import UNIT, _find, split_code

	frappe.has_permission(CO, "create", throw=True)
	_doctype, bare = split_code(text)
	return _find(UNIT, bare) if len(bare) >= 2 else []


@frappe.whitelist()
def get_unit(name: str) -> dict:
	from hse.shop_qc.utils import get_applicable_stages

	unit = frappe.get_doc("QC Unit", name)
	unit.check_permission("read")
	return {
		"name": unit.name,
		"model": unit.model,
		"customer_name": unit.customer_name,
		"customer_po": unit.customer_po,
		"stages": get_applicable_stages(name),
	}


def _by_key(request_id: str):
	return frappe.db.get_value(CO, {"mobile_request_id": request_id}, ["name", "owner"], as_dict=True)


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=30, seconds=60 * 60, user_based=True)
def create(data: str | dict) -> dict:
	"""Raise it as Pending. Sending the same one again (a retry on a weak signal) returns the first."""
	frappe.has_permission(CO, "create", throw=True)
	data = frappe._dict(json.loads(data) if isinstance(data, str) else data)
	key = check_key(data.request_id)
	existing = _by_key(key)
	if existing:
		if existing.owner != frappe.session.user:
			frappe.throw(_("Not permitted"), frappe.PermissionError)
		return {"name": existing.name}
	if data.order_type not in (co_api.INTERNAL, co_api.CUSTOMER):
		frappe.throw(_("Choose who asked for the change."))
	if not cstr(data.description).strip():
		frappe.throw(_("Describe the change."))

	doc = frappe.new_doc(CO)
	doc.update(
		{
			"order_type": data.order_type,
			"description": cstr(data.description).strip(),
			"requested_by": cstr(data.requested_by).strip() or None,
			"mobile_request_id": key,
		}
	)
	if data.order_type == co_api.CUSTOMER:
		if not doc.requested_by or not data.request_method:
			frappe.throw(_("Enter who at the customer asked, and how."))
		doc.update(
			{
				"customer_name": data.customer_name,
				"customer_po": data.customer_po,
				"request_method": data.request_method,
			}
		)
	else:
		doc.source = data.source
		doc.requested_by = doc.requested_by or frappe.utils.get_fullname(frappe.session.user)
	if data.qc_unit:
		frappe.get_doc("QC Unit", data.qc_unit).check_permission("read")
		doc.append(
			"units", {"qc_unit": data.qc_unit, "affected_stages": "\n".join(data.stages or []) or None}
		)
	doc.insert()
	return {"name": doc.name}


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=120, seconds=60 * 60, user_based=True)
def add_photo(request_id: str, photo_id: str) -> dict:
	"""Attach one photo (private) to a change order this person just raised."""
	row = _by_key(check_key(request_id))
	if not row or row.owner != frappe.session.user:
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	return save_photo(CO, row.name, f"change-{check_key(photo_id)}")


# --------------------------------------------------------------------------- unit page
def for_unit(qc_unit: str) -> list[dict]:
	if not _can(CO):
		return []
	names = frappe.get_all(
		"Change Order Unit", filters={"parenttype": CO, "qc_unit": qc_unit}, pluck="parent"
	)
	if not names:
		return []
	return [
		_row(frappe.get_doc(CO, n))
		for n in frappe.get_list(
			CO, filters={"name": ["in", names]}, pluck="name", order_by="co_date desc, name desc"
		)
	]
