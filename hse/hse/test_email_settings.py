# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import frappe
from frappe.email.doctype.email_account.email_account import EmailAccount
from frappe.tests import IntegrationTestCase

from hse.hse.email_settings import (
	EMAIL_SETTINGS,
	SENDER_SWITCHES,
	SWITCHES,
	account_field,
	email_enabled,
	email_sender,
	ensure_defaults,
)

OLD = "Training Matrix Settings"


def set_raw(doctype, field, value=None):
	"""Write or remove one stored Single value directly, as an older site would have it."""
	singles = frappe.qb.DocType("Singles")
	frappe.qb.from_(singles).delete().where((singles.doctype == doctype) & (singles.field == field)).run()
	if value is not None:
		frappe.qb.into(singles).columns("doctype", "field", "value").insert(doctype, field, value).run()
	frappe.clear_document_cache(doctype, doctype)


class IntegrationTestEmailSettings(IntegrationTestCase):
	def test_new_switches_start_on_and_monthly_carries_over(self):
		for switch in SWITCHES:
			set_raw(EMAIL_SETTINGS, switch)
		set_raw(OLD, "monthly_email", "0")  # the site had unticked the old monthly switch
		try:
			ensure_defaults()
			self.assertFalse(email_enabled("monthly_email"))
			for switch in SWITCHES:
				if switch != "monthly_email":
					self.assertTrue(email_enabled(switch), switch)
			# a saved choice is left alone on the next migrate
			frappe.db.set_single_value(EMAIL_SETTINGS, "retraining_email", 0)
			frappe.clear_document_cache(EMAIL_SETTINGS, EMAIL_SETTINGS)
			ensure_defaults()
			self.assertFalse(email_enabled("retraining_email"))
		finally:
			set_raw(OLD, "monthly_email")
			for switch in SWITCHES:
				frappe.db.set_single_value(EMAIL_SETTINGS, switch, 1)
			frappe.clear_document_cache(EMAIL_SETTINGS, EMAIL_SETTINGS)


def make_account(name, email_id, outgoing=1):
	if frappe.db.exists("Email Account", name):
		frappe.delete_doc("Email Account", name, force=True)
	return frappe.get_doc(
		{
			"doctype": "Email Account",
			"email_account_name": name,
			"email_id": email_id,
			"password": "password",
			"smtp_server": "smtp.example.com",
			"enable_outgoing": outgoing,
			"default_outgoing": 0,
		}
	).insert(ignore_permissions=True)


class IntegrationTestSendFrom(IntegrationTestCase):
	def setUp(self):
		self.quality = make_account("_Test IMS Quality", "quality-ims@example.com")
		self.inbox = make_account("_Test IMS Inbox Only", "inbox-ims@example.com", outgoing=0)

	def tearDown(self):
		for switch in SENDER_SWITCHES:
			frappe.db.set_single_value(EMAIL_SETTINGS, account_field(switch), None)
		frappe.clear_document_cache(EMAIL_SETTINGS, EMAIL_SETTINGS)
		for name in (self.quality.name, self.inbox.name):
			frappe.delete_doc("Email Account", name, force=True)

	def pick(self, switch, account):
		frappe.db.set_single_value(EMAIL_SETTINGS, account_field(switch), account)
		frappe.clear_document_cache(EMAIL_SETTINGS, EMAIL_SETTINGS)

	def test_blank_uses_default_account(self):
		for switch in SENDER_SWITCHES:
			self.assertIsNone(email_sender(switch), switch)

	def test_picked_account_is_the_sender_and_frappe_routes_to_it(self):
		self.pick("action_reminder_email", self.quality.name)
		sender = email_sender("action_reminder_email")
		self.assertEqual(sender, "_Test IMS Quality <quality-ims@example.com>")
		self.assertEqual(EmailAccount.find_outgoing(match_by_email=sender).name, self.quality.name)
		# other emails are untouched
		self.assertIsNone(email_sender("monthly_email"))

	def test_account_that_stops_sending_falls_back(self):
		self.pick("retraining_email", self.quality.name)
		frappe.db.set_value("Email Account", self.quality.name, "enable_outgoing", 0)
		self.assertIsNone(email_sender("retraining_email"))

	def test_assignment_emails_have_no_send_from(self):
		self.assertNotIn("assignment_emails", SENDER_SWITCHES)
		self.assertIsNone(frappe.get_meta(EMAIL_SETTINGS).get_field(account_field("assignment_emails")))
		self.assertIsNone(email_sender("assignment_emails"))

	def test_every_sender_switch_has_its_field(self):
		meta = frappe.get_meta(EMAIL_SETTINGS)
		for switch in SENDER_SWITCHES:
			field = meta.get_field(account_field(switch))
			self.assertIsNotNone(field, switch)
			self.assertEqual(field.options, "Email Account")

	def test_saving_an_account_that_does_not_send_is_refused(self):
		settings = frappe.get_doc(EMAIL_SETTINGS)
		settings.set(account_field("escalation_email"), self.inbox.name)
		self.assertRaises(frappe.ValidationError, settings.save)
		settings.reload()
		settings.set(account_field("escalation_email"), self.quality.name)
		settings.save()
		self.assertEqual(email_sender("escalation_email"), "_Test IMS Quality <quality-ims@example.com>")
