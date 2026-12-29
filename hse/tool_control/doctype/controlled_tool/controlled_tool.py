# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cstr

# Set only by hse.tool_control.locker, which logs each change.
LOGGED_FIELDS = ("status", "holder", "holder_name", "checked_out_on", "due_back")


class ControlledTool(Document):
	def before_naming(self):
		self.tool_id = cstr(self.tool_id).strip().upper()

	def validate(self):
		self.tool_id = cstr(self.tool_id).strip().upper()
		# Two tools without one must not clash on the unique index.
		self.measuring_instrument = self.measuring_instrument or None
		self.asset = self.asset or None
		self.set_serial_no()
		if self.flags.status_logged:
			return
		if self.is_new():
			self.update(dict.fromkeys(LOGGED_FIELDS))
			self.status = "Available"
			return
		for field in LOGGED_FIELDS:
			if self.has_value_changed(field):
				frappe.throw(_("Scan the tool or use the Status buttons, so the change is logged."))

	def set_serial_no(self):
		"""A linked Measuring Instrument with a serial number sets the tool's; otherwise keep what
		was typed."""
		if self.measuring_instrument:
			serial = frappe.db.get_value("Measuring Instrument", self.measuring_instrument, "serial_no")
			self.serial_no = cstr(serial).strip() or self.serial_no

	def on_trash(self):
		if frappe.db.exists("Tool Transaction", {"tool": self.name}):
			frappe.throw(_("This tool has a history. Mark it Retired instead of deleting it."))


def instrument_on_update(doc, method=None):
	"""doc_events: a serial number corrected on the instrument also corrects it on its tool."""
	serial = cstr(doc.serial_no).strip()
	if serial and doc.has_value_changed("serial_no"):
		frappe.db.set_value("Controlled Tool", {"measuring_instrument": doc.name}, "serial_no", serial)
