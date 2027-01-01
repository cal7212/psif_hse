# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Section numbering and print data for SOPs, in the PSIF SOP/Policy Template layout.

Every line keeps its full number (4.1, 4.1.2, 4.1.2.A) for cross-references. The printed label
depends on Step Numbering: "1." prints 1., 2. under each item, as the template and the released
SOPs do; "4.1.1" prints the full number.
"""

import frappe
from frappe import _
from frappe.utils import cint, cstr, escape_html, formatdate, getdate

# field, section number, printed heading
SECTIONS = (
	("scope", 1, "SCOPE"),
	("sop_roles", 2, "ROLES AND RESPONSIBILITIES"),
	("definitions", 3, "DEFINITIONS"),
	("instructions", 4, "INSTRUCTIONS"),
	("related_documents", 5, "REFERENCES AND RELATED DOCUMENTS"),
	("records", 6, "RECORDS"),
)
LINE_SECTIONS = tuple(s for s in SECTIONS if s[0] != "scope")

ITEM, STEP, SUBSTEP, BULLET, REVIEW_NOTE = "Item", "Step", "Sub-step", "Bullet", "Review Note"
FULL_NUMBERS = "4.1.1"


def letter(n: int) -> str:
	"""1 → A, 26 → Z, 27 → AA"""
	out = ""
	while n:
		n, r = divmod(n - 1, 26)
		out = chr(65 + r) + out
	return out


def number_lines(rows, section: int, title: str) -> None:
	"""Set the full number on each line of a section. Steps need an Item above them, and
	Sub-steps a Step."""
	item = step = sub = 0
	for row in rows:
		row.number = None
		if row.line_type == ITEM:
			item, step, sub = item + 1, 0, 0
			row.number = f"{section}.{item}"
		elif row.line_type == STEP:
			if not item:
				frappe.throw(
					_("{0}, row {1}: add an Item above the first Step.").format(frappe.bold(title), row.idx)
				)
			step, sub = step + 1, 0
			row.number = f"{section}.{item}.{step}"
		elif row.line_type == SUBSTEP:
			if not step:
				frappe.throw(
					_("{0}, row {1}: add a Step above the first Sub-step.").format(
						frappe.bold(title), row.idx
					)
				)
			sub += 1
			row.number = f"{section}.{item}.{step}.{letter(sub)}"


def printed_label(row, numbering: str) -> str:
	if row.line_type == BULLET:
		return "•"
	number = cstr(row.number)
	if row.line_type == SUBSTEP or (row.line_type == STEP and numbering != FULL_NUMBERS):
		return number.rsplit(".", 1)[-1] + "."
	return number


def month_year(date) -> str:
	return getdate(date).strftime("%m/%Y") if date else ""


def get_sop_print_data(doc) -> dict:
	"""For the PSIF SOP print format."""
	approved = cint(doc.docstatus) == 1
	return {
		"department": doc.department or "",
		"code": doc.document_number,
		"title": doc.document_title or "",
		"purpose": multiline(doc.purpose),
		"footer_rev": f"Rev: {doc.revision} {month_year(doc.effective_date) if approved else _('DRAFT')}",
		"notice": status_notice(doc),
		"revisions": revision_rows(doc),
		"content": doc.content or "",  # loaded from Word, with its own sections and numbers
		"official_copy": doc.official_copy or "",
		"sections": [] if doc.content else [s for s in (section_data(doc, *s) for s in SECTIONS) if s],
		"appendices": [
			{"label": letter(row.idx), "title": row.title, "content": row.content, "image": row.image}
			for row in doc.appendices
		],
	}


def status_notice(doc) -> str:
	"""Shown at the top of every page unless the revision is approved and not replaced."""
	if cint(doc.docstatus) == 2:
		return _("WITHDRAWN - NOT FOR USE")
	if cint(doc.docstatus) == 0:
		return _("DRAFT - NOT APPROVED FOR USE")
	if doc.workflow_state == "Superseded":
		return _("SUPERSEDED - NOT FOR USE")
	if doc.workflow_state == "Approved":
		return _("APPROVED - NOT YET ISSUED")
	return ""


def revision_rows(doc) -> list[dict]:
	"""Newest first, as on the released SOPs. The approver and date stay blank until approval."""
	approved = cint(doc.docstatus) == 1
	rows = [
		{
			"revision": doc.revision,
			"description": multiline(doc.change_summary),
			"author": doc.author_name or doc.author,
			"approver": (doc.approver_name or doc.approver) if approved else "",
			"date": formatdate(doc.approved_on, "MM/dd/yyyy") if approved and doc.approved_on else "",
		}
	]
	for row in reversed(doc.revision_history):
		rows.append(
			{
				"revision": row.revision,
				"description": multiline(row.description),
				"author": row.author or "",
				"approver": row.approver or "",
				"date": formatdate(row.date, "MM/dd/yyyy") if row.date else "",
			}
		)
	return rows


def section_data(doc, field: str, number: int, title: str) -> dict | None:
	section = {"number": number, "title": title, "html": "", "groups": []}
	if field == "scope":
		section["html"] = doc.scope or ""
		return section
	rows = doc.get(field) or []
	if not rows and field == "records":
		return None  # last section: leaving it out does not renumber the others
	section["groups"] = keep_together(
		[
			{
				"type": frappe.scrub(row.line_type).replace("_", "-"),
				"label": printed_label(row, doc.numbering),
				"heading": row.heading or "",
				"text": multiline(row.text),
				"details": row.details or "",
				"long": bool(row.details) or len(cstr(row.text)) > 900,
			}
			for row in rows
		]
	)
	return section


def keep_together(lines: list[dict]) -> list[list[dict]]:
	"""Groups that print on one page: a heading-only Item stays with the line under it, so no
	heading is left at the foot of a page."""
	groups = []
	for line in lines:
		previous = groups[-1][-1] if groups else None
		if previous and previous["type"] == "item" and not previous["text"] and line["type"] != "item":
			groups[-1].append(line)
		else:
			groups.append([line])
	return groups


def multiline(text) -> str:
	return escape_html(cstr(text).strip()).replace("\n", "<br>")
