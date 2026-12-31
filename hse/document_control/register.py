# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Keeps the Controlled Document register in step with Document Revisions (QM-005).

- Submitting a revision effective today or earlier makes it the document's current revision
  (status Issued). One effective later is held as the pending revision, and the daily job makes
  it current on its effective date.
- Before a revision becomes current, what the register showed is saved on the revision, so
  cancelling it puts the register back exactly as it was, including details imported from the
  Smartsheet list that no revision recorded.
- A revision of an SOP written in IMS keeps the SOP's status in step: Issued when it becomes
  current, Superseded when a later revision does.
- A revision that a later one has replaced can't be cancelled until the later one is.
"""

import json

import frappe
from frappe import _
from frappe.utils import add_days, formatdate, getdate, today

from hse.document_control.doctype.controlled_document.controlled_document import (
	ISSUED,
	OBSOLETE,
	REVIEW_LEAD_DAYS,
	REVIEW_TAG,
)
from hse.document_control.doctype.sop.sop import close_todos, set_issued, undo_issued
from hse.hse.assignments import assign

REGISTER = "Controlled Document"
REVISION = "Document Revision"
REVIEW_FALLBACK_ROLE = "Quality Manager"

# What a revision changes on the register, and so what cancelling it restores.
CURRENT_FIELDS = (
	"current_revision",
	"effective_date",
	"current_document_revision",
	"approved_by",
	"approval_date",
	"status",
	"file_location",
	"last_review_date",
	"next_review_date",
)


def on_revision_submit(revision) -> None:
	close_todos(REVISION, revision.name)  # the ToDo to issue an approved SOP
	register = frappe.get_doc(REGISTER, revision.document_number)
	if getdate(revision.effective_date) <= getdate(today()):
		make_current(register, revision)
	else:
		register.pending_revision = revision.revision
		register.pending_effective_date = revision.effective_date
		register.pending_document_revision = revision.name
	save(register)


def make_current(register, revision) -> None:
	"""Set the revision on the register (not saved). Saves what it replaces on the revision."""
	snapshot = {field: register.get(field) for field in CURRENT_FIELDS}
	frappe.db.set_value(
		REVISION, revision.name, "register_snapshot", json.dumps(snapshot, default=str), update_modified=False
	)
	revision.register_snapshot = json.dumps(snapshot, default=str)
	register.update(
		{
			"current_revision": revision.revision,
			"effective_date": revision.effective_date,
			"current_document_revision": revision.name,
			"approved_by": revision.approved_by,
			"approval_date": revision.approval_date,
			"last_review_date": revision.effective_date,
			"file_location": revision.file_location or register.file_location,
		}
	)
	if register.status != OBSOLETE:
		register.status = ISSUED
	if register.pending_document_revision == revision.name:
		clear_pending(register)
	set_issued(revision.sop, revision.document_number)


def before_revision_cancel(revision) -> None:
	current = frappe.db.get_value(REGISTER, revision.document_number, "current_document_revision")
	if not current or current == revision.name:
		return
	replaced = json.loads(frappe.db.get_value(REVISION, current, "register_snapshot") or "{}")
	if replaced.get("current_document_revision") == revision.name:
		frappe.throw(
			_("{0} Rev {1} has replaced this revision. Cancel {2} first.").format(
				revision.document_number,
				frappe.db.get_value(REVISION, current, "revision"),
				frappe.bold(current),
			),
			title=_("Revision Replaced"),
		)


def on_revision_cancel(revision) -> None:
	if not frappe.db.exists(REGISTER, revision.document_number):
		return
	register = frappe.get_doc(REGISTER, revision.document_number)
	if register.pending_document_revision == revision.name:
		clear_pending(register)
	elif register.current_document_revision == revision.name:
		snapshot = json.loads(revision.register_snapshot or "{}")
		register.update({field: snapshot.get(field) for field in CURRENT_FIELDS})
		undo_issued(revision.sop, snapshot.get("current_document_revision"))
	else:
		return
	save(register)


def clear_pending(register) -> None:
	register.pending_revision = register.pending_effective_date = register.pending_document_revision = None


def save(register) -> None:
	register.flags.ignore_permissions = True
	register.flags.from_register = True
	register.save()


def apply_due_revisions() -> None:
	"""Daily: approved revisions whose effective date has come become current."""
	for name, revision in frappe.get_all(
		REGISTER,
		filters={"pending_document_revision": ["is", "set"], "pending_effective_date": ["<=", today()]},
		fields=["name", "pending_document_revision"],
		as_list=True,
	):
		revision_doc = frappe.get_doc(REVISION, revision)
		register = frappe.get_doc(REGISTER, name)
		if revision_doc.docstatus != 1:
			clear_pending(register)
		else:
			make_current(register, revision_doc)
		save(register)


def assign_due_reviews() -> None:
	"""Daily: a ToDo for the process owner (or the Quality Managers) on each issued document whose
	periodic review (QM-005 §4.8) is due within 30 days. One open ToDo per person per document."""
	due = frappe.get_all(
		REGISTER,
		filters={
			"status": ISSUED,
			"next_review_date": ["<=", add_days(today(), REVIEW_LEAD_DAYS)],
		},
		fields=["name", "title", "process_owner", "next_review_date"],
	)
	fallback = None
	for doc in due:
		if not doc.process_owner and fallback is None:
			fallback = role_users(REVIEW_FALLBACK_ROLE)
		assign(
			[doc.process_owner] if doc.process_owner else fallback,
			REGISTER,
			doc.name,
			_(
				"Review {0} {1} (due {2}, {3}): use Record Review on the form, or submit a Document Revision if it changes."
			).format(doc.name, doc.title, formatdate(doc.next_review_date), REVIEW_TAG),
		)


def role_users(role: str) -> list[str]:
	users = frappe.get_all("Has Role", filters={"role": role, "parenttype": "User"}, pluck="parent")
	return frappe.get_all(
		"User",
		filters=[
			["name", "in", users or [""]],
			["name", "not in", ["Administrator", "Guest"]],
			["enabled", "=", 1],
		],
		pluck="name",
	)
