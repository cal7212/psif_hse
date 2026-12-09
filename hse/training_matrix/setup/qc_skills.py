# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Skills behind the Welding Workmanship Standard and QM-165 4.9.2, and the stages that name them.

Welding Workmanship Standard:
- 4.3 shop tests: one skill per material group and process, for the common pairs (carbon steel
  MIG, flux-core and stick; stainless TIG and MIG; aluminum TIG and MIG). Each is tagged with its
  Welding Material Group and Welding Process and lapses after 6 months without welding (4.3.6).
  Carbon to stainless joints count under the stainless skill for the same process. A pair with no
  skill here (for example stainless flux-core) falls back to the Workmanship Welder skill.
- 4.3.7 code work: Code Welder - AWS D1.1 replaces the shop test.
- 2.3.1 / 4.9 independent visual inspection: Weld Visual Inspector.
- 2.3.3 / 4.10 dye penetrant on lifting points and fittings below the oil line: PT Examiner.
- 2.1.2: the Quality Manager approves welder tests and the training of weld and PT inspectors, so
  only the Quality Manager authorizes these skills.

QM-165 4.9.2: the Final Release stage and the pressure test stages (Pressure & Function Test,
Crimp & Pressure Test, Repair Test and Field Test) name an Inspector Skill Required: Final Release
Inspector and Pressure Test Inspector.

Each skill is granted on a Technical course (TEC-10 to TEC-15), because a Skill Authorization is
submitted only once the skill's courses are current. The shop test itself is the welder's Skill
Authorization, with positions and thickness range in its Scope and the test record attached (4.3.5).

Stages: a blank Inspector Skill Required, Code Welder Skill or Workmanship Welder Skill is filled in;
a skill already chosen is never changed. Require Inspector Skill on Build Shops and the Weld
Traceability Record flag on stages stay with the Quality Manager (QM-165 4.8.2).

