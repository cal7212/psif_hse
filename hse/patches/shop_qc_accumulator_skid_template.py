# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""QM-165 4.1.4: "Accumulator Skid Test" Rev 00, the first test procedure template that lists its own
steps (WI-QM-165-002). It is added as a Draft: no unit uses it until the Quality Manager approves it."""

import json
from pathlib import Path

import frappe

import hse.shop_qc
from hse.shop_qc.test_procedure import TEMPLATE_DOCTYPE

SOURCE = Path(hse.shop_qc.__file__).parent / "test_procedure_accumulator_skid.json"


def execute():
	data = json.loads(SOURCE.read_text())
	if frappe.db.exists(TEMPLATE_DOCTYPE, data["template_name"]):
		return
	wi = data.pop("controlled_document")
	doc = frappe.new_doc(TEMPLATE_DOCTYPE)
	doc.update(data)
	doc.status = "Draft"
	doc.controlled_document = wi if frappe.db.exists("Controlled Document", wi) else None
	doc.change_summary = f"First issue, from the shop Supply Skid Test Procedure and {wi}."
	doc.insert(ignore_permissions=True)
	print(f"Added QC Test Procedure Template {doc.name}, Rev {doc.revision} (Draft).")
