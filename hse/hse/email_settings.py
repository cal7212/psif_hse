# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""PSIF IMS Email Settings: one switch per automatic email, and the Email Account each one is sent
from.

Switching an email off skips only the email; the record, status change or ToDo that goes with it
still happens. The HSE Snapshot emails keep their own switches in HSE Snapshot Settings.

Send From: each email except ToDo Assignment Emails can name an Email Account. Left blank, or if that
account has since stopped sending, the email goes out as before through Frappe's own choice (the
default outgoing account). ToDo assignment emails are sent by Frappe's Notification Log, which always
uses the default outgoing account, so they have no Send From.
"""

import email.utils

import frappe
from frappe.utils import cint

EMAIL_SETTINGS = "PSIF IMS Email Settings"
SWITCHES = (
	"escalation_email",
	"acknowledgment_email",
	"retraining_email",
	"monthly_email",
	"request_decision_email",
	"certificate_reminder_email",
	"expiry_reminder_email",
	"expiry_leadership_email",
	"retraining_reminder_email",
	"action_reminder_email",
	"assignment_emails",
)
# Emails PSIF IMS sends itself, so it can choose the account. Field: <switch>_account.
SENDER_SWITCHES = tuple(s for s in SWITCHES if s != "assignment_emails")
# monthly_email used to live on Training Matrix Settings; its saved value carries over.
CARRIED_OVER = {"monthly_email": "Training Matrix Settings"}


def email_enabled(switch: str) -> bool:
	return bool(frappe.get_cached_doc(EMAIL_SETTINGS).get(switch))


def account_field(switch: str) -> str:
	return f"{switch}_account"


def email_sender(switch: str) -> str | None:
	"""The From for this email ("Account Name <address>"), passed to frappe.sendmail as sender.
	Frappe then sends through the outgoing Email Account with that address. None means nothing is
	picked or the picked account no longer sends: Frappe falls back to the default outgoing account."""
	if switch not in SENDER_SWITCHES:
		return None
	account = frappe.get_cached_doc(EMAIL_SETTINGS).get(account_field(switch))
	if not account:
		return None
	row = frappe.db.get_value("Email Account", account, ["email_id", "enable_outgoing"], as_dict=True)
	if not row or not row.enable_outgoing or not row.email_id:
		return None
	return email.utils.formataddr((account, row.email_id))


def ensure_defaults() -> None:
	"""after_install / after_migrate: store every switch the site has not saved yet, ticked, so each
	email keeps going out as before until someone unticks it."""
	if not frappe.db.exists("DocType", EMAIL_SETTINGS):
		return
	saved = frappe.db.get_singles_dict(EMAIL_SETTINGS)
	missing = [s for s in SWITCHES if s not in saved]
	if not missing:
		return
	for switch in missing:
		frappe.db.set_single_value(EMAIL_SETTINGS, switch, old_value(switch))
	frappe.clear_document_cache(EMAIL_SETTINGS, EMAIL_SETTINGS)


def old_value(switch: str) -> int:
	doctype = CARRIED_OVER.get(switch)
	if not doctype:
		return 1
	singles = frappe.qb.DocType("Singles")
	row = (
		frappe.qb.from_(singles)
		.select(singles.value)
		.where((singles.doctype == doctype) & (singles.field == switch))
		.run()
	)
	return cint(row[0][0]) if row else 1
