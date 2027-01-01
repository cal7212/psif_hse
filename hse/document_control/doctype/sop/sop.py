# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""An SOP or policy in IMS, one record per revision (QM-005).

SOPs are written in Word and approved outside IMS. Loading the approved Word file (sop_import.py)
records it here: Approved → Issued → Superseded. The approved Word or PDF file is the official copy;
this record is for reading, searching and printing.

- Loading drafts its Document Revision, where the document controller sets the retraining (TRN-700
  §4.5) and submits. The register then makes it current on its effective date: this revision becomes
  Issued and the one before it Superseded (see register.py).
- SOPs can also be written and approved in IMS, but only while the SOP Approval workflow is turned on
  (it is off: one approval path). Draft → In Review → Pending Approval → Approved. The author sends it
  for review, the named reviewer completes the review, and the named approver (Document Approver role:
  Management or an authorized designee, QM-005 §4.2) approves it. Either can return it with a reason,
  and the author can recall it. The content is locked outside Draft.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.model.workflow import get_workflow_name
from frappe.utils import cint, cstr, getdate, now_datetime, strip_html, today

from hse.document_control.sop_format import LINE_SECTIONS, REVIEW_NOTE, number_lines
from hse.hse.assignments import assign

DRAFT, IN_REVIEW, PENDING_APPROVAL = "Draft", "In Review", "Pending Approval"
APPROVED, ISSUED, SUPERSEDED, WITHDRAWN = "Approved", "Issued", "Superseded", "Withdrawn"
OPEN_STATES = (DRAFT, IN_REVIEW, PENDING_APPROVAL, APPROVED)
APPROVER_ROLE = "Document Approver"
CONTROLLER_ROLE = "Quality Manager"  # acts as the document controller (QM-005 §2.3)
CONTROLLER_ROLES = {CONTROLLER_ROLE, "System Manager"}

# The register's process area → the department printed at the top of each page
DEPARTMENTS = {"Quality": "Quality Management"}

# Kept by the workflow, so allowed to change while the content is locked
WORKFLOW_FIELDS = {
	"workflow_state",
	"return_reason",
	"sent_on",
	"reviewed_on",
	"approved_on",
	"effective_date",
	"author_name",
	"reviewer_name",
	"approver_name",
}


