# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class ToolTransaction(Document):
	def validate(self):
		if not self.is_new():
			frappe.throw(_("Tool Transactions cannot be changed."), frappe.PermissionError)

	def on_trash(self):
		frappe.throw(_("Tool Transactions cannot be deleted."), frappe.PermissionError)
