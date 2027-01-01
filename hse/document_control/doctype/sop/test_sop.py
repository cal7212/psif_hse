# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import frappe
from frappe.model.workflow import apply_workflow, get_transitions
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, today

from hse.document_control import register
from hse.document_control.doctype.controlled_document.test_controlled_document import make_document
from hse.document_control.doctype.sop.sop import make_new_revision, record_return_reason
from hse.document_control.install import WORKFLOW, make_role, make_workflow
from hse.document_control.sop_format import get_sop_print_data, letter

AUTHOR, REVIEWER, APPROVER = "sop.author@example.com", "sop.reviewer@example.com", "sop.approver@example.com"
CONTROLLER, READER = "sop.controller@example.com", "sop.reader@example.com"

REFUSED = (frappe.ValidationError, frappe.PermissionError)


def make_user(email, *roles):
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": email.split("@")[0].split(".")[1].title(),
				"last_name": "Test",
				"send_welcome_email": 0,
				"user_type": "System User",
			}
		).insert(ignore_permissions=True)
	frappe.get_doc("User", email).add_roles(*roles)


def make_reader():
	"""An employee. ERPNext only keeps the Employee role on users linked to an Employee."""
	make_user(READER)
	if "Employee" not in frappe.get_roles(READER):
		role = {"doctype": "Has Role", "parent": READER, "parenttype": "User", "parentfield": "roles"}
		frappe.get_doc({**role, "role": "Employee"}).db_insert()
		frappe.clear_cache(user=READER)


def set_workflow(active):
	"""The workflow is off by default: SOPs are loaded from Word. These tests write them in IMS."""
	make_workflow()
	workflow = frappe.get_doc("Workflow", WORKFLOW)
	workflow.is_active = active
	workflow.save(ignore_permissions=True)


def line(line_type, heading=None, text=None):
	return {"line_type": line_type, "heading": heading, "text": text}


