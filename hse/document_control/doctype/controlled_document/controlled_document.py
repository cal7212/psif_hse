# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""QM-005 Controlled Documents List: one record per controlled document.

The revision fields (current revision, effective date, approval) are kept by Document Revision:
submitting one makes it current on its effective date, cancelling it puts the register back as
it was. See hse/document_control/register.py.
"""

import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, add_years, cint, formatdate, getdate, today

NOT_STARTED, DRAFT, IN_REVIEW, ISSUED, OBSOLETE = "Not Started", "Draft", "In Review", "Issued", "Obsolete"
REVIEW_LEAD_DAYS = 30  # the review ToDo goes out this many days before it is due
REVIEW_TAG = "QM-005 §4.8"  # in the review ToDo's description, so only those are closed

PREFIX_AREAS = {
	"QM": "Quality",
	"QMS": "Quality",
	"MAN": "Manufacturing",
	"WH": "Warehouse",
	"SAL": "Sales",
	"SAF": "Safety",
	"TRN": "Training",
	"HR": "HR",
	"CMP": "Compliance",
	"TEC": "Technical",
	"ORG": "Organization",
}


class ControlledDocument(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		approval_date: DF.Date | None
		approved_by: DF.Link | None
		current_document_revision: DF.Link | None
		current_revision: DF.Data | None
		document_number: DF.Data
		document_type: DF.Literal[
			"Policy",
			"Manual",
			"Procedure",
			"Work Instruction",
			"Standard",
			"Flowchart",
			"Form",
			"Template",
			"Log",
			"Drawing",
			"Specification",
			"Other",
		]
		effective_date: DF.Date | None
		file_location: DF.Data | None
		last_review_date: DF.Date | None
		link: DF.Data | None
		next_review_date: DF.Date | None
		notes: DF.Text | None
		obsolete_date: DF.Date | None
		obsolete_reason: DF.SmallText | None
		origin: DF.Literal["Internal", "External"]
		pending_document_revision: DF.Link | None
		pending_effective_date: DF.Date | None
		pending_revision: DF.Data | None
		process_area: DF.Literal[
			"",
			"Quality",
			"Manufacturing",
			"Warehouse",
			"Sales",
			"Safety",
			"Training",
			"HR",
			"Compliance",
			"Technical",
			"Organization",
			"Other",
		]
		process_owner: DF.Link | None
		process_owner_name: DF.Data | None
		review_interval_years: DF.Int
		status: DF.Literal["Not Started", "Draft", "In Review", "Issued", "Obsolete"]
		superseded_by: DF.Link | None
		title: DF.Data
	# end: auto-generated types

	def before_insert(self):
		# before the name is set from the number
		self.document_number = clean_number(self.document_number)

	def validate(self):
		self.document_number = clean_number(self.document_number)
		self.title = (self.title or "").strip()
		if not self.process_area:
			self.process_area = area_for(self.document_number)
		self.validate_status()
		self.set_next_review_date()

	def validate_status(self):
		if (
			self.status == ISSUED
			and not self.current_revision
			and self.has_value_changed("status")
			and not self.flags.from_register
			and not self.flags.from_import
		):
			frappe.throw(
				_(
					"Submit a Document Revision to issue {0}: it records the revision, effective date and approval."
				).format(frappe.bold(self.document_number)),
				title=_("Not Yet Issued"),
			)
		if self.status == OBSOLETE:
			self.obsolete_date = self.obsolete_date or today()
			if self.superseded_by == self.name:
				frappe.throw(_("A document cannot be superseded by itself."))
		elif self.has_value_changed("status") and self.get_doc_before_save():
			# reinstated: the obsolete details no longer apply
			self.obsolete_date = self.superseded_by = self.obsolete_reason = None

	def set_next_review_date(self):
		interval = cint(self.review_interval_years)
		dates = [getdate(d) for d in (self.effective_date, self.last_review_date) if d]
		if interval > 0 and dates and self.status != OBSOLETE:
			self.next_review_date = add_years(max(dates), interval)

	def on_update(self):
		if (
			self.status != ISSUED
			or not self.next_review_date
			or getdate(self.next_review_date) > getdate(add_days(today(), REVIEW_LEAD_DAYS))
		):
			close_review_todos(self.name)


def close_review_todos(name: str) -> None:
	"""Close the periodic review ToDos (register.assign_due_reviews) once the review is no longer due."""
	for todo in frappe.get_all(
		"ToDo",
		filters={
			"reference_type": "Controlled Document",
			"reference_name": name,
			"status": "Open",
			"description": ["like", f"%{REVIEW_TAG}%"],
		},
		pluck="name",
	):
		frappe.db.set_value("ToDo", todo, "status", "Closed")


@frappe.whitelist()
def record_review(name: str, review_date: str | None = None) -> str:
	"""The process owner (or anyone who can edit the register) records a periodic review with no
	change to the document. Returns the new next review date."""
	doc = frappe.get_doc("Controlled Document", name)
	if frappe.session.user != doc.process_owner and not doc.has_permission("write"):
		frappe.throw(
			_("Only the process owner or the document controller can record a review."),
			frappe.PermissionError,
		)
	if doc.status != ISSUED:
		frappe.throw(_("Only an issued document has periodic reviews."))
	review_date = getdate(review_date or today())
	if review_date > getdate(today()):
		frappe.throw(_("The review date cannot be in the future."))
	doc.last_review_date = review_date
	doc.add_comment("Info", _("Periodic review recorded for {0}: no change.").format(formatdate(review_date)))
	doc.flags.ignore_permissions = True
	doc.save()
	return doc.next_review_date


def clean_number(number: str | None) -> str:
	return re.sub(r"\s+", " ", (number or "").strip()).upper()


def area_for(number: str | None) -> str | None:
	prefix = re.split(r"[-\s]", clean_number(number), maxsplit=1)[0]
	return PREFIX_AREAS.get(prefix)
