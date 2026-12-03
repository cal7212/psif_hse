# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Links between the Nonconformance Report SCAR / SPAR tab and the QM-145 Approved Supplier List.

The tab's Approved Supplier is found on save from its Supplier Name when blank, and fills the
Supplier Name when that is blank. The list is a QMS record only; it is not tied to ERPNext's
Supplier. Saving or deleting a record
refreshes the open NCR, SCAR and SPAR counts on the Approved Suppliers it points to, before and
after the change.
"""

import frappe
from frappe import _
from frappe.utils import cstr

ASL = "Approved Supplier"
NCR = "Nonconformance Report"
CORRECTIVE, PREVENTIVE = "Corrective (SCAR)", "Preventive (SPAR)"
OPEN_ACTION_STATUSES = ("Issued", "Response Received", "Rejected")
FLAGGED_STATUSES = ("Restricted", "Removed")


def find_approved_supplier(supplier_name: str | None) -> str | None:
	"""The Approved Supplier with this supplier name."""
	supplier_name = cstr(supplier_name).strip()
	if supplier_name:
		return frappe.db.get_value(ASL, {"supplier_name": supplier_name}, "name")
	return None


def link_approved_supplier(doc, prefix: str = "scar") -> None:
	"""Keep the tab's Approved Supplier and Supplier Name in step."""
	name_field, asl_field = f"{prefix}_supplier_name", f"{prefix}_approved_supplier"
	asl = doc.get(asl_field)
	if not asl:
		asl = find_approved_supplier(doc.get(name_field))
		doc.set(asl_field, asl)
	if not asl:
		return
	row = frappe.db.get_value(ASL, asl, ["supplier_name", "status"], as_dict=True)
	if not row:
		frappe.throw(_("Approved Supplier {0} does not exist.").format(asl))
	if not cstr(doc.get(name_field)).strip():
		doc.set(name_field, row.supplier_name)
	if row.status in FLAGGED_STATUSES and (doc.is_new() or doc.has_value_changed(asl_field)):
		frappe.msgprint(
			_("{0} is {1} on the Approved Supplier List.").format(row.supplier_name, _(row.status)),
			indicator="orange",
			alert=True,
		)


def on_update(doc, method=None):
	names = {doc.get("scar_approved_supplier")}
	before = doc.get_doc_before_save()
	if before:
		names.add(before.get("scar_approved_supplier"))
	refresh_counts(n for n in names if n)


def after_delete(doc, method=None):
	if doc.get("scar_approved_supplier"):
		refresh_counts([doc.scar_approved_supplier])


def action_counts(approved_supplier: str) -> dict:
	"""Open NCR / Rework records linked to the supplier, and its open SCARs and SPARs."""
	linked = {"scar_approved_supplier": approved_supplier, "scar_required": 1}
	open_actions = {**linked, "scar_status": ("in", OPEN_ACTION_STATUSES)}
	spars = frappe.db.count(NCR, {**open_actions, "scar_type": PREVENTIVE})
	return {
		"open_ncr_count": frappe.db.count(NCR, {**linked, "status": "Open"}),
		# Everything else is a SCAR, including any saved before the type existed.
		"open_scar_count": frappe.db.count(NCR, open_actions) - spars,
		"open_spar_count": spars,
	}


def refresh_counts(names) -> None:
	for name in names or ():
		if frappe.db.exists(ASL, name):
			frappe.db.set_value(ASL, name, action_counts(name), update_modified=False)


@frappe.whitelist()
def get_supplier_actions(approved_supplier: str) -> dict:
	"""SCARs and SPARs raised against an Approved Supplier, newest first, for its form."""
	frappe.has_permission(ASL, "read", approved_supplier, throw=True)
	rows = []
	if frappe.has_permission(NCR, "read"):
		rows = frappe.get_all(
			NCR,
			filters={"scar_approved_supplier": approved_supplier, "scar_required": 1},
			fields=[
				"name",
				"subject",
				"record_type",
				"status",
				"ncr_no",
				"rework_no",
				"scar_type",
				"scar_no",
				"scar_status",
				"scar_issued_date",
				"scar_response_due",
			],
			order_by="scar_issued_date desc, creation desc",
			limit=100,
		)
	return {
		"actions": [
			{
				"name": r.name,
				"subject": r.subject,
				"record": r.rework_no if r.record_type == "Rework" else r.ncr_no,
				"record_status": r.status,
				"type": "SPAR" if r.scar_type == PREVENTIVE else "SCAR",
				"number": r.scar_no,
				"status": r.scar_status,
				"issued": r.scar_issued_date,
				"response_due": r.scar_response_due,
			}
			for r in rows
		],
		"counts": action_counts(approved_supplier),
	}
