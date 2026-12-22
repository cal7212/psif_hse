# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""QM-165 4.1.4 / A.4: the starter QC Test Procedure Template, "Power Unit Test" Rev A, with the
wording the Unit Test Procedure uses today. It is added as a Draft: until the Quality Manager
approves it (or another template), units keep the built-in wording, which is the same text."""

import json

import frappe

from hse.shop_qc.test_procedure import REV_A, TEMPLATE_DOCTYPE


def execute():
	rev = json.loads(REV_A.read_text())
	if frappe.db.exists(TEMPLATE_DOCTYPE, rev["template_name"]):
		return
	doc = frappe.new_doc(TEMPLATE_DOCTYPE)
	doc.update(
		{
			"template_name": rev["template_name"],
			"revision": rev["revision"],
			"status": "Draft",
			"product_type": rev["product_type"],
			"purpose": rev["purpose"],
			"change_summary": "First issue: the wording of the generated Unit Test Procedure (patches 0021 to 0026).",
		}
	)
	for row in rev["steps"]:
		doc.append("steps", row)
	doc.insert(ignore_permissions=True)
	print(f"Added QC Test Procedure Template {doc.name}, Rev {doc.revision} (Draft).")
