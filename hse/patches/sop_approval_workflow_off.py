"""SOPs are approved outside IMS and loaded from their Word file, so the SOP Approval workflow is turned
off: one approval path. Runs once; it can be turned on again in the desk."""

import frappe

from hse.document_control.install import WORKFLOW


def execute():
	if frappe.db.get_value("Workflow", WORKFLOW, "is_active"):
		workflow = frappe.get_doc("Workflow", WORKFLOW)
		workflow.is_active = 0
		workflow.save(ignore_permissions=True)
