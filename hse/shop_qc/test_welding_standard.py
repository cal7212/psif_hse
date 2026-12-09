# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Welding Workmanship Standard (C. Vickers review): checklists, the weld record fields, and the
6-month qualification lapse."""

import json
from pathlib import Path

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase
from frappe.utils import add_months, getdate

from hse.shop_qc import welding
from hse.testing_fixtures import ensure_company, ensure_gender

APP = Path(__file__).parent.parent


def templates():
	data = json.loads((Path(__file__).parent / "sample_templates.json").read_text())
	return {t["template_name"]: {i["check_item"]: i for i in t["items"]} for t in data}


def fields(path):
	return {f["fieldname"]: f for f in json.loads((APP / path).read_text())["fields"]}


class UnitTestWeldingStandard(UnitTestCase):
	def test_checklists(self):
		t = templates()
		fw, coating = t["HPU - Frame & Weld"], t["HPU - Coating"]
		# Section 8 hold: the weld inspection is completed before paint, so DFT is a Coating check.
		self.assertFalse([k for k in fw if k.startswith("Paint dry film")])
		self.assertTrue([k for k in coating if k.startswith("Paint dry film")])
		# PSIF does not build reservoirs: fittings welded below the oil line get PT (4.2, 4.10).
		self.assertIn("dye penetrant", fw["Fittings welded below the oil line"]["criteria"])
		self.assertNotIn("Reservoir weld leak test", fw)
		self.assertEqual(fw["Reservoir interior clean"]["is_critical"], 1)
		self.assertIn("dye penetrant (PT)", fw["Lifting points"]["criteria"])
		self.assertIn("did not make the welds", fw["Welds visually inspected"]["criteria"])
		for name in ("HPU - Hydraulic Plumbing", "Manifold - Hydraulic Plumbing"):
			self.assertEqual(t[name]["Pipe welds and weld-on fittings"]["is_critical"], 1, name)

	def test_weld_record_fields(self):
		row = fields("shop_qc/doctype/qc_unit_welder/qc_unit_welder.json")
		for name in ("material_group", "welding_process", "filler_metal"):
			self.assertIn(name, row)
		self.assertEqual(row["material_group"]["options"].split("\n")[1:], list(welding.MATERIAL_GROUPS))
		self.assertEqual(row["welding_process"]["options"].split("\n")[1:], list(welding.PROCESSES))
		skill = fields("training_matrix/doctype/skill_definition/skill_definition.json")
		self.assertEqual(skill["welding_lapse_months"]["default"], str(welding.DEFAULT_LAPSE_MONTHS))
		self.assertEqual(skill["welding_process"]["options"], row["welding_process"]["options"])

	def test_dissimilar_joint_needs_stainless(self):
		self.assertEqual(welding.qualification_group(welding.CARBON_TO_STAINLESS), welding.STAINLESS)
		self.assertEqual(
			welding.row_groups(welding.STAINLESS), (welding.STAINLESS, welding.CARBON_TO_STAINLESS)
		)
		self.assertEqual(welding.row_groups(welding.CARBON), (welding.CARBON,))


def authorize(employee: str, skill: str, on_date):
	"""A submitted Skill Authorization, inserted directly: submitting one checks the skill's courses,
	which are not part of these tests."""
	doc = frappe.get_doc(
		{
			"doctype": "Skill Authorization",
			"employee": employee,
			"skill": skill,
			"authorization_date": on_date,
			"docstatus": 1,
		}
	)
	doc.set_new_name()
	doc.db_insert()
	return doc


class IntegrationTestWeldingLapse(IntegrationTestCase):
	def test_shop_test_lapses_without_welding(self):
		company = ensure_company()
		emp = frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": "_Test Lapse Welder",
				"gender": ensure_gender(),
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2020-01-01",
				"company": company,
				"status": "Active",
			}
		).insert()
		skill = "_Test Welding SS GTAW"
		if not frappe.db.exists("Skill", skill):
			frappe.get_doc({"doctype": "Skill", "skill_name": skill}).insert()
		if not frappe.db.exists("Skill Definition", skill):
			# Inserted directly: the shop-test courses are not part of this test.
			definition = frappe.get_doc(
				{
					"doctype": "Skill Definition",
					"skill": skill,
					"welding_material_group": welding.STAINLESS,
					"welding_process": "GTAW (TIG)",
					"welding_lapse_months": 6,
				}
			)
			definition.name = skill
			definition.db_insert()
		old = authorize(emp.name, skill, add_months(getdate(), -12))
		# Granted a year ago, no weld record since: lapsed, so no qualification counts.
		self.assertTrue(welding.lapsed(old.name, emp.name, welding.STAINLESS, "GTAW (TIG)", 6))
		self.assertEqual(welding.authorization_for(emp.name, welding.STAINLESS, "GTAW (TIG)"), (True, None))
		self.assertFalse(
			welding.lapsed(old.name, emp.name, welding.STAINLESS, "GTAW (TIG)", 0)
		)  # 0 = no lapse
		# Carbon to stainless is welded under the stainless shop test.
		self.assertEqual(
			welding.authorization_for(emp.name, welding.CARBON_TO_STAINLESS, "GTAW (TIG)"), (True, None)
		)
		# No shop test defined for aluminum TIG: the stage's welder skill still decides.
		self.assertEqual(welding.authorization_for(emp.name, welding.ALUMINUM, "GTAW (TIG)"), (False, None))
		# A re-test inside the period counts.
		new = authorize(emp.name, skill, getdate())
		self.assertEqual(
			welding.authorization_for(emp.name, welding.STAINLESS, "GTAW (TIG)"), (True, new.name)
		)
