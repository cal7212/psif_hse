# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Who sees which SOPs. Employees see the issued revision only (QM-005 §2.6: use only current,
approved documents), plus any SOP they are writing, reviewing or approving. The roles that write
SOPs see every revision and status.

has_permission hooks can only deny: True means role permissions decide.
"""

import frappe

AUTHOR_ROLES = {
	"System Manager",
	"Quality Manager",
	"Document Approver",
	"Safety Manager",
	"HR Manager",
	"Training Coordinator",
	"Production Manager",
	"Manufacturing Manager",  # same rights as Production Manager (see shop_qc/roles.py)
	"Operations Manager",
	"Projects Manager",
	"Design Team",
	"Senior Management",
}
PEOPLE_FIELDS = ("author", "reviewer", "approver", "owner")


def sees_all(user: str) -> bool:
	return user == "Administrator" or bool(AUTHOR_ROLES & set(frappe.get_roles(user)))


def sop_query_conditions(user: str | None = None) -> str:
	user = user or frappe.session.user
	if sees_all(user):
		return ""
	mine = " or ".join(f"`tabSOP`.`{field}` = {frappe.db.escape(user)}" for field in PEOPLE_FIELDS)
	return f"(`tabSOP`.`workflow_state` = 'Issued' or {mine})"


def sop_has_permission(doc, ptype: str | None = None, user: str | None = None) -> bool:
	user = user or frappe.session.user
	return (
		sees_all(user)
		or doc.get("workflow_state") == "Issued"
		or user in {doc.get(field) for field in PEOPLE_FIELDS}
	)
