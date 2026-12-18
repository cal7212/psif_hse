# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""QM-005 Controlled Documents List moves from Smartsheet to the Controlled Document register.

1. The 45 numbered documents on the Smartsheet list (December 2026) are added, unless already
   there: number, title, a document type, and the sheet's status mapped to the register's
   (Final → Issued; Ready for Final Review, Needs Content Review, Needs Template Updated →
   In Review; In Progress, Draft/Never Finalized → Draft; Not Started). The sheet's own status
   is kept in Notes. Rows with no number yet (MAN-xxx, SAF-xxx, QM-175 - Wayne, QM-MAP) are left
   on the sheet. Links, reviewers, approvers and revision notes are not carried over; copy them
   from the sheet where they are needed.
2. Any other document number already used by a Document Revision, or by a Training Requirement
   that names a document other than itself, is added as a Draft with its number as the title,
   so every Document Revision links to the register.
Issued documents from the sheet have no revision until their next Document Revision.
"""

import json
from pathlib import Path

import frappe
from frappe.utils import today

from hse.document_control.doctype.controlled_document.controlled_document import DRAFT, clean_number

SEED = Path(__file__).resolve().parent.parent / "document_control" / "controlled_documents_seed.json"


def execute():
	added = seed_from_list()
	added_from_use = seed_from_use()
	print(
		f"QM-005: added {added} controlled document(s) from the Smartsheet list and "
		f"{added_from_use} more from document numbers already in use."
	)


def seed_from_list() -> int:
	added = 0
	for row in json.loads(SEED.read_text()):
		number = clean_number(row["document_number"])
		if frappe.db.exists("Controlled Document", number):
			continue
		owner = find_user(row.get("process_owner_name"))
		notes = [f"Imported {today()} from the Controlled Document List (Smartsheet)."]
		if row.get("smartsheet_status"):
			notes.append(f"Smartsheet status: {row['smartsheet_status']}.")
		if row.get("process_owner_name") and not owner:
			notes.append(f"Author/Owner on the sheet: {row['process_owner_name']}.")
		insert(
			{
				"document_number": number,
				"title": row["title"],
				"document_type": row.get("document_type") or "Procedure",
				"status": row.get("status") or DRAFT,
				"process_owner": owner,
				"current_revision": row.get("current_revision"),
				"effective_date": row.get("effective_date"),
				"next_review_date": row.get("next_review_date"),
				"notes": "\n".join(notes),
			}
		)
		added += 1
	return added


def seed_from_use() -> int:
	numbers = set(frappe.get_all("Document Revision", pluck="document_number", distinct=True))
	for name, number in frappe.get_all(
		"Training Requirement", fields=["name", "document_number"], as_list=True
	):
		if number and clean_number(number) != clean_number(name):
			numbers.add(number)
	added = 0
	for number in sorted({clean_number(n) for n in numbers if n}):
		if frappe.db.exists("Controlled Document", number):
			continue
		insert(
			{
				"document_number": number,
				"title": number,
				"status": DRAFT,
				"notes": "Added from the document numbers used on Document Revisions and Training Requirements. "
				"Enter its title and type.",
			}
		)
		added += 1
	return added


def insert(values: dict) -> None:
	doc = frappe.get_doc({"doctype": "Controlled Document", **values})
	doc.flags.from_import = True  # Issued from the sheet, before any Document Revision
	doc.flags.ignore_permissions = True
	doc.flags.ignore_links = True
	doc.insert()


def find_user(full_name: str | None) -> str | None:
	if not full_name:
		return None
	users = frappe.get_all("User", filters={"full_name": full_name, "enabled": 1}, pluck="name", limit=2)
	return users[0] if len(users) == 1 else None
