# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""bench --site <test-site> run-tests --module hse.shop_qc.test_test_procedure"""

import json
import re
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from hse.shop_qc.doctype.qc_inspection.qc_inspection import test_procedure_errors, tester_skills
from hse.shop_qc.test_procedure import (
	OWN_STEPS,
	REPEATS,
	STEP_KEYS,
	TEXT_FIELDS,
	blank_values,
	build_steps,
	built_in_template,
	empty_repeats,
	get_work_instruction,
	is_outdated,
	limits,
	pct,
	placeholders_in,
	plan_steps,
	select_template,
	set_test_procedure,
	stamp_sign_offs,
	template_choice_error,
)

HERE = Path(__file__).parent
UNIT = json.loads((HERE / "doctype" / "qc_unit" / "qc_unit.json").read_text())
STEP = json.loads((HERE / "doctype" / "qc_test_procedure_step" / "qc_test_procedure_step.json").read_text())
INSPECTION = json.loads((HERE / "doctype" / "qc_inspection" / "qc_inspection.json").read_text())
PRINT = json.loads((HERE / "print_format" / "unit_test_procedure" / "unit_test_procedure.json").read_text())
TEMPLATE = json.loads(
	(HERE / "doctype" / "qc_test_procedure_template" / "qc_test_procedure_template.json").read_text()
)
TEMPLATE_STEP = json.loads(
	(
		HERE / "doctype" / "qc_test_procedure_template_step" / "qc_test_procedure_template_step.json"
	).read_text()
)
WI = json.loads(
	(
		HERE / "print_format" / "test_procedure_work_instruction" / "test_procedure_work_instruction.json"
	).read_text()
)
D = frappe._dict
FLOW = "PMG Test: Test Pressure, Actual Flow, Running Amps L1 / L2 / L3, Voltage at Motor"


def make_unit() -> frappe._dict:
	return D(
		product_type="Power Unit",
		job_type="New Build",
		max_operating_psi=2500,
		setting_tolerance_psi=0,
		env_noise_level="",
		pump_motor_groups=[
			D(
				pmg_tag="PMG-1",
				pump_type="Variable Piston",
				motor_rpm=1780,
				motor_fla=58,
				service_factor=1.15,
				design_flow_gpm=37.6,
				relief_setting_psi=3000,
				compensator_setting_psi=2750,
				max_volume_stop_gpm=30,
			)
		],
		circuit_devices=[
			D(pmg_tag="PMG-1", bom_item="12", description="Sequence valve", design_setting="1500 psi"),
			D(pmg_tag="ACC", description="Unloading valve", design_setting="2400 psi"),
		],
		accumulators=[D(pmg_tag="PMG-1", description="Bladder accumulator", precharge_psi=1800)],
	)


def step(steps, record_on):
	return next(s for s in steps if s["record_on"] == record_on)


