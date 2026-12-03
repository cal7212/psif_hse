# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""QM-145 Approved Supplier List moves from Smartsheet to the Approved Supplier doctype.

1. The 38 suppliers on the QM-145 sheet (December 2026) are added, unless already there by
   name: Supplier ID, tier, status, approval basis, scores, Vendor OTD %, survey, insurance,
   on-site and training dates and flags. Contact names and email notes are not carried over;
   copy them from the sheet if they are needed.
2. Existing SCARs get Type Corrective (SCAR), and their Approved Supplier is found from their
   Supplier Name. (The ERPNext Supplier link on the SCAR tab is retired; its column stays in
   the database, and a SCAR with no Supplier Name takes that supplier's name.)
3. Open NCR / SCAR / SPAR counts are worked out from those links.
Direct updates are used on NCRs so old records are not re-validated.
"""

import json
from pathlib import Path

import frappe
from frappe.utils import cstr

from hse.quality_metrics.scar import CORRECTIVE
from hse.quality_metrics.supplier_links import find_approved_supplier, refresh_counts

SEED = Path(__file__).resolve().parent.parent / "quality_metrics" / "approved_suppliers_seed.json"


def execute():
	added = seed_suppliers()
	scars = frappe.get_all(
		"Nonconformance Report",
		filters={"scar_required": 1},
		fields=["name", "scar_type", "scar_supplier_name", "scar_approved_supplier"],
	)
	old_links = retired_supplier_links()
	linked = set()
	for row in scars:
		values = {}
		if not row.scar_type:
			values["scar_type"] = CORRECTIVE
		name = row.scar_supplier_name
		if not cstr(name).strip() and old_links.get(row.name):
			name = values["scar_supplier_name"] = old_links[row.name]
		asl = row.scar_approved_supplier or find_approved_supplier(name)
		if asl and asl != row.scar_approved_supplier:
			values["scar_approved_supplier"] = asl
		if values:
			frappe.db.set_value("Nonconformance Report", row.name, values, update_modified=False)
		if asl:
			linked.add(asl)
	refresh_counts(linked)
	print(
		f"QM-145: added {added} approved supplier(s); {len(scars)} SCAR(s) checked, "
		f"{len(linked)} supplier(s) linked to SCARs."
	)


def seed_suppliers() -> int:
	added = 0
	for row in json.loads(SEED.read_text()):
		if frappe.db.exists("Approved Supplier", {"supplier_name": row["supplier_name"]}):
			continue
		frappe.get_doc({"doctype": "Approved Supplier", **row}).insert(ignore_permissions=True)
		added += 1
	return added


def retired_supplier_links() -> dict:
	"""NCR -> supplier name from the retired scar_supplier column, read directly."""
	if not frappe.db.has_column("Nonconformance Report", "scar_supplier"):
		return {}
	rows = frappe.db.sql(
		"""select ncr.name, coalesce(s.supplier_name, ncr.scar_supplier) as supplier_name
		from `tabNonconformance Report` ncr left join `tabSupplier` s on s.name = ncr.scar_supplier
		where ifnull(ncr.scar_supplier, '') != ''""",
		as_dict=True,
	)
	return {r.name: r.supplier_name for r in rows}