class IntegrationTestSOP(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_role()
		set_workflow(1)
		make_user(AUTHOR, "Production Manager")
		make_user(REVIEWER, "Maintenance User")  # no role that writes SOPs: gets access when named reviewer
		make_user(APPROVER, "Document Approver")
		make_user(CONTROLLER, "Quality Manager")
		make_reader()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		set_workflow(0)
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")

	def tearDown(self):
		frappe.set_user("Administrator")

	def make_sop(self, number, new_document=True, **values):
		frappe.set_user("Administrator")
		if new_document:
			make_document(number, status="Not Started")
		frappe.set_user(AUTHOR)
		return frappe.get_doc(
			{
				"doctype": "SOP",
				"document_number": number,
				"revision": "0",
				"change_summary": "Initial Creation",
				"purpose": "To test.",
				"author": AUTHOR,
				"reviewer": REVIEWER,
				"approver": APPROVER,
				"scope": "<p>All departments.</p>",
				"sop_roles": [line("Item", "Quality Manager"), line("Step", text="Owns it.")],
				"definitions": [line("Item", "Record", "Evidence.")],
				"instructions": [
					line("Item", "First"),
					line("Step", text="Do this."),
					line("Step", text="Then this:"),
					line("Sub-step", text="One"),
					line("Sub-step", text="Two"),
					line("Item", "Second"),
					line("Step", text="Finish."),
				],
				"related_documents": [line("Item", "QM-005", "Document Control")],
				**values,
			}
		).insert()

	def act(self, sop, user, action):
		frappe.set_user(user)
		apply_workflow(frappe.get_doc("SOP", sop.name), action)
		return sop.reload()

	def approve(self, sop):
		self.act(sop, AUTHOR, "Send for Review")
		self.act(sop, REVIEWER, "Review Complete")
		return self.act(sop, APPROVER, "Approve")

	def issue(self, sop):
		frappe.set_user(CONTROLLER)
		revision = frappe.get_doc("Document Revision", {"sop": sop.name, "docstatus": 0})
		revision.submit()
		sop.reload()
		return revision

	def todos(self, user, name):
		return frappe.db.count("ToDo", {"allocated_to": user, "reference_name": name, "status": "Open"})

	def test_numbering(self):
		sop = self.make_sop("QM-9801")
		self.assertEqual(sop.name, "QM-9801-R0")
		self.assertEqual(sop.department, "Quality Management")
		self.assertEqual(
			[r.number for r in sop.instructions],
			["4.1", "4.1.1", "4.1.2", "4.1.2.A", "4.1.2.B", "4.2", "4.2.1"],
		)
		labels = lambda: [  # noqa: E731
			row["label"] for group in get_sop_print_data(sop)["sections"][3]["groups"] for row in group
		]
		self.assertEqual(labels(), ["4.1", "1.", "2.", "A.", "B.", "4.2", "1."])
		sop.numbering = "4.1.1"
		self.assertEqual(labels(), ["4.1", "4.1.1", "4.1.2", "A.", "B.", "4.2", "4.2.1"])
		self.assertEqual([letter(1), letter(26), letter(27)], ["A", "Z", "AA"])
		sop.instructions[0].line_type = "Step"
		self.assertRaises(frappe.ValidationError, sop.save)

	def test_review_approve_issue(self):
		sop = self.make_sop("QM-9802", content="<p>Not from Word</p>")
		self.assertFalse(sop.content)  # would skip the review
		self.assertEqual(frappe.db.get_value("Controlled Document", "QM-9802", "status"), "Draft")
		self.act(sop, AUTHOR, "Send for Review")
		self.assertEqual(frappe.db.get_value("Controlled Document", "QM-9802", "status"), "In Review")
		self.assertEqual(self.todos(REVIEWER, sop.name), 1)
		self.act(sop, REVIEWER, "Review Complete")
		self.assertEqual((self.todos(REVIEWER, sop.name), self.todos(APPROVER, sop.name)), (0, 1))
		data = get_sop_print_data(sop)
		self.assertEqual((data["footer_rev"], data["revisions"][0]["approver"]), ("Rev: 0 DRAFT", ""))

		self.act(sop, APPROVER, "Approve")
		self.assertEqual((sop.docstatus, sop.workflow_state), (1, "Approved"))
		self.assertEqual(getdate(sop.effective_date), getdate(today()))
		data = get_sop_print_data(sop)
		self.assertEqual(data["footer_rev"], f"Rev: 0 {getdate(today()):%m/%Y}")
		self.assertEqual(data["revisions"][0]["approver"], "Approver Test")

		revision = frappe.get_doc("Document Revision", {"sop": sop.name})
		self.assertEqual((revision.docstatus, revision.approved_by), (0, APPROVER))
		self.assertEqual(self.todos(CONTROLLER, revision.name), 1)
		revision = self.issue(sop)
		self.assertEqual(self.todos(CONTROLLER, revision.name), 0)
		self.assertEqual(sop.workflow_state, "Issued")
		self.assertEqual(get_sop_print_data(sop)["notice"], "")
		doc = frappe.get_doc("Controlled Document", "QM-9802")
		self.assertEqual((doc.status, doc.current_revision, doc.approved_by), ("Issued", "0", APPROVER))

	def test_next_revision_supersedes_and_cancel_restores(self):
		first = self.approve(self.make_sop("QM-9803"))
		self.issue(first)
		frappe.set_user(AUTHOR)
		second = make_new_revision(first.name)
		self.assertEqual((second.revision, second.workflow_state, second.author), ("1", "Draft", AUTHOR))
		self.assertEqual(second.revision_history[0].approver, "Approver Test")
		self.assertFalse(second.approved_on or second.effective_date or second.change_summary)
		second.change_summary = "Second"
		second.insert()
		self.assertEqual(frappe.db.get_value("Controlled Document", "QM-9803", "status"), "Issued")
		self.assertEqual([r["revision"] for r in get_sop_print_data(second)["revisions"]], ["1", "0"])
		self.approve(second)
		self.assertEqual(first.reload().workflow_state, "Issued")  # in force until the new one is issued
		revision = self.issue(second)
		self.assertEqual((first.reload().workflow_state, second.workflow_state), ("Superseded", "Issued"))
		frappe.set_user(CONTROLLER)
		revision.reload().cancel()
		self.assertEqual(
			(first.reload().workflow_state, second.reload().workflow_state), ("Issued", "Approved")
		)
		self.act(second, CONTROLLER, "Withdraw")
		self.assertEqual((second.docstatus, second.workflow_state), (2, "Withdrawn"))

	def test_future_effective_date(self):
		sop = self.approve(self.make_sop("QM-9804", effective_date=add_days(today(), 5)))
		self.issue(sop)
		self.assertEqual(sop.workflow_state, "Approved")
		frappe.set_user("Administrator")
		frappe.db.set_value("Controlled Document", "QM-9804", "pending_effective_date", today())
		register.apply_due_revisions()
		self.assertEqual(sop.reload().workflow_state, "Issued")

	def test_return_needs_a_reason(self):
		sop = self.make_sop("QM-9805")
		self.act(sop, AUTHOR, "Send for Review")
		self.assertRaises(frappe.ValidationError, self.act, sop, REVIEWER, "Return to Author")
		frappe.set_user(READER)
		self.assertRaises(frappe.PermissionError, record_return_reason, sop.name, "No")
		frappe.set_user(REVIEWER)
		record_return_reason(sop.name, "Add the forklift step")
		self.act(sop, REVIEWER, "Return to Author")
		self.assertEqual((sop.workflow_state, sop.return_reason), ("Draft", "Add the forklift step"))
		self.assertEqual(self.todos(AUTHOR, sop.name), 1)
		self.act(sop, AUTHOR, "Send for Review")
		self.assertFalse(sop.return_reason)
		self.act(sop, REVIEWER, "Review Complete")
		self.act(sop, AUTHOR, "Recall")
		self.assertEqual((sop.workflow_state, sop.reviewed_on), ("Draft", None))

	def test_only_the_named_person_acts(self):
		sop = self.make_sop("QM-9806")
		actions = lambda user: (  # noqa: E731
			frappe.set_user(user),
			{t.action for t in get_transitions(frappe.get_doc("SOP", sop.name))},
		)[1]
		self.act(sop, AUTHOR, "Send for Review")
		self.assertEqual(actions(REVIEWER), {"Review Complete", "Return to Author"})
		self.assertEqual(actions(AUTHOR), {"Recall"})
		self.assertEqual(actions(APPROVER), set())
		self.assertRaises(frappe.ValidationError, self.act, sop, CONTROLLER, "Review Complete")
		self.act(sop, REVIEWER, "Review Complete")
		for user in (AUTHOR, REVIEWER, CONTROLLER):
			self.assertRaises(frappe.ValidationError, self.act, sop, user, "Approve")
		# around the workflow
		frappe.set_user(CONTROLLER)
		self.assertRaises(frappe.ValidationError, frappe.get_doc("SOP", sop.name).submit)
		doc = frappe.get_doc("SOP", sop.name)
		doc.workflow_state = "Approved"
		self.assertRaises(REFUSED, doc.save)

	def test_controller_rules_hold_without_the_workflow(self):
		"""An edited or disabled desk workflow can't let anyone skip the review or approval."""
		sop = self.make_sop("QM-9807")
		frappe.set_user("Administrator")
		frappe.db.set_value("Workflow", "SOP Approval", "is_active", 0)
		frappe.clear_cache(doctype="SOP")
		frappe.cache.hdel("workflow", "SOP")
		try:
			frappe.set_user(CONTROLLER)
			for state in ("Pending Approval", "Approved", "Issued"):
				doc = frappe.get_doc("SOP", sop.name)
				doc.workflow_state = state
				self.assertRaises(frappe.PermissionError, doc.save)
			doc = frappe.get_doc("SOP", sop.name)
			doc.workflow_state = "Approved"
			self.assertRaises(REFUSED, doc.submit)
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_value("Workflow", "SOP Approval", "is_active", 1)
			frappe.clear_cache(doctype="SOP")
			frappe.cache.hdel("workflow", "SOP")

	def test_three_different_people(self):
		self.assertRaises(frappe.ValidationError, self.make_sop, "QM-9808", reviewer=AUTHOR)
		self.assertRaises(frappe.ValidationError, self.make_sop, "QM-9808", approver=AUTHOR)
		self.assertRaises(frappe.ValidationError, self.make_sop, "QM-9808", reviewer=APPROVER)
		# the approver needs the role
		self.assertRaises(frappe.ValidationError, self.make_sop, "QM-9808", approver=READER)

	def test_content_locked_after_draft(self):
		sop = self.make_sop("QM-9809")
		self.act(sop, AUTHOR, "Send for Review")
		for user in (AUTHOR, REVIEWER, CONTROLLER):
			frappe.set_user(user)
			doc = frappe.get_doc("SOP", sop.name)
			doc.instructions[1].text = "Something else"
			self.assertRaises(frappe.ValidationError, doc.save)
		self.act(sop, AUTHOR, "Recall")
		frappe.set_user(APPROVER)  # can write SOPs, but this draft is not theirs
		doc = frappe.get_doc("SOP", sop.name)
		doc.purpose = "To change."
		self.assertRaises(frappe.PermissionError, doc.save)

	def test_not_ready_and_review_notes(self):
		sop = self.make_sop("QM-9810", purpose=None, scope="<p><br></p>")
		self.assertRaises(frappe.ValidationError, self.act, sop, AUTHOR, "Send for Review")
		frappe.set_user(AUTHOR)
		sop.reload().update({"purpose": "To test.", "scope": "<p>All.</p>"})
		sop.append("instructions", line("Review Note", text="Decide who."))
		sop.save()
		self.act(sop, AUTHOR, "Send for Review")
		self.assertRaises(frappe.ValidationError, self.act, sop, REVIEWER, "Review Complete")

	def test_one_open_revision(self):
		sop = self.make_sop("QM-9811")
		self.assertRaises(frappe.ValidationError, self.make_sop, "QM-9811", new_document=False, revision="1")
		self.issue(self.approve(sop))
		self.assertRaises(frappe.ValidationError, self.make_sop, "QM-9811", new_document=False)

	def test_employees_see_issued_only(self):
		sop = self.make_sop("QM-9812")

		def visible():
			frappe.set_user(READER)
			listed = bool(frappe.get_list("SOP", {"name": sop.name}))
			return listed, frappe.get_doc("SOP", sop.name).has_permission("read")

		self.assertEqual(visible(), (False, False))
		self.issue(self.approve(sop))
		self.assertEqual(visible(), (True, True))
		self.assertFalse(frappe.has_permission("SOP", "write", sop.name, user=READER))

	def test_release_matches_the_approval(self):
		sop = self.approve(self.make_sop("QM-9813"))
		frappe.set_user("Administrator")
		revision = frappe.get_doc("Document Revision", {"sop": sop.name})
		self.assertRaises(frappe.ValidationError, frappe.delete_doc, "Document Revision", revision.name)
		frappe.set_user(CONTROLLER)
		revision.approved_by = CONTROLLER
		revision.revision = "7"
		revision.save()
		self.assertEqual((revision.approved_by, revision.revision), (APPROVER, "0"))
		self.act(sop, CONTROLLER, "Withdraw")
		self.assertFalse(frappe.db.exists("Document Revision", revision.name))

	def test_print_format(self):
		sop = self.make_sop(
			"QM-9814",
			purpose="To <b>escape</b> & print",
			appendices=[{"title": "Flowchart", "content": "<p>See chart</p>"}],
		)
		html = frappe.get_print("SOP", sop.name, "PSIF SOP")
		for text in ("Revision Table", "DRAFT - NOT APPROVED", "APPENDIX A", "&lt;b&gt;escape", "Do this."):
			self.assertIn(text, html)
