# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""bench --site <test-site> run-tests --module hse.shop_qc.doctype.qc_inspection.test_qc_inspection"""

from types import MappingProxyType

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase

from hse.shop_qc.api import upsert_qc_units
from hse.shop_qc.doctype.qc_inspection.qc_inspection import (
	FAIL,
	PASS,
	build_circuit_tests,
	build_hose_tests,
	build_items,
	build_pmg_tests,
	crimp_status,
	evaluate_accumulator,
	evaluate_hose,
	evaluate_numeric,
	evaluate_pmg,
	evaluate_proof,
	get_stage_test_rows,
	parse_number,
	pmg_limit_failures,
	pmg_readings_missing,
	set_amps,
	set_cancel_reason,
)
from hse.shop_qc.doctype.qc_unit.qc_unit import (
	crimp_diameter_warning,
	format_iso_code,
	hose_spec,
	iso_within,
	normalise_dash,
)
from hse.shop_qc.multi_unit import create_hose_build, create_remaining_units, get_order_units
from hse.shop_qc.repair_costing import calc_repair_costing, load_shop_defaults, sell_price
from hse.shop_qc.test_procedure import generate_test_procedure
from hse.shop_qc.unit_stages import get_qc_stage_rows, make_draft_inspections
from hse.shop_qc.utils import (
	certificate_format_for,
	get_applicable_stages,
	get_qc_certificate_data,
	get_qc_photos,
	get_stages,
	is_image_url,
	qc_photo_appendix,
	stage_applies,
)
from hse.testing_fixtures import ensure_company, ensure_gender

PROC = "_Test QC Procedure"
WO = "_TEST-WO-1"
HOSE_WO = "_TEST-HOSE-WO-1"
MU_WO = "_TEST-MU-1"
CP_WO = "_TEST-CP-1"
SHOP = "_T Shop"
HOSE_SHOP = "_T Hose Shop"
REPAIR_SHOP = "_T Repair Shop"
COSTING_DEFAULTS = {
	"default_burden_pct": 5,
	"default_inbound_freight_pct": 5,
	"default_expendables_pct": 3,
	"default_margin_pct": 40,
	"default_labor_cost_rate": 65,
	"default_labor_sell_rate": 125,
}
STAGES = [("_T Assembly", 10, 0), ("_T Test", 20, 0), ("_T Release", 30, 1)]
HOSE_STAGES = [("_T Hose Test", 10, 0, 1), ("_T Hose Release", 20, 1, 0)]
# Pressure gauge plus the flow, temperature and sound instruments a PMG test run needs.
PMG_INSTRUMENTS = ["_T-G1", "_T-FM", "_T-TH", "_T-SL"]


CRITERIA = ("crit_scrap", "crit_cannot_rework", "crit_customer_safety", "crit_supplier")
# Rework NCR Criteria Evaluation answered: none applies.
# Read-only: frappe.db.set_value writes modified / modified_by into a dict it is given.
EVAL_NO = MappingProxyType({f"rw_{c}": "No" for c in CRITERIA})


class UnitTestQCInspection(UnitTestCase):
	def test_repair_costing_worksheet(self):
		# Test values only (from a sample worksheet); the real rates live on the Repair shop.
		doc = frappe._dict(
			repair_parts=[
				frappe._dict(qty=1, list_price=128.39, multiplier=0.5),
				frappe._dict(qty=None, list_price=10, multiplier=0.5),  # note line: no extended cost
			],
			accessory_items=[frappe._dict(qty=2, list_price=100, multiplier=0.6)],
			labor_inspection_hr=0,
			labor_repair_hr=0.25,
			labor_assembly_hr=0.25,
			labor_testing_hr=0.5,
			new_unit_price=1000,
			new_unit_accessories_price=2000,
		)
		load_shop_defaults(doc, COSTING_DEFAULTS)
		load_shop_defaults(doc, {"default_margin_pct": 10})  # copied once only
		calc_repair_costing(doc)
		self.assertAlmostEqual(doc.repair_parts[0].cost_each, 64.195)
		self.assertAlmostEqual(doc.repair_parts[0].extended_cost, 64.195)
		self.assertEqual(doc.repair_parts[1].extended_cost, 0)
		self.assertAlmostEqual(doc.parts_cost_total, 64.195 * 1.13)
		self.assertAlmostEqual(doc.parts_sell_price, 64.195 * 1.13 / 0.6)
		self.assertAlmostEqual(doc.parts_margin, doc.parts_sell_price - doc.parts_cost_total)
		self.assertAlmostEqual(doc.accessories_total, 120)
		self.assertEqual(doc.labor_rep_assy_hr, 0.5)
		self.assertEqual(doc.labor_total_hr, 1)
		self.assertEqual(doc.labor_cost, 65)
		self.assertEqual(doc.labor_sell_price, 125)
		self.assertAlmostEqual(doc.repair_price, doc.parts_sell_price + 125)
		self.assertAlmostEqual(doc.repair_accessories_price, doc.repair_price + doc.accessories_sell_price)
		self.assertAlmostEqual(doc.repair_pct_of_new, doc.repair_price / 10)
		self.assertEqual(sell_price(100, 100), 0)

	def test_proof_and_accumulator_evaluation(self):
		row = frappe._dict(p1_spec=4500, p1_psi=4500, leak_check="No Leak")
		self.assertEqual(evaluate_proof(row), PASS)
		self.assertEqual(evaluate_proof(frappe._dict(row, p1_psi=4400)), FAIL)
		self.assertEqual(evaluate_proof(frappe._dict(row, leak_check="Leak")), FAIL)
		self.assertIsNone(evaluate_proof(frappe._dict(row, leak_check=None)))
		self.assertIsNone(evaluate_proof(frappe._dict(row, p2_spec=6000)))  # P2 not entered yet
		self.assertEqual(evaluate_proof(frappe._dict(row, p2_spec=6000, p2_psi=6000)), PASS)
		acc = frappe._dict(precharge_spec=1000, tolerance_psi=50, precharge_actual=1030)
		self.assertEqual(evaluate_accumulator(acc), PASS)
		# Rating, charge / leak and dump answers (accumulator test procedure).
		self.assertEqual(evaluate_accumulator(frappe._dict(acc, charged_leak_free="No")), FAIL)
		self.assertEqual(evaluate_accumulator(frappe._dict(acc, dump_verified="No")), FAIL)
		self.assertEqual(evaluate_accumulator(frappe._dict(acc, rated_psi=2000, relief_psi=3000)), FAIL)
		self.assertEqual(evaluate_accumulator(frappe._dict(acc, rated_psi=3000, relief_psi=3000)), PASS)
		self.assertEqual(evaluate_accumulator(frappe._dict(acc, precharge_actual=900)), FAIL)
		self.assertIsNone(evaluate_accumulator(frappe._dict(acc, tolerance_psi=0)))

	def test_pmg_evaluation(self):
		row = frappe._dict(
			relief_spec=3000,
			compensator_spec=2800,
			tolerance_psi=50,
			nameplate_verified="Yes",
			rotation_verified="Yes",
			relief_as_set=3020,
			compensator_as_set=2790,
		)
		self.assertEqual(evaluate_pmg(row), PASS)
		self.assertEqual(evaluate_pmg(frappe._dict(row, relief_as_set=3100)), FAIL)
		self.assertEqual(evaluate_pmg(frappe._dict(row, compensator_as_set=0)), "")  # incomplete
		self.assertEqual(evaluate_pmg(frappe._dict(row, rotation_verified="No")), FAIL)
		# no tolerance: the inspector decides, unless an answer is "No"
		self.assertIsNone(evaluate_pmg(frappe._dict(row, tolerance_psi=0)))
		self.assertEqual(evaluate_pmg(frappe._dict(row, tolerance_psi=0, nameplate_verified="No")), FAIL)
		# Relief set by motor current: anywhere up to the design setting (+ tolerance) passes.
		by_current = frappe._dict(row, relief_set_by="Motor Current", amps_max=66.7, motor_amps=66)
		self.assertEqual(evaluate_pmg(frappe._dict(by_current, relief_as_set=2600)), PASS)
		self.assertEqual(evaluate_pmg(frappe._dict(by_current, relief_as_set=3100)), FAIL)
		self.assertEqual(evaluate_pmg(frappe._dict(by_current, relief_as_set=2600, motor_amps=70)), FAIL)

	def test_pmg_run_limits(self):
		row = frappe._dict(
			relief_spec=3000,
			tolerance_psi=90,
			nameplate_verified="Yes",
			rotation_verified="Yes",
			relief_as_set=3050,
			flow_min_gpm=38,
			flow_max_gpm=44,
			temp_rise_max_f=40,
			sound_limit_db=85,
		)
		self.assertEqual(evaluate_pmg(row), "")  # flow not entered yet
		row.actual_flow_gpm = 40
		self.assertEqual(evaluate_pmg(row), PASS)
		self.assertEqual(evaluate_pmg(frappe._dict(row, actual_flow_gpm=37)), FAIL)
		self.assertEqual(evaluate_pmg(frappe._dict(row, actual_flow_gpm=45)), FAIL)
		self.assertEqual(evaluate_pmg(frappe._dict(row, fluid_temp_begin_f=80, fluid_temp_end_f=125)), FAIL)
		self.assertEqual(evaluate_pmg(frappe._dict(row, fluid_temp_begin_f=80, fluid_temp_end_f=120)), PASS)
		self.assertEqual(evaluate_pmg(frappe._dict(row, sound_level_db=86)), FAIL)
		# a reading over its limit fails even when the inspector would otherwise decide
		self.assertEqual(evaluate_pmg(frappe._dict(row, tolerance_psi=0, sound_level_db=90)), FAIL)
		self.assertIsNone(evaluate_pmg(frappe._dict(row, tolerance_psi=0)))
		self.assertEqual(parse_number("85 dBA at 1 m"), 85)
		self.assertEqual(parse_number("quiet"), 0)

	def test_pmg_amps_and_case_flow_against_design(self):
		"""QM-165 A.4: amps against FLA x service factor and case flow against the pump maker's
		limit, both from the unit's design data."""
		row = frappe._dict(
			relief_spec=3000,
			tolerance_psi=90,
			nameplate_verified="Yes",
			rotation_verified="Yes",
			relief_as_set=3000,
			amps_max=57.5,
			case_flow_max_gpm=2,
		)
		self.assertEqual(evaluate_pmg(row), "")  # amps and case flow not entered yet
		row.update({"motor_amps": 55, "case_flow_gpm": 1.5})
		self.assertEqual(evaluate_pmg(row), PASS)
		self.assertEqual(evaluate_pmg(frappe._dict(row, motor_amps=58)), FAIL)
		self.assertEqual(evaluate_pmg(frappe._dict(row, case_flow_gpm=2.5)), FAIL)
		# over a design limit fails even where the settings have no tolerance
		self.assertEqual(evaluate_pmg(frappe._dict(row, tolerance_psi=0, motor_amps=60)), FAIL)

	def test_pmg_amps_on_three_legs_and_imbalance(self):
		"""Running amps are recorded on each leg; the highest is judged against FLA x service factor
		and the imbalance (largest leg's difference from the average) fails over 5%."""
		row = frappe._dict(
			relief_spec=3000,
			tolerance_psi=90,
			nameplate_verified="Yes",
			rotation_verified="Yes",
			relief_as_set=3000,
			amps_max=57.5,
			phases=3,
			amps_l1=50,
		)
		set_amps(row)
		self.assertEqual(row.motor_amps, 50)
		self.assertEqual(pmg_readings_missing(row), ["amps_l2", "amps_l3"])
		self.assertEqual(evaluate_pmg(row), "")
		row.update(amps_l2=51, amps_l3=52)
		set_amps(row)
		self.assertEqual((row.motor_amps, row.amps_imbalance_pct), (52, 2.0))
		self.assertEqual(evaluate_pmg(row), PASS)
		row.update(amps_l3=56)  # average 52.3, largest difference 3.7 = 7.0%
		set_amps(row)
		self.assertEqual(row.amps_imbalance_pct, 7.0)
		self.assertIn("current imbalance over 5%", pmg_limit_failures(row))
		self.assertEqual(evaluate_pmg(row), FAIL)
		# Single phase: L1 only, no imbalance.
		single = frappe._dict(row, phases=1, amps_l1=55, amps_l2=0, amps_l3=0)
		set_amps(single)
		self.assertEqual((single.motor_amps, single.amps_imbalance_pct), (55, None))
		self.assertEqual(pmg_readings_missing(single), [])
		self.assertEqual(evaluate_pmg(single), PASS)
		# A row recorded before legs keeps its single reading.
		legacy = frappe._dict(row, amps_l1=0, amps_l2=0, amps_l3=0, motor_amps=55)
		set_amps(legacy)
		self.assertEqual(legacy.motor_amps, 55)
		self.assertEqual(pmg_readings_missing(legacy), [])

	def test_hose_evaluation(self):
		row = frappe._dict(
			crimp_min=0.990,
			crimp_max=1.010,
			test_pressure_spec=6000,
			hold_spec_min=10,
			crimp_a=1.000,
			crimp_b=1.005,
			pressure_reached=6050,
			hold_actual_min=10,
			leak_check="No Leak",
		)
		self.assertEqual(evaluate_hose(row), PASS)
		self.assertEqual(crimp_status(row), "In Spec")
		# one end out of spec fails at once, before the pressure test is entered
		early = frappe._dict(row, crimp_b=1.020, pressure_reached=0, leak_check=None)
		self.assertEqual(crimp_status(early), "Out of Spec")
		self.assertEqual(evaluate_hose(early), FAIL)
		self.assertEqual(crimp_status(frappe._dict(row, crimp_b=0)), "")
		self.assertEqual(evaluate_hose(frappe._dict(row, crimp_b=1.020)), FAIL)
		self.assertEqual(evaluate_hose(frappe._dict(row, pressure_reached=5900)), FAIL)
		self.assertEqual(evaluate_hose(frappe._dict(row, hold_actual_min=9.5)), FAIL)
		self.assertEqual(evaluate_hose(frappe._dict(row, leak_check="Leak")), FAIL)
		self.assertIsNone(evaluate_hose(frappe._dict(row, leak_check=None)))
		self.assertIsNone(evaluate_hose(frappe._dict(row, crimp_a=0)))
		# no crimp spec: crimp not required
		self.assertEqual(
			evaluate_hose(frappe._dict(row, crimp_min=0, crimp_max=0, crimp_a=0, crimp_b=0)), PASS
		)

	def test_stage_applies(self):
		st = frappe._dict(shop="HPU", job_type="New Build")
		self.assertTrue(stage_applies(st, "HPU", "New Build"))
		self.assertFalse(stage_applies(st, "Hose", "New Build"))
		self.assertFalse(stage_applies(st, "HPU", "Repair"))
		self.assertTrue(stage_applies(frappe._dict(shop=None, job_type="Repair"), "Hose", "Repair"))
		self.assertTrue(stage_applies(frappe._dict(shop=None, job_type="Both"), "Hose", "New Build"))

	def test_certificate_format(self):
		self.assertEqual(certificate_format_for("Repair", "Hose Assembly"), "QC Repair Report")
		self.assertEqual(
			certificate_format_for("New Build", "Hose Assembly"), "Hose Assembly Test Certificate"
		)
		self.assertEqual(certificate_format_for("New Build", "Valve Stand"), "Manifold QC Certificate")
		self.assertEqual(certificate_format_for("New Build", "Power Unit"), "System Construction Test Record")
		self.assertEqual(
			certificate_format_for("New Build", "Other", "Light Assembly"), "Power Unit QC Certificate"
		)
		self.assertEqual(
			certificate_format_for("New Build", "Power Unit", "HPU"), "System Construction Test Record"
		)
		self.assertEqual(certificate_format_for("Repair", "Other", "Light Assembly"), "QC Repair Report")

	def test_numeric_limits(self):
		self.assertEqual(evaluate_numeric(3000, 2910, 3090), PASS)
		self.assertEqual(evaluate_numeric(3100, 2910, 3090), FAIL)
		self.assertEqual(evaluate_numeric(2900, 2910, 3090), FAIL)
		self.assertEqual(evaluate_numeric(5), PASS)


class UnitTestQCPhotos(UnitTestCase):
	def test_is_image_url(self):
		self.assertTrue(is_image_url("/private/files/pump.JPG"))
		self.assertTrue(is_image_url("/files/a.png?fid=123"))
		self.assertFalse(is_image_url("/files/report.pdf"))
		self.assertFalse(is_image_url(None))


