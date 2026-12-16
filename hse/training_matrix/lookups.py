# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Find an employee's matrix or HR skill map by its Employee field, not by its record name.

New matrices and skill maps are named after the Employee ID, but older ones may carry another
name (a plain number, from before the naming rule, or a Frappe HR series). Looking them up by
name misses those, and the caller then tries to create a second one, which fails with
"Employee must be unique". Keep this module free of other training_matrix imports so any
module can use it.
"""

import frappe

MATRIX = "Employee Training Matrix"
SKILL_MAP = "Employee Skill Map"


def matrix_name(employee: str | None) -> str | None:
	"""The name of the employee's Employee Training Matrix, whatever it is called."""
	if not employee:
		return None
	if frappe.db.exists(MATRIX, employee):  # the usual case: named after the Employee ID
		return employee
	return frappe.db.get_value(MATRIX, {"employee": employee}, "name")


def skill_map_name(employee: str | None) -> str | None:
	"""The name of the employee's Frappe HR Employee Skill Map, whatever it is called."""
	if not employee or not frappe.db.exists("DocType", SKILL_MAP):
		return None
	if frappe.db.exists(SKILL_MAP, employee):
		return employee
	return frappe.db.get_value(SKILL_MAP, {"employee": employee}, "name")
