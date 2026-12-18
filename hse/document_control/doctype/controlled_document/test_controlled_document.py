# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_years, getdate, today

from hse.document_control import register
from hse.document_control.doctype.controlled_document.controlled_document import (
	DRAFT,
	IN_REVIEW,
	ISSUED,
	OBSOLETE,
	record_review,
)


def make_document(number, **values):
	if frappe.db.exists("Controlled Document", number):
		frappe.delete_doc("Controlled Document", number, force=True)
	for name in frappe.get_all(
		"Document Revision", filters={"document_number": number, "docstatus": 1}, pluck="name"
	):
		frappe.db.set_value("Document Revision", name, "docstatus", 2)
	doc = frappe.get_doc(
		{"doctype": "Controlled Document", "document_number": number, "title": f"Test {number}", **values}
	)
	doc.insert()
	return doc


def make_revision(number, revision, effective=None, submit=True, **values):
	doc = frappe.get_doc(
		{
			"doctype": "Document Revision",
			"document_number": number,
			"revision": revision,
			"effective_date": effective or today(),
			"change_summary": f"Rev {revision}",
			"approved_by": "Administrator",
			**values,
		}
	)
	doc.insert()
	if submit:
		doc.submit()
	return doc


class IntegrationTestControlledDocument(IntegrationTestCase):
	def test_number_area_and_review_date(self):
		doc = make_document(" qm-9901 ", status=IN_REVIEW, last_review_date="2026-01-15")
		self.assertEqual(doc.name, "QM-9901")
		self.assertEqual(doc.process_area, "Quality")
		self.assertEqual(getdate(doc.next_review_date), getdate("2029-01-15"))  # QM-005 §4.8: 3 years

	def test_issued_only_through_a_revision(self):
		doc = make_document("QM-9902")
		doc.status = ISSUED
		self.assertRaises(frappe.ValidationError, doc.save)

	def test_revision_updates_register_and_cancel_restores(self):
		make_document("QM-9903", status=IN_REVIEW, file_location="M:/old")
		revision = make_revision("QM-9903", "1", file_location="M:/QMS/QM-9903 Rev 1.pdf")
		doc = frappe.get_doc("Controlled Document", "QM-9903")
		self.assertEqual((doc.status, doc.current_revision), (ISSUED, "1"))
		self.assertEqual(doc.current_document_revision, revision.name)
		self.assertEqual((doc.approved_by, getdate(doc.approval_date)), ("Administrator", getdate(today())))
		self.assertEqual(doc.file_location, "M:/QMS/QM-9903 Rev 1.pdf")
		self.assertEqual(getdate(doc.next_review_date), getdate(add_years(today(), 3)))

		second = make_revision("QM-9903", "2")
		self.assertEqual(second.previous_revision, "1")
		# the replaced revision can't be cancelled while the later one stands
		self.assertRaises(frappe.ValidationError, revision.cancel)
		second.cancel()
		doc.reload()
		self.assertEqual((doc.current_revision, doc.current_document_revision), ("1", revision.name))
		revision.reload()
		revision.cancel()
		doc.reload()
		self.assertEqual((doc.status, doc.current_revision), (IN_REVIEW, None))
		self.assertEqual(doc.file_location, "M:/old")

	def test_future_revision_is_pending_until_effective(self):
		make_document("QM-9904", status=IN_REVIEW)
		revision = make_revision("QM-9904", "A", effective=add_days(today(), 10))
		doc = frappe.get_doc("Controlled Document", "QM-9904")
		self.assertEqual((doc.status, doc.current_revision), (IN_REVIEW, None))
		self.assertEqual((doc.pending_revision, doc.pending_document_revision), ("A", revision.name))
		# a second revision waits until the pending one takes effect
		self.assertRaises(frappe.ValidationError, make_revision, "QM-9904", "B")

		frappe.db.set_value("Controlled Document", "QM-9904", "pending_effective_date", today())
		register.apply_due_revisions()
		doc.reload()
		self.assertEqual(
			(doc.status, doc.current_revision, doc.pending_document_revision), (ISSUED, "A", None)
		)

	def test_duplicate_and_obsolete_revisions_blocked(self):
		make_document("QM-9905", status=DRAFT)
		make_revision("QM-9905", "0")
		self.assertRaises(frappe.ValidationError, make_revision, "QM-9905", "0", submit=False)

		doc = frappe.get_doc("Controlled Document", "QM-9905")
		doc.status = OBSOLETE
		doc.save()
		self.assertEqual(getdate(doc.obsolete_date), getdate(today()))
		self.assertRaises(frappe.ValidationError, make_revision, "QM-9905", "1", submit=False)

	def test_review_todo_and_record_review(self):
		make_document("QM-9906", status=IN_REVIEW, process_owner="Administrator")
		make_revision("QM-9906", "1", effective=add_years(today(), -3))
		register.assign_due_reviews()
		todo = {"reference_type": "Controlled Document", "reference_name": "QM-9906", "status": "Open"}
		self.assertTrue(frappe.db.exists("ToDo", todo))

		next_review = record_review("QM-9906")
		self.assertEqual(getdate(next_review), getdate(add_years(today(), 3)))
		self.assertFalse(frappe.db.exists("ToDo", todo))

	def test_seed_patch_is_repeatable(self):
		from hse.patches import document_control_register as patch

		patch.execute()
		count = frappe.db.count("Controlled Document")
		self.assertTrue(frappe.db.exists("Controlled Document", "QM-165"))
		self.assertEqual(frappe.db.get_value("Controlled Document", "QM-400", "document_type"), "Manual")
		patch.execute()
		self.assertEqual(frappe.db.count("Controlled Document"), count)
