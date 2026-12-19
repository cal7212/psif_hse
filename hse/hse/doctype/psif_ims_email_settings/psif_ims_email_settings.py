# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from hse.hse.email_settings import SENDER_SWITCHES, account_field


class PSIFIMSEmailSettings(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		acknowledgment_email: DF.Check
		acknowledgment_email_account: DF.Link | None
		action_reminder_days: DF.Data | None
		action_reminder_email: DF.Check
		action_reminder_email_account: DF.Link | None
		assignment_emails: DF.Check
		certificate_reminder_email: DF.Check
		certificate_reminder_email_account: DF.Link | None
		escalation_email: DF.Check
		escalation_email_account: DF.Link | None
		expiry_leadership_email: DF.Check
		expiry_leadership_email_account: DF.Link | None
		expiry_reminder_email: DF.Check
		expiry_reminder_email_account: DF.Link | None
		monthly_email: DF.Check
		monthly_email_account: DF.Link | None
		request_decision_email: DF.Check
		request_decision_email_account: DF.Link | None
		retraining_email: DF.Check
		retraining_email_account: DF.Link | None
		retraining_reminder_email: DF.Check
		retraining_reminder_email_account: DF.Link | None
	# end: auto-generated types

	def validate(self):
		for switch in SENDER_SWITCHES:
			account = self.get(account_field(switch))
			if account and not frappe.db.get_value("Email Account", account, "enable_outgoing"):
				frappe.throw(
					_(
						"{0}: Email Account {1} does not send email. Tick Enable Outgoing on it, or pick another account."
					).format(_(self.meta.get_label(switch)), frappe.bold(account))
				)
