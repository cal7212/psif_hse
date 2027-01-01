# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""The Document Approver role and the SOP Approval workflow (QM-005 §4.2).

SOPs are written in Word and approved outside IMS, so the workflow is created turned off. It can be
turned on in the desk (Workflow, SOP Approval, Is Active) to write and approve SOPs in IMS.

The workflow is created once and then left alone, so changes made in the desk are kept. The rules
that matter (who acts at each step, three different people, content locked once sent for review)
are in the SOP controller and hold whatever the desk workflow says.
"""

import frappe

from hse.document_control.doctype.sop.sop import (
	APPROVED,
	APPROVER_ROLE,
	DRAFT,
	IN_REVIEW,
	ISSUED,
	PENDING_APPROVAL,
	SUPERSEDED,
	WITHDRAWN,
)

WORKFLOW = "SOP Approval"
ANYONE = "Desk User"  # the condition on each step names the person
LOCKED = "Administrator"  # read-only form: content changes only in Draft

STATES = (  # state, docstatus, who can edit the form, style
	(DRAFT, 0, ANYONE, ""),
	(IN_REVIEW, 0, LOCKED, "Primary"),
	(PENDING_APPROVAL, 0, LOCKED, "Warning"),
	(APPROVED, 1, LOCKED, "Info"),
	(ISSUED, 1, LOCKED, "Success"),
	(SUPERSEDED, 1, LOCKED, "Inverse"),
	(WITHDRAWN, 2, LOCKED, "Danger"),
)

ME = "frappe.session.user"
WRITER = f"{ME} in (doc.author, doc.owner)"
TRANSITIONS = (  # from, action, to, role, condition
	(DRAFT, "Send for Review", IN_REVIEW, ANYONE, WRITER),
	(IN_REVIEW, "Review Complete", PENDING_APPROVAL, ANYONE, f"doc.reviewer == {ME}"),
	(IN_REVIEW, "Return to Author", DRAFT, ANYONE, f"doc.reviewer == {ME}"),
	(IN_REVIEW, "Recall", DRAFT, ANYONE, WRITER),
	(PENDING_APPROVAL, "Approve", APPROVED, APPROVER_ROLE, f"doc.approver == {ME}"),
	(PENDING_APPROVAL, "Return to Author", DRAFT, APPROVER_ROLE, f"doc.approver == {ME}"),
	(PENDING_APPROVAL, "Recall", DRAFT, ANYONE, WRITER),
	(APPROVED, "Withdraw", WITHDRAWN, "Quality Manager", None),
)


def after_install():
	make_role()
	make_workflow()


def after_migrate():
	after_install()


def make_role():
	if not frappe.db.exists("Role", APPROVER_ROLE):
		frappe.get_doc({"doctype": "Role", "role_name": APPROVER_ROLE, "desk_access": 1}).insert(
			ignore_permissions=True
		)


def make_workflow(active: int = 0):
	if frappe.db.exists("Workflow", WORKFLOW) or not frappe.db.exists("DocType", "SOP"):
		return
	for state, _docstatus, _role, style in STATES:
		if not frappe.db.exists("Workflow State", state):
			frappe.get_doc(
				{"doctype": "Workflow State", "workflow_state_name": state, "style": style}
			).insert(ignore_permissions=True)
	for action in dict.fromkeys(t[1] for t in TRANSITIONS):
		if not frappe.db.exists("Workflow Action Master", action):
			frappe.get_doc({"doctype": "Workflow Action Master", "workflow_action_name": action}).insert(
				ignore_permissions=True
			)
	frappe.get_doc(
		{
			"doctype": "Workflow",
			"workflow_name": WORKFLOW,
			"document_type": "SOP",
			"workflow_state_field": "workflow_state",
			"is_active": active,
			"send_email_alert": 0,  # the SOP gives the next person a ToDo instead
			"states": [
				{"state": state, "doc_status": str(docstatus), "allow_edit": role}
				for state, docstatus, role, _style in STATES
			],
			"transitions": [
				{
					"state": source,
					"action": action,
					"next_state": target,
					"allowed": role,
					"allow_self_approval": 1,  # the controller checks the named people
					"condition": condition,
				}
				for source, action, target, role, condition in TRANSITIONS
			],
		}
	).insert(ignore_permissions=True)