class UnitTestTestProcedure(UnitTestCase):
	def test_layout(self):
		order = UNIT["field_order"]
		self.assertEqual(order, [f["fieldname"] for f in UNIT["fields"]])
		self.assertLess(order.index("section_devices"), order.index("section_test_procedure"))
		self.assertLess(order.index("test_procedure_steps"), order.index("section_proof_items"))
		table = next(f for f in UNIT["fields"] if f["fieldname"] == "test_procedure_steps")
		self.assertEqual(table["options"], STEP["name"])

	def test_print_format_uses_existing_fields(self):
		unit = {f["fieldname"] for f in UNIT["fields"]} | {"name"}
		used = set(re.findall(r"doc\.(\w+)", PRINT["html"]))
		self.assertFalse(used - unit, used - unit)
		step_fields = {f["fieldname"] for f in STEP["fields"]}
		used = set(re.findall(r"\bs\.(\w+)", PRINT["html"]))
		self.assertFalse(used - step_fields, used - step_fields)

	def test_relief_and_compensator_setpoints_from_pmg(self):
		steps = build_steps(make_unit())
		relief = step(steps, "PMG Test: Relief As-Set")
		comp = step(steps, "PMG Test: Compensator As-Set")
		self.assertEqual(relief["setpoint"], "3,000 psi ± 90 psi")  # 3% when the unit has no tolerance
		self.assertEqual(comp["setpoint"], "2,750 psi ± 82 psi")
		# The relief is set first, with the compensator raised above it, then the compensator is set.
		self.assertLess(steps.index(relief), steps.index(comp))
		self.assertIn("Above 3,000 psi", steps[steps.index(relief) - 1]["setpoint"])

	def test_max_volume_stop(self):
		steps = build_steps(make_unit())
		stop = next(s for s in steps if s["step"].startswith("Set the max volume stop"))
		self.assertEqual(stop["setpoint"], "30 GPM at 1780 RPM")
		self.assertEqual(stop["acceptance"], "Flow 28.5 to 33 GPM")  # limits follow the stop
		self.assertLess(steps.index(stop), steps.index(step(steps, "PMG Test: Relief As-Set")))
		no_stop = build_steps(_without_stop())
		self.assertFalse(any(s["step"].startswith("Set the max volume stop") for s in no_stop))

	def test_relief_only_and_compensator_only(self):
		relief_only = build_steps(_group(pump_type="Gear", relief_setting_psi=1200))
		self.assertTrue(any(s["record_on"] == "PMG Test: Relief As-Set" for s in relief_only))
		self.assertFalse(any(s["record_on"] == "PMG Test: Compensator As-Set" for s in relief_only))
		flow = step(relief_only, FLOW)
		self.assertEqual(flow["setpoint"], "Below 1,200 psi")  # max operating would open the relief

		comp_only = build_steps(_group(pump_type="Variable Piston", compensator_setting_psi=1500))
		self.assertTrue(any(s["record_on"] == "PMG Test: Compensator As-Set" for s in comp_only))
		self.assertFalse(any(s["record_on"] == "PMG Test: Relief As-Set" for s in comp_only))

	def test_voltage_read_under_load_not_at_first_start(self):
		unit = make_unit()
		unit.pump_motor_groups[0].motor_voltage = "460"
		steps = build_steps(unit)
		load = step(steps, FLOW)
		self.assertIn("Voltage 414 to 506 V", load["acceptance"])
		start = next(s for s in steps if s["step"].startswith("Start the motor"))
		self.assertNotIn("voltage", start["step"].lower())

	def test_max_motor_amps_step(self):
		steps = build_steps(make_unit())
		amps = next(s for s in steps if s["step"].startswith("Determine the max motor amps"))
		self.assertEqual(amps["setpoint"], "66.7 A (FLA 58 x SF 1.15)")
		# Before any setting that is made or checked by current.
		self.assertLess(steps.index(amps), steps.index(step(steps, "PMG Test: Relief As-Set")))

	def test_relief_set_by_motor_current(self):
		unit = _group(pump_type="Gear", relief_setting_psi=1200, relief_set_by="Motor Current", motor_fla=7.2)
		relief = step(build_steps(unit), "PMG Test: Relief As-Set")
		self.assertEqual(relief["setpoint"], "7.2 A; not over 1,200 psi")
		self.assertIn("by motor current", relief["step"])

	def test_current_recorded_once_on_every_leg(self):
		unit = make_unit()
		unit.pump_motor_groups[0].max_volume_stop_amps = 60
		steps = build_steps(unit)
		amps_rows = [s for s in steps if "Running Amps" in (s["record_on"] or "")]
		self.assertEqual(amps_rows, [step(steps, FLOW)])
		flow = amps_rows[0]
		self.assertIn("L1, L2 and L3", flow["step"])
		self.assertIn("Highest leg not over 66.7 A", flow["acceptance"])
		self.assertIn("Imbalance not over 5%", flow["acceptance"])
		self.assertIn("about 60 A (volume stop)", flow["setpoint"])
		self.assertIn("do not move the stop", flow["step"])
		# Read after the relief and compensator are set.
		self.assertGreater(steps.index(flow), steps.index(step(steps, "PMG Test: Compensator As-Set")))

	def test_single_phase_records_l1_only(self):
		unit = make_unit()
		unit.phase = "1"
		flow = step(
			build_steps(unit), "PMG Test: Test Pressure, Actual Flow, Running Amps L1, Voltage at Motor"
		)
		self.assertNotIn("Imbalance", flow["acceptance"])
		self.assertIn("running amps on L1 ", flow["step"])

	def test_volume_stop_by_current_only(self):
		unit = _without_stop()
		unit.pump_motor_groups[0].max_volume_stop_amps = 50
		steps = build_steps(unit)
		stop = next(s for s in steps if s["step"].startswith("Set the max volume stop by motor current"))
		self.assertEqual(stop["setpoint"], "50 A, Below 2,750 psi")
		self.assertEqual(stop["acceptance"], "At the setpoint; not over 66.7 A")
		self.assertFalse(stop["record_on"])  # current is recorded once, at the flow reading
		# Flow follows the current, so it is recorded, not judged.
		self.assertTrue(step(steps, FLOW)["acceptance"].startswith("Record flow"))

	def test_components_described_without_brand_or_part_number(self):
		unit = make_unit()
		g = unit.pump_motor_groups[0]
		g.update(
			motor_bom_item="5",
			motor_serial="M123",
			motor_hp=50,
			pump_bom_item="6",
			motor_manufacturer="Baldor",
			motor_model="EM4314T",
			pump_manufacturer="Parker",
			pump_model="PV080",
		)
		unit.circuit_devices[0].description = "Sequence valve"
		unit.accumulators[0].update(description="Bladder accumulator", bom_item="30", serial_no="A9")
		steps = build_steps(unit)
		nameplates = step(steps, "PMG Test: Nameplates Match")["setpoint"]
		self.assertEqual(
			nameplates,
			"Motor, 50 HP, 1780 RPM, FLA 58 (BOM 5, SN M123); Variable Piston pump (BOM 6)",
		)
		for brand in ("Baldor", "EM4314T", "Parker", "PV080"):
			self.assertNotIn(brand, nameplates)
		device = step(steps, "Device Settings: As-Set")
		self.assertIn("adjust the Sequence valve (BOM 12) to its setting", device["step"])
		acc = step(steps, "Accumulators: Actual Pre-Charge")
		self.assertIn("pre-charge of the Bladder accumulator (BOM 30, SN A9) before", acc["step"])

	def test_circuit_devices_follow_their_group(self):
		steps = build_steps(make_unit())
		devices = [s for s in steps if s["record_on"] == "Device Settings: As-Set"]
		self.assertEqual(
			[(s["circuit"], s["setpoint"]) for s in devices], [("PMG-1", "1500 psi"), ("ACC", "2400 psi")]
		)
		self.assertLess(steps.index(step(steps, "PMG Test: Compensator As-Set")), steps.index(devices[0]))

	def test_outdated_when_a_setting_changes(self):
		unit = make_unit()
		unit.test_procedure_steps = [D(s) for s in build_steps(unit)]
		self.assertFalse(is_outdated(unit))
		unit.pump_motor_groups[0].relief_setting_psi = 3100
		self.assertTrue(is_outdated(unit))

	def test_inspection_logs_tester_and_procedure_version(self):
		fields = {f["fieldname"]: f for f in INSPECTION["fields"]}
		self.assertEqual(fields["tested_by"]["options"], "Employee")
		for name in ("tested_on", "test_procedure_generated_on", "signed_procedure_ref", "signed_procedure"):
			self.assertIn(name, fields)
		self.assertEqual(fields["test_procedure_generated_on"].get("read_only"), 1)
		self.assertEqual(INSPECTION["field_order"], [f["fieldname"] for f in INSPECTION["fields"]])

	def test_procedure_errors_block_completion(self):
		current = D(test_procedure_generated_on="2026-12-19 22:00:00", test_procedure_outdated=0)
		self.assertEqual(test_procedure_errors("U1", current, "HR-EMP-0001", "2026-12-19"), [])
		missing = test_procedure_errors("U1", D(), "HR-EMP-0001", "2026-12-19")
		self.assertIn("has no Test Procedure", missing[0])
		outdated = test_procedure_errors("U1", D(current, test_procedure_outdated=1), "HR-EMP-0001", None)
		self.assertIn("out of date", outdated[0])
		no_tester = test_procedure_errors("U1", current, None, "2026-12-19")
		self.assertIn("Tested By", no_tester[0])

	def test_tester_skill_or_inspector_skill_qualifies(self):
		stage = D(tester_skill="HPU Testing", required_skill="HPU Final Inspection")
		self.assertEqual(tester_skills(stage, False), ["HPU Testing", "HPU Final Inspection"])
		# No tester skill: checked against the inspector skill only when the shop requires skills.
		self.assertEqual(
			tester_skills(D(required_skill="HPU Final Inspection"), True), ["HPU Final Inspection"]
		)
		self.assertEqual(tester_skills(D(required_skill="HPU Final Inspection"), False), [])
		self.assertEqual(tester_skills(D(tester_skill="HPU Testing"), False), ["HPU Testing"])
		stage_json = json.loads((HERE / "doctype" / "qc_stage" / "qc_stage.json").read_text())
		field = next(f for f in stage_json["fields"] if f["fieldname"] == "tester_skill")
		self.assertEqual(field["options"], "Skill Definition")

	def test_accumulator_procedure_from_the_accumulators_table(self):
		unit = make_unit()
		unit.accumulators[0].update(bom_item="30", rated_psi=3000, has_dump_valve=1)
		steps = build_steps(unit)
		rating = step(steps, "Accumulators: Rating Verified")
		self.assertEqual(rating["setpoint"], "Rated 3,000 psi; relief 3,000 psi")
		precharge = step(steps, "Accumulators: Actual Pre-Charge")
		charge = step(steps, "Accumulators: Charged, No Leaks")
		dump = step(steps, "Accumulators: Dump Valve Discharges")
		rotation = step(steps, "PMG Test: Rotation Correct")
		# Rating and pre-charge before anything runs; charge and dump once the pressures are set.
		self.assertLess(steps.index(rating), steps.index(precharge))
		self.assertLess(steps.index(precharge), steps.index(rotation))
		self.assertGreater(steps.index(charge), steps.index(step(steps, "PMG Test: Compensator As-Set")))
		self.assertEqual(charge["setpoint"], "2,750 psi")  # compensated system pressure
		self.assertLess(steps.index(charge), steps.index(dump))
		# The dump valve is proved at shutdown, after the group's run.
		self.assertGreater(steps.index(dump), steps.index(step(steps, "PMG Test: Sound Level")))
		unit.accumulators[0].has_dump_valve = 0
		self.assertFalse(
			any(s["record_on"] == "Accumulators: Dump Valve Discharges" for s in build_steps(unit))
		)

	def test_step_sign_off_is_optional_and_kept_on_regenerate(self):
		unit = _FormUnit(make_unit())
		set_test_procedure(unit)
		rows = unit.test_procedure_steps
		self.assertFalse(any(r.get("performed_by") for r in rows))  # optional
		employees = {"HR-EMP-T1": D(employee_name="Tess Tester", user_id="tester@psifla.com")}

		def get_value(doctype, filters, field):
			if isinstance(filters, dict):
				return next((n for n, e in employees.items() if e.user_id == filters["user_id"]), None)
			return employees[filters][field] if filters in employees else None

		with (
			patch.object(frappe, "db", D(get_value=get_value), create=True),
			patch.object(frappe, "session", D(user="tester@psifla.com"), create=True),
		):
			rows[0].update(signature="data:image/png;base64,AAA")
			stamp_sign_offs(unit)  # signing fills in the signer's employee and name
		self.assertEqual((rows[0].performed_by, rows[0].performed_by_name), ("HR-EMP-T1", "Tess Tester"))
		self.assertTrue(rows[0].signed_on)
		set_test_procedure(unit)  # same wording: the sign-off stays
		self.assertEqual(unit.test_procedure_steps[0].performed_by, "HR-EMP-T1")
		self.assertEqual(unit.test_procedure_steps[0].performed_by_name, "Tess Tester")
		step_doc = json.loads(
			(HERE / "doctype" / "qc_test_procedure_step" / "qc_test_procedure_step.json").read_text()
		)
		performed_by = next(f for f in step_doc["fields"] if f["fieldname"] == "performed_by")
		self.assertEqual(performed_by["options"], "Employee")
		unit.pump_motor_groups[0].relief_setting_psi = 3100
		set_test_procedure(unit)  # the relief step changed: its old sign-off does not carry over
		relief = next(r for r in unit.test_procedure_steps if r.record_on == "PMG Test: Relief As-Set")
		self.assertFalse(relief.get("performed_by"))

	def test_built_in_wording_covers_every_step(self):
		rows = built_in_template()["steps"]
		self.assertEqual([r["step_key"] for r in rows], list(STEP_KEYS))
		for r in rows:
			values = set(STEP_KEYS[r["step_key"]][2])
			for field in TEXT_FIELDS:
				unknown = placeholders_in(r.get(field)) - values
				self.assertFalse(unknown, (r["step_key"], field, unknown))
		for unit in (make_unit(), _group(pump_type="Gear", relief_setting_psi=1200)):
			self.assertFalse({p["key"] for p in plan_steps(unit)} - set(STEP_KEYS))

	def test_template_words_the_steps(self):
		"""The template changes the wording only; the setpoints still come from the unit."""
		template = built_in_template()
		for r in template["steps"]:
			if r["step_key"] == "pmg.relief_dead_headed":
				r["step"] = "Adjust the relief on {{ tag }} to {{ relief }}."
		template["steps"].append(
			{"insert_after": "pmg.leaks", "step": "Wipe down {{ tag }}.", "acceptance": "Clean"}
		)
		steps = build_steps(make_unit(), template)
		relief = step(steps, "PMG Test: Relief As-Set")
		self.assertEqual(relief["step"], "Adjust the relief on PMG-1 to 3,000 psi.")
		self.assertEqual(relief["setpoint"], "3,000 psi ± 90 psi")
		leaks = next(s for s in steps if s["step"].startswith("Inspect every joint"))
		self.assertEqual(steps[steps.index(leaks) + 1]["step"], "Wipe down PMG-1.")
		self.assertEqual(steps[steps.index(leaks) + 1]["circuit"], "PMG-1")
		self.assertEqual(build_steps(make_unit()), build_steps(make_unit(), built_in_template()))

	def test_procedure_records_its_wording(self):
		unit = _FormUnit(make_unit())
		set_test_procedure(unit)  # no template approved: the built-in wording
		self.assertIsNone(unit.test_procedure_template)
		self.assertEqual(unit.test_procedure_template_rev, "Built-in, Rev A")
		for f in ("test_procedure_template", "test_procedure_template_rev"):
			self.assertIn(f, UNIT["field_order"])

	def test_work_instruction_prints_labels(self):
		rows = [D(r, step_key=r["step_key"], insert_after=None) for r in built_in_template()["steps"]]
		rows.append(D(step_key=None, insert_after="pmg.leaks", step="Wipe down {{ tag }}."))
		wi = get_work_instruction(D(steps=rows))
		self.assertEqual(
			[s["section"] for s in wi],
			["Setup", "Each Pump / Motor Group", "Each Adjustable Device", "Each Accumulator", "Final"],
		)
		pmg = next(s for s in wi if s["section"] == "Each Pump / Motor Group")["steps"]
		relief = next(s for s in pmg if s["record_on"] == "PMG Test: Relief As-Set")
		self.assertEqual(relief["setpoint"], "[relief setting] ± [relief tolerance] psi")
		self.assertIn("Wipe down [PMG tag].", [s["step"] for s in pmg])
		self.assertTrue(all(s["when"] for s in pmg))

	def test_template_doctypes_and_work_instruction_print(self):
		self.assertEqual(TEMPLATE["field_order"], [f["fieldname"] for f in TEMPLATE["fields"]])
		self.assertEqual(TEMPLATE_STEP["field_order"], [f["fieldname"] for f in TEMPLATE_STEP["fields"]])
		steps = next(f for f in TEMPLATE["fields"] if f["fieldname"] == "steps")
		self.assertEqual(steps["options"], TEMPLATE_STEP["name"])
		insert_after = next(f for f in TEMPLATE_STEP["fields"] if f["fieldname"] == "insert_after")
		self.assertEqual(insert_after["options"].split("\n")[1:], list(STEP_KEYS))
		self.assertEqual(WI["doc_type"], TEMPLATE["name"])
		used = set(re.findall(r"doc\.(\w+)", WI["html"]))
		fields = {f["fieldname"] for f in TEMPLATE["fields"]} | {"name"}
		self.assertFalse(used - fields, used - fields)
		writers = {p["role"] for p in TEMPLATE["permissions"] if p.get("write")}
		self.assertEqual(writers, {"Quality Manager", "System Manager"})  # QM-400 6.3

	def test_use_template_overrides_the_automatic_choice(self):
		"""Use Template on the unit wins over shop and model prefix, while it is Approved."""
		templates = {
			"HPU Test": D(status="Approved", product_type="Power Unit", shop="HPU", model_prefix=""),
			"Special": D(status="Approved", product_type="Power Unit", shop="", model_prefix=""),
			"Old": D(status="Obsolete", product_type="Power Unit", shop="", model_prefix=""),
		}

		def get_all(doctype, filters=None, fields=None):
			return [D(t, name=n) for n, t in templates.items() if t.status == filters["status"]]

		def get_value(doctype, name, fields, as_dict=False):
			return templates.get(name)

		def get_cached_doc(doctype, name):
			return D(name=name, revision="1", steps=built_in_template()["steps"])

		db = D(get_value=get_value)
		with (
			patch.object(frappe, "get_all", get_all, create=True),
			patch.object(frappe, "db", db, create=True),
			patch.object(frappe, "get_cached_doc", get_cached_doc, create=True),
		):
			unit = make_unit()
			unit.shop = "HPU"
			self.assertEqual(select_template(unit)["name"], "HPU Test")  # automatic: shop match
			unit.test_procedure_template_choice = "Special"
			self.assertEqual(select_template(unit)["name"], "Special")
			self.assertIsNone(template_choice_error(unit))
			unit.test_procedure_template_choice = "Old"  # no longer Approved: automatic choice
			self.assertEqual(select_template(unit)["name"], "HPU Test")
			self.assertIn("is not Approved", template_choice_error(unit))
		field = next(f for f in UNIT["fields"] if f["fieldname"] == "test_procedure_template_choice")
		self.assertEqual(field["options"], "QC Test Procedure Template")

	def test_no_steps_without_a_template_that_fits(self):
		with patch.object(frappe, "get_all", lambda *a, **k: [], create=True):
			self.assertEqual(build_steps(D(product_type="Manifold", pump_motor_groups=[])), [])
			# A power unit with no groups has nothing for the built-in steps to work from.
			self.assertEqual(build_steps(D(product_type="Power Unit", pump_motor_groups=[])), [])

	def test_own_steps_for_any_product(self):
		template = _own(
			("Setup", "Once", "Mount {{ model }}.", "", ""),
			("Test", "Once", "Raise to {{ proof_pressure }}.", "{{ pct(proof_pressure, 44) }}", ""),
		)
		for product in ("Manifold", "Valve Stand", "Hose Assembly", "Component", "Other", "Power Unit"):
			steps = build_steps(D(product_type=product, model="M-1", proof_test_psi=4500), template)
			self.assertEqual([s["step"] for s in steps], ["Mount M-1.", "Raise to 4,500 psi."])
			self.assertEqual([s["circuit"] for s in steps], ["Setup", "Test"])
			self.assertEqual(steps[1]["setpoint"], "2,000 psi")

	def test_own_steps_repeat_as_a_set(self):
		"""Every step of the set for the first circuit, then every step for the second."""
		template = _own(
			("Proof", "Each Circuit", "Energize {{ circuit }}.", "", ""),
			("Proof", "Each Circuit", "Vent {{ circuit }}.", "", ""),
			("Charge", "Each Accumulator", "Charge {{ accumulator_no }}.", "{{ precharge }}", ""),
		)
		steps = build_steps(_skid(), template)
		self.assertEqual(
			[s["step"] for s in steps],
			["Energize 1.", "Vent 1.", "Energize 2.", "Vent 2.", "Charge 1.", "Charge 2."],
		)
		self.assertEqual([s["setpoint"] for s in steps[-2:]], ["900 psi", "1,200 psi"])
		self.assertEqual(steps[2]["circuit"], "Proof: Circuit 2")
		# Any number of circuits; a step can be worded for the later ones only.
		unit = _skid()
		unit.accumulators += [D(pmg_tag=t, description="Accumulator", precharge_psi=900) for t in "345"]
		later = _own(
			("A", "Each Circuit", "{% if later_circuit %}Change to {{ circuit }}.{% endif %}", "", "")
		)
		self.assertEqual([s["step"] for s in build_steps(unit, later)], [f"Change to {c}." for c in "2345"])

	def test_own_steps_for_hoses_and_proof_items(self):
		unit = D(
			product_type="Hose Assembly",
			hoses=[
				D(hose_tag="H1", test_pressure_psi=6000, hold_time_min=1),
				D(hose_tag="H2", test_pressure_psi=8000),
			],
			proof_test_items=[D(description="Block", bom_item="3", p1_psi=4500)],
		)
		template = _own(
			("Hoses", "Each Hose", "Test {{ hose }}.", "{{ test_pressure }}", ""),
			("Items", "Each Proof Test Item", "Proof {{ item }}.", "{{ p1 }}", ""),
		)
		self.assertEqual(
			[(s["step"], s["setpoint"]) for s in build_steps(unit, template)],
			[("Test H1.", "6,000 psi"), ("Test H2.", "8,000 psi"), ("Proof Block (BOM 3).", "4,500 psi")],
		)
		self.assertEqual(
			empty_repeats(D(product_type="Other"), template), ["Each Hose", "Each Proof Test Item"]
		)

	def test_blank_values_stop_a_procedure(self):
		template = _own(
			("Test", "Once", "Raise to {{ proof_pressure }}.", "{% if fluid %}{{ fluid }}{% endif %}", ""),
			("Test", "Each Accumulator", "Check it.", "{{ rated }}", ""),
		)
		unit = _skid()
		unit.proof_test_psi = 0
		blank = blank_values(unit, template)
		self.assertIn("proof test pressure", blank)
		self.assertEqual(len([b for b in blank if b.endswith("accumulator rating")]), 2)
		self.assertFalse([b for b in blank if "fluid" in b])  # the wording allows for a blank fluid
		unit.proof_test_psi = 4500
		for a in unit.accumulators:
			a.rated_psi = 3500
		self.assertEqual(blank_values(unit, template), [])

	def test_pressure_helpers(self):
		self.assertEqual(
			[pct("4,500 psi", 44), pct("4,500 psi", 22), pct("3,300 psi", 109), pct("3,300 psi", 94)],
			["2,000 psi", "1,000 psi", "3,600 psi", "3,100 psi"],  # the shop's supply skid procedure
		)
		self.assertEqual(pct("500 psi", 109), "550 psi")
		self.assertEqual(pct("[relief setting]", 109), "[109% of relief setting]")
		self.assertEqual(limits("3,300 psi", 3, 3), "3,201 to 3,399 psi")
		self.assertEqual(limits("3,000 psi", 3, 0), "2,910 to 3,000 psi")
		self.assertEqual(limits("1,001 psi", 3, 3), "971 to 1,031 psi")  # rounded inward
		self.assertEqual((pct("", 44), limits("", 3, 3)), ("", ""))

	def test_accumulator_skid_template(self):
		data = json.loads((HERE / "test_procedure_accumulator_skid.json").read_text())
		self.assertEqual(data["steps_from"], OWN_STEPS)
		for r in data["steps"]:
			values = set(REPEATS[r["repeat_for"]])
			for field in TEXT_FIELDS:
				self.assertFalse(placeholders_in(r[field]) - values, (r["step"], field))
		unit = _skid()
		for a in unit.accumulators:
			a.rated_psi = 3500
		self.assertEqual(
			set(blank_values(unit, data)), {"drawing / revision", "fluid", "target cleanliness code"}
		)
		unit.update(drawing_rev="D-1 R0", fluid="MIL-PRF-83282", target_cleanliness="16/14/11")
		steps = build_steps(unit, data)
		text = [f"{s['circuit']}|{s['step']}|{s['setpoint']}|{s['acceptance']}" for s in steps]
		self.assertFalse([t for t in text if "{" in t])
		on = [i for i, t in enumerate(text) if "|Energize solenoid 6.A on circuit" in t and "Proof" in t]
		off = [i for i, t in enumerate(text) if "de-energize solenoid 6.A" in t and "Proof" in t]
		self.assertEqual(len(on), 2)
		self.assertLess(off[0], on[1])  # circuit 1 is vented before circuit 2 is energized
		low = [t for t in text if "below its final setting" in t]
		self.assertEqual(len(low), 2)  # every circuit's relief valve
		self.assertIn("3,100 psi, then 3,300 psi", low[0])
		wi = get_work_instruction(D(steps_from=OWN_STEPS, steps=[D(r) for r in data["steps"]]))
		self.assertEqual(wi[0]["section"], "Setup")
		self.assertIn("[44% of proof test pressure]", [s["setpoint"] for sec in wi for s in sec["steps"]])

	def test_repeat_for_options(self):
		field = next(f for f in TEMPLATE_STEP["fields"] if f["fieldname"] == "repeat_for")
		self.assertEqual(field["options"].split("\n")[1:], list(REPEATS))
		types = next(f for f in UNIT["fields"] if f["fieldname"] == "product_type")["options"]
		self.assertEqual(
			next(f for f in TEMPLATE["fields"] if f["fieldname"] == "product_type")["options"], types
		)

	def test_group_templates_are_not_used_without_groups(self):
		templates = [
			D(name="HPU Test", shop="HPU", model_prefix="", steps_from="Pump / Motor Groups"),
			D(name="Skid", shop="", model_prefix="AHH-56226", steps_from=OWN_STEPS),
		]
		doc = lambda doctype, name: D(name=name, revision="1", steps_from=OWN_STEPS, steps=[])  # noqa: E731
		with (
			patch.object(frappe, "get_all", lambda *a, **k: templates, create=True),
			patch.object(frappe, "get_cached_doc", doc, create=True),
		):
			unit = _skid()
			self.assertEqual(select_template(unit)["name"], "Skid")
			unit.model = "AHH-1"
			self.assertIsNone(select_template(unit))
			hpu = make_unit()
			hpu.shop, hpu.model = "HPU", "HUH-1"
			self.assertEqual(select_template(hpu)["name"], "HPU Test")