class SOP(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from hse.document_control.doctype.sop_appendix.sop_appendix import SOPAppendix
		from hse.document_control.doctype.sop_line.sop_line import SOPLine
		from hse.document_control.doctype.sop_revision_history.sop_revision_history import SOPRevisionHistory

		amended_from: DF.Link | None
		appendices: DF.Table[SOPAppendix]
		approved_on: DF.Datetime | None
		approver: DF.Link | None
		approver_name: DF.Data | None
		author: DF.Link
		author_name: DF.Data | None
		change_summary: DF.SmallText
		definitions: DF.Table[SOPLine]
		department: DF.Data | None
		document_number: DF.Link
		document_title: DF.Data | None
		effective_date: DF.Date | None
		instructions: DF.Table[SOPLine]
		numbering: DF.Literal["1.", "4.1.1"]
		purpose: DF.SmallText | None
		records: DF.Table[SOPLine]
		related_documents: DF.Table[SOPLine]
		return_reason: DF.SmallText | None
		reviewed_on: DF.Datetime | None
		reviewer: DF.Link | None
		reviewer_name: DF.Data | None
		revision: DF.Data
		revision_history: DF.Table[SOPRevisionHistory]
		scope: DF.TextEditor | None
		sent_on: DF.Datetime | None
		sop_roles: DF.Table[SOPLine]
		workflow_state: DF.Link | None
	# end: auto-generated types

	def autoname(self):
		self.name = f"{self.document_number}-R{cstr(self.revision).strip()}"

	@property
	def is_loaded(self) -> bool:
		"""Loaded from its approved Word file, not written in IMS."""
		return bool(self.content)

	def before_insert(self):
		if self.flags.from_word:
			self.workflow_state = APPROVED
			return
		if not get_workflow_name("SOP"):
			frappe.throw(
				_("SOPs are written in Word. Load the approved Word file from the SOP list."),
				title=_("Load from Word"),
			)
		self.workflow_state = DRAFT
		self.return_reason = self.sent_on = self.reviewed_on = self.approved_on = None
		self.author = self.author or frappe.session.user

	def validate(self):
		self.revision = cstr(self.revision).strip()
		self.department = self.department or department_for(self.document_number)
		if self.flags.from_word:
			return  # its text and approval are as in the Word file, and Frappe locks a submitted record
		self.content = None  # only a Word file sets it
		self.set_names()
		self.validate_editor()
		self.validate_document()
		self.validate_people()
		for field, number, title in LINE_SECTIONS:
			number_lines(self.get(field), number, title)
		self.validate_step()

	def on_update(self):
		before = self.get_doc_before_save()
		if not before or before.workflow_state != self.workflow_state:
			self.after_step(before.workflow_state if before else None)

	# --- rules ---------------------------------------------------------------

	def set_names(self):
		"""These fields are only fetched when empty, so a loaded SOP keeps the names in its Word file."""
		self.document_title = frappe.db.get_value("Controlled Document", self.document_number, "title")
		for field in ("author", "reviewer", "approver"):
			user = self.get(field)
			self.set(f"{field}_name", user and frappe.db.get_value("User", user, "full_name"))

	def validate_editor(self):
		"""Content changes only in Draft, and only by the author or the document controller."""
		before = self.get_doc_before_save()
		if not before:
			return
		changed = self.content_changes(before)
		if not changed:
			return
		if before.workflow_state != DRAFT or self.workflow_state != DRAFT:
			frappe.throw(
				_(
					"{0} is {1}, so its content is locked. Return or recall it to Draft to change: {2}."
				).format(frappe.bold(self.name), _(before.workflow_state), ", ".join(changed)),
				title=_("Content Locked"),
			)
		user = frappe.session.user
		if user not in (before.author, self.owner, "Administrator") and not is_controller():
			frappe.throw(
				_("Only the author or the document controller can edit this draft."), frappe.PermissionError
			)

	def content_changes(self, before) -> list[str]:
		changed = []
		for df in self.meta.fields:
			if df.fieldname in WORKFLOW_FIELDS:
				continue
			if df.fieldtype in frappe.model.table_fields:  # before no_value_fields, which includes them
				same = table_values(self, df) == table_values(before, df)
			elif df.fieldtype in frappe.model.no_value_fields:
				continue
			else:
				same = cstr(self.get(df.fieldname)) == cstr(before.get(df.fieldname))
			if not same:
				changed.append(_(df.label))
		return changed

	def validate_document(self):
		"""One open SOP per document, and a revision not already used."""
		if not self.is_new():
			return
		register = frappe.db.get_value(
			"Controlled Document", self.document_number, ["status", "current_revision"], as_dict=True
		)
		if not register:
			return  # the Link field reports it
		if register.status == "Obsolete":
			frappe.throw(
				_("{0} is obsolete. Reinstate it on the register before revising it.").format(
					frappe.bold(self.document_number)
				)
			)
		others = frappe.get_all(
			"SOP",
			filters={"document_number": self.document_number, "docstatus": ["<", 2]},
			fields=["name", "revision", "workflow_state"],
		)
		for other in others:
			if other.workflow_state in OPEN_STATES:
				frappe.throw(
					_("{0} is already {1}. Finish or delete it before starting another revision.").format(
						frappe.bold(other.name), _(other.workflow_state)
					),
					title=_("Revision in Progress"),
				)
		released = frappe.db.exists(
			"Document Revision",
			{"document_number": self.document_number, "revision": self.revision, "docstatus": 1},
		)
		if released or self.revision in {o.revision for o in others} | {register.current_revision}:
			frappe.throw(
				_("{0} Rev {1} is already recorded. Enter the new revision.").format(
					self.document_number, self.revision
				),
				title=_("Duplicate Revision"),
			)

	def validate_people(self):
		if self.reviewer and self.reviewer in (self.author, self.owner):
			frappe.throw(_("The reviewer must be someone other than the author."))
		if self.approver and self.approver in (self.author, self.owner):
			frappe.throw(_("The approver must be someone other than the author."))
		if self.reviewer and self.reviewer == self.approver:
			frappe.throw(_("The reviewer and the approver must be two different people."))
		if self.workflow_state == DRAFT and self.approver and self.has_value_changed("approver"):
			if APPROVER_ROLE not in frappe.get_roles(self.approver):
				frappe.throw(
					_(
						"{0} does not have the {1} role (QM-005 §4.2: Management or an authorized designee)."
					).format(frappe.bold(self.approver), frappe.bold(_(APPROVER_ROLE))),
					title=_("Not an Approver"),
				)

	def validate_ready(self):
		"""What an SOP needs before anyone is asked to review it (QM-005 §4.1)."""
		missing = [
			_(self.meta.get_label(f))
			for f in ("purpose", "sop_roles", "instructions", "related_documents", "reviewer", "approver")
			if not self.get(f)
		]
		if not strip_html(self.scope or "").strip():
			missing.insert(0, _("Scope"))
		if missing:
			frappe.throw(
				_("Complete these before sending the SOP for review: {0}.").format(", ".join(missing)),
				title=_("Not Ready for Review"),
			)

	def validate_no_review_notes(self):
		notes = [
			f"{_(title.title())} {_('row')} {row.idx}"
			for field, _number, title in LINE_SECTIONS
			for row in self.get(field)
			if row.line_type == REVIEW_NOTE
		]
		if notes:
			frappe.throw(
				_("Resolve and remove the review notes before approval: {0}.").format(", ".join(notes)),
				title=_("Open Review Notes"),
			)

	def validate_step(self):
		"""Each workflow step is taken by the person named for it, whatever the desk workflow allows."""
		before = self.get_doc_before_save()
		if not before or before.workflow_state == self.workflow_state:
			return
		source, target, user = before.workflow_state, self.workflow_state, frappe.session.user
		writer = user in (self.author, self.owner)
		named = {IN_REVIEW: self.reviewer, PENDING_APPROVAL: self.approver}.get(source)

		if (source, target) == (DRAFT, IN_REVIEW) and writer:
			self.validate_ready()
			self.sent_on, self.return_reason, self.reviewed_on = now_datetime(), None, None
		elif (source, target) == (IN_REVIEW, PENDING_APPROVAL) and user == named:
			self.validate_no_review_notes()
			self.reviewed_on = now_datetime()
		elif target == DRAFT and user == named:
			if not self.return_reason:
				frappe.throw(_("Enter why the SOP is being returned."), title=_("Reason Required"))
			self.sent_on = self.reviewed_on = None
		elif target == DRAFT and named and writer:
			self.sent_on = self.reviewed_on = self.return_reason = None
		elif (source, target) == (PENDING_APPROVAL, APPROVED) and user == named and self.docstatus == 1:
			pass  # before_submit
		else:
			frappe.throw(
				_("You can't move this SOP from {0} to {1}.").format(_(source), _(target)),
				frappe.PermissionError,
			)

	# --- approval ------------------------------------------------------------

	def before_submit(self):
		if self.flags.from_word:
			return
		before = self.get_doc_before_save()
		if not before or before.workflow_state != PENDING_APPROVAL or self.workflow_state != APPROVED:
			frappe.throw(_("An SOP is approved through its workflow, after its review."))
		if frappe.session.user != self.approver or APPROVER_ROLE not in frappe.get_roles():
			frappe.throw(
				_("Only {0} can approve this SOP.").format(frappe.bold(self.approver_name or self.approver)),
				frappe.PermissionError,
			)
		self.validate_no_review_notes()
		self.approved_on = now_datetime()
		if not self.effective_date or getdate(self.effective_date) < getdate(today()):
			self.effective_date = today()

	def on_submit(self):
		if not self.flags.from_word:  # sop_import makes it when the revision is not on the register yet
			self.make_document_revision()

	def make_document_revision(self) -> Document:
		"""The draft Document Revision that issues this SOP, or the one already started for it."""
		from hse.document_control.doctype.document_revision.document_revision import get_courses
		from hse.document_control.register import role_users

		key = {"document_number": self.document_number, "revision": self.revision}
		started = frappe.db.get_value("Document Revision", {**key, "docstatus": 0})
		revision = (
			frappe.get_doc("Document Revision", started) if started else frappe.new_doc("Document Revision")
		)
		revision.update(
			{
				**key,
				"effective_date": self.effective_date,
				"change_summary": self.change_summary,
				"file_location": self.official_copy or f"IMS: SOP {self.name}",
				"sop": self.name,
				"reviewed_by": self.reviewer or revision.reviewed_by,
				"approved_by": self.approver,
				"approval_date": getdate(self.approved_on),
			}
		)
		if not started:
			revision.set("courses", get_courses(self.document_number))
		revision.flags.ignore_permissions = True
		revision.save()
		assign(
			[frappe.session.user] if self.is_loaded else role_users(CONTROLLER_ROLE),
			"Document Revision",
			revision.name,
			_("{0} Rev {1} is approved. Set the retraining for each course and submit to issue it.").format(
				self.document_number, self.revision
			),
		)
		return revision

	def before_cancel(self):
		state = frappe.db.get_value("SOP", self.name, "workflow_state")
		if state != APPROVED or not is_controller():
			frappe.throw(
				_("Only an approved SOP that is not yet issued can be withdrawn, by the document controller.")
			)
		self.workflow_state = WITHDRAWN
		for name in frappe.get_all("Document Revision", {"sop": self.name, "docstatus": 0}, pluck="name"):
			close_todos("Document Revision", name)
			frappe.delete_doc(
				"Document Revision", name, ignore_permissions=True, flags={"sop_withdrawn": True}
			)

	def on_cancel(self):
		close_todos(self.doctype, self.name)

	def on_trash(self):
		if self.workflow_state in (IN_REVIEW, PENDING_APPROVAL):
			frappe.throw(_("Return or recall the SOP to Draft before deleting it."))
		close_todos(self.doctype, self.name)

	# --- after each step -----------------------------------------------------

	def after_step(self, source: str | None):
		"""Tell the next person, and keep the register's status in step."""
		close_todos(self.doctype, self.name)
		label = f"{self.name} {self.document_title or ''}".strip()
		if self.workflow_state == IN_REVIEW:
			# the reviewer may hold none of the roles that write SOPs
			share(self.name, self.reviewer, write=1)
			self.give_todo(self.reviewer, _("Review {0}.").format(label))
			set_register_status(self.document_number, "In Review")
		elif self.workflow_state == PENDING_APPROVAL:
			self.give_todo(self.approver, _("Approve {0}.").format(label))
		elif self.workflow_state == DRAFT:
			set_register_status(self.document_number, "Draft")
			if source and self.return_reason:
				self.add_comment(
					"Comment", _("Returned: {0}").format(frappe.utils.escape_html(self.return_reason))
				)
				self.give_todo(
					self.author,
					_("{0} was returned: {1}").format(label, frappe.utils.escape_html(self.return_reason)),
				)

	def give_todo(self, user: str, description: str):
		assign([user], self.doctype, self.name, description)


def table_values(doc, df) -> list[tuple]:
	fields = [
		f.fieldname
		for f in frappe.get_meta(df.options).fields
		if f.fieldtype not in frappe.model.no_value_fields and f.fieldname != "number"
	]
	return [tuple(cstr(row.get(f)) for f in fields) for row in doc.get(df.fieldname)]


def is_controller() -> bool:
	return frappe.session.user == "Administrator" or bool(CONTROLLER_ROLES & set(frappe.get_roles()))


def department_for(document_number: str) -> str:
	area = frappe.db.get_value("Controlled Document", document_number, "process_area") or ""
	return DEPARTMENTS.get(area, area)


def share(name: str, user: str, **rights) -> None:
	frappe.share.add_docshare("SOP", name, user, flags={"ignore_share_permission": True}, **rights)


def close_todos(doctype: str, name: str) -> None:
	for todo in frappe.get_all(
		"ToDo", {"reference_type": doctype, "reference_name": name, "status": "Open"}, pluck="name"
	):
		frappe.db.set_value("ToDo", todo, "status", "Closed")


def set_register_status(document_number: str, status: str) -> None:
	"""A document that is already issued stays Issued while its next revision is written."""
	current = frappe.db.get_value("Controlled Document", document_number, "status")
	if current in ("Not Started", "Draft", "In Review") and current != status:
		doc = frappe.get_doc("Controlled Document", document_number)
		doc.status = status
		doc.flags.ignore_permissions = True
		doc.save()


# --- called by the register ---------------------------------------------------


def set_issued(sop: str | None, document_number: str) -> None:
	"""The register has made a revision current. The SOP issued before it is superseded, also when
	the new revision was not written in IMS."""
	for name in frappe.get_all(
		"SOP",
		{"document_number": document_number, "workflow_state": ISSUED, "name": ["!=", sop or ""]},
		pluck="name",
	):
		set_state(name, SUPERSEDED)
	if sop:
		set_state(sop, ISSUED)


def undo_issued(sop: str | None, previous_revision: str | None) -> None:
	"""A Document Revision was cancelled: its SOP is Approved again, and the SOP of the revision
	the register went back to is Issued again."""
	if sop:
		set_state(sop, APPROVED)
	previous = previous_revision and frappe.db.get_value("Document Revision", previous_revision, "sop")
	if previous:
		set_state(previous, ISSUED)


def set_state(name: str, state: str) -> None:
	doc = frappe.get_doc("SOP", name)
	if doc.docstatus == 1 and doc.workflow_state != state:
		doc.db_set("workflow_state", state)
		doc.add_comment("Workflow", _(state))


# --- desk ----------------------------------------------------------------------


@frappe.whitelist()
def get_defaults(document_number: str) -> dict:
	"""The next revision and the department, for a new SOP."""
	frappe.has_permission("SOP", "create", throw=True)
	current = frappe.db.get_value("Controlled Document", document_number, "current_revision")
	return {"revision": next_revision(current), "department": department_for(document_number)}


def next_revision(current: str | None) -> str:
	current = cstr(current).strip()
	if not current:
		return "0"
	return str(cint(current) + 1) if current.isdigit() else ""


@frappe.whitelist()
def make_new_revision(source_name: str, target_doc: str | dict | None = None) -> Document:
	"""A draft of the next revision, with this one's content and its row in the Revision Table."""
	source = frappe.get_doc("SOP", source_name)
	source.check_permission("read")
	frappe.has_permission("SOP", "create", throw=True)
	if source.workflow_state != ISSUED:
		frappe.throw(_("Start a new revision from the issued SOP."))
	doc = frappe.copy_doc(source, ignore_no_copy=False)
	doc.docstatus = 0  # copy_doc keeps the source's docstatus while tests run
	doc.workflow_state = DRAFT
	doc.revision = next_revision(source.revision)
	doc.author = frappe.session.user
	doc.author_name = frappe.db.get_value("User", doc.author, "full_name")
	for field in ("reviewer", "approver"):
		if doc.get(field) == doc.author:
			doc.set(field, None)
			doc.set(f"{field}_name", None)
	doc.append(
		"revision_history",
		{
			"revision": source.revision,
			"description": source.change_summary,
			"author": source.author_name or source.author,
			"approver": source.approver_name or source.approver,
			"date": getdate(source.approved_on),
		},
	)
	return doc


@frappe.whitelist(methods=["POST"])
def record_return_reason(name: str, reason: str) -> None:
	"""Saved just before Return to Author, which reloads the SOP and requires it."""
	doc = frappe.get_doc("SOP", name)
	named = {IN_REVIEW: doc.reviewer, PENDING_APPROVAL: doc.approver}.get(doc.workflow_state)
	if not named or frappe.session.user != named:
		frappe.throw(_("Only the current reviewer or approver can return this SOP."), frappe.PermissionError)
	if not cstr(reason).strip():
		frappe.throw(_("Enter why the SOP is being returned."))
	doc.db_set("return_reason", cstr(reason).strip(), update_modified=False)