class IntegrationTestQCInspection(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# Most tests use units made before Required QC existed (every applicable stage, no drafts).
		frappe.flags.skip_required_qc = True
		frappe.db.set_value("QC Stage", {"name": ("not like", "_T %")}, "disabled", 1)
		if not frappe.db.exists("Quality Procedure", PROC):
			frappe.get_doc({"doctype": "Quality Procedure", "quality_procedure_name": PROC}).insert()
		if not frappe.db.exists("Build Shop", REPAIR_SHOP):
			frappe.get_doc(
				{
					"doctype": "Build Shop",
					"shop_name": REPAIR_SHOP,
					"inspection_prefix": "TQR",
					"is_repair_shop": 1,
					**COSTING_DEFAULTS,
				}
			).insert()
		for shop, prefix, mult in ((SHOP, "TQA", 0), (HOSE_SHOP, "TQH", 2)):
			if not frappe.db.exists("Build Shop", shop):
				frappe.get_doc(
					{
						"doctype": "Build Shop",
						"shop_name": shop,
						"inspection_prefix": prefix,
						"test_pressure_multiplier": mult,
						"default_hold_time_min": 10,
					}
				).insert()
		for iid, itype, due in (
			("_T-G1", "Pressure Gauge", "2099-12-31"),
			("_T-G2", "Pressure Gauge", "2099-12-31"),
			("_T-CAL", "Caliper / Micrometer", "2099-12-31"),
			("_T-EXP", "Pressure Gauge", "2000-01-01"),
			("_T-FM", "Flowmeter", "2099-12-31"),
			("_T-TH", "Thermometer", "2099-12-31"),
			("_T-SL", "Sound Level Meter", "2099-12-31"),
		):
			if not frappe.db.exists("Measuring Instrument", iid):
				frappe.get_doc(
					{
						"doctype": "Measuring Instrument",
						"instrument_id": iid,
						"instrument_type": itype,
						"calibration_due": due,
					}
				).insert()
		if not frappe.db.exists("QC Failure Cause", "Other"):
			frappe.get_doc({"doctype": "QC Failure Cause", "failure_cause": "Other"}).insert()
		for name, seq, final, hose in HOSE_STAGES:
			if not frappe.db.exists("QC Stage", name):
				frappe.get_doc(
					{
						"doctype": "QC Stage",
						"stage_name": name,
						"sequence": seq,
						"shop": HOSE_SHOP,
						"job_type": "New Build",
						"is_required": 1,
						"hold_point": 1,
						"is_final_release": final,
						"hose_test": hose,
					}
				).insert()
			tname = f"{name} Template"
			if not frappe.db.exists("QC Inspection Template", tname):
				frappe.get_doc(
					{
						"doctype": "QC Inspection Template",
						"template_name": tname,
						"stage": name,
						"product_type": "Hose Assembly",
						"quality_procedure": PROC,
						"items": [{"check_item": "Visual", "criteria": "OK"}],
					}
				).insert()
		for name, seq, final in STAGES:
			if not frappe.db.exists("QC Stage", name):
				frappe.get_doc(
					{
						"doctype": "QC Stage",
						"stage_name": name,
						"sequence": seq,
						"shop": SHOP,
						"job_type": "Both",
						"is_required": 1,
						"hold_point": 1,
						"is_final_release": final,
					}
				).insert()
			tname = f"{name} Template"
			if not frappe.db.exists("QC Inspection Template", tname):
				items = [{"check_item": "Visual", "criteria": "OK"}]
				if name == "_T Test":
					items.append(
						{
							"check_item": "Relief setting",
							"numeric": 1,
							"unit_spec_field": "relief_setting_psi",
							"tolerance_minus_pct": 3,
							"tolerance_plus_pct": 3,
							"is_critical": 1,
						}
					)
				frappe.get_doc(
					{
						"doctype": "QC Inspection Template",
						"template_name": tname,
						"stage": name,
						"quality_procedure": PROC,
						"items": items,
					}
				).insert()
		cls.company = ensure_company()
		cls.employee = frappe.db.get_value("Employee", {"status": "Active", "company": cls.company}, "name")
		if not cls.employee:
			cls.employee = (
				frappe.get_doc(
					{
						"doctype": "Employee",
						"first_name": "_Test HPU Inspector",
						"gender": ensure_gender(),
						"date_of_birth": "1990-01-01",
						"date_of_joining": "2020-01-01",
						"company": cls.company,
						"status": "Active",
					}
				)
				.insert()
				.name
			)
		# QM-165 4.2.11: inspections are completed by the logged-in inspector.
		frappe.db.set_value("Employee", {"user_id": "Administrator"}, "user_id", None)
		frappe.db.set_value("Employee", cls.employee, "user_id", "Administrator")

	def clear_unit(self, unit):
		if not frappe.db.exists("QC Unit", unit):
			return
		# Remove records left by earlier tests directly; cancelling would trip the
		# "resolved by this re-inspection" guard.
		names = frappe.get_all("QC Inspection", {"qc_unit": unit}, pluck="name")
		if names:
			frappe.db.delete("QC Inspection Reading", {"parent": ("in", names)})
			frappe.db.delete("QC Hose Test", {"parent": ("in", names)})
			for child in (
				"QC PMG Test",
				"QC Device Test",
				"QC Accumulator Test",
				"QC Proof Test",
				"QC Coating Layer",
				"QC Missing Part",
			):
				frappe.db.delete(child, {"parent": ("in", names)})
		frappe.db.delete("QC Inspection", {"qc_unit": unit})
		frappe.db.delete("Nonconformance Report", {"qc_unit": unit})
		frappe.db.delete("Nonconformance Report", {"repair_qc_unit": unit})
		frappe.delete_doc("QC Unit", unit, force=1)

	def setUp(self):
		for unit in (
			CP_WO,
			f"{WO}-H",
			WO,
			HOSE_WO,
			"_TEST-HOSE-WO-2",
			"RGA-_T100",
			"RGA-_T101",
			"RGA-_T102",
			"RGA-_T103",
		):
			self.clear_unit(unit)
		frappe.get_doc(
			{
				"doctype": "QC Unit",
				"shop": SHOP,
				"product_type": "Power Unit",
				"job_type": "New Build",
				"trulinx_work_order": WO,
				"model": "HPU-30-460-3",
				"company": self.company,
				"relief_setting_psi": 3000,
			}
		).insert()

	def make_hose_unit(self):
		hose = {"working_pressure_psi": 3000, "crimp_diameter_spec": 1.0, "crimp_tolerance": 0.01}
		return frappe.get_doc(
			{
				"doctype": "QC Unit",
				"shop": HOSE_SHOP,
				"product_type": "Hose Assembly",
				"job_type": "New Build",
				"trulinx_work_order": HOSE_WO,
				"model": "HOSE-8",
				"company": self.company,
				"hoses": [dict(hose, hose_tag="_TH-1"), dict(hose, hose_tag="_TH-2")],
			}
		).insert()

	def default_instruments(self, unit):
		return ["_T-G1", "_T-CAL"] if unit == HOSE_WO else ["_T-G1"]

	def set_item_instrument(self, doc, instrument="_T-G1"):
		"""With several instruments listed, checklist readings name theirs by hand."""
		for row in doc.items:
			if row.numeric:
				row.instrument = instrument

	def make(
		self,
		stage,
		results=None,
		reading=None,
		submit=True,
		unit=WO,
		hose_values=None,
		instruments=None,
		**kw,
	):
		doc = frappe.get_doc(
			{
				"doctype": "QC Inspection",
				"qc_unit": unit,
				"stage": stage,
				"template": f"{stage} Template",
				"inspected_by": self.employee,
				"instruments": [{"instrument": i} for i in (instruments or self.default_instruments(unit))],
				**kw,
			}
		)
		doc.insert()
		for row in doc.items:
			if row.numeric:
				row.reading_value = reading
				# Out-of-limit readings auto-fail on save, and a failed line needs a finding.
				row.finding = "Reading recorded by test"
			else:
				row.result = (results or {}).get(row.check_item, PASS)
				if row.result == FAIL:
					row.finding = "Test failure"
		for h in doc.hose_tests:
			h.update((hose_values or {}).get(h.hose_tag, {}))
			h.finding = h.finding or "Recorded by test"
		doc.save()
		if submit:
			doc.submit()
		return doc

	def status(self):
		return frappe.db.get_value("QC Unit", WO, "status")

	def test_spec_limits_from_unit(self):
		rows = [r for r in build_items("_T Test Template", WO) if r["numeric"]]
		self.assertAlmostEqual(rows[0]["min_value"], 2910)
		self.assertAlmostEqual(rows[0]["max_value"], 3090)

	def test_hold_point_blocks_out_of_order(self):
		with self.assertRaises(frappe.ValidationError):
			self.make("_T Test", reading=3000)

	def test_reject_creates_nc_and_qc_hold(self):
		self.make("_T Assembly")
		self.assertEqual(self.status(), "In Build")
		bad = self.make("_T Test", reading=3200)
		self.assertEqual(bad.status, "Rejected")
		self.assertTrue(bad.non_conformance)
		self.assertTrue(bad.non_conformance.startswith("QA-RW-"))  # every failure starts as Rework
		nc = frappe.db.get_value(
			"Nonconformance Report", bad.non_conformance, ["severity", "record_type"], as_dict=True
		)
		self.assertEqual(nc.severity, "Critical")
		self.assertEqual(nc.record_type, "Rework")
		self.assertEqual(self.status(), "QC Hold")
		with self.assertRaises(frappe.ValidationError):
			self.make("_T Release")  # hold point: _T Test not accepted

	def test_missing_parts_shared_ncr_and_test_gate(self):
		"""One missing-parts list across checks: it raises an NCR, blocks testing, and the NCR
		can be resolved once every part is Found."""
		frappe.db.set_value("QC Stage", "_T Test", "requires_all_parts", 1)
		self.addCleanup(frappe.db.set_value, "QC Stage", "_T Test", "requires_all_parts", 0)
		asm = self.make("_T Assembly", submit=False)
		asm.append(
			"missing_parts",
			{"item_description": "Relief valve", "part_number": "_T-RV-1", "qty": 1, "reason": "Missing"},
		)
		asm.save()
		unit = frappe.get_doc("QC Unit", WO)
		self.assertEqual(len(unit.missing_parts), 1)
		part = unit.missing_parts[0]
		self.assertEqual(part.reported_stage, "_T Assembly")
		self.assertEqual(part.reported_inspection, asm.name)
		self.assertEqual(part.reported_by, self.employee)
		self.assertTrue(part.non_conformance)
		self.assertEqual(asm.missing_parts[0].part_id, part.name)
		ncr = part.non_conformance
		self.assertTrue(ncr.startswith("QA-RW-"))  # QM-104 Rev. 3: missing parts are Rework
		rw = frappe.db.get_value(
			"Nonconformance Report", ncr, ["qc_unit", "record_type", "rw_requirement"], as_dict=True
		)
		self.assertEqual(rw.qc_unit, WO)
		self.assertEqual(rw.record_type, "Rework")
		self.assertIn("_T-RV-1", rw.rw_requirement)
		self.assertEqual(self.status(), "QC Hold")
		# The Rework cannot be resolved while a part is outstanding.
		nc = frappe.get_doc("Nonconformance Report", ncr)
		nc.update({"status": "Resolved", "rw_quality_verification": "Accept", **EVAL_NO})
		with self.assertRaisesRegex(frappe.ValidationError, "every missing part"):
			nc.save()

		# A later check shows the same shared list.
		test = self.make("_T Test", reading=3000, submit=False)
		self.assertEqual([r.part_id for r in test.missing_parts], [part.name])

		# An older open copy of another check must not undo a part found meanwhile.
		stale = frappe.get_doc("QC Inspection", asm.name)
		test.missing_parts[0].found = 1
		test.save()
		part.reload()
		self.assertTrue(part.found)
		self.assertTrue(part.found_on)
		self.assertEqual(part.found_by, self.employee)
		self.assertEqual(part.found_inspection, test.name)
		self.assertTrue(frappe.get_doc("QC Inspection", asm.name).missing_parts[0].found)  # copy refreshed
		stale.remarks = "Saved from an older copy"
		stale.save()
		part.reload()
		self.assertTrue(part.found)

		# A second part reported from the test check joins the same NCR.
		test.reload()
		test.append(
			"missing_parts",
			{"item_description": "Pressure gauge", "part_number": "_T-PG-1", "qty": 1, "reason": "In Fab"},
		)
		test.save()
		unit.reload()
		self.assertEqual(len(unit.missing_parts), 2)
		self.assertEqual(unit.missing_parts[1].non_conformance, ncr)
		self.assertIn("_T-PG-1", frappe.db.get_value("Nonconformance Report", ncr, "rw_requirement"))

		# Earlier checks can be completed; testing cannot while a part is outstanding.
		asm.reload()
		asm.submit()
		test.reload()
		with self.assertRaisesRegex(frappe.ValidationError, "missing parts outstanding"):
			test.submit()
		test.reload()
		test.missing_parts[1].found = 1
		test.save()

		test.reload()
		test.submit()
		self.assertEqual(test.status, "Accepted")
		self.assertTrue(test.missing_parts[0].found)  # snapshot kept on the completed check
		nc = frappe.get_doc("Nonconformance Report", ncr)
		nc.update({"status": "Resolved", "rw_quality_verification": "Accept", **EVAL_NO})
		nc.save()
		self.assertEqual(frappe.db.get_value("Nonconformance Report", ncr, "status"), "Resolved")
		self.assertEqual(nc.quality_verification, "Accept")  # mirrored for the closure rules
		self.assertEqual(nc.disposition, "Rework to Specification")

	def test_every_failure_is_rework_evaluated_on_the_rework(self):
		"""QM-104 Rev. 3: a failed check always raises a Rework, which holds the unit. The four
		NCR criteria are answered on the Rework: any Yes forces an NCR, and the Rework cannot be
		accepted or resolved until all four are No."""
		self.make("_T Assembly")
		bad = self.make("_T Test", reading=3200)
		self.assertEqual(bad.status, "Rejected")
		self.assertTrue(bad.non_conformance.startswith("QA-RW-"))
		rw = frappe.get_doc("Nonconformance Report", bad.non_conformance)
		self.assertEqual(rw.record_type, "Rework")
		self.assertIn("rework", rw.subject)
		self.assertTrue(rw.rw_requirement)
		self.assertEqual(rw.rw_job_no, rw.job_no)
		self.assertFalse(any(rw.get(f) for f in CRITERIA))
		self.assertFalse(any(rw.get(f) for f in EVAL_NO))
		self.assertEqual(self.status(), "QC Hold")

		# Ticking a criterion, or answering Yes on the evaluation, is refused: escalate instead.
		rw.crit_scrap = 1
		with self.assertRaisesRegex(frappe.ValidationError, "NCR criteria"):
			rw.save()
		rw.reload()
		rw.rw_crit_supplier = "Yes"
		with self.assertRaisesRegex(frappe.ValidationError, "Escalate to NCR"):
			rw.save()
		rw.reload()

		# Partly answered: saved, but not yet stamped, and it cannot be accepted or resolved.
		rw.rw_crit_scrap = "No"
		rw.save()
		self.assertFalse(rw.rw_evaluated_by)
		rw.rw_quality_verification = "Accept"
		with self.assertRaisesRegex(frappe.ValidationError, "NCR Criteria Evaluation"):
			rw.save()
		rw.reload()
		rw.status = "Resolved"
		with self.assertRaisesRegex(frappe.ValidationError, "NCR Criteria Evaluation"):
			rw.save()
		rw.reload()

		# All four No: the evaluation is stamped.
		rw.update(EVAL_NO)
		rw.save()
		self.assertEqual(rw.rw_evaluated_by, frappe.session.user)
		self.assertTrue(rw.rw_evaluated_on)

		# Resolving still needs the rework verified, like an NCR.
		rw.status = "Resolved"
		with self.assertRaisesRegex(frappe.ValidationError, "Cannot resolve this Rework"):
			rw.save()
		rw.reload()
		re = self.make("_T Test", reading=3010, is_reinspection=1, reinspection_of=bad.name)
		rw.reload()
		self.assertEqual(rw.qc_reinspection, re.name)
		rw.update(
			{
				"status": "Resolved",
				"rw_rework_performed": "Reset relief valve",
				"rw_quality_verification": "Accept",
				"rw_inspected_by": self.employee,
				"rw_inspected_date": frappe.utils.nowdate(),
			}
		)
		rw.save()
		self.assertEqual(rw.corrective_action, "Reset relief valve")
		self.assertEqual(rw.verified_by, self.employee)
		self.assertEqual(self.status(), "Ready for Release")
		html = frappe.get_print(
			"Nonconformance Report", rw.name, print_format="QM-104 Rework Report", no_letterhead=1
		)
		self.assertIn("QM-104 Rework Report", html)
		self.assertIn("NCR CRITERIA EVALUATION", html)
		self.assertIn("REWORK PERFORMED", html)
		self.assertIn("Reset relief valve", html)
		self.assertIn("Rev. 3: 10/26", html)

	def test_rework_escalated_to_ncr(self):
		from hse.quality_metrics.rework import escalate_to_ncr

		self.make("_T Assembly")
		bad = self.make("_T Test", reading=3200)
		rw_name = bad.non_conformance
		with self.assertRaises(frappe.ValidationError):
			escalate_to_ncr(rw_name, [], "No criteria")
		ncr = escalate_to_ncr(rw_name, ["crit_supplier"], "Supplier relief valve out of spec")
		self.assertTrue(ncr.startswith("QA-NC-"))
		nc = frappe.get_doc("Nonconformance Report", ncr)
		self.assertEqual(nc.record_type, "NCR")
		self.assertEqual(nc.escalated_from, rw_name)
		self.assertTrue(nc.crit_supplier)
		self.assertIn("QC failure", nc.subject)
		self.assertIn("Supplier relief valve", nc.details)
		self.assertEqual(frappe.db.get_value("QC Inspection", bad.name, "non_conformance"), ncr)
		rw = frappe.db.get_value(
			"Nonconformance Report", rw_name, ["status", "escalated_to", "rw_crit_supplier"], as_dict=True
		)
		self.assertEqual(rw.status, "Cancelled")
		self.assertEqual(rw.escalated_to, ncr)
		self.assertEqual(rw.rw_crit_supplier, "Yes")  # the evaluation records why
		self.assertEqual(self.status(), "QC Hold")  # the NCR now holds the unit
		with self.assertRaises(frappe.ValidationError):
			escalate_to_ncr(rw_name, ["crit_supplier"])  # only an open Rework

	def ncr_from_failed_test(self, **kw):
		from hse.quality_metrics.rework import escalate_to_ncr

		self.make("_T Assembly", **kw)
		bad = self.make("_T Test", reading=3200, **kw)
		return bad, escalate_to_ncr(bad.non_conformance, ["crit_cannot_rework"], "Relief set high")

	def test_use_as_is_reinspection_accepts_against_concession(self):
		"""QM-165 4.6.8: once the Use As-Is disposition is authorized and the customer concession
		is attached, the same failed line is accepted on the re-inspection; other failures are not."""
		bad, ncr = self.ncr_from_failed_test()
		rejected = self.make("_T Test", reading=3200, is_reinspection=1, reinspection_of=bad.name)
		self.assertEqual(rejected.status, "Rejected")  # no concession yet
		frappe.db.set_value(
			"Nonconformance Report",
			ncr,
			{
				"disposition": "Use As-Is",
				"auth_quality_manager": self.employee,
				"auth_customer": "J. Buyer",
				"customer_concession": "/files/_t_concession.pdf",
			},
		)
		other = self.make(
			"_T Test", reading=3200, results={"Visual": FAIL}, is_reinspection=1, reinspection_of=bad.name
		)
		self.assertEqual(other.status, "Rejected")  # a new failure is not covered by the concession
		re = self.make("_T Test", reading=3200, is_reinspection=1, reinspection_of=bad.name)
		self.assertEqual(re.status, "Accepted")
		self.assertIn(ncr, re.accepted_under_concession)

	def test_ncr_verifier_and_closure_by_disposition(self):
		"""QM-165 4.6.9: the verifier must differ from the inspector who raised it, not from the QM who
		escalated it. A.6: Other closes without a re-inspection."""
		from hse.testing_fixtures import ensure_employee

		inspector_user = "_t_qc_inspector@example.com"
		if not frappe.db.exists("User", inspector_user):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": inspector_user,
					"first_name": "_T QC Inspector",
					"send_welcome_email": 0,
				}
			).insert(ignore_permissions=True)
		old_user = frappe.db.get_value("Employee", self.employee, "user_id")
		frappe.db.set_value("Employee", self.employee, "user_id", inspector_user)
		self.addCleanup(frappe.db.set_value, "Employee", self.employee, "user_id", old_user)
		qm = ensure_employee("_T Quality Manager", self.company)
		old_qm_user = frappe.db.get_value("Employee", qm, "user_id")
		frappe.db.set_value("Employee", qm, "user_id", frappe.session.user)
		self.addCleanup(frappe.db.set_value, "Employee", qm, "user_id", old_qm_user)

		# Inspected by the inspector, escalated by the QM. The session user now holds the QM's Employee
		# record, so it enters the inspector's results with a reason (QM-165 4.2.11).
		_bad, ncr = self.ncr_from_failed_test(entered_for_reason="Entered for the inspector")
		nc = frappe.get_doc("Nonconformance Report", ncr)
		self.assertEqual(nc.initiator, frappe.session.user)
		values = {
			"status": "Resolved",
			"corrective_action": "Customer accepted the relief setting in writing",
			"disposition": "Other",
			"disposition_other": "Ship with relief at 3200 psi per customer",
			"auth_quality_manager": qm,
			"auth_customer": "J. Buyer",
			"customer_concession": "/files/_t_concession.pdf",
			"quality_verification": "Accept",
			"verified_by": self.employee,  # the inspector who raised it
			"verification_date": frappe.utils.nowdate(),
			"customer_notified_on": frappe.utils.nowdate(),
		}
		nc.update(values)
		with self.assertRaisesRegex(frappe.ValidationError, "other than the person who raised it"):
			nc.save()
		nc.reload()
		nc.update({**values, "verified_by": qm})  # the QM who escalated it may verify
		nc.save()  # and Other needs no QC re-inspection
		self.assertEqual(nc.status, "Resolved")

	def test_rework_no_unique(self):
		proc = PROC
		names = []
		for i in range(2):
			doc = frappe.get_doc(
				{
					"doctype": "Nonconformance Report",
					"record_type": "Rework",
					"subject": f"_T rework log {i}",
					"procedure": proc,
					"status": "Open",
					"rework_no": " _T-RW-1 " if i else "_T-RW-1",
				}
			)
			if i:
				with self.assertRaisesRegex(frappe.ValidationError, "already used"):
					doc.insert()
			else:
				doc.insert()
				names.append(doc.name)
				self.assertTrue(doc.name.startswith("QA-RW-"))
		for n in names:
			frappe.delete_doc("Nonconformance Report", n, force=1)

	def test_control_panel_sub_assembly_tested_with_hpu(self):
		"""A control panel on its own work order is linked to the HPU and must be Released, on its
		own stages and Final Release, before the HPU test (QM-165 4.17.2)."""
		frappe.db.set_value("QC Stage", "_T Test", "requires_all_parts", 1)
		self.addCleanup(frappe.db.set_value, "QC Stage", "_T Test", "requires_all_parts", 0)
		panel = frappe.get_doc(
			{
				"doctype": "QC Unit",
				"shop": SHOP,
				"product_type": "Power Unit",
				"job_type": "New Build",
				"trulinx_work_order": CP_WO,
				"model": "CP-460-3",
				"serial_no": "_T-CP-SN1",
				"company": self.company,
				"installed_in": WO,
				"relief_setting_psi": 3000,  # its own test stage judges against its design data
			}
		).insert()
		self.addCleanup(self.clear_unit, CP_WO)
		self.assertEqual(panel.installed_in_work_order, WO)
		# One level only, and never itself.
		host = frappe.get_doc("QC Unit", WO)
		host.installed_in = CP_WO
		with self.assertRaises(frappe.ValidationError):
			host.save()
		panel.installed_in = CP_WO
		with self.assertRaises(frappe.ValidationError):
			panel.save()
		panel.reload()

		self.make("_T Assembly")
		with self.assertRaisesRegex(frappe.ValidationError, "sub-assemblies installed in"):
			self.make("_T Test", reading=3000)
		test = frappe.get_doc("QC Inspection", {"qc_unit": WO, "stage": "_T Test", "docstatus": 0})
		test.run_method("onload")
		self.assertTrue(test.get_onload().get("sub_assembly_blockers"))

		# QM-165 4.17.2: the panel completes its own stages, test included, and releases itself.
		self.make("_T Assembly", unit=CP_WO)
		self.make("_T Test", unit=CP_WO, reading=3000)
		self.assertEqual(frappe.db.get_value("QC Unit", CP_WO, "status"), "Ready for Release")
		test.reload()
		with self.assertRaisesRegex(frappe.ValidationError, "Released"):
			test.submit()  # the panel is not Released yet
		self.make("_T Release", unit=CP_WO)
		self.assertEqual(frappe.db.get_value("QC Unit", CP_WO, "status"), "Released")
		test.reload()
		test.submit()
		self.assertEqual(test.status, "Accepted")
		self.make("_T Release")
		self.assertEqual(self.status(), "Released")
		self.assertEqual([u.name for u in get_qc_certificate_data(WO).sub_units], [CP_WO])

	def test_delete_ncr_and_its_inspection(self):
		"""An NCR and the inspection that raised it can both be deleted once it is cancelled."""
		self.make("_T Assembly")
		bad = self.make("_T Test", reading=3200)
		ncr = bad.non_conformance
		self.assertTrue(ncr)
		# A submitted source inspection keeps its NCR.
		with self.assertRaisesRegex(frappe.ValidationError, "Cancel these submitted"):
			frappe.delete_doc("Nonconformance Report", ncr)
		bad.reload()
		with self.assertRaisesRegex(frappe.ValidationError, "Cancel Reason"):
			bad.cancel()  # QM-165 4.5.3: a Rejected inspection is cancelled only with a reason
		bad.reload()
		set_cancel_reason(bad.name, "Entered on the wrong unit")
		bad.reload()
		bad.cancel()
		self.assertEqual(frappe.db.get_value("Nonconformance Report", ncr, "status"), "Cancelled")
		comments = frappe.get_all(
			"Comment",
			filters={"reference_doctype": "Nonconformance Report", "reference_name": ncr},
			pluck="content",
		)
		self.assertTrue(any("Entered on the wrong unit" in (c or "") for c in comments))
		frappe.delete_doc("Nonconformance Report", ncr)
		self.assertFalse(frappe.db.exists("Nonconformance Report", ncr))
		self.assertIsNone(frappe.db.get_value("QC Inspection", bad.name, "non_conformance"))
		frappe.delete_doc("QC Inspection", bad.name)
		self.assertFalse(frappe.db.exists("QC Inspection", bad.name))

	def test_photo_appendix_is_optional(self):
		insp = self.make("_T Assembly")
		row = insp.items[0]
		frappe.db.set_value("QC Inspection Reading", row.name, "photo", "/files/_t_qc_photo.jpg")
		frappe.db.set_value("QC Unit", WO, {"as_received_photo": "/files/_t_received.png", "print_photos": 0})
		photos = get_qc_photos(WO)
		self.assertEqual([p.url for p in photos[:2]], ["/files/_t_received.png", "/files/_t_qc_photo.jpg"])
		self.assertEqual(photos[1].no, 2)
		self.assertIn(row.check_item, photos[1].title)
		unit = frappe.get_doc("QC Unit", WO)
		self.assertEqual(qc_photo_appendix(unit), "")
		unit.print_photos = 1
		html = qc_photo_appendix(unit)
		self.assertIn("Photo Appendix", html)
		self.assertIn("/files/_t_qc_photo.jpg", html)
		frappe.db.set_value("QC Unit", WO, {"as_received_photo": None, "print_photos": 0})

	def test_line_check_stamps(self):
		from frappe.utils import getdate

		doc = self.make("_T Assembly", submit=False)
		first = doc.items[0]
		self.assertTrue(first.checked_on)
		self.assertEqual(first.checked_by, self.employee)
		self.assertTrue(first.checked_by_name)
		# A hand correction is kept, and re-saving an unchanged line keeps its stamp.
		first.checked_on = "2026-01-05 08:00:00"
		doc.save()
		doc.save()
		self.assertEqual(str(getdate(doc.items[0].checked_on)), "2026-01-05")
		# A line checked on a later save gets its own stamp.
		doc.append("items", {"check_item": "Second check", "criteria": "OK"})
		doc.save()
		self.assertFalse(doc.items[1].checked_on)
		doc.items[1].result = PASS
		doc.save()
		doc.reload()
		self.assertEqual(getdate(doc.items[1].checked_on), getdate())
		self.assertEqual(str(getdate(doc.items[0].checked_on)), "2026-01-05")
		# Clearing the result clears the stamp.
		doc.items[1].result = None
		doc.save()
		self.assertFalse(doc.items[1].checked_on)
		doc.items[1].result = PASS
		doc.save()
		doc.submit()
		self.assertTrue(all(r.checked_on and r.checked_by for r in doc.items))

	def test_photos_table_meets_requirement_and_prints(self):
		doc = self.make("_T Assembly", submit=False)
		row = doc.items[0]
		row.requires_photo = 1
		doc.save()
		with self.assertRaises(frappe.ValidationError):
			doc.submit()  # no photo yet
		doc.reload()
		doc.append("photos", {"photo": "/files/_t_extra.jpg", "check_item": "Not on this checklist"})
		with self.assertRaises(frappe.ValidationError):
			doc.save()
		doc.reload()
		for url, item, cap, prn in (
			("/files/_t_a.jpg", row.check_item, "Left side", 1),
			("/files/_t_b.jpg", row.check_item, "Right side", 1),
			("/files/_t_c.jpg", None, "Shop floor overview", 0),
		):
			doc.append("photos", {"photo": url, "check_item": item, "caption": cap, "print_photo": prn})
		doc.save()
		doc.submit()
		urls = [p.url for p in get_qc_photos(WO)]
		self.assertEqual(urls, ["/files/_t_a.jpg", "/files/_t_b.jpg"])
		titles = [p.title for p in get_qc_photos(WO)]
		self.assertIn(row.check_item, titles[0])
		# Print can be changed after the inspection is submitted.
		doc.photos[1].print_photo = 0
		doc.photos[2].print_photo = 1
		doc.save()
		self.assertEqual([p.url for p in get_qc_photos(WO)], ["/files/_t_a.jpg", "/files/_t_c.jpg"])

	def test_full_release_path(self):
		self.make("_T Assembly")
		bad = self.make("_T Test", reading=3200)
		re = self.make("_T Test", reading=3010, is_reinspection=1, reinspection_of=bad.name)
		self.assertEqual(re.status, "Accepted")
		nc = frappe.get_doc("Nonconformance Report", bad.non_conformance)
		self.assertEqual(nc.qc_reinspection, re.name)
		nc.update(
			{
				"status": "Resolved",
				"corrective_action": "Reset relief valve",
				"disposition": "Rework to Specification",
				"quality_verification": "Accept",
				"auth_quality_manager": self.employee,
				"auth_operations_manager": self.employee,
				"verified_by": self.employee,
				"verification_date": frappe.utils.nowdate(),
				**EVAL_NO,
			}
		)
		nc.save()
		self.assertEqual(self.status(), "Ready for Release")
		self.make("_T Release")
		self.assertEqual(self.status(), "Released")
		self.assertTrue(frappe.db.get_value("QC Unit", WO, "released_on"))

	def test_required_qc_and_draft_inspections(self):
		self.clear_unit(WO)
		self.assertEqual([r["stage"] for r in get_qc_stage_rows(SHOP, "New Build")], [s[0] for s in STAGES])
		frappe.flags.skip_required_qc = False
		try:
			frappe.get_doc(
				{
					"doctype": "QC Unit",
					"shop": SHOP,
					"product_type": "Power Unit",
					"job_type": "New Build",
					"trulinx_work_order": WO,
					"model": "HPU-30-460-3",
					"company": self.company,
					"relief_setting_psi": 0,
				}
			).insert()
		finally:
			frappe.flags.skip_required_qc = True
		unit = frappe.get_doc("QC Unit", WO)
		self.assertEqual([r.stage for r in unit.qc_stages], [s[0] for s in STAGES])
		self.assertTrue(all(r.required and r.inspection for r in unit.qc_stages))
		drafts = frappe.get_all(
			"QC Inspection", {"qc_unit": WO}, ["name", "stage", "docstatus", "inspected_by"]
		)
		self.assertEqual(sorted(d.stage for d in drafts), sorted(s[0] for s in STAGES))
		self.assertTrue(all(d.docstatus == 0 and not d.inspected_by for d in drafts))
		by_stage = {d.stage: d.name for d in drafts}
		# Limits from the unit's design data follow the unit while the inspection is a draft.
		frappe.db.set_value("QC Unit", WO, "relief_setting_psi", 3000)
		test_draft = frappe.get_doc("QC Inspection", by_stage["_T Test"])
		test_draft.save()
		self.assertAlmostEqual(next(r for r in test_draft.items if r.numeric).min_value, 2910)
		# The button only adds missing drafts.
		self.assertEqual(make_draft_inspections(WO), [])
		# A draft is completed only with an inspector.
		asm = frappe.get_doc("QC Inspection", by_stage["_T Assembly"])
		for row in asm.items:
			row.result = PASS
		asm.append("instruments", {"instrument": "_T-G1"})
		with self.assertRaisesRegex(frappe.ValidationError, "Inspected By"):
			asm.submit()
		asm.reload()
		for row in asm.items:
			row.result = PASS
		asm.inspected_by = self.employee
		asm.append("instruments", {"instrument": "_T-G1"})
		asm.submit()
		# Untick _T Test: not offered, rejected, and not needed for release. Final release stays ticked.
		unit = frappe.get_doc("QC Unit", WO)
		for row in unit.qc_stages:
			row.required = 0 if row.stage in ("_T Test", "_T Release") else row.required
		with self.assertRaisesRegex(frappe.ValidationError, "Removal Reason"):
			unit.save()  # QM-165 4.1.5: a Required for Release stage is removed only with a reason
		unit.reload()
		for row in unit.qc_stages:
			if row.stage in ("_T Test", "_T Release"):
				row.required = 0
				row.removal_reason = "Customer waived the test"
		unit.save()
		self.assertEqual([r.stage for r in unit.qc_stages if r.required], ["_T Assembly", "_T Release"])
		removed = next(r for r in unit.qc_stages if r.stage == "_T Test")
		self.assertEqual(removed.removed_by, frappe.session.user)
		self.assertTrue(removed.removed_on)
		release_row = next(r for r in unit.qc_stages if r.stage == "_T Release")
		self.assertFalse(release_row.removed_by)  # final release stays ticked, nothing removed
		self.assertNotIn("_T Test", get_applicable_stages(WO))
		with self.assertRaisesRegex(frappe.ValidationError, "Required QC"):
			self.make("_T Test", reading=3000, submit=False)
		self.assertEqual(self.status(), "Ready for Release")
		self.make("_T Release")
		self.assertEqual(self.status(), "Released")

	def test_delete_unneeded_drafts_and_unit(self):
		"""Draft inspections and their unit can be deleted despite the Required QC links."""
		self.clear_unit(WO)
		frappe.flags.skip_required_qc = False
		try:
			frappe.get_doc(
				{
					"doctype": "QC Unit",
					"shop": SHOP,
					"product_type": "Power Unit",
					"job_type": "New Build",
					"trulinx_work_order": WO,
					"model": "HPU-30-460-3",
					"company": self.company,
					"relief_setting_psi": 0,
				}
			).insert()
		finally:
			frappe.flags.skip_required_qc = True
		by_stage = {r.stage: r.inspection for r in frappe.get_doc("QC Unit", WO).qc_stages}
		# One unneeded draft: deleting it empties the Draft Inspection link on its row.
		frappe.delete_doc("QC Inspection", by_stage["_T Test"])
		rows = {r.stage: r.inspection for r in frappe.get_doc("QC Unit", WO).qc_stages}
		self.assertIsNone(rows["_T Test"])
		self.assertEqual(rows["_T Assembly"], by_stage["_T Assembly"])
		# A submitted inspection blocks deleting the unit.
		asm = frappe.get_doc("QC Inspection", by_stage["_T Assembly"])
		for row in asm.items:
			row.result = PASS
		asm.inspected_by = self.employee
		asm.append("instruments", {"instrument": "_T-G1"})
		asm.submit()
		with self.assertRaisesRegex(frappe.ValidationError, "Cancel the submitted"):
			frappe.delete_doc("QC Unit", WO)
		# Once cancelled, the unit and all its inspections can be deleted.
		asm.reload()
		asm.cancel()
		frappe.delete_doc("QC Unit", WO)
		self.assertFalse(frappe.db.exists("QC Unit", WO))
		self.assertFalse(frappe.db.exists("QC Inspection", {"qc_unit": WO}))

	def test_shop_prefix_naming(self):
		doc = self.make("_T Assembly", submit=False)
		self.assertTrue(doc.name.startswith("TQA-"))
		self.assertEqual(doc.shop, SHOP)

	def test_stage_from_other_shop_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			self.make("_T Hose Test", submit=False)

	def test_hose_unit_defaults_and_tests(self):
		unit = self.make_hose_unit()
		self.assertEqual(unit.hose_count, 2)
		self.assertEqual(unit.hoses[0].test_pressure_psi, 6000)  # 3000 x multiplier 2
		self.assertEqual(unit.hoses[0].hold_time_min, 10)
		self.assertEqual([s.name for s in get_stages(HOSE_WO)], ["_T Hose Test", "_T Hose Release"])
		good = {
			"crimp_a": 1.0,
			"crimp_b": 1.0,
			"pressure_reached": 6100,
			"hold_actual_min": 10,
			"leak_check": "No Leak",
		}
		bad = dict(good, leak_check="Leak")
		first = self.make("_T Hose Test", unit=HOSE_WO, hose_values={"_TH-1": good, "_TH-2": bad})
		self.assertTrue(first.name.startswith("TQH-"))
		self.assertEqual(first.status, "Rejected")
		nc = frappe.db.get_value(
			"Nonconformance Report", first.non_conformance, ["severity", "details"], as_dict=True
		)
		self.assertEqual(nc.severity, "Critical")
		self.assertIn("_TH-2", nc.details)
		retest = self.make(
			"_T Hose Test",
			unit=HOSE_WO,
			hose_values={"_TH-2": good},
			is_reinspection=1,
			reinspection_of=first.name,
		)
		self.assertEqual([h.hose_tag for h in retest.hose_tests], ["_TH-2"])
		self.assertEqual(retest.status, "Accepted")

	def test_duplicate_hose_tag_rejected(self):
		self.make_hose_unit()
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc(
				{
					"doctype": "QC Unit",
					"shop": HOSE_SHOP,
					"product_type": "Hose Assembly",
					"trulinx_work_order": "_TEST-HOSE-WO-2",
					"model": "HOSE-8",
					"company": self.company,
					"hoses": [{"hose_tag": "_th-1"}],
				}
			).insert()

	def test_repair_named_by_rga_and_release_gate(self):
		unit = frappe.get_doc(
			{
				"doctype": "QC Unit",
				"shop": SHOP,
				"product_type": "Power Unit",
				"job_type": "Repair",
				"rga_number": "_t100",
				"model": "HPU-30-460-3",
				"company": self.company,
				"received_date": frappe.utils.nowdate(),
				"reported_problem": "Noisy pump",
				"relief_setting_psi": 3000,
			}
		).insert()
		self.assertEqual(unit.name, "RGA-_T100")
		self.make("_T Assembly", unit=unit.name)
		self.make("_T Test", unit=unit.name, reading=3000)
		with self.assertRaises(frappe.ValidationError):
			self.make("_T Release", unit=unit.name)  # failure cause, work performed, disposition missing
		frappe.db.set_value(
			"QC Unit",
			unit.name,
			{"failure_cause": "Other", "work_performed": "Replaced pump", "disposition": "Repair"},
		)
		self.make("_T Release", unit=unit.name)
		self.assertEqual(frappe.db.get_value("QC Unit", unit.name, "status"), "Released")

	def test_repair_shop_sets_repair_and_costing(self):
		unit = frappe.get_doc(
			{
				"doctype": "QC Unit",
				"shop": REPAIR_SHOP,
				"product_type": "Component",
				"job_type": "New Build",
				"rga_number": "_t101",
				"model": "MOTOR-1",
				"company": self.company,
				"received_date": frappe.utils.nowdate(),
				"repair_parts": [
					{"qty": 2, "item_description": "Seal kit", "list_price": 50, "multiplier": 0.5}
				],
				"labor_testing_hr": 1,
			}
		).insert()
		self.assertEqual(unit.job_type, "Repair")
		self.assertEqual(unit.name, "RGA-_T101")
		self.assertEqual(unit.repair_parts[0].cost_each, 25)
		self.assertEqual(unit.repair_parts[0].extended_cost, 50)
		self.assertEqual(unit.parts_burden_pct, 5)
		self.assertEqual(unit.labor_sell_price, 125)
		unit.parts_margin_pct = 0
		unit.save()
		self.assertEqual(unit.parts_margin_pct, 0)  # defaults are not re-applied after the first save
		self.assertEqual(unit.parts_sell_price, unit.parts_cost_total)
		unit.parts_margin_pct = 100
		self.assertRaises(frappe.ValidationError, unit.save)

	def test_repair_record_opens_qc_unit_repair_form(self):
		from hse.quality_metrics.repair import make_qc_unit_repair, raise_ncr

		frappe.db.delete("Nonconformance Report", {"ra_number": ("in", ("_T102", "_T103"))})
		rec = frappe.get_doc(
			{
				"doctype": "Nonconformance Report",
				"subject": "_T repair intake",
				"record_type": "Repair",
				"ra_number": " _t102 ",
				"repair_shop": REPAIR_SHOP,
				"repair_model": "MOTOR-2",
				"repair_reported_problem": "Shaft seal leaks",
			}
		).insert()
		self.assertTrue(rec.name.startswith("QA-RP-"))
		self.assertEqual(rec.ra_number, "_T102")
		self.assertEqual(rec.repair_product_type, "Component")
		self.assertFalse(rec.ncr_due_date)  # no NCR target close date on a repair
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc(
				{
					"doctype": "Nonconformance Report",
					"subject": "_T duplicate RA",
					"record_type": "Repair",
					"ra_number": "_T102",
					"repair_model": "MOTOR-2",
				}
			).insert()

		unit = make_qc_unit_repair(rec.name)
		self.assertEqual(unit, "RGA-_T102")
		values = frappe.db.get_value(
			"QC Unit",
			unit,
			["job_type", "repair_record", "model", "reported_problem", "status"],
			as_dict=True,
		)
		self.assertEqual(
			(values.job_type, values.repair_record, values.model, values.reported_problem),
			("Repair", rec.name, "MOTOR-2", "Shaft seal leaks"),
		)
		self.assertNotEqual(values.status, "QC Hold")  # a repair intake is not an open NCR
		rec.reload()
		self.assertEqual(rec.repair_qc_unit, unit)
		self.assertEqual(make_qc_unit_repair(rec.name), unit)  # opens the same form again

		rec.status = "Resolved"
		with self.assertRaises(frappe.ValidationError):
			rec.save()  # the unit is not released yet
		frappe.db.set_value("QC Unit", unit, "status", "Released")
		rec.reload()
		rec.status = "Resolved"
		rec.save()
		self.assertEqual(rec.status, "Resolved")

		# A repair QC Unit entered by hand links to the repair record for its RA Number.
		rec2 = frappe.get_doc(
			{
				"doctype": "Nonconformance Report",
				"subject": "_T repair intake 2",
				"record_type": "Repair",
				"ra_number": "_T103",
				"repair_model": "PUMP-1",
			}
		).insert()
		unit2 = frappe.get_doc(
			{
				"doctype": "QC Unit",
				"shop": REPAIR_SHOP,
				"product_type": "Component",
				"job_type": "Repair",
				"rga_number": "_t103",
				"model": "PUMP-1",
				"company": self.company,
			}
		).insert()
		self.assertEqual(unit2.repair_record, rec2.name)
		self.assertEqual(
			frappe.db.get_value("Nonconformance Report", rec2.name, "repair_qc_unit"), unit2.name
		)

		# The repair finds a nonconformance: a linked NCR puts the repair unit on QC Hold and
		# the repair stays open.
		ncr = raise_ncr(rec2.name, "Customer", "Pump bearing failed from a build defect")
		nc = frappe.get_doc("Nonconformance Report", ncr)
		self.assertEqual(
			(nc.record_type, nc.raised_from_repair, nc.qc_unit, nc.ra_number, nc.source),
			("NCR", rec2.name, unit2.name, "_T103", "Customer"),
		)
		self.assertIn("Pump bearing failed", nc.details)
		self.assertTrue(nc.ncr_due_date)
		rec2.reload()
		self.assertEqual((rec2.repair_ncr, rec2.status), (ncr, "Open"))
		self.assertEqual(frappe.db.get_value("QC Unit", unit2.name, "status"), "QC Hold")

	def test_expired_instrument_blocks_submit(self):
		self.make("_T Assembly")
		with self.assertRaises(frappe.ValidationError):
			self.make("_T Test", reading=3000, instruments=["_T-EXP"])

	def test_single_instrument_fills_readings(self):
		self.make("_T Assembly")
		doc = self.make("_T Test", reading=3000, instruments=["_T-G1"])
		self.assertTrue(all(r.instrument == "_T-G1" for r in doc.items if r.numeric))
		self.assertEqual(str(doc.instruments[0].calibration_due), "2099-12-31")

	def test_two_instruments_need_reading_instrument(self):
		self.make("_T Assembly")
		with self.assertRaises(frappe.ValidationError):
			self.make("_T Test", reading=3000, instruments=["_T-G1", "_T-G2"])
		doc = self.make("_T Test", reading=3000, instruments=["_T-G1", "_T-G2"], submit=False)
		for r in doc.items:
			if r.numeric:
				r.instrument = "_T-G2"
		doc.save()
		doc.submit()
		self.assertEqual(doc.status, "Accepted")

	def test_reading_instrument_added_to_table(self):
		self.make("_T Assembly")
		doc = self.make("_T Test", reading=3000, instruments=["_T-G1"], submit=False)
		for r in doc.items:
			if r.numeric:
				r.instrument = "_T-G2"
		doc.save()
		self.assertEqual(sorted(i.instrument for i in doc.instruments), ["_T-G1", "_T-G2"])

	def test_hose_instruments_picked_by_type(self):
		self.make_hose_unit()
		good = {
			"crimp_a": 1.0,
			"crimp_b": 1.0,
			"pressure_reached": 6100,
			"hold_actual_min": 10,
			"leak_check": "No Leak",
		}
		doc = self.make("_T Hose Test", unit=HOSE_WO, hose_values={"_TH-1": good, "_TH-2": good})
		self.assertTrue(
			all(h.instrument == "_T-G1" and h.crimp_instrument == "_T-CAL" for h in doc.hose_tests)
		)

	def set_pmgs(self, groups, tolerance=None, **kw):
		unit = frappe.get_doc("QC Unit", WO)
		unit.update(kw)
		unit.setting_tolerance_psi = tolerance
		unit.set("pump_motor_groups", groups)
		unit.save()
		return unit

	def test_pmg_tags_and_limit(self):
		unit = self.set_pmgs(
			[{"relief_setting_psi": 3000}, {"pmg_tag": "pilot", "relief_setting_psi": 1000}, {}]
		)
		self.assertEqual([g.pmg_tag for g in unit.pump_motor_groups], ["PMG-1", "PILOT", "PMG-3"])
		self.assertEqual(unit.pmg_count, 3)
		with self.assertRaises(frappe.ValidationError):
			self.set_pmgs([{} for _ in range(11)])
		with self.assertRaises(frappe.ValidationError):
			self.set_pmgs([{"pmg_tag": "A"}, {"pmg_tag": "a"}])

	def test_legacy_motor_fields_copied_to_pmg1(self):
		unit = self.set_pmgs([], motor_hp=30, pump_type="Variable Piston")
		self.assertEqual(len(unit.pump_motor_groups), 1)
		self.assertEqual(unit.pump_motor_groups[0].motor_hp, 30)
		self.assertEqual(unit.pump_motor_groups[0].pump_type, "Variable Piston")
		unit = self.set_pmgs([], motor_hp=0, pump_type="PV270 axial piston")
		self.assertIn("PV270", unit.pump_motor_groups[0].notes)

	def test_pmg_tests_loaded_evaluated_and_failed(self):
		self.set_pmgs(
			[
				{"relief_setting_psi": 3000, "compensator_setting_psi": 2800, "pump_type": "Variable Piston"},
				{"relief_setting_psi": 2500, "pump_type": "Gear"},
			],
			tolerance=50,
		)
		generate_test_procedure(WO)  # QM-165 4.1.4: PMG tests follow the unit's Test Procedure
		frappe.db.set_value("QC Stage", "_T Test", "pmg_test", 1)
		try:
			self.make("_T Assembly")
			doc = self.make("_T Test", reading=3000, submit=False, instruments=PMG_INSTRUMENTS)
			self.set_item_instrument(doc)
			doc.save()
			self.assertEqual([g.pmg_tag for g in doc.pmg_tests], ["PMG-1", "PMG-2"])
			self.assertEqual(doc.tested_by, doc.inspected_by)  # the inspector tests unless changed
			self.assertEqual(doc.pmg_tests[0].compensator_spec, 2800)
			with self.assertRaises(frappe.ValidationError):
				doc.submit()  # PMG entries missing
			doc.reload()
			for g, relief, comp, flow in (
				(doc.pmg_tests[0], 3010, 2790, 40),
				(doc.pmg_tests[1], 2600, 0, 20),
			):
				g.update(
					{
						"nameplate_verified": "Yes",
						"rotation_verified": "Yes",
						"relief_as_set": relief,
						"compensator_as_set": comp,
						"actual_flow_gpm": flow,
					}
				)
			doc.pmg_tests[1].finding = "Relief set high"
			doc.save()
			self.assertEqual([g.result for g in doc.pmg_tests], [PASS, FAIL])
			with self.assertRaises(frappe.ValidationError):
				doc.submit()  # test-run temperatures and sound level missing
			doc.reload()
			doc.pmg_tests[0].update({"fluid_temp_begin_f": 80, "fluid_temp_end_f": 110, "sound_level_db": 78})
			doc.save()
			self.assertEqual(doc.pmg_tests[0].instrument, "_T-G1")
			# QM-400 7.1.5: each test-run reading names its own instrument
			g = doc.pmg_tests[0]
			self.assertEqual(
				(g.flow_instrument, g.temp_instrument, g.sound_instrument), ("_T-FM", "_T-TH", "_T-SL")
			)
			doc.submit()
			self.assertEqual(doc.status, "Rejected")
			self.assertEqual(
				frappe.db.get_value("Nonconformance Report", doc.non_conformance, "severity"), "Critical"
			)
		finally:
			frappe.db.set_value("QC Stage", "_T Test", "pmg_test", 0)

	def test_pmg_rows_get_new_build_limits(self):
		self.set_pmgs(
			[
				{
					"relief_setting_psi": 3000,
					"displacement": 80,
					"displacement_uom": "cc/rev",
					"motor_rpm": 1780,
				}
			],
			env_noise_level="80 dBA",
		)
		row = build_pmg_tests(WO)[0]
		self.assertEqual(row["tolerance_psi"], 90)  # 3% of relief: the unit has no Setting Tolerance
		self.assertAlmostEqual(row["flow_min_gpm"], 35.74, places=2)
		self.assertAlmostEqual(row["flow_max_gpm"], 41.38, places=2)
		self.assertEqual((row["temp_rise_max_f"], row["sound_limit_db"]), (40, 80))
		self.assertNotIn("amps_max", row)  # no Full Load Amps on the group
		frappe.db.set_value("QC Unit", WO, "setting_tolerance_psi", 50)
		self.assertEqual(build_pmg_tests(WO)[0]["tolerance_psi"], 50)
		frappe.db.set_value("QC Unit", WO, "setting_tolerance_psi", 0)
		group = frappe.get_doc("QC Unit", WO).pump_motor_groups[0]
		frappe.db.set_value(
			"QC Pump Motor Group",
			group.name,
			{"motor_fla": 50, "service_factor": 1.15, "case_flow_max_gpm": 2},
		)
		frappe.db.set_value("QC Unit", WO, "job_type", "Repair")
		try:
			repair = build_pmg_tests(WO)[0]
			self.assertNotIn("flow_min_gpm", repair)
			self.assertNotIn("sound_limit_db", repair)
			# QM-165 A.4: a repair is judged against its design data too
			self.assertEqual((repair["amps_max"], repair["case_flow_max_gpm"]), (57.5, 2))
			self.assertEqual(repair["tolerance_psi"], 90)
		finally:
			frappe.db.set_value("QC Unit", WO, "job_type", "New Build")

	def test_unit_values_on_checklist(self):
		# A second template for the stage would make the default ambiguous for other tests, so
		# this one lives only for the test.
		tname = "_T Assembly Unit Values"
		frappe.get_doc(
			{
				"doctype": "QC Inspection Template",
				"template_name": tname,
				"stage": "_T Assembly",
				"quality_procedure": PROC,
				"items": [
					{"check_item": "Fluid", "record_text": 1, "unit_text_field": "fluid"},
					{
						"check_item": "Cleanliness",
						"record_text": 1,
						"unit_text_field": "target_cleanliness",
						"prefill_text_value": 0,
					},
					{"check_item": "Motors", "record_text": 1, "unit_text_field": "pmg_motor_nameplates"},
					{"check_item": "Max pressure hold", "unit_text_field": "max_operating_psi"},
				],
			}
		).insert()
		try:
			self.check_unit_values_on_checklist(tname)
		finally:
			self.clear_unit(WO)
			frappe.delete_doc("QC Inspection Template", tname, force=1)

	def check_unit_values_on_checklist(self, tname):
		self.set_pmgs(
			[{"motor_manufacturer": "Baldor", "motor_serial": "M-77", "motor_hp": 30}],
			fluid="ISO VG 46",
			target_cleanliness="17/15/12",
			max_operating_psi=2500,
		)
		rows = {r["check_item"]: r for r in build_items(tname, WO)}
		self.assertEqual(rows["Fluid"]["text_value"], "ISO VG 46")
		self.assertIn("[Hydraulic Fluid: ISO VG 46]", rows["Fluid"]["criteria"])
		self.assertNotIn("text_value", rows["Cleanliness"])  # measured, so only shown
		self.assertIn("17/15/12", rows["Cleanliness"]["criteria"])
		self.assertEqual(rows["Motors"]["text_value"], "PMG-1: Baldor, SN M-77, 30 HP")
		self.assertIn("2500", rows["Max pressure hold"]["criteria"])

		# A draft made before the unit had a value picks it up on save, until the line is checked.
		frappe.db.set_value("QC Unit", WO, "fluid", None)
		doc = self.make("_T Assembly", submit=False, template=tname)
		fluid = next(r for r in doc.items if r.check_item == "Fluid")
		self.assertFalse(fluid.text_value)
		self.assertIn("blank on the unit", fluid.criteria)
		frappe.db.set_value("QC Unit", WO, "fluid", "ISO VG 32")
		fluid.result = None
		doc.save()
		fluid = next(r for r in doc.items if r.check_item == "Fluid")
		self.assertEqual(fluid.text_value, "ISO VG 32")
		fluid.result = PASS
		doc.save()
		frappe.db.set_value("QC Unit", WO, "fluid", "ISO VG 68")
		doc.reload()
		doc.save()
		self.assertEqual(next(r for r in doc.items if r.check_item == "Fluid").text_value, "ISO VG 32")

	def test_change_order_sends_stage_back(self):
		from hse.shop_qc.utils import get_accepted_by_stage, get_stage_progress

		first = self.make("_T Assembly")
		self.assertEqual(get_accepted_by_stage(WO)["_T Assembly"].name, first.name)

		unit = frappe.get_doc("QC Unit", WO)
		unit.append(
			"change_orders",
			{
				"co_no": "CO-1",
				"source": "Engineering & Design",
				"description": "Move the filter",
				"affected_stages": "_T Assembly",
			},
		)
		unit.save()
		self.assertFalse(unit.change_orders[0].superseded_inspections)  # still pending
		self.assertIn("_T Assembly", get_accepted_by_stage(WO))

		unit.change_orders[0].status = "Approved"
		with self.assertRaisesRegex(frappe.ValidationError, "change review"):
			unit.save()  # ISO 9001 8.3.6: no approval without review results
		unit.reload()
		unit.change_orders[0].review_results = "Filter moved 6 in.; same element, no flow or pressure impact."
		unit.change_orders[0].status = "Approved"
		unit.save()
		co = unit.change_orders[0]
		self.assertEqual(co.change_type, "Design")
		self.assertEqual(co.reviewed_by, frappe.session.user)
		self.assertEqual(co.superseded_inspections, first.name)
		self.assertTrue(co.approved_on)
		self.assertNotIn("_T Assembly", get_accepted_by_stage(WO))
		row = next(r for r in get_stage_progress(WO) if r["stage"] == "_T Assembly")
		self.assertIn("CO-1", row["status"])

		unit.reload()
		unit.change_orders[0].affected_stages = ""
		with self.assertRaises(frappe.ValidationError):
			unit.save()  # approved: stages are locked
		unit.reload()

		second = self.make("_T Assembly")  # the stage can be inspected again
		self.assertEqual(get_accepted_by_stage(WO)["_T Assembly"].name, second.name)

		unit.reload()
		unit.append(
			"change_orders",
			{"co_no": "CO-2", "source": "Customer", "description": "x", "affected_stages": "No Such Stage"},
		)
		with self.assertRaises(frappe.ValidationError):
			unit.save()

	def test_change_review_rules(self):
		"""ISO 9001 8.3.6 / 8.5.6: impacts need actions, customer changes need sign-off, and the
		review record is frozen once approved."""
		unit = frappe.get_doc("QC Unit", WO)
		unit.append(
			"change_orders",
			{
				"co_no": "CO-R1",
				"source": "Customer",
				"description": "Customer wants a larger reservoir",
				"impact_function": 1,
				"review_results": "Reservoir 40 to 60 gal; frame and lifting lugs re-checked.",
				"status": "Approved",
			},
		)
		with self.assertRaisesRegex(frappe.ValidationError, "Actions Required.*Approval Reference"):
			unit.save()
		unit.reload()
		unit.append(
			"change_orders",
			{
				"co_no": "CO-R1",
				"source": "Customer",
				"description": "Customer wants a larger reservoir",
				"impact_function": 1,
				"review_results": "Reservoir 40 to 60 gal; frame and lifting lugs re-checked.",
				"actions_required": "Update drawing to Rev C; revise BOM; re-run level switch check.",
				"approval_reference": "Signed CO from customer 2026-11-20",
				"status": "Approved",
			},
		)
		unit.save()
		co = unit.change_orders[0]
		self.assertTrue(co.approved_by and co.reviewed_by)
		self.assertFalse(co.actions_complete)

		unit.reload()
		unit.change_orders[0].review_results = "Rewritten after approval"
		with self.assertRaises(frappe.ValidationError):
			unit.save()  # approved: the review record is locked
		unit.reload()

		unit.change_orders[0].actions_complete = 1
		unit.save()
		self.assertEqual(unit.change_orders[0].actions_verified_by, frappe.session.user)

		unit.change_orders[0].status = "Pending"  # withdrawing approval reopens the actions
		unit.save()
		self.assertFalse(unit.change_orders[0].actions_complete)
		self.assertFalse(unit.change_orders[0].actions_verified_by)

	def test_production_change_type_from_source(self):
		unit = frappe.get_doc("QC Unit", WO)
		unit.append(
			"change_orders",
			{"co_no": "CO-P1", "source": "Production", "description": "Substitute equivalent fitting"},
		)
		unit.save()
		self.assertEqual(unit.change_orders[0].change_type, "Production")

	def test_open_change_order_blocks_release(self):
		from hse.shop_qc.change_control import open_change_orders

		self.make("_T Assembly")
		self.make("_T Test", reading=3000)
		unit = frappe.get_doc("QC Unit", WO)
		unit.append(
			"change_orders",
			{
				"co_no": "CO-B1",
				"source": "Engineering & Design",
				"description": "Change relief cartridge",
				"impact_function": 1,
			},
		)
		unit.save()
		self.assertEqual(open_change_orders(WO), ["CO-B1 (pending approval)"])
		release = self.make("_T Release", submit=False)
		with self.assertRaisesRegex(frappe.ValidationError, "open change orders"):
			release.submit()

		unit.reload()
		row = unit.change_orders[0]
		row.review_results = "Same cartridge family, setting unchanged at 3000 psi."
		row.actions_required = "Update valve settings sheet; record new part on BOM."
		row.status = "Approved"
		unit.save()
		self.assertEqual(open_change_orders(WO), ["CO-B1 (actions not complete)"])
		release.reload()
		with self.assertRaisesRegex(frappe.ValidationError, "open change orders"):
			release.submit()

		unit.reload()
		unit.change_orders[0].actions_complete = 1
		unit.save()
		self.assertEqual(open_change_orders(WO), [])
		release.reload()
		release.submit()
		self.assertEqual(self.status(), "Released")

	def test_design_safety_change_needs_three_signoffs(self):
		"""QM-165 4.13.3: a design change affecting pressure rating or safety stays Pending until the
		Quality Manager, the Production Manager and the Design team have each signed off."""
		from hse.shop_qc.doctype.qc_unit.qc_unit import sign_off_change_order

		def user_with(email, role):
			if not frappe.db.exists("User", email):
				frappe.get_doc(
					{
						"doctype": "User",
						"email": email,
						"first_name": role,
						"send_welcome_email": 0,
						"roles": [{"role": role}],
					}
				).insert(ignore_permissions=True)
			return email

		pm = user_with("_t_production_manager@example.com", "Production Manager")
		design = user_with("_t_design_team@example.com", "Design Team")
		unit = frappe.get_doc("QC Unit", WO)
		unit.append(
			"change_orders",
			{
				"co_no": "CO-S1",
				"source": "Engineering & Design",
				"description": "Raise relief setting to 3200 psi",
				"impact_safety": 1,
				"review_results": "Pressure rating of manifold confirmed at 5000 psi.",
				"actions_required": "Update valve settings sheet.",
			},
		)
		unit.save()
		self.assertEqual(sign_off_change_order(WO, "CO-S1"), "Pending")  # Quality (Administrator)
		self.assertEqual(sign_off_change_order(WO, "CO-S1"), "Pending")  # same person: no second function
		frappe.set_user(design)
		try:
			self.assertEqual(sign_off_change_order(WO, "CO-S1"), "Pending")
		finally:
			frappe.set_user("Administrator")
		frappe.set_user(pm)
		try:
			self.assertEqual(sign_off_change_order(WO, "CO-S1"), "Approved")
		finally:
			frappe.set_user("Administrator")
		row = frappe.get_doc("QC Unit", WO).change_orders[0]
		self.assertEqual(
			(row.approval_quality_by, row.approval_operations_by, row.approval_design_by),
			("Administrator", pm, design),
		)

	def test_bom_revision_change_needs_rerelease(self):
		"""QM-165 4.12.2: a BOM change after release needs a new BOM Rev and a re-release."""
		frappe.db.set_value("QC Unit", WO, {"drawing_rev": "D-100 Rev A", "bom_rev": "R0"})
		frappe.db.set_value("QC Stage", "_T Assembly", "requires_build_package", 1)
		self.addCleanup(frappe.db.set_value, "QC Stage", "_T Assembly", "requires_build_package", 0)
		unit = frappe.get_doc("QC Unit", WO)
		unit.build_package_released = 1
		unit.save()
		self.assertEqual(unit.build_package_bom_rev, "R0")
		for name in frappe.get_all("QC Inspection", {"qc_unit": WO, "docstatus": 0}, pluck="name"):
			frappe.delete_doc("QC Inspection", name, force=1)
		frappe.db.set_value("QC Unit", WO, "bom_rev", "R1")
		with self.assertRaisesRegex(frappe.ValidationError, "BOM"):
			self.make("_T Assembly")
		unit.reload()
		unit.build_package_bom_rev = "R1"
		unit.save()  # re-release at R1
		for name in frappe.get_all("QC Inspection", {"qc_unit": WO, "docstatus": 0}, pluck="name"):
			frappe.delete_doc("QC Inspection", name, force=1)
		self.assertEqual(self.make("_T Assembly").status, "Accepted")

	def test_failed_reinspection_keeps_rework_open(self):
		"""QM-165 4.6.8: a failed re-inspection stays on the same Rework; the second failure clears
		the NCR Criteria Evaluation so the Quality Manager answers it again."""
		self.make("_T Assembly")
		bad = self.make("_T Test", reading=3200)
		rw = bad.non_conformance
		frappe.db.set_value("Nonconformance Report", rw, dict(EVAL_NO))
		again = self.make("_T Test", reading=3200, is_reinspection=1, reinspection_of=bad.name)
		self.assertEqual(again.non_conformance, rw)
		self.assertEqual(frappe.db.count("Nonconformance Report", {"qc_unit": WO, "status": "Open"}), 1)
		doc = frappe.get_doc("Nonconformance Report", rw)
		self.assertEqual(doc.failed_reinspections, 1)
		self.assertTrue(all(doc.get(f) for f in EVAL_NO))  # first repeat: evaluation kept
		third = self.make("_T Test", reading=3200, is_reinspection=1, reinspection_of=again.name)
		self.assertEqual(third.non_conformance, rw)
		doc.reload()
		self.assertEqual(doc.failed_reinspections, 2)
		answers = frappe.db.get_value("Nonconformance Report", rw, list(EVAL_NO), as_dict=True)
		history = frappe.get_all(
			"Comment",
			filters={"reference_doctype": "Nonconformance Report", "reference_name": rw},
			pluck="content",
			order_by="creation asc",
		)
		self.assertFalse(any(answers.values()), f"second failure: evaluate again. {answers} {history}")
		# Cancelling a failed re-inspection leaves the shared Rework open.
		third.cancel_reason = "Wrong gauge"
		frappe.db.set_value("QC Inspection", third.name, "cancel_reason", "Wrong gauge")
		third.reload()
		third.cancel()
		self.assertEqual(frappe.db.get_value("Nonconformance Report", rw, "status"), "Open")

	def test_rework_sends_accepted_stage_back(self):
		"""QM-165 4.6.8: the Quality Manager lists Accepted stages the rework disturbs; they must be
		inspected again."""
		from hse.shop_qc.utils import get_accepted_by_stage

		first = self.make("_T Assembly")
		bad = self.make("_T Test", reading=3200)
		rw = frappe.get_doc("Nonconformance Report", bad.non_conformance)
		rw.reinspect_stages = "_T Assembly"
		rw.save()
		self.assertEqual(rw.superseded_inspections, first.name)
		self.assertNotIn("_T Assembly", get_accepted_by_stage(WO))
		rw.reinspect_stages = "No Such Stage"
		with self.assertRaises(frappe.ValidationError):
			rw.save()

	def test_severity_scale_and_change(self):
		"""QM-165 4.6.2: High when the customer or ship date is affected; only the Quality Manager
		changes the severity, with a reason."""
		from hse.quality_metrics.rework import escalate_to_ncr

		self.make("_T Assembly")
		bad = self.make("_T Test", reading=3010, results={"Visual": FAIL})  # not critical
		ncr = escalate_to_ncr(bad.non_conformance, ["crit_customer_safety"], "Ship date at risk")
		nc = frappe.get_doc("Nonconformance Report", ncr)
		self.assertEqual(nc.severity, "High")
		nc.severity = "Medium"
		with self.assertRaisesRegex(frappe.ValidationError, "Severity Change Reason"):
			nc.save()
		nc.reload()
		nc.update({"severity": "Critical", "severity_change_reason": "Leak found at the fitting"})
		nc.save()
		self.assertEqual(nc.severity, "Critical")

	def test_manual_unit_shipped_or_cancelled(self):
		"""QM-165 4.1.1: the Production Manager sets Shipped or Cancelled on a manual unit."""
		from hse.shop_qc.manual_units import set_manual_unit_status

		frappe.db.set_value("QC Unit", WO, "sync_source", "TrulinX")
		with self.assertRaisesRegex(frappe.ValidationError, "TrulinX"):
			set_manual_unit_status(WO, "Cancelled", frappe.utils.nowdate(), "Order cancelled")
		frappe.db.set_value("QC Unit", WO, "sync_source", "Manual")
		with self.assertRaisesRegex(frappe.ValidationError, "Released"):
			set_manual_unit_status(WO, "Shipped", frappe.utils.nowdate(), "Delivered to stock")
		self.assertEqual(
			set_manual_unit_status(WO, "Cancelled", frappe.utils.nowdate(), "Internal build scrapped"),
			"Cancelled",
		)

	def test_inspector_skill_required_on_release_stages(self):
		"""QM-165 4.9.2: with Require Inspector Skill, final release and pressure test stages name a skill."""
		shop = frappe.get_doc("Build Shop", SHOP)
		shop.require_inspector_skill = 1
		with self.assertRaisesRegex(frappe.ValidationError, "_T Release"):
			shop.save()  # its release stage has no skill yet
		frappe.db.set_value("Build Shop", SHOP, "require_inspector_skill", 1)
		self.addCleanup(frappe.db.set_value, "Build Shop", SHOP, "require_inspector_skill", 0)
		with self.assertRaisesRegex(frappe.ValidationError, "Inspector Skill"):
			frappe.get_doc("QC Stage", "_T Release").save()
		self.make("_T Assembly")
		self.make("_T Test", reading=3000)
		with self.assertRaisesRegex(frappe.ValidationError, "Inspector Skill"):
			self.make("_T Release")

	def test_required_documents_need_file_path(self):
		"""QM-165 4.3.2: Required documents are on the shared drive (File Path) before release."""
		unit = frappe.get_doc("QC Unit", WO)
		unit.construction_documents[0].required = "Yes"
		unit.save()
		self.make("_T Assembly")
		self.make("_T Test", reading=3000)
		release = self.make("_T Release", submit=False)
		with self.assertRaisesRegex(frappe.ValidationError, "File Path"):
			release.submit()
		unit.reload()
		unit.construction_documents[0].file_path = "M:\\Jobs\\_T\\drawings.pdf"
		unit.save()
		release.reload()
		release.submit()
		self.assertEqual(self.status(), "Released")

	def test_scrap_needs_customer_authorization(self):
		"""QM-165 4.4.6: scrapping a customer's unit needs their written authorization."""
		unit = frappe.get_doc(
			{
				"doctype": "QC Unit",
				"shop": SHOP,
				"product_type": "Power Unit",
				"job_type": "Repair",
				"rga_number": "_t101",
				"model": "HPU-30-460-3",
				"company": self.company,
				"received_date": frappe.utils.nowdate(),
				"reported_problem": "Cracked reservoir",
				"relief_setting_psi": 3000,
			}
		).insert()
		self.make("_T Assembly", unit=unit.name)
		self.make("_T Test", unit=unit.name, reading=3000)
		frappe.db.set_value(
			"QC Unit",
			unit.name,
			{"failure_cause": "Other", "work_performed": "Not repaired", "disposition": "Scrap"},
		)
		with self.assertRaisesRegex(frappe.ValidationError, "Scrap Authorization"):
			self.make("_T Release", unit=unit.name)
		frappe.db.set_value("QC Unit", unit.name, "scrap_authorization", "/files/_t_scrap_ok.pdf")
		self.make("_T Release", unit=unit.name)
		self.assertEqual(frappe.db.get_value("QC Unit", unit.name, "status"), "Released")

	def test_feedback_due_after_shipment(self):
		"""QM-165 4.10.1: PM / Sales calls the customer 30 days after shipment."""
		from hse.shop_qc.manual_units import set_manual_unit_status

		self.make("_T Assembly")
		self.make("_T Test", reading=3000)
		self.make("_T Release")
		frappe.db.set_value("QC Unit", WO, "sync_source", "Manual")
		set_manual_unit_status(WO, "Shipped", "2026-12-01", "Delivered")
		self.assertEqual(str(frappe.db.get_value("QC Unit", WO, "feedback_due")), "2026-12-31")

	def test_not_on_bom_part_raises_change_order(self):
		"""QM-165 4.16.1: a part not on the BOM is a BOM error with a Pending change order."""
		from hse.shop_qc.change_control import open_change_orders

		asm = self.make("_T Assembly", submit=False)
		asm.append(
			"missing_parts",
			{"item_description": "Return filter", "part_number": "_T-RF-1", "qty": 1, "reason": "Not on BOM"},
		)
		asm.save()
		unit = frappe.get_doc("QC Unit", WO)
		self.assertEqual(unit.missing_parts[0].change_order, "BOM-01")
		row = unit.change_orders[0]
		self.assertEqual((row.co_no, row.status, row.source), ("BOM-01", "Pending", "Engineering & Design"))
		self.assertIn("_T-RF-1", row.description)
		unit.append(
			"missing_parts",
			{"item_description": "Gauge snubber", "part_number": "_T-GS-1", "qty": 1, "reason": "Not on BOM"},
		)
		unit.save()
		self.assertEqual([r.co_no for r in unit.change_orders], ["BOM-01", "BOM-02"])
		self.assertEqual(unit.missing_parts[1].change_order, "BOM-02")
		unit.save()  # no duplicates on a later save
		self.assertEqual(len(unit.change_orders), 2)
		self.assertEqual(open_change_orders(WO), ["BOM-01 (pending approval)", "BOM-02 (pending approval)"])

	def test_cancelled_unit_disposition_closes_records(self):
		"""QM-165 A.1: a cancelled unit's open Rework closes once its product disposition is recorded."""
		asm = self.make("_T Assembly", submit=False)
		asm.append(
			"missing_parts",
			{"item_description": "Relief valve", "part_number": "_T-RV-1", "qty": 1, "reason": "Missing"},
		)
		asm.save()
		rw = frappe.db.get_value(
			"QC Missing Part", {"parenttype": "QC Unit", "parent": WO}, "non_conformance"
		)
		unit = frappe.get_doc("QC Unit", WO)
		unit.cancelled_disposition = "Scrap"
		with self.assertRaisesRegex(frappe.ValidationError, "Cancelled unit"):
			unit.save()  # only on a Cancelled unit
		frappe.db.set_value("QC Unit", WO, "status", "Cancelled")
		nc = frappe.get_doc("Nonconformance Report", rw)
		nc.update({"status": "Resolved", "rw_quality_verification": "Accept", **EVAL_NO})
		with self.assertRaisesRegex(frappe.ValidationError, "Cancelled Unit Disposition"):
			nc.save()
		unit = frappe.get_doc("QC Unit", WO)
		unit.cancelled_disposition = "Return to Stock"
		unit.cancelled_disposition_notes = "Frame and pump returned to stock"
		unit.save()
		self.assertEqual(unit.cancelled_disposition_by, frappe.session.user)
		nc = frappe.get_doc("Nonconformance Report", rw)
		nc.update({"status": "Resolved", "rw_quality_verification": "Accept", **EVAL_NO})
		nc.save()  # the part was never found; the disposition closes it
		self.assertEqual(frappe.db.get_value("Nonconformance Report", rw, "status"), "Resolved")

	def test_customer_spec_review_and_witness(self):
		"""QM-165 4.1.4 and 4.2.10: customer crimp values are reviewed, and an F.A.T. test records
		its witnesses or the customer's waiver."""
		unit = self.make_hose_unit()
		unit.hoses[0].update(
			{
				"spec_basis": "Customer Spec",
				"spec_reference": "CUST-HS-100 Rev C",
				"customer_crimp_diameter": 1.0,
			}
		)
		unit.save()
		self.assertEqual(unit.hoses[0].customer_spec_reviewed, 0)
		good = {
			"crimp_a": 1.0,
			"crimp_b": 1.0,
			"pressure_reached": 6100,
			"hold_actual_min": 10,
			"leak_check": "No Leak",
		}
		test = self.make(
			"_T Hose Test", unit=HOSE_WO, submit=False, hose_values={"_TH-1": good, "_TH-2": good}
		)
		with self.assertRaisesRegex(frappe.ValidationError, "_TH-1"):
			test.submit()
		unit.reload()
		unit.hoses[0].customer_spec_reviewed = 1
		unit.save()
		self.assertEqual(unit.hoses[0].customer_spec_reviewed_by, frappe.session.user)
		unit.hoses[0].customer_crimp_diameter = 1.005
		unit.save()
		self.assertEqual(unit.hoses[0].customer_spec_reviewed, 0)  # changed values: review again
		unit.hoses[0].customer_spec_reviewed = 1
		unit.save()

		frappe.db.set_value("QC Unit", HOSE_WO, "test_operational", 1)
		test.reload()
		with self.assertRaisesRegex(frappe.ValidationError, "Witness"):
			test.submit()
		test.reload()
		test.update({"witnessed_by": "J. Smith, customer QA", "test_report": "/files/_t_fat_signed.pdf"})
		test.save()
		test.submit()
		self.assertEqual(test.status, "Accepted")

	def test_inspected_by_is_the_submitter(self):
		"""QM-165 4.2.11: Inspected By is the person submitting; the Quality Manager or Production
		Manager may submit for someone else with a reason."""
		from unittest.mock import patch

		other = frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": "_Test Other Inspector",
				"gender": ensure_gender(),
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2020-01-01",
				"company": self.company,
				"status": "Active",
			}
		).insert()
		doc = self.make("_T Assembly", submit=False, inspected_by=other.name)
		with patch("frappe.get_roles", return_value=["Manufacturing User"]):
			with self.assertRaisesRegex(frappe.ValidationError, "own login"):
				doc.submit()
		doc.reload()
		with self.assertRaisesRegex(frappe.ValidationError, "reason"):
			doc.submit()  # Administrator holds System Manager: allowed, but only with a reason
		doc.reload()
		doc.entered_for_reason = "Paper checklist entered after an IMS outage"
		doc.save()
		doc.submit()
		self.assertEqual(doc.submitted_by, frappe.session.user)
		own = self.make("_T Test", reading=3000)  # own Employee record: no reason needed
		self.assertFalse(own.entered_for_reason)
		self.assertNotIn("signature", [f.fieldname for f in frappe.get_meta("QC Inspection").fields])

	def test_compensator_judged_on_its_own_tolerance(self):
		self.set_pmgs([{"relief_setting_psi": 3000, "compensator_setting_psi": 2000}])
		row = build_pmg_tests(WO)[0]
		self.assertEqual((row["tolerance_psi"], row["compensator_tolerance_psi"]), (90, 60))
		g = frappe._dict(
			row,
			nameplate_verified="Yes",
			rotation_verified="Yes",
			relief_as_set=3000,
			compensator_as_set=2070,
			actual_flow_gpm=1,
		)
		g.flow_min_gpm = g.flow_max_gpm = 0
		self.assertEqual(evaluate_pmg(g), FAIL)  # 70 psi off: inside 90, outside 60
		self.assertEqual(evaluate_pmg(frappe._dict(g, compensator_as_set=2050)), PASS)

	def test_build_package_gate(self):
		frappe.db.set_value("QC Unit", WO, "drawing_rev", "D-100 Rev A")
		for stage in ("_T Assembly", "_T Test"):
			frappe.db.set_value("QC Stage", stage, "requires_build_package", 1)
		try:
			with self.assertRaises(frappe.ValidationError):
				self.make("_T Assembly")  # not released to the floor
			unit = frappe.get_doc("QC Unit", WO)
			unit.build_package_released = 1
			unit.save()
			self.assertEqual(unit.build_package_drawing_rev, "D-100 Rev A")
			self.assertEqual(unit.build_package_released_by, frappe.session.user)
			first = frappe.get_all("QC Inspection", {"qc_unit": WO, "docstatus": 0}, pluck="name")
			for name in first:
				frappe.delete_doc("QC Inspection", name, force=1)
			done = self.make("_T Assembly")
			self.assertEqual(done.drawing_rev, "D-100 Rev A")
			frappe.db.set_value("QC Unit", WO, "drawing_rev", "D-100 Rev B")
			with self.assertRaises(frappe.ValidationError):
				self.make("_T Test", reading=3000)  # package superseded by Rev B
		finally:
			for stage in ("_T Assembly", "_T Test"):
				frappe.db.set_value("QC Stage", stage, "requires_build_package", 0)

	def test_cross_functional_release(self):
		from hse.shop_qc.release import (
			ACCOUNTING,
			OPERATIONS,
			PM_SALES,
			RELEASE_FUNCTIONS,
			confirm_release,
			withdraw_release_confirmation,
		)

		frappe.db.set_value("Build Shop", SHOP, "cross_functional_release", 1)
		frappe.clear_document_cache("Build Shop", SHOP)
		try:
			unit = frappe.get_doc("QC Unit", WO)
			unit.save()
			self.assertEqual([r.function for r in unit.release_confirmations], list(RELEASE_FUNCTIONS))
			unit.release_confirmations[0].confirmed_on = frappe.utils.now_datetime()
			with self.assertRaises(frappe.ValidationError):
				unit.save()  # rows change through confirm_release only
			self.make("_T Assembly")
			self.make("_T Test", reading=3000)
			with self.assertRaises(frappe.ValidationError):
				confirm_release(WO, OPERATIONS)  # QM-165 4.3.5: not before the final release inspection
			self.make("_T Release")
			self.assertEqual(self.status(), "Ready for Release")  # Quality alone is not release
			confirm_release(WO, PM_SALES)
			with self.assertRaises(frappe.ValidationError):
				confirm_release(WO, OPERATIONS)  # Accounting has not confirmed
			confirm_release(WO, ACCOUNTING, note="No billing hold")
			self.assertEqual(self.status(), "Ready for Release")
			confirm_release(WO, OPERATIONS)
			self.assertEqual(self.status(), "Released")
			# QM-165 4.3.6: Released By is whoever gave the Operations release.
			self.assertEqual(frappe.db.get_value("QC Unit", WO, "released_by"), frappe.session.user)
			# Another function withdrawing also withdraws Operations, which must confirm again last.
			withdraw_release_confirmation(WO, ACCOUNTING, reason="Customer credit hold")
			self.assertEqual(self.status(), "Ready for Release")
			unit = frappe.get_doc("QC Unit", WO)
			ops = next(r for r in unit.release_confirmations if r.function == OPERATIONS)
			self.assertFalse(ops.confirmed_on)
			confirm_release(WO, ACCOUNTING, note="Hold lifted")
			self.assertEqual(self.status(), "Ready for Release")
			confirm_release(WO, OPERATIONS)
			self.assertEqual(self.status(), "Released")
		finally:
			frappe.db.set_value("Build Shop", SHOP, "cross_functional_release", 0)
			frappe.clear_document_cache("Build Shop", SHOP)

	def test_raise_rework_or_ncr_outside_inspection(self):
		"""QM-165 4.6.14: the Quality Manager raises a Rework or NCR on the unit itself; after
		shipment only an NCR, and the unit stays Shipped."""
		from hse.shop_qc.nonconformance import raise_on_unit

		name = raise_on_unit(WO, "Rework", "Paint damage on the frame found during assembly")
		rw = frappe.db.get_value(
			"Nonconformance Report", name, ["record_type", "qc_unit", "qc_inspection"], as_dict=True
		)
		self.assertTrue(name.startswith("QA-RW-"))
		self.assertEqual((rw.record_type, rw.qc_unit, rw.qc_inspection), ("Rework", WO, None))
		self.assertEqual(self.status(), "QC Hold")
		frappe.db.set_value("QC Unit", WO, "status", "Shipped")
		with self.assertRaisesRegex(frappe.ValidationError, "NCR"):
			raise_on_unit(WO, "Rework", "Leak reported by the customer")
		ncr = raise_on_unit(WO, "NCR", "Leak reported by the customer", severity="High")
		nc = frappe.db.get_value("Nonconformance Report", ncr, ["record_type", "source"], as_dict=True)
		self.assertEqual((nc.record_type, nc.source), ("NCR", "Customer"))
		self.assertEqual(self.status(), "Shipped")

	def test_release_concession(self):
		"""QM-165 4.3.8: Quality and Operations approve (two different people), the customer's
		approval is attached when needed, and changing the concession clears the approvals."""
		from hse.shop_qc import release

		unit = frappe.get_doc("QC Unit", WO)
		with self.assertRaises(frappe.ValidationError):
			release.approve_release_concession(WO, "Quality")  # no open items yet
		unit.concession_open_items = "Final paint touch-up at site by 12/20"
		unit.concession_customer_approval_needed = 1
		unit.save()
		release.approve_release_concession(WO, "Quality")
		with self.assertRaisesRegex(frappe.ValidationError, "two different people"):
			release.approve_release_concession(WO, "Operations")
		frappe.db.set_value(
			"QC Unit",
			WO,
			{"concession_operations_by": "Guest", "concession_operations_on": frappe.utils.now()},
		)
		unit.reload()
		unit.save()
		self.assertEqual(unit.concession_approved, 0)  # customer approval not attached
		unit.concession_customer_approval = "/files/_t_customer_ok.pdf"
		unit.save()
		self.assertEqual(unit.concession_approved, 0)  # changing the concession cleared the approvals
		self.assertFalse(unit.concession_quality_by)
		unit.concession_quality_by = "Administrator"
		with self.assertRaisesRegex(frappe.ValidationError, "Release Concession buttons"):
			unit.save()

	def test_welding_two_tiers(self):
		from hse.shop_qc.doctype.qc_inspection.qc_inspection import unit_text_value

		frappe.db.set_value("QC Stage", "_T Assembly", "weld_record", 1)
		frappe.db.set_value("QC Stage", "_T Test", "weld_record", 1)
		try:
			with self.assertRaises(frappe.ValidationError):
				self.make("_T Assembly")  # Welding Standard must be decided
			self.drop_drafts()
			unit = frappe.get_doc("QC Unit", WO)
			unit.welding_standard = "PSIF Workmanship (no code)"
			unit.weld_performance_code = "AWS D1.1"
			with self.assertRaises(frappe.ValidationError):
				unit.save()  # a code with no one requiring it
			unit.reload()
			unit.welding_standard = "PSIF Workmanship (no code)"
			unit.save()
			self.assertEqual(unit_text_value(unit, "welding_standard"), "PSIF Welding Workmanship Standard")
			with self.assertRaises(frappe.ValidationError):
				self.make("_T Assembly")  # no welders listed
			self.drop_drafts()
			unit.reload()
			unit.append(
				"welders",
				{
					"employee": self.employee,
					"material_group": "Carbon Steel",
					"welding_process": "GMAW (MIG)",
				},
			)
			unit.save()
			# Welding Workmanship Standard 4.9: the inspector did not make the welds.
			with self.assertRaisesRegex(frappe.ValidationError, "independent weld inspection"):
				self.make("_T Assembly")
			self.drop_drafts()
			unit.reload()
			unit.welders[0].employee = self.welder()
			unit.save()
			with self.assertRaisesRegex(frappe.ValidationError, "filler metal"):
				self.make("_T Assembly")  # material group, process and filler on every row
			self.drop_drafts()
			unit.reload()
			unit.welders[0].filler_metal = "ER70S-6"
			unit.save()
			self.assertTrue(unit.welders[0].employee_name)
			self.make("_T Assembly")  # workmanship: no heat numbers or MTRs needed

			unit.reload()
			unit.welding_standard = "Required by Customer"
			with self.assertRaises(frappe.ValidationError):
				unit.save()  # the code itself is required
			unit.reload()
			unit.update({"welding_standard": "Required by Customer", "weld_performance_code": "AWS D1.1"})
			unit.save()
			self.assertEqual(unit_text_value(unit, "welding_standard"), "AWS D1.1 (required by customer)")
			mtr = next(r for r in unit.quality_documents if r.document == "Material Test Reports")
			self.assertEqual(mtr.required, "Yes")
			with self.assertRaises(frappe.ValidationError):
				self.make("_T Test", reading=3000)  # code work: traceable material required
			self.drop_drafts()
			unit.reload()
			unit.append("material_traceability", {"part_number": "A36 plate", "heat_lot_no": "h123"})
			unit.save()
			self.assertEqual(unit.material_traceability[0].heat_lot_no, "H123")
			with self.assertRaises(frappe.ValidationError):
				self.make("_T Test", reading=3000)  # MTR not attached
			self.drop_drafts()
			unit.reload()
			unit.material_traceability[0].mtr = "/files/_t_mtr.pdf"
			unit.save()
			self.make("_T Test", reading=3000)
		finally:
			for stage in ("_T Assembly", "_T Test"):
				frappe.db.set_value("QC Stage", stage, "weld_record", 0)

	def welder(self):
		name = frappe.db.get_value("Employee", {"first_name": "_Test Welder"}, "name")
		if name:
			return name
		return (
			frappe.get_doc(
				{
					"doctype": "Employee",
					"first_name": "_Test Welder",
					"gender": ensure_gender(),
					"date_of_birth": "1990-01-01",
					"date_of_joining": "2020-01-01",
					"company": self.company,
					"status": "Active",
				}
			)
			.insert()
			.name
		)

	def drop_drafts(self):
		for name in frappe.get_all("QC Inspection", {"qc_unit": WO, "docstatus": 0}, pluck="name"):
			frappe.delete_doc("QC Inspection", name, force=1)

	def test_template_revision_control(self):
		tname = "_T Revision Template"
		if frappe.db.exists("QC Inspection Template", tname):
			frappe.delete_doc("QC Inspection Template", tname, force=1)
		doc = frappe.get_doc(
			{
				"doctype": "QC Inspection Template",
				"template_name": tname,
				"stage": "_T Assembly",
				"quality_procedure": PROC,
				"disabled": 1,
				"items": [{"check_item": "Visual", "criteria": "OK"}],
			}
		).insert()
		try:
			self.assertEqual(doc.revision, 1)
			doc.instructions = "Wording only"
			doc.save()
			self.assertEqual(doc.revision, 1)  # no checklist change, no new revision
			doc.items[0].criteria = "No damage"
			with self.assertRaises(frappe.ValidationError):
				doc.save()  # needs a change summary
			doc.reload()
			doc.items[0].criteria = "No damage"
			doc.change_summary = "Tightened visual criteria"
			doc.save()
			self.assertEqual(doc.revision, 2)
			self.assertEqual(doc.approved_by, frappe.session.user)
		finally:
			frappe.delete_doc("QC Inspection Template", tname, force=1)

	def test_out_of_tolerance_calibration_opens_ncr(self):
		iid = "_T-OOT"
		if frappe.db.exists("Measuring Instrument", iid):
			frappe.delete_doc("Measuring Instrument", iid, force=1)
		inst = frappe.get_doc(
			{
				"doctype": "Measuring Instrument",
				"instrument_id": iid,
				"instrument_type": "Pressure Gauge",
				"calibration_required": 1,
				"calibration_interval_months": 12,
				"calibrations": [
					{
						"calibration_date": "2026-01-05",
						"as_found": "In Tolerance",
						"as_left": "In Tolerance",
						"certificate_location": " \\\\psif-fs\\Quality\\Calibration\\_T-OOT\\2026-01-05.pdf ",
					}
				],
			}
		).insert()
		ncr = None
		try:
			self.assertEqual(str(inst.last_calibrated), "2026-01-05")
			self.assertEqual(str(inst.calibration_due), "2027-01-05")
			self.assertTrue(inst.calibration_certificate_location.endswith("2026-01-05.pdf"))
			used = self.make("_T Assembly", instruments=[iid])
			inst.append(
				"calibrations",
				{
					"calibration_date": frappe.utils.nowdate(),
					"as_found": "Out of Tolerance",
					"as_left": "Adjusted to Tolerance",
				},
			)
			inst.save()
			ncr = frappe.db.get_value(
				"Measuring Instrument Calibration",
				{"parent": iid, "as_found": "Out of Tolerance"},
				"impact_ncr",
			)
			self.assertTrue(ncr)
			self.assertIn(used.name, frappe.db.get_value("Nonconformance Report", ncr, "details"))
			self.assertEqual(frappe.db.get_value("Nonconformance Report", ncr, "source"), "Calibration")
		finally:
			self.clear_unit(WO)
			if ncr:
				frappe.delete_doc("Nonconformance Report", ncr, force=1)
			frappe.delete_doc("Measuring Instrument", iid, force=1)

	def test_unit_order_documents_and_theoretical_flow(self):
		unit = self.set_pmgs([{"displacement": 80, "displacement_uom": "cc/rev", "motor_rpm": 1780}])
		self.assertEqual(len(unit.construction_documents), 18)
		self.assertEqual(len(unit.quality_documents), 10)
		self.assertAlmostEqual(unit.pump_motor_groups[0].design_flow_gpm, 37.62, places=2)
		unit.append("circuit_devices", {"pmg_tag": "PMG-9", "description": "PRV"})
		with self.assertRaises(frappe.ValidationError):
			unit.save()

	def test_circuit_devices_accumulators_and_proof(self):
		unit = self.set_pmgs([{"relief_setting_psi": 3000}], tolerance=50)
		unit.append(
			"circuit_devices", {"pmg_tag": "pmg-1", "description": "PRV-1", "design_setting": "1500 psi"}
		)
		unit.append("accumulators", {"pmg_tag": "PMG-1", "description": "ACC-1", "precharge_psi": 1000})
		unit.append("proof_test_items", {"description": "Manifold MF-1", "p1_psi": 4500})
		unit.save()
		generate_test_procedure(WO)
		for flag in ("pmg_test", "proof_test"):
			frappe.db.set_value("QC Stage", "_T Test", flag, 1)
		try:
			self.make("_T Assembly")
			doc = self.make("_T Test", reading=3000, submit=False, instruments=PMG_INSTRUMENTS)
			self.set_item_instrument(doc)
			self.assertEqual([r.description for r in doc.device_tests], ["PRV-1"])
			self.assertEqual(doc.accumulator_tests[0].precharge_spec, 1000)
			self.assertEqual(doc.proof_tests[0].p1_spec, 4500)
			doc.pmg_tests[0].update(
				{
					"nameplate_verified": "Yes",
					"rotation_verified": "Yes",
					"relief_as_set": 3000,
					"actual_flow_gpm": 40,
					"fluid_temp_begin_f": 80,
					"fluid_temp_end_f": 100,
					"sound_level_db": 80,
					"test_pressure_psi": 2800,
				}
			)
			doc.device_tests[0].update({"as_set": "1500 psi", "result": PASS})
			doc.accumulator_tests[0].update(
				{"precharge_actual": 1010, "rating_verified": "Yes", "charged_leak_free": "Yes"}
			)
			doc.proof_tests[0].update(
				{
					"p1_psi": 4300,
					"p1_media": "Hydraulic Oil",
					"p1_duration_min": 5,
					"leak_check": "No Leak",
					"finding": "Pump could not reach proof pressure",
				}
			)
			doc.save()
			self.assertEqual(doc.accumulator_tests[0].result, PASS)
			self.assertEqual(doc.accumulator_tests[0].instrument, "_T-G1")
			self.assertEqual(doc.pmg_tests[0].test_pressure_psi, 2800)  # baseline pressure kept
			self.assertEqual(doc.proof_tests[0].result, FAIL)
			doc.submit()
			self.assertEqual(doc.status, "Rejected")
			self.assertEqual(
				frappe.db.get_value("Nonconformance Report", doc.non_conformance, "severity"), "Critical"
			)
		finally:
			for flag in ("pmg_test", "proof_test"):
				frappe.db.set_value("QC Stage", "_T Test", flag, 0)

	def make_order_unit(self, **kw):
		return frappe.get_doc(
			{
				"doctype": "QC Unit",
				"shop": SHOP,
				"product_type": "Power Unit",
				"job_type": "New Build",
				"trulinx_work_order": MU_WO,
				"model": "HPU-MU",
				"company": self.company,
				**kw,
			}
		).insert()

	def clear_order(self):
		for name in frappe.get_all("QC Unit", {"trulinx_work_order": MU_WO}, pluck="name"):
			self.clear_unit(name)

	def test_amend_keeps_missing_part_links(self):
		"""Amending a cancelled inspection must not fail on missing-part lines that name it."""
		asm = self.make("_T Assembly", submit=False)
		asm.append(
			"missing_parts",
			{"item_description": "Gauge", "part_number": "_T-G-9", "qty": 1, "reason": "Missing", "found": 1},
		)
		asm.save()
		self.assertEqual(asm.missing_parts[0].reported_inspection, asm.name)
		asm.submit()
		asm.cancel()

		amended = frappe.copy_doc(asm)
		amended.amended_from = asm.name
		amended.docstatus = 0
		amended.insert()  # used to raise "Cannot link cancelled document"
		row = next(r for r in amended.missing_parts if r.part_number == "_T-G-9")
		self.assertEqual(row.reported_inspection, amended.name)
		self.assertIn(row.found_inspection, (amended.name, None))

		# The unit's shared list follows, so the next check copies a clean line and saves.
		self.assertEqual(
			frappe.db.get_value(
				"QC Missing Part",
				{"parenttype": "QC Unit", "parent": WO, "part_number": "_T-G-9"},
				"reported_inspection",
			),
			amended.name,
		)
		other = self.make("_T Test", submit=False)
		copied = [r for r in other.missing_parts if r.part_number == "_T-G-9"]
		self.assertTrue(all(r.reported_inspection == amended.name for r in copied))

	def test_multi_unit_naming_and_create_remaining(self):
		self.clear_order()
		with self.assertRaises(frappe.ValidationError):
			self.make_order_unit(unit_qty=3)  # Unit No. missing
		with self.assertRaises(frappe.ValidationError):
			self.make_order_unit(unit_qty=3, unit_no=4)
		one = self.make_order_unit(unit_qty=3, unit_no=1, serial_no="_T-MU-SN1")
		self.assertEqual(one.name, f"{MU_WO}-1")
		# Missing parts belong to the physical unit, never copied to the other units.
		one.append(
			"missing_parts", {"item_description": "Filter element", "qty": 1, "reason": "Missing", "found": 1}
		)
		one.save()
		with self.assertRaises(frappe.ValidationError):
			self.make_order_unit(unit_qty=3, unit_no=1)
		res = create_remaining_units(one.name)
		self.assertEqual(res["created"], [f"{MU_WO}-2", f"{MU_WO}-3"])
		self.assertEqual(res["renamed_to"], one.name)
		two = frappe.get_doc("QC Unit", f"{MU_WO}-2")
		self.assertEqual((two.unit_no, two.unit_qty, two.model), (2, 3, "HPU-MU"))
		self.assertIsNone(two.serial_no)
		self.assertEqual(two.status, "Pending Build")
		self.assertEqual(two.missing_parts, [])
		self.assertEqual(len(frappe.get_doc("QC Unit", one.name).missing_parts), 1)
		self.assertEqual(create_remaining_units(one.name)["created"], [])
		self.clear_order()

	def test_plain_named_unit_renamed_for_order(self):
		self.clear_order()
		unit = self.make_order_unit()
		self.assertEqual(unit.name, MU_WO)
		with self.assertRaises(frappe.ValidationError):
			self.make_order_unit(unit_qty=2, unit_no=2)  # plain unit must be numbered first
		unit.update({"unit_no": 1, "unit_qty": 2})
		unit.save()
		res = create_remaining_units(unit.name)
		self.assertEqual(res["renamed_to"], f"{MU_WO}-1")
		self.assertEqual(res["created"], [f"{MU_WO}-2"])
		self.assertFalse(frappe.db.exists("QC Unit", MU_WO))
		self.clear_order()

	def test_sync_quantity_creates_one_unit_each(self):
		self.clear_order()
		row = {"work_order": MU_WO, "quantity": 3, "model": "HPU-MU", "serial_no": "_T-MU-SN9"}
		out = upsert_qc_units([row], company=self.company)
		self.assertEqual(out["errors"], [])
		names = frappe.get_all(
			"QC Unit", {"trulinx_work_order": MU_WO}, ["name", "serial_no"], order_by="unit_no"
		)
		self.assertEqual([u.name for u in names], [f"{MU_WO}-{n}" for n in (1, 2, 3)])
		self.assertFalse(any(u.serial_no for u in names))
		self.assertEqual(upsert_qc_units([row], company=self.company)["unchanged"], [MU_WO])
		upsert_qc_units([dict(row, quantity=2)], company=self.company)
		self.assertTrue(frappe.db.get_value("QC Unit", f"{MU_WO}-3", "qc_flag"))
		self.assertEqual(frappe.db.get_value("QC Unit", f"{MU_WO}-1", "unit_qty"), 2)
		self.clear_order()

	def test_hose_build_on_parent_work_order(self):
		if not frappe.db.exists("Build Shop", "Hose"):
			frappe.get_doc(
				{"doctype": "Build Shop", "shop_name": "Hose", "inspection_prefix": "_THB"}
			).insert()
		frappe.db.set_value("QC Unit", WO, {"customer_po": "_T-PO-9", "promised_date": "2099-01-31"})
		name = create_hose_build(WO)
		self.assertEqual(name, f"{WO}-H")
		hb = frappe.get_doc("QC Unit", name)
		self.assertEqual(
			(hb.trulinx_work_order, hb.parent_qc_unit, hb.parent_work_order, hb.shop, hb.product_type),
			(WO, WO, WO, "Hose", "Hose Assembly"),
		)
		self.assertEqual((hb.customer_po, str(hb.promised_date)), ("_T-PO-9", "2099-01-31"))
		self.assertEqual(hb.status, "Pending Build")
		self.assertEqual(create_hose_build(WO), name)  # one per parent: opens the existing one
		self.assertEqual([u.name for u in get_order_units(frappe.get_doc("QC Unit", WO))], [WO])
		with self.assertRaises(frappe.ValidationError):
			create_hose_build(name)  # a hose build cannot have its own
		self.clear_unit(name)

	def test_accumulator_default_tolerance(self):
		"""QM-165 A.4: with no Setting Tolerance on the unit, pre-charge is judged within 3% of design."""
		unit = frappe.get_doc("QC Unit", WO)
		unit.setting_tolerance_psi = 0
		unit.append("accumulators", {"pmg_tag": "ACC", "description": "ACC-1", "precharge_psi": 1000})
		unit.save()
		_devices, accumulators = build_circuit_tests(WO)
		self.assertEqual(accumulators[0]["tolerance_psi"], 30)

	def test_circuit_without_pump_motor_group(self):
		unit = frappe.get_doc("QC Unit", WO)
		unit.append(
			"circuit_devices",
			{"pmg_tag": "acc", "description": "Relief valve RV-1", "design_setting": "2500 psi"},
		)
		unit.append("accumulators", {"pmg_tag": "ACC", "description": "ACC-1", "precharge_psi": 1000})
		unit.setting_tolerance_psi = 50
		unit.save()
		self.assertEqual(unit.circuit_devices[0].pmg_tag, "ACC")
		frappe.db.set_value("QC Stage", "_T Test", "pmg_test", 1)
		try:
			self.make("_T Assembly")
			doc = self.make("_T Test", reading=3000, submit=False)
			self.assertEqual(doc.pmg_tests, [])
			doc.device_tests[0].update({"as_set": "2500 psi", "result": PASS})
			doc.accumulator_tests[0].update(
				{"precharge_actual": 1000.4, "rating_verified": "Yes", "charged_leak_free": "Yes"}
			)
			doc.save()
			self.assertEqual(doc.accumulator_tests[0].precharge_actual, 1000)  # psi: whole number
			doc.submit()
			self.assertEqual(doc.status, "Accepted")
			printed = get_qc_certificate_data(WO).circuit.accumulators[0]
			self.assertEqual(repr(printed.precharge_actual), "1000")
			html = frappe.get_print("QC Unit", WO, print_format="System Construction Test Record")
			self.assertIn("Circuit ACC", html)
			self.assertIn("Relief valve RV-1", html)
		finally:
			frappe.db.set_value("QC Stage", "_T Test", "pmg_test", 0)

	def test_print_hides_documents_not_required(self):
		unit = frappe.get_doc("QC Unit", WO)
		for r in unit.construction_documents + unit.quality_documents:
			r.required = "No"
			r.reference = None
		unit.construction_documents[0].required = "Yes"
		unit.quality_documents[0].reference = "_T-REF-7"
		unit.save()
		html = frappe.get_print("QC Unit", WO, print_format="System Construction Test Record")
		self.assertIn(unit.construction_documents[0].document, html)
		self.assertIn("_T-REF-7", html)
		self.assertNotIn(unit.construction_documents[1].document, html)

	def test_coating_record_required(self):
		frappe.db.set_value("QC Stage", "_T Assembly", "coating_record", 1)
		try:
			doc = self.make("_T Assembly", submit=False)
			self.assertEqual(len(doc.coating_layers), 5)
			with self.assertRaises(frappe.ValidationError):
				doc.submit()  # layers not marked
			doc.reload()
			for row in doc.coating_layers:
				row.applied = "N/A"
			doc.coating_layers[1].update(
				{
					"applied": "Yes",
					"product_type": "Epoxy",
					"brand": "B",
					"product_code": "X1",
					"mil_thickness": 3,
				}
			)
			doc.save()
			doc.submit()
			self.assertEqual(doc.status, "Accepted")
		finally:
			frappe.db.set_value("QC Stage", "_T Assembly", "coating_record", 0)

	def test_document_templates(self):
		names = ("_T HPU Quality Docs", "_T HPU Quality Docs 2")
		try:
			self.check_document_templates()
		finally:
			for name in names:
				frappe.delete_doc("QC Document Template", name, force=1, ignore_missing=True)
			unit = frappe.get_doc("QC Unit", WO)
			unit.quality_document_template = None
			unit.construction_document_template = None
			unit.set("quality_documents", [])
			unit.set("construction_documents", [])
			unit.save()

	def check_document_templates(self):
		tmpl = frappe.get_doc(
			{
				"doctype": "QC Document Template",
				"template_name": "_T HPU Quality Docs",
				"category": "Quality",
				"product_type": "Power Unit",
				"is_default": 1,
				"documents": [
					{"document": "Material Test Reports", "required": "Yes"},
					{"document": "Hydrostatic Test Chart", "required": "Yes", "reference": "QP-12"},
				],
			}
		).insert()
		unit = frappe.get_doc("QC Unit", WO)
		unit.set("quality_documents", [])
		unit.quality_document_template = None
		unit.save()
		self.assertEqual(unit.quality_document_template, tmpl.name)
		self.assertEqual(
			[r.document for r in unit.quality_documents], ["Material Test Reports", "Hydrostatic Test Chart"]
		)
		self.assertEqual(unit.quality_documents[1].reference, "QP-12")
		# a second default for the same category and product type replaces the first
		frappe.get_doc(
			{
				"doctype": "QC Document Template",
				"template_name": "_T HPU Quality Docs 2",
				"category": "Quality",
				"product_type": "Power Unit",
				"is_default": 1,
				"documents": [{"document": "Certificate of Conformance"}],
			}
		).insert()
		self.assertEqual(frappe.db.get_value("QC Document Template", tmpl.name, "is_default"), 0)
		# a quality template cannot be used for the construction list
		unit.reload()
		unit.construction_document_template = tmpl.name
		unit.set("construction_documents", [])
		with self.assertRaises(frappe.ValidationError):
			unit.save()

	def test_hose_customer_spec(self):
		unit = self.make_hose_unit()
		unit.hoses[0].update(
			{
				"spec_basis": "Customer Spec",
				"spec_reference": "CUST-HS-100 Rev C",
				"customer_test_pressure_psi": 7500,
				"customer_crimp_diameter": 1.05,
				"customer_hold_time_min": 15,
			}
		)
		unit.save()
		spec = hose_spec(unit.hoses[0])
		self.assertEqual(spec.basis, "Customer Spec")
		self.assertEqual(spec.test_pressure, 7500)
		self.assertEqual(spec.crimp_diameter, 1.05)
		self.assertEqual(spec.crimp_tolerance, 0.01)  # blank customer tolerance: PSIF value applies
		self.assertEqual(spec.hold_min, 15)
		rows = {r["hose_tag"]: r for r in build_hose_tests(HOSE_WO)}
		self.assertEqual(rows["_TH-1"]["crimp_min"], 1.04)
		self.assertEqual(rows["_TH-1"]["spec_reference"], "CUST-HS-100 Rev C")
		self.assertEqual(rows["_TH-2"]["spec_basis"], "PSIF Standard")
		self.assertEqual(rows["_TH-2"]["test_pressure_spec"], 6000)
		# customer spec needs a reference
		unit.hoses[0].spec_reference = ""
		with self.assertRaises(frappe.ValidationError):
			unit.save()

	def test_out_of_spec_crimp_links_nc(self):
		self.make_hose_unit()
		good = {
			"crimp_a": 1.0,
			"crimp_b": 1.0,
			"pressure_reached": 6100,
			"hold_actual_min": 10,
			"leak_check": "No Leak",
		}
		bad = dict(good, crimp_b=1.03, finding="End B over-crimped")
		doc = self.make("_T Hose Test", unit=HOSE_WO, hose_values={"_TH-1": good, "_TH-2": bad})
		rows = {h.hose_tag: h for h in doc.hose_tests}
		self.assertEqual(rows["_TH-2"].crimp_status, "Out of Spec")
		self.assertEqual(rows["_TH-2"].result, FAIL)
		self.assertTrue(doc.non_conformance)
		self.assertEqual(
			frappe.db.get_value("QC Hose Test", rows["_TH-2"].name, "non_conformance"), doc.non_conformance
		)
		self.assertFalse(frappe.db.get_value("QC Hose Test", rows["_TH-1"].name, "non_conformance"))
		details = frappe.db.get_value("Nonconformance Report", doc.non_conformance, "details")
		self.assertIn("Out of Spec", details)

	def test_dash_size_and_crimp_warning(self):
		self.assertEqual(normalise_dash("12"), ("-12", 0.75))
		self.assertEqual(normalise_dash("-8"), ("-8", 0.5))
		self.assertEqual(normalise_dash("custom"), ("custom", 0.0))
		hose = frappe._dict(hose_tag="0001", hose_size="-12", nominal_id_in=0.75)
		self.assertIsNone(
			crimp_diameter_warning(frappe._dict(hose, crimp_diameter_spec=1.21), "crimp_diameter_spec")
		)
		self.assertTrue(
			crimp_diameter_warning(frappe._dict(hose, crimp_diameter_spec=12.002), "crimp_diameter_spec")
		)
		self.assertTrue(
			crimp_diameter_warning(frappe._dict(hose, crimp_diameter_spec=0.5), "crimp_diameter_spec")
		)

	def test_stage_rows_before_first_save(self):
		self.make_hose_unit()
		tables = get_stage_test_rows(HOSE_WO, "_T Hose Test")
		self.assertEqual(sorted(r["hose_tag"] for r in tables["hose_tests"]), ["_TH-1", "_TH-2"])
		self.assertEqual(tables["hose_tests"][0]["spec_basis"], "PSIF Standard")
		self.assertEqual(tables["pmg_tests"], [])

	def test_iso_cleanliness_codes(self):
		self.assertEqual(format_iso_code(" 18 / 16 / 13 "), "18/16/13")
		self.assertEqual(format_iso_code(""), "")
		self.assertTrue(iso_within("17/15/12", "18/16/13"))
		self.assertTrue(iso_within("18/16/13", "18/16/13"))
		self.assertFalse(iso_within("19/15/12", "18/16/13"))
		self.assertFalse(iso_within("17/15/14", "18/16/13"))
		# two-part requirement: 6 and 14 micron scales only
		self.assertTrue(iso_within("21/16/13", "16/13"))
		self.assertTrue(iso_within("19/15/12", "-/16/13"))
		self.assertFalse(iso_within("", "18/16/13"))
		for bad in ("18-16-13", "ISO 18", "40/16/13", "18"):
			with self.assertRaises(frappe.ValidationError):
				format_iso_code(bad)

	def test_hose_cleanliness_spec_and_fail(self):
		unit = self.make_hose_unit()
		unit.target_cleanliness = "19/17/14"
		unit.hoses[0].update(
			{
				"spec_basis": "Customer Spec",
				"spec_reference": "CUST-ISO Rev A",
				"customer_cleanliness": "16/14/11",
			}
		)
		unit.hoses[1].cleanliness_spec = "18 / 16 / 13"
		unit.save()
		self.assertEqual(unit.hoses[1].cleanliness_spec, "18/16/13")
		self.assertEqual(hose_spec(unit.hoses[0], unit.target_cleanliness).cleanliness, "16/14/11")
		rows = {r["hose_tag"]: r for r in build_hose_tests(HOSE_WO)}
		self.assertEqual(rows["_TH-1"]["cleanliness_spec"], "16/14/11")
		self.assertEqual(rows["_TH-2"]["cleanliness_spec"], "18/16/13")
		good = {
			"crimp_a": 1.0,
			"crimp_b": 1.0,
			"pressure_reached": 6100,
			"hold_actual_min": 10,
			"leak_check": "No Leak",
		}
		doc = self.make(
			"_T Hose Test",
			unit=HOSE_WO,
			submit=False,
			hose_values={
				"_TH-1": dict(good, cleanliness_actual="17/14/11", finding="4 um count high"),
				"_TH-2": dict(good, cleanliness_actual="17/15/12"),
			},
		)
		rows = {h.hose_tag: h for h in doc.hose_tests}
		self.assertEqual(rows["_TH-1"].cleanliness_status, "Out of Spec")
		self.assertEqual(rows["_TH-1"].result, FAIL)
		self.assertEqual(rows["_TH-2"].cleanliness_status, "In Spec")
		self.assertEqual(rows["_TH-2"].result, PASS)
		# a required code with no actual leaves the hose incomplete
		row = frappe._dict(
			dict(good, cleanliness_spec="18/16/13", crimp_min=0.99, crimp_max=1.01, test_pressure_spec=6000)
		)
		self.assertIsNone(evaluate_hose(row))

	def test_draft_hose_rows_follow_unit_spec(self):
		unit = self.make_hose_unit()
		doc = self.make("_T Hose Test", unit=HOSE_WO, submit=False)
		self.assertFalse(doc.hose_tests[0].cleanliness_spec)
		unit.reload()
		unit.target_cleanliness = "18/16/13"
		unit.save()
		doc.reload()
		doc.save()
		self.assertEqual(doc.hose_tests[0].cleanliness_spec, "18/16/13")

	def make_crimp_chart(self):
		if not frappe.db.exists("Hose Type", "_T-HT1"):
			frappe.get_doc({"doctype": "Hose Type", "hose_type": "_T-HT1"}).insert()
		frappe.db.delete("Hose Crimp Spec", {"hose_type": "_T-HT1"})
		return frappe.get_doc(
			{
				"doctype": "Hose Crimp Spec",
				"hose_type": "_T-HT1",
				"dash_size": "12",
				"fitting_part_number": "_t-fit 12",
				"crimp_diameter": 1.18,
				"crimp_tolerance": 0.005,
				"die_size": "D-12",
				"source": "_T Chart",
				"revision": "3",
			}
		).insert()

	def test_crimp_chart_fills_hose_row(self):
		spec = self.make_crimp_chart()
		self.assertEqual((spec.dash_size, spec.fitting_part_number), ("-12", "_T-FIT12"))
		with self.assertRaises(frappe.DuplicateEntryError):
			frappe.get_doc(
				{
					"doctype": "Hose Crimp Spec",
					"hose_type": "_T-HT1",
					"dash_size": "-12",
					"fitting_part_number": "_T-FIT12",
					"crimp_diameter": 1.2,
				}
			).insert()
		unit = self.make_hose_unit()
		h = unit.hoses[0]
		h.update({"hose_type": "_T-HT1", "hose_size": "12", "fitting_a": "_T-FIT12", "fitting_b": ""})
		unit.save()
		h = unit.hoses[0]
		self.assertEqual(h.fitting_b, "_T-FIT12")
		self.assertEqual(h.crimp_spec, spec.name)
		self.assertEqual((h.crimp_diameter_spec, h.crimp_tolerance, h.die_size), (1.18, 0.005, "D-12"))
		self.assertEqual(h.crimp_spec_source, "_T Chart / 3")
		rows = {r["hose_tag"]: r for r in build_hose_tests(HOSE_WO)}
		self.assertEqual(rows["_TH-1"]["die_size"], "D-12")
		self.assertEqual(rows["_TH-1"]["hose_type"], "_T-HT1")
		self.assertEqual(rows["_TH-1"]["crimp_min"], 1.175)
		# a manual override is kept while the chart key is unchanged
		unit.hoses[0].crimp_diameter_spec = 1.19
		unit.save()
		self.assertEqual(unit.hoses[0].crimp_diameter_spec, 1.19)
		# no chart entry: the link is cleared and manual values stay
		unit.hoses[0].fitting_a = "_T-OTHER"
		unit.save()
		self.assertFalse(unit.hoses[0].crimp_spec)
		self.assertEqual(unit.hoses[0].crimp_diameter_spec, 1.19)

	def test_crimp_chart_matches_coupling_series(self):
		from hse.shop_qc.doctype.hose_crimp_spec.hose_crimp_spec import find_crimp_spec, series_prefix

		self.assertEqual(
			[series_prefix(k) for k in ("T2000", "TP000", "TW4000", "66000N", "1G000", "1100", "7200-M")],
			["T2", "TP", "TW4", "66", "1G", "11", "72"],
		)
		self.assertIsNone(series_prefix("T2040-1212"))
		self.make_crimp_chart()
		series = {}
		for key, crimp in (("_T2000", 1.291), ("_T7000", 1.398)):
			series[key] = frappe.get_doc(
				{
					"doctype": "Hose Crimp Spec",
					"hose_type": "_T-HT1",
					"dash_size": "-12",
					"fitting_part_number": key,
					"crimp_diameter": crimp,
					"crimp_tolerance": 0.008,
					"source": "_T Chart",
					"revision": "3",
				}
			).insert()
		spec = find_crimp_spec("_T-HT1", "12", "_t2040-1212")
		self.assertEqual((spec.name, spec.matched_series), (series["_T2000"].name, "_T2000"))
		self.assertEqual(find_crimp_spec("_T-HT1", "-12", "_T7340-1212").name, series["_T7000"].name)
		# an exact part-number entry wins over the series
		self.assertIsNone(find_crimp_spec("_T-HT1", "-12", "_T-FIT12").matched_series)
		self.assertIsNone(find_crimp_spec("_T-HT1", "-12", "_T9040-1212"))
		unit = self.make_hose_unit()
		unit.hoses[0].update({"hose_type": "_T-HT1", "hose_size": "-12", "fitting_a": "_T2040-1212"})
		unit.save()
		h = unit.hoses[0]
		self.assertEqual(h.crimp_spec, series["_T2000"].name)
		self.assertEqual(h.crimp_diameter_spec, 1.291)
		self.assertEqual(h.crimp_spec_source, "_T Chart / 3 / _T2000 series")
