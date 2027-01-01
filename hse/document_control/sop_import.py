# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Loads an approved SOP from its Word file (step 7 of the document approval process).

SOPs are written in Word and approved outside IMS, and the approved Word or PDF file stays the
official copy. Loading one records that approval: the SOP is stored with the author, approver and
date in its Revision Table, and a draft Document Revision is made for the document controller to
set the retraining and submit. The Word file itself is not kept.

- upload: reads the file and returns a preview. The file waits in the cache for an hour.
- load: reads it again and records it.
"""

import base64
import os
import re

import frappe
from frappe import _
from frappe.utils import cint, cstr, now_datetime

from hse.document_control.doctype.sop.sop import (
	APPROVED,
	ISSUED,
	department_for,
	is_controller,
	set_issued,
)
from hse.document_control.word_reader import NotAWordFile, image_mark, read_sop

RELEASE, TEXT_ONLY = "release", "text"
CACHE_SECONDS = 60 * 60
IMAGE_MIME = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif"}


# --- desk ----------------------------------------------------------------------


@frappe.whitelist(methods=["POST"])
def upload() -> dict:
	"""Called by the file uploader in place of saving the file."""
	check_controller()
	content, filename = frappe.local.uploaded_file, cstr(frappe.local.uploaded_filename)
	if not content:
		frappe.throw(_("Choose the approved Word file from your computer."))
	out = preview(content, filename)
	if not out["problems"]:
		out["token"] = frappe.generate_hash(length=20)
		frappe.cache.set_value(
			cache_key(out["token"]), {"content": content, "filename": filename}, expires_in_sec=CACHE_SECONDS
		)
	return out


@frappe.whitelist(methods=["POST"])
def load(
	token: str,
	approver: str | None = None,
	effective_date: str | None = None,
	official_copy: str | None = None,
) -> dict:
	"""Record the previewed file. Returns the record to open next."""
	check_controller()
	waiting = frappe.cache.get_value(cache_key(token), expires=True)
	if not waiting:
		frappe.throw(_("The preview has expired. Choose the Word file again."))
	result = load_sop(
		waiting["content"],
		waiting["filename"],
		approver=approver,
		effective_date=effective_date,
		official_copy=official_copy,
	)
	frappe.cache.delete_value(cache_key(token))
	return result


def cache_key(token: str) -> str:
	return f"sop_word:{frappe.session.user}:{token}"


def check_controller():
	if not is_controller():
		frappe.throw(
			_("Only the document controller (Quality Manager) can load an approved SOP."),
			frappe.PermissionError,
		)


# --- reading -------------------------------------------------------------------


def read(content: bytes) -> dict:
	try:
		return read_sop(content)
	except NotAWordFile:
		frappe.throw(
			_(
				"This file can't be opened. Save it in Word as a .docx file without a password, and try again."
			),
			title=_("Not a Word Document"),
		)


def preview(content: bytes, filename: str = "") -> dict:
	data = read(content)
	plan = make_plan(data)
	html = data["html"]
	for i, image in enumerate(data["images"]):
		encoded = base64.b64encode(image["data"]).decode()
		html = html.replace(image_mark(i), f"data:{IMAGE_MIME[image['type']]};base64,{encoded}")
	return {
		**{k: data[k] for k in ("number", "title", "purpose", "revisions", "problems", "warnings")},
		"filename": filename,
		"html": html,
		"action": plan.action,
		"sop": plan.sop,
		"approver": plan.approver,
		"effective_date": plan.effective_date,
		"official_copy": plan.official_copy,
		"current_revision": plan.current_revision,
	}


def make_plan(data: dict) -> frappe._dict:
	"""What loading this file would do. Adds to the file's problems and warnings."""
	problems, warnings, number = data["problems"], data["warnings"], data["number"]
	plan = frappe._dict(action=RELEASE, sop=None, approver=None)
	newest = data["revisions"][0] if data["revisions"] else None
	if newest and not (newest["approver"] and newest["date"]):
		problems.append(
			_(
				"Revision {0} has no approver or no date in its Revision Table, so it does not show as approved."
			).format(newest["revision"])
		)
	register = number and frappe.db.get_value(
		"Controlled Document",
		number,
		[
			"title",
			"status",
			"current_revision",
			"effective_date",
			"approved_by",
			"file_location",
			"pending_revision",
			"pending_effective_date",
		],
		as_dict=True,
	)
	if number and not register:
		problems.append(
			_("{0} is not on the Controlled Document register. Add it to the register first.").format(number)
		)
	if not (newest and register):
		return plan
	if register.status == "Obsolete":
		problems.append(_("{0} is obsolete on the register.").format(number))

	revision = newest["revision"]
	current = cstr(register.current_revision).strip()
	recorded = frappe.db.exists(
		"Document Revision", {"document_number": number, "revision": revision, "docstatus": 1}
	)
	plan.update(current_revision=current, revision=revision, recorded=recorded, pending=False)
	if revision == current:
		plan.update(action=TEXT_ONLY, effective_date=register.effective_date or newest["date"])
	elif recorded and revision == register.pending_revision:
		plan.update(action=TEXT_ONLY, pending=True, effective_date=register.pending_effective_date)
	elif recorded:
		problems.append(
			_("Revision {0} was recorded before and is no longer current ({1}).").format(revision, recorded)
		)
	elif revision.isdigit() and current.isdigit() and cint(revision) < cint(current):
		problems.append(
			_("This is revision {0}, and the register already shows revision {1}.").format(revision, current)
		)
	else:
		plan.effective_date = newest["date"]

	for sop in frappe.get_all(
		"SOP",
		filters={"document_number": number},
		fields=["name", "revision", "docstatus", "workflow_state"],
	):
		if sop.revision == revision:
			plan.sop = sop.name
			if sop.docstatus != 1:  # a submitted one was loaded before: its text is replaced
				problems.append(
					_("{0} is {1}. Delete it before loading this revision.").format(
						sop.name, _(sop.workflow_state)
					)
				)
		elif sop.workflow_state == APPROVED and plan.action == RELEASE:
			problems.append(
				_(
					"{0} is approved and not yet issued. Submit its Document Revision, or cancel it, first."
				).format(sop.name)
			)

	if data["title"] and letters(register.title) != letters(data["title"]):
		warnings.append(_("The title on the register is different: {0}.").format(frappe.bold(register.title)))
	plan.approver = register.approved_by if plan.action == TEXT_ONLY else None
	plan.approver = plan.approver or match_user(newest["approver"])
	if len(split_names(newest["approver"])) > 1:
		warnings.append(
			_(
				"More than one approver is named ({0}). The SOP shows them all, but its Document Revision holds one."
			).format(newest["approver"])
		)
	location = cstr(register.file_location)
	plan.official_copy = "" if location.startswith("IMS:") else location
	return plan


