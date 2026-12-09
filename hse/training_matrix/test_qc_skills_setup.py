# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Welding Workmanship Standard and QM-165 4.9.2 skills (setup/qc_skills.py)."""

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase

from hse.shop_qc import welding
from hse.training_matrix.setup import qc_skills as qs


class UnitTestQcSkills(UnitTestCase):
	def test_shop_tests_use_the_module_values(self):
		self.assertEqual(len(qs.SHOP_TESTS), 7)
		for group, process in qs.SHOP_TESTS:
			self.assertIn(group, welding.MATERIAL_GROUPS)
			self.assertNotEqual(group, welding.CARBON_TO_STAINLESS)  # covered by stainless
			self.assertIn(process, welding.PROCESSES)
			spec = qs.SKILLS[qs.shop_test_skill(group, process)]
			self.assertEqual(spec["welding_lapse_months"], welding.DEFAULT_LAPSE_MONTHS)
			self.assertTrue(spec["quality_manager_only"])

	def test_every_skill_has_a_known_course(self):
		for skill, spec in qs.SKILLS.items():
			self.assertTrue(spec["courses"], skill)
			for course in spec["courses"]:
				self.assertIn(course, qs.COURSES, skill)

	def test_welder_course_is_ojt(self):
		self.assertTrue(qs.COURSES[qs.WELDER_COURSE]["delivery_method"].startswith("OJT"))

	def test_stage_skills(self):
		def stage(name, **flags):
			return frappe._dict(
				{"name": name, "is_final_release": 0, "weld_record": 0, **dict.fromkeys(qs.PRESSURE_FLAGS, 0)}
				| flags
			)

		self.assertEqual(
			qs.stage_skills(stage("Pressure & Function Test", pmg_test=1, proof_test=1)),
			{"required_skill": qs.PRESSURE_TEST_INSPECTOR},
		)
		self.assertEqual(
			qs.stage_skills(stage("Hose - Crimp & Pressure Test", hose_test=1))["required_skill"],
			qs.PRESSURE_TEST_INSPECTOR,
		)
		# QM-165 4.9.2: Field Test is a pressure test stage, though it is also the final release.
		self.assertEqual(
			qs.stage_skills(stage("Field - Test", is_final_release=1))["required_skill"],
			qs.PRESSURE_TEST_INSPECTOR,
		)
		self.assertEqual(
			qs.stage_skills(stage("Final Release", is_final_release=1)),
			{"required_skill": qs.FINAL_RELEASE_INSPECTOR},
		)
		self.assertEqual(
			qs.stage_skills(stage("Frame & Weld")),
			{
				"required_skill": qs.WELD_INSPECTOR,
				"workmanship_welder_skill": qs.WORKMANSHIP_WELDER,
				"welder_skill": qs.CODE_WELDER,
			},
		)
		self.assertEqual(qs.stage_skills(stage("Mechanical Assembly")), {})


class IntegrationTestQcSkillsSetup(IntegrationTestCase):
	def test_setup_creates_once_and_keeps_chosen_skills(self):
		if not frappe.db.exists("DocType", "Skill"):
			self.skipTest("HRMS Skill doctype not installed")
		stage = "_T QC Skills Release"
		if not frappe.db.exists("QC Stage", stage):
			frappe.get_doc(
				{
					"doctype": "QC Stage",
					"stage_name": stage,
					"sequence": 990,
					"job_type": "Both",
					"pmg_test": 1,
					"disabled": 0,
				}
			).insert(ignore_permissions=True)
		frappe.db.set_value("QC Stage", stage, "required_skill", None)

		qs.setup([stage])
		for course in qs.COURSES:
			self.assertEqual(frappe.db.get_value("Training Requirement", course, "avenue"), qs.TECHNICAL)
		group, process = qs.SHOP_TESTS[3]
		definition = frappe.get_doc("Skill Definition", qs.shop_test_skill(group, process))
		self.assertEqual(
			(definition.welding_material_group, definition.welding_process, definition.welding_lapse_months),
			(group, process, 6),
		)
		self.assertEqual([c.training_requirement for c in definition.courses], [qs.WELDER_COURSE])
		# Carbon to stainless counts under the stainless shop test.
		self.assertIn(
			definition.name, [s.name for s in welding.qualifying_skills(welding.CARBON_TO_STAINLESS, process)]
		)
		if frappe.db.exists("Role", qs.QUALITY_MANAGER):
			self.assertEqual(
				(definition.authorizer_role, definition.authorizer_role_only), (qs.QUALITY_MANAGER, 1)
			)
			self.assertEqual(
				frappe.db.get_value("Skill Definition", qs.PRESSURE_TEST_INSPECTOR, "authorizer_role_only"), 0
			)
		self.assertEqual(frappe.db.get_value("QC Stage", stage, "required_skill"), qs.PRESSURE_TEST_INSPECTOR)

		# A second run creates nothing and keeps a skill the Quality Manager chose.
		frappe.db.set_value("QC Stage", stage, "required_skill", qs.FINAL_RELEASE_INSPECTOR)
		self.assertNotIn(stage, qs.setup([stage]))
		self.assertEqual(frappe.db.get_value("QC Stage", stage, "required_skill"), qs.FINAL_RELEASE_INSPECTOR)
		self.assertFalse(set(qs.setup([stage])) & (set(qs.COURSES) | set(qs.SKILLS)))
