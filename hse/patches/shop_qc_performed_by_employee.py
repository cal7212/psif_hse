# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Test Procedure steps: Performed By was a User (email) and is now an Employee, shown by name.
Each step signed before the change gets the employee whose user it was; a user with no employee
record is cleared (the signature and Signed On stay)."""

import frappe

STEP = "QC Test Procedure Step"


def execute():
	rows = frappe.get_all(STEP, filters={"performed_by": ("is", "set")}, fields=["name", "performed_by"])
	for row in rows:
		if frappe.db.exists("Employee", row.performed_by):
			employee = row.performed_by
		else:
			employee = frappe.db.get_value("Employee", {"user_id": row.performed_by}, "name")
		name = frappe.db.get_value("Employee", employee, "employee_name") if employee else None
		frappe.db.set_value(
			STEP, row.name, {"performed_by": employee, "performed_by_name": name}, update_modified=False
		)