def letters(text) -> str:
	return re.sub(r"[\W_]+", "", cstr(text)).lower()


def split_names(text) -> list[str]:
	return [n.strip() for n in re.split(r"\s*(?:,|;|/|&|\band\b)\s*", cstr(text)) if n.strip()]


def match_user(text) -> str | None:
	"""The one user with this name, or None: the document controller then picks the person."""
	for name in split_names(text):
		users = frappe.get_all(
			"User", filters={"full_name": name, "user_type": "System User"}, pluck="name", limit=2
		)
		if len(users) == 1:
			return users[0]
	return None


# --- recording -----------------------------------------------------------------


def load_sop(
	content: bytes,
	filename: str = "",
	approver: str | None = None,
	effective_date=None,
	official_copy: str | None = None,
) -> dict:
	data = read(content)
	plan = make_plan(data)
	if data["problems"]:
		frappe.throw("<br>".join(data["problems"]), title=_("Can't Load This File"))
	approver = approver or plan.approver
	if plan.action == RELEASE and not approver:
		frappe.throw(
			_("Choose the IMS user for the approver, {0}.").format(data["revisions"][0]["approver"]),
			title=_("Approver Needed"),
		)

	if plan.sop:
		sop = frappe.get_doc("SOP", plan.sop)
	else:
		sop = frappe.new_doc("SOP")
		sop.update({"document_number": data["number"], "revision": plan.revision})
	old_files = attached_pictures(sop)
	sop.flags.from_word = True
	sop.flags.ignore_validate_update_after_submit = True
	newest, earlier = data["revisions"][0], data["revisions"][1:]
	sop.update(
		{
			"document_title": data["title"],
			"department": data["department"] or department_for(data["number"]),
			"purpose": data["purpose"],
			"change_summary": newest["description"] or "—",
			"author": None,
			"author_name": newest["author"],
			"approver": approver,
			"approver_name": newest["approver"],
			"approved_on": newest["date"],
			"effective_date": effective_date or plan.effective_date,
			"official_copy": official_copy if official_copy is not None else plan.official_copy,
			"source_file": os.path.basename(filename)[:140],
			"loaded_by": frappe.session.user,
			"loaded_on": now_datetime(),
			"content": data["html"],
			"revision_history": [
				{
					**{k: row[k] for k in ("revision", "author", "approver", "date")},
					"description": row["description"] or "—",
				}
				for row in reversed(earlier)
			],
		}
	)
	if sop.is_new():
		sop.insert()
	sop.content = save_pictures(sop, data)
	if sop.docstatus == 0:
		sop.submit()
	else:
		sop.save()
		sop.add_comment("Info", _("loaded the text again from {0}").format(sop.source_file))
	for name in old_files:
		frappe.delete_doc("File", name, ignore_permissions=True)

	if plan.action == TEXT_ONLY:
		if plan.recorded:
			frappe.db.set_value("Document Revision", plan.recorded, "sop", sop.name)
		if not plan.pending:
			set_issued(sop.name, sop.document_number)
		return {"doctype": "SOP", "name": sop.name, "sop": sop.name, "action": plan.action}
	revision = sop.make_document_revision()
	return {
		"doctype": "Document Revision",
		"name": revision.name,
		"sop": sop.name,
		"action": plan.action,
	}


def attached_pictures(sop) -> list[str]:
	"""The pictures saved by an earlier load, by the names used in its text."""
	urls = re.findall(r'src="(/private/files/[^"]+)"', cstr(sop.content))
	if sop.is_new() or not urls:
		return []
	return frappe.get_all(
		"File",
		filters={"attached_to_doctype": "SOP", "attached_to_name": sop.name, "file_url": ["in", urls]},
		pluck="name",
	)


def save_pictures(sop, data: dict) -> str:
	"""Private files attached to the SOP, so who can read the SOP can see them."""
	html = data["html"]
	for i, image in enumerate(data["images"]):
		file = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": f"{frappe.scrub(sop.name)}-{i + 1}.{image['type']}",
				"attached_to_doctype": "SOP",
				"attached_to_name": sop.name,
				"is_private": 1,
				"content": image["data"],
			}
		).insert(ignore_permissions=True)
		html = html.replace(image_mark(i), file.file_url)
	return html