def _own(*rows) -> dict:
	fields = ("section", "repeat_for", "step", "setpoint", "acceptance")
	return {
		"name": "Own",
		"revision": "A",
		"steps_from": OWN_STEPS,
		"steps": [dict(zip(fields, r, strict=True)) for r in rows],
	}


def _skid():
	return D(
		product_type="Power Unit",
		shop="HPU",
		model="AHH-56226-0010",
		relief_setting_psi=3300,
		max_operating_psi=3000,
		proof_test_psi=4500,
		setting_tolerance_psi=0,
		circuit_devices=[
			D(pmg_tag="1", description="Relief valve"),
			D(pmg_tag="2", description="Relief valve"),
		],
		accumulators=[
			D(pmg_tag="1", description="Accumulator", precharge_psi=900),
			D(pmg_tag="2", description="Accumulator", precharge_psi=1200),
		],
	)


def _without_stop():
	unit = make_unit()
	unit.pump_motor_groups[0].max_volume_stop_gpm = 0
	return unit


def _group(**values):
	unit = make_unit()
	unit.circuit_devices = unit.accumulators = []
	unit.pump_motor_groups = [D(pmg_tag="PMG-1", design_flow_gpm=5, **values)]
	return unit


class _FormUnit(frappe._dict):
	"""Just enough of a QC Unit document for set_test_procedure."""

	def set(self, field, value):
		self[field] = value

	def append(self, field, row):
		row = D(row)
		row.as_dict = lambda r=row: dict(r)
		self.setdefault(field, []).append(row)
