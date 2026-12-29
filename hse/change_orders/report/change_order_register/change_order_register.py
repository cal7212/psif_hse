# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Every change order with its review, authorisation and action status: the retained documented
information for ISO 9001 8.3.6 (design changes) and 8.5.6 (production changes), and the Change Order
Log of MAN-103.

One line for each QC Unit on a change order, or one line when it has no QC Unit (field / service work,
or an order not yet in production)."""

import frappe
from frappe import _
from frappe.utils import cstr, date_diff, today

from hse.change_orders.review import APPROVED, IMPACT_FIELDS, PENDING

ORDER_FIELDS = (
	"name as change_order",
	"original_co_no",
	"order_type",
	"customer_name",
	"customer_po",
	"customer_co_no",
	"trulinx_sales_order",
	"trulinx_work_orders",
	"co_date",
	"change_type",
	"source",
	"requested_by",
	"description",
	"from_rev",
	"to_rev",
	"change_value",
	"revised_ship_date",
	"review_results",
	"reviewed_by",
	"status",
	"hold_placed_on",
	"hold_released_on",
	"approved_by",
	"approved_on",
	"approval_reference",
	"actions_required",
	"actions_complete",
	"actions_verified_by",
	*IMPACT_FIELDS,
)


def execute(filters=None):
	filters = frappe._dict(filters or {})
	return get_columns(), get_data(filters)


def get_columns():
	def col(label, fieldname, fieldtype="Data", width=110, options=None):
		c = {"label": _(label), "fieldname": fieldname, "fieldtype": fieldtype, "width": width}
		if options:
			c["options"] = options
		return c

	return [
		col("CO No.", "co_no", width=110),
		col("Change Order", "change_order", "Link", 120, "Change Order"),
		col("Order Type", "order_type", width=90),
		col("QC Unit", "qc_unit", "Link", 130, "QC Unit"),
		col("Customer", "customer_name", width=150),
		col("Customer PO", "customer_po", width=110),
		col("Customer Change No.", "customer_co_no", width=80),
		col("Sales Order", "trulinx_sales_order", width=110),
		col("Work Order(s)", "trulinx_work_orders", width=110),
		col("Date", "co_date", "Date", 95),
		col("Type", "change_type", width=95),
		col("Source", "source", width=130),
		col("Requested By", "requested_by", width=130),
		col("Change", "description", width=240),
		col("From Rev", "from_rev", width=70),
		col("To Rev", "to_rev", width=70),
		col("Value", "change_value", "Currency", 100),
		col("Revised Ship Date", "revised_ship_date", "Date", 95),
		col("Impacts", "impacts", width=200),
		col("Review Results", "review_results", width=240),
		col("Reviewed By", "reviewed_by", "Link", 140, "User"),
		col("Status", "status", width=120),
		col("On Hold", "on_hold", "Check", 70),
		col("Approved By", "approved_by", "Link", 140, "User"),
		col("Approved On", "approved_on", "Datetime", 150),
		col("Approval Reference", "approval_reference", width=160),
		col("Re-inspected Stages", "affected_stages", width=160),
		col("Actions Required", "actions_required", width=240),
		col("Actions Complete", "actions_complete", "Check", 80),
		col("Actions Verified By", "actions_verified_by", "Link", 140, "User"),
		col("Open", "open_reason", width=150),
		col("Days Open", "days_open", "Int", 80),
	]


def get_data(filters):
	conds = {f: filters.get(f) for f in ("order_type", "change_type", "source", "status") if filters.get(f)}
	if filters.from_date and filters.to_date:
		conds["co_date"] = ("between", (filters.from_date, filters.to_date))
	elif filters.from_date:
		conds["co_date"] = (">=", filters.from_date)
	elif filters.to_date:
		conds["co_date"] = ("<=", filters.to_date)
	orders = frappe.get_all(
		"Change Order", filters=conds, fields=list(ORDER_FIELDS), order_by="co_date desc, name desc"
	)
	lines = {}
	for r in frappe.get_all(
		"Change Order Unit",
		filters={"parenttype": "Change Order"},
		fields=["parent", "qc_unit", "affected_stages"],
		order_by="idx asc",
	):
		lines.setdefault(r.parent, []).append(r)
	units = {
		u.name: u
		for u in frappe.get_all(
			"QC Unit",
			filters={"name": ("in", {r.qc_unit for rows in lines.values() for r in rows} or {""})},
			fields=["name", "customer_name", "customer_po", "trulinx_sales_order", "trulinx_work_order"],
		)
	}
	meta = frappe.get_meta("Change Order")

	data = []
	for order in orders:
		order.co_no = order.original_co_no or order.change_order
		order.on_hold = int(bool(order.hold_placed_on and not order.hold_released_on))
		order.impacts = ", ".join(_(meta.get_label(f)) for f in IMPACT_FIELDS if order.get(f)) or _("None")
		order.open_reason = open_reason(order)
		if order.open_reason and order.co_date:
			order.days_open = date_diff(today(), order.co_date)
		if filters.only_open and not order.open_reason:
			continue
		for line in lines.get(order.change_order) or [frappe._dict()]:
			if filters.qc_unit and line.qc_unit != filters.qc_unit:
				continue
			row = frappe._dict(order)
			unit = units.get(line.qc_unit) or frappe._dict()
			row.qc_unit = line.qc_unit
			row.affected_stages = ", ".join(cstr(line.affected_stages).split("\n")) or None
			for f in ("customer_name", "customer_po", "trulinx_sales_order"):
				row[f] = order.get(f) or unit.get(f)
			row.trulinx_work_orders = unit.trulinx_work_order or order.trulinx_work_orders
			data.append(row)
	return data


def open_reason(r) -> str | None:
	if r.status == PENDING:
		return _("Awaiting review / approval")
	if r.status == "Awaiting Customer":
		return _("Awaiting customer acceptance")
	if r.status == APPROVED and cstr(r.actions_required).strip() and not r.actions_complete:
		return _("Actions outstanding")
	if r.status == APPROVED and r.order_type == "Customer":
		return _("Closeout not finished")
	return None
