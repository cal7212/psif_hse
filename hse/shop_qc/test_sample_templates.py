# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import json
from pathlib import Path

import frappe
from frappe.tests import IntegrationTestCase

from hse.shop_qc.install import DEFAULT_STAGES, create_sample_templates


class TestSampleTemplates(IntegrationTestCase):
	def test_every_sample_template_loads(self):
		data = json.loads((Path(__file__).parent / "sample_templates.json").read_text())
		stages = {name for rows in DEFAULT_STAGES.values() for name, *_ in rows}
		self.assertTrue({t["stage"] for t in data} <= stages, "sample template points at an unknown stage")
		create_sample_templates()
		for t in data:
			self.assertTrue(
				frappe.db.exists("QC Inspection Template", t["template_name"]), t["template_name"]
			)

	def test_every_default_stage_has_a_sample(self):
		data = json.loads((Path(__file__).parent / "sample_templates.json").read_text())
		covered = {t["stage"] for t in data}
		missing = [name for rows in DEFAULT_STAGES.values() for name, *_ in rows if name not in covered]
		self.assertEqual(missing, [])

	def test_update_unused_refreshes_items(self):
		create_sample_templates()
		name = "LA - Final Release"
		frappe.db.delete("QC Inspection Template Item", {"parent": name})
		create_sample_templates(update_unused=True)
		self.assertGreater(len(frappe.get_doc("QC Inspection Template", name).items), 0)

	def test_light_assembly_seeded(self):
		self.assertEqual(frappe.db.get_value("Build Shop", "Light Assembly", "inspection_prefix"), "LAI")
		self.assertFalse(frappe.db.exists("Build Shop", "Small Assembly"))

	def test_field_shop_seeded(self):
		"""QM-165 4.18: the Field shop with its pre-test and test stages and sample checklists."""
		self.assertEqual(frappe.db.get_value("Build Shop", "Field", "inspection_prefix"), "FLD")
		self.assertEqual(
			frappe.get_all("QC Stage", filters={"shop": "Field"}, pluck="name", order_by="sequence asc"),
			["Field - Pre-Test", "Field - Test"],
		)
		self.assertEqual(frappe.db.get_value("QC Stage", "Field - Test", "is_final_release"), 1)
		created = create_sample_templates(stages=("Field - Pre-Test", "Field - Test"))
		self.assertTrue(set(created) <= {"Field - Pre-Test", "Field - Test"})
		for name in ("Field - Pre-Test", "Field - Test"):
			self.assertTrue(frappe.db.exists("QC Inspection Template", name))

	def test_template_choice_by_product_type(self):
		from hse.shop_qc.utils import get_default_template

		create_sample_templates()
		for product_type, expected in (
			("Power Unit", "HPU - Final Release"),
			("Manifold", "Manifold - Final Release"),
			("Component", "General - Final Release"),
			("Other", "General - Final Release"),
		):
			self.assertEqual(get_default_template("Final Release", "AHH-0000-0010", product_type), expected)
		self.assertEqual(get_default_template("Coating", "AHH-0000-0010", "Manifold"), "HPU - Coating")
