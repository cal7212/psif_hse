# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt


class BuildShop(Document):
	def validate(self):
		self.inspection_prefix = (self.inspection_prefix or "").strip().upper()
		if not re.fullmatch(r"[A-Z0-9]{2,6}", self.inspection_prefix):
			frappe.throw(_("Inspection Number Prefix must be 2-6 letters or digits, e.g. HBI."))
		other = frappe.db.get_value(
			"Build Shop", {"inspection_prefix": self.inspection_prefix, "name": ("!=", self.name)}, "name"
		)
		if other:
			frappe.throw(_("Prefix {0} is already used by {1}.").format(self.inspection_prefix, other))
		if self.test_pressure_multiplier and flt(self.test_pressure_multiplier) < 1:
			frappe.throw(_("Test Pressure Multiplier should be 1 or more."))
		self.check_stage_skills()

	def check_stage_skills(self):
		"""Ticking Require Inspector Skill: its final release and pressure test stages (and those
		for all shops) must already name the skill (QM-165 4.9.2)."""
		if not self.require_inspector_skill or self.disabled:
			return
		before = self.get_doc_before_save()
		if before and before.require_inspector_skill:
			return
		from hse.shop_qc.doctype.qc_stage.qc_stage import SKILL_FLAGS, needs_inspector_skill

		stages = frappe.get_all(
			"QC Stage",
			filters={"disabled": 0, "required_skill": ("is", "not set")},
			or_filters=[["shop", "=", self.name], ["shop", "is", "not set"]],
			fields=["name", *SKILL_FLAGS],
			order_by="sequence asc",
		)
		missing = [s.name for s in stages if needs_inspector_skill(s)]
		if missing:
			frappe.throw(
				_("Choose the Inspector Skill Required on these stages first: {0}").format(
					", ".join(missing)
				),
				title=_("Inspector Skill Required"),
			)
