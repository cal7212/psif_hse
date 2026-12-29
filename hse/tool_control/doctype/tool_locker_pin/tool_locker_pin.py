# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

from frappe.model.document import Document
from frappe.utils.password import delete_all_passwords_for


class ToolLockerPIN(Document):
	def on_trash(self):
		delete_all_passwords_for(self.doctype, self.name)