Existing records are left as they are, so edits made in Frappe are never overwritten.
"""

import frappe

from hse.training_matrix.matrix import enqueue_resync
from hse.training_matrix.status import ASSIGNED, ONE_TIME, PER_CERTIFICATION

QUALITY_MANAGER = "Quality Manager"
TECHNICAL = "Technical"
WELDING_STANDARD = "Welding Workmanship Standard"

WELDER_COURSE = "TEC-10"
WELD_INSPECTION_COURSE = "TEC-11"
PT_COURSE = "TEC-12"
CODE_WELDER_COURSE = "TEC-13"
PRESSURE_TEST_COURSE = "TEC-14"
FINAL_RELEASE_COURSE = "TEC-15"

COURSES = {
	WELDER_COURSE: {
		"course_title": "Welding Workmanship Standard: Welder OJT",
		# Welders come with prior welding training; this is OJT on PSIF's standard before the shop test.
		"delivery_method": "OJT (prior welding training expected)",
		"verification_method": "Practical Demonstration",
		"refresher_frequency": ONE_TIME,
		"retrain_on_revision": 1,
		"frequency_notes": "before the shop test; on revision of the standard",
	},
	WELD_INSPECTION_COURSE: {
		"course_title": "Welding Workmanship Standard: Weld Visual Inspection",
		"delivery_method": "Classroom / OJT with the sample weld set",
		"verification_method": "Practical Evaluation",
		"refresher_frequency": ONE_TIME,
		"retrain_on_revision": 1,
		"frequency_notes": "before inspecting welds; on revision of the standard",
	},
	PT_COURSE: {
		"course_title": "Dye Penetrant Testing (ASTM E165)",
		"delivery_method": "OJT on the PSIF PT kit",
		"verification_method": "Practical Demonstration",
		"refresher_frequency": ONE_TIME,
		"frequency_notes": "before performing PT; when the kit changes",
	},
	CODE_WELDER_COURSE: {
		"course_title": "AWS D1.1 Welder Performance Qualification",
		"delivery_method": "External / test by a CWI",
		"verification_method": "Valid Certificate",
		"refresher_frequency": PER_CERTIFICATION,
		"frequency_notes": "keep current per AWS D1.1 (continuity at least every 6 months)",
	},
	PRESSURE_TEST_COURSE: {
		"course_title": "QM-165 Pressure and Function Testing",
		"delivery_method": "Classroom / OJT",
		"verification_method": "Practical Evaluation",
		"refresher_frequency": ONE_TIME,
		"retrain_on_revision": 1,
		"document_number": "QM-165",
		"frequency_notes": "before performing pressure, proof, hose or field tests; on revision of QM-165",
	},
	FINAL_RELEASE_COURSE: {
		"course_title": "QM-165 Final Release",
		"delivery_method": "Classroom / OJT",
		"verification_method": "Practical Evaluation",
		"refresher_frequency": ONE_TIME,
		"retrain_on_revision": 1,
		"document_number": "QM-165",
		"frequency_notes": "before releasing units; on revision of QM-165",
	},
}

# Welding Workmanship Standard 4.3: the common material group and process pairs.
SHOP_TESTS = (
	("Carbon Steel", "GMAW (MIG)"),
	("Carbon Steel", "FCAW"),
	("Carbon Steel", "SMAW (Stick)"),
	("Stainless Steel", "GTAW (TIG)"),
	("Stainless Steel", "GMAW (MIG)"),
	("Aluminum", "GTAW (TIG)"),
	("Aluminum", "GMAW (MIG)"),
)
LAPSE_MONTHS = 6  # Welding Workmanship Standard 4.3.6


def shop_test_skill(material_group: str, process: str) -> str:
	return f"Welder Shop Test - {material_group} {process}"


WORKMANSHIP_WELDER = "Welding Workmanship Welder"
CODE_WELDER = "Code Welder - AWS D1.1"
WELD_INSPECTOR = "Weld Visual Inspector"
PT_EXAMINER = "Dye Penetrant (PT) Examiner"
PRESSURE_TEST_INSPECTOR = "Pressure Test Inspector"
FINAL_RELEASE_INSPECTOR = "Final Release Inspector"

SKILLS = {
	**{
		shop_test_skill(group, process): {
			"skill_description": f"Passed the PSIF shop test for {group}, {process} (Welding Workmanship "
			"Standard 4.3).",
			"description": "Shop test per Welding Workmanship Standard 4.3.2 to 4.3.4: fillet test, plus a "
			"groove test for groove or full-penetration welds. Record the positions and thickness range in "
			"the Skill Authorization Scope and attach the test record. Lapses after 6 months without an "
			"accepted weld in this material group and process (4.3.6); a lapsed welder re-tests.",
			"courses": (WELDER_COURSE,),
			"welding_material_group": group,
			"welding_process": process,
			"welding_lapse_months": LAPSE_MONTHS,
			"quality_manager_only": True,
		}
		for group, process in SHOP_TESTS
	},
	WORKMANSHIP_WELDER: {
		"skill_description": "In-house welding authorization for PSIF workmanship work (no code).",
		"description": "Fallback on weld stages for a material group and process with no shop-test skill "
		"(Welding Workmanship Standard 4.3). Grant it only with a passed shop test for the material and "
		"process named in the Scope.",
		"courses": (WELDER_COURSE,),
		"quality_manager_only": True,
	},
	CODE_WELDER: {
		"skill_description": "Welder performance qualification to AWS D1.1, for code work.",
		"description": "Replaces the shop test on units whose Welding Standard is Required by Design or "
		"Required by Customer (Welding Workmanship Standard 4.3.7). Attach the welder qualification record "
		"and set the expiry from it.",
		"courses": (CODE_WELDER_COURSE,),
		"quality_manager_only": True,
	},
	WELD_INSPECTOR: {
		"skill_description": "Independent visual weld inspection to the Welding Workmanship Standard.",
		"description": "Performs the independent visual inspection on Frame & Weld (Welding Workmanship "
		"Standard 2.3.1, 4.9) and may judge welder shop tests (4.3.4). Never inspects their own welds. A "
		"CWI inspects instead where a customer or code requires one.",
		"courses": (WELD_INSPECTION_COURSE,),
		"quality_manager_only": True,
	},
	PT_EXAMINER: {
		"skill_description": "In-house dye penetrant testing (ASTM E165) on the PSIF kit.",
		"description": "Performs PT on lifting lugs and lifting points and on fittings welded below the oil "
		"line, recorded on the Frame & Weld inspection (Welding Workmanship Standard 2.3.3, 4.10). "
		"Certified NDT personnel are used only where a customer or code requires them.",
		"courses": (PT_COURSE,),
		"quality_manager_only": True,
	},
	PRESSURE_TEST_INSPECTOR: {
		"skill_description": "Performs and accepts QM-165 pressure, proof, hose and field tests.",
		"description": "Inspector Skill Required on the pressure test stages: Pressure & Function Test, "
		"Crimp & Pressure Test, Repair Test and Field Test (QM-165 4.9.2).",
		"courses": (PRESSURE_TEST_COURSE,),
	},
	FINAL_RELEASE_INSPECTOR: {
		"skill_description": "Completes the QM-165 Final Release inspection.",
		"description": "Inspector Skill Required on the Final Release stages (QM-165 4.9.2).",
		"courses": (FINAL_RELEASE_COURSE,),
	},
}

PRESSURE_FLAGS = ("pmg_test", "proof_test", "hose_test")
# QM-165 4.9.2 lists Field Test with the pressure test stages; it is also the Field shop's final release.
PRESSURE_STAGE_NAMES = ("Field - Test",)
WELD_STAGE_NAMES = ("Frame & Weld",)


def _insert(values: dict) -> None:
	doc = frappe.get_doc(values)
	doc.flags.skip_resync = True
	doc.insert(ignore_permissions=True)


def create_course(course_id: str) -> bool:
	if frappe.db.exists("Training Requirement", course_id):
		return False
	_insert(
		{
			"doctype": "Training Requirement",
			"course_id": course_id,
			"avenue": TECHNICAL,
			"initial_due_basis": ASSIGNED,
			"initial_due_days": 0,
			**COURSES[course_id],
		}
	)
	return True


def create_skill(skill: str) -> bool:
	if not frappe.db.exists("DocType", "Skill") or frappe.db.exists("Skill Definition", skill):
		return False
	spec = SKILLS[skill]
	if not frappe.db.exists("Skill", skill):
		frappe.get_doc(
			{"doctype": "Skill", "skill_name": skill, "description": spec["skill_description"]}
		).insert(ignore_permissions=True)
	courses = [c for c in spec["courses"] if frappe.db.exists("Training Requirement", c)]
	if not courses:
		return False
	values = {
		"doctype": "Skill Definition",
		"skill": skill,
		"description": spec["description"],
		"courses": [{"training_requirement": c} for c in courses],
	}
	for field in ("welding_material_group", "welding_process", "welding_lapse_months"):
		if field in spec:
			values[field] = spec[field]
	if frappe.db.exists("Role", QUALITY_MANAGER):
		values["authorizer_role"] = QUALITY_MANAGER
		values["authorizer_role_only"] = int(bool(spec.get("quality_manager_only")))
	_insert(values)
	return True


def stage_skills(stage) -> dict:
	"""The skills a stage should name, by what the stage does."""
	values = {}
	if any(stage.get(f) for f in PRESSURE_FLAGS) or stage.name in PRESSURE_STAGE_NAMES:
		values["required_skill"] = PRESSURE_TEST_INSPECTOR
	elif stage.is_final_release:
		values["required_skill"] = FINAL_RELEASE_INSPECTOR
	elif stage.weld_record or stage.name in WELD_STAGE_NAMES:
		values["required_skill"] = WELD_INSPECTOR
	if stage.weld_record or stage.name in WELD_STAGE_NAMES:
		values["workmanship_welder_skill"] = WORKMANSHIP_WELDER
		values["welder_skill"] = CODE_WELDER
	return values


def set_stage_skills(only: list[str] | None = None) -> list[str]:
	"""Fill blank skill fields on enabled stages (or only the stages named). A skill already chosen
	is kept."""
	updated = []
	filters = {"disabled": 0}
	if only is not None:
		filters["name"] = ("in", only)
	stages = frappe.get_all(
		"QC Stage",
		filters=filters,
		fields=[
			"name",
			"is_final_release",
			"weld_record",
			"required_skill",
			"welder_skill",
			"workmanship_welder_skill",
			*PRESSURE_FLAGS,
		],
		order_by="name asc",
	)
	for stage in stages:
		values = {
			field: skill
			for field, skill in stage_skills(stage).items()
			if not stage.get(field) and frappe.db.exists("Skill Definition", skill)
		}
		if values:
			frappe.db.set_value("QC Stage", stage.name, values)
			updated.append(stage.name)
	return updated


def setup(stages: list[str] | None = None) -> list[str]:
	"""Courses, skills, then the stages (all enabled stages, or only those named). Returns what was
	created or filled in."""
	created = [c for c in COURSES if create_course(c)]
	created += [s for s in SKILLS if create_skill(s)]
	if created:
		enqueue_resync()
	return created + set_stage_skills(stages)
