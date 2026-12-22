# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""QM-165 4.1.4 / A.4: the wording of the generated Unit Test Procedure. Printed as a Work
Instruction (Test Procedure Work Instruction) for the document repository.

The generator (hse.shop_qc.test_procedure) decides which steps a unit needs, in what order, and
the values in them; a template only words them. Each row with a Step Key words that step; a row
with no key is a step added after its Insert After step."""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cstr, today

from hse.shop_qc.test_procedure import (
	APPROVED,
	STEP_KEYS,
	TEXT_FIELDS,
	built_in_template,
	placeholders_in,
	render,
	specimen,
)

OBSOLETE = "Obsolete"
DRAFT = "Draft"


def wording(rows) -> list[tuple]:
	return [
		(cstr(r.get("step_key")), cstr(r.get("insert_after")), *(cstr(r.get(f)).strip() for f in TEXT_FIELDS))
		for r in rows or []
	]


def values_help(values: dict) -> str:
	return "\n".join(f"{k}: {label}" for k, label in values.items())


class QCTestProcedureTemplate(Document):
	def before_insert(self):
		if not self.steps:
			self.set("steps", [])
			for row in built_in_template()["steps"]:
				self.append("steps", row)

	def validate(self):
		self.check_locked()
		self.describe_steps()
		self.check_steps()
		if self.status == APPROVED:
			self.check_complete()
			if self.has_value_changed("status"):
				self.approved_by = frappe.session.user
				self.approved_on = today()

	def on_update(self):
		if self.status == APPROVED and self.has_value_changed("status"):
			self.obsolete_others()

	def check_locked(self):
		before = self.get_doc_before_save()
		if not before or before.status != APPROVED or self.status != APPROVED:
			return
		if wording(before.steps) != wording(self.steps) or before.revision != self.revision:
			frappe.throw(
				_(
					"{0} is Approved, so its steps and revision cannot change. Set the status to Draft, "
					"raise the revision and approve it again."
				).format(self.name)
			)

	def describe_steps(self):
		for row in self.steps:
			key = row.step_key or row.insert_after
			section, when, values = STEP_KEYS.get(key, ("", "", {}))
			row.section = section
			row.applies_when = when if row.step_key else _("After: {0}").format(row.insert_after or "")
			row.placeholders = values_help(values)

	def check_steps(self):
		seen = set()
		for row in self.steps:
			tag = _("Row {0}").format(row.idx)
			if row.step_key:
				if row.step_key not in STEP_KEYS:
					frappe.throw(_("{0}: {1} is not a generated step.").format(tag, row.step_key))
				if row.step_key in seen:
					frappe.throw(_("{0}: {1} is listed twice.").format(tag, row.step_key))
				seen.add(row.step_key)
			elif not row.insert_after:
				frappe.throw(_("{0}: an added step needs Insert After.").format(tag))
			values = STEP_KEYS[row.step_key or row.insert_after][2]
			for field in TEXT_FIELDS:
				text = row.get(field)
				if not text:
					continue
				try:
					unknown = placeholders_in(text) - set(values)
					render(text, specimen(values))
				except Exception as e:
					frappe.throw(
						_("{0}, {1}: the wording cannot be read ({2}).").format(
							tag, _(row.meta.get_label(field)), e
						)
					)
				if unknown:
					frappe.throw(
						_("{0}, {1}: {2} is not a value of this step. Use one listed under Values.").format(
							tag, _(row.meta.get_label(field)), ", ".join(sorted(unknown))
						)
					)

	def check_complete(self):
		missing = [k for k in STEP_KEYS if k not in {r.step_key for r in self.steps}]
		if missing:
			frappe.throw(
				_(
					"Every generated step needs its wording before approval. Missing: {0}. Use Add Missing Steps."
				).format(", ".join(missing))
			)

	def obsolete_others(self):
		others = frappe.get_all(
			self.doctype,
			filters={
				"status": APPROVED,
				"name": ("!=", self.name),
				"product_type": self.product_type,
				"shop": self.shop or ("is", "not set"),
				"model_prefix": self.model_prefix or ("is", "not set"),
			},
			pluck="name",
		)
		for name in others:
			frappe.db.set_value(self.doctype, name, "status", OBSOLETE)
		if others:
			frappe.msgprint(
				_("Set to Obsolete (superseded by {0}): {1}").format(self.name, ", ".join(others)),
				alert=True,
			)

	@frappe.whitelist()
	def add_missing_steps(self):
		"""Add the built-in wording for any generated step the template does not word yet, in test
		order. Existing rows and added steps keep their wording and place."""
		if not frappe.has_permission(self.doctype, "write", self):
			frappe.throw(_("Not permitted"), frappe.PermissionError)
		have = {r.step_key for r in self.steps if r.step_key}
		default = {r["step_key"]: r for r in built_in_template()["steps"]}
		rows, added = [], {}
		for r in self.steps:
			if not r.step_key:
				added.setdefault(r.insert_after, []).append(r.as_dict())
		existing = {r.step_key: r.as_dict() for r in self.steps if r.step_key}
		for key in STEP_KEYS:
			rows.append(existing.get(key) or default[key])
			rows.extend(added.pop(key, []))
		for extra in added.values():
			rows.extend(extra)
		self.set("steps", [])
		for r in rows:
			self.append("steps", {f: r.get(f) for f in ("step_key", "insert_after", *TEXT_FIELDS)})
		self.describe_steps()
		return len(STEP_KEYS) - len(have & set(STEP_KEYS))
