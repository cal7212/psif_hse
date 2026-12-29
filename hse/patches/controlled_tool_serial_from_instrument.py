# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Fill blank serial numbers on Controlled Tools from their Measuring Instrument."""

import frappe


def execute():
	for tool in frappe.get_all(
		"Controlled Tool",
		filters={"measuring_instrument": ("is", "set"), "serial_no": ("is", "not set")},
		fields=["name", "measuring_instrument"],
	):
		serial = frappe.db.get_value("Measuring Instrument", tool.measuring_instrument, "serial_no")
		if serial:
			frappe.db.set_value("Controlled Tool", tool.name, "serial_no", serial)
