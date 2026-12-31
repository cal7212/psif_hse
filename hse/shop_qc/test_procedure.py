# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Unit Test Procedure (QM-165 4.1.4, A.4): step-by-step test instructions for a unit.

A template takes its steps from one of two places (Steps Come From):
- Pump / Motor Groups: a power unit's steps, built from its Pump / Motor Groups, Adjustable Devices
  and Accumulators. The generator picks the steps; the template words them.
- This Template: any product the shops build. The template lists its own steps, and says what each
  one repeats for (each circuit, accumulator, hose, ...).

Setpoints and acceptance limits come from the same source as the QC Inspection's PMG test rows
(build_pmg_tests), so the procedure and the test record never disagree. Generated steps are
replaced each time the procedure is generated; steps added by hand are kept after them."""

import json
import math
import re
from functools import lru_cache
from itertools import groupby
from pathlib import Path

import frappe
from frappe import _
from frappe.utils import cstr, flt, now_datetime

SETUP = "Setup"
FINAL = "Final"
UNASSIGNED = "Other"
RELIEF_SEARCH_MARGIN_PCT = 10  # how far the compensator may be raised past the relief setting
MOTOR_CURRENT = "Motor Current"
VOLTAGE_TOLERANCE_PCT = 10  # NEMA MG 1 running voltage range
STEP_FIELDS = ("circuit", "step", "setpoint", "acceptance", "record_on")
TEXT_FIELDS = ("step", "setpoint", "acceptance", "record_on")
SIGN_OFF_FIELDS = ("performed_by", "performed_by_name", "signature", "signed_on")
TEMPLATE_DOCTYPE = "QC Test Procedure Template"
APPROVED = "Approved"
BUILT_IN = "Built-in"
POWER_UNIT = "Power Unit"
GROUP_STEPS = "Pump / Motor Groups"
OWN_STEPS = "This Template"
REV_A = Path(__file__).resolve().parent / "test_procedure_rev_a.json"

# What the generator supplies to each step's wording. Labels are what the Work Instruction prints
# in place of a value; a flag (True / False) decides an optional phrase.
UNIT_VALUES = {
	"drawing_rev": "drawing / revision",
	"fluid": "fluid",
	"cleanliness": "target cleanliness code",
	"voltage": "supply voltage",
	"phase": "phase",
	"hz": "frequency",
	"control_voltage": "control voltage",
	"has_relief": "flag: any group has a relief setting",
	"has_compensator": "flag: any group has a compensator",
	"has_volume_stop": "flag: any group has a max volume stop",
	"has_devices": "flag: the unit has adjustable devices",
	"has_accumulators": "flag: the unit has accumulators",
	"proof_pressure": "proof test pressure",
}
PMG_VALUES = {
	"tag": "PMG tag",
	"service": "service",
	"nameplate": "motor and pump (description, BOM, SN)",
	"rotation": "pump rotation",
	"rpm": "motor RPM",
	"fla": "motor FLA",
	"service_factor": "service factor",
	"max_amps": "max motor amps",
	"amps_limit": "max motor amps (A)",
	"relief": "relief setting",
	"relief_tolerance": "relief tolerance",
	"relief_max": "relief setting + tolerance",
	"relief_search_max": "relief setting + 10%",
	"relief_by_pressure": "flag: relief set by pressure",
	"compensator": "compensator setting",
	"compensator_tolerance": "compensator tolerance",
	"stop_gpm": "max volume stop flow",
	"stop_amps": "max volume stop current",
	"has_volume_stop": "flag: the group has a max volume stop",
	"judge_flow": "flag: flow judged against limits (new build)",
	"flow_min": "min flow",
	"flow_max": "max flow",
	"case_flow_max": "max case flow",
	"load_below": "flag: test pressure held below the setting",
	"limit_name": "compensator or relief",
	"load_setpoint": "test pressure",
	"stop_load_below": "flag: volume stop set below the setting",
	"stop_limit_name": "compensator or relief",
	"stop_load_setpoint": "volume stop test pressure",
	"three_phase": "flag: three-phase motor",
	"imbalance_max": "max current imbalance (%)",
	"volts_min": "nameplate voltage - 10%",
	"volts_max": "nameplate voltage + 10%",
	"temp_rise_max": "max temperature rise",
	"sound_limit": "sound limit",
}
DEVICE_VALUES = {
	"supplied_by": "pump group supplying the circuit",
	"device": "device (description, BOM)",
	"design_setting": "design setting",
	"comment": "device note",
}
ACCUMULATOR_VALUES = {
	"accumulator": "accumulator (description, BOM, SN)",
	"supplied_by": "pump group supplying the circuit",
	"rated": "accumulator rating",
	"protecting_relief": "relief protecting the circuit",
	"precharge": "pre-charge",
	"precharge_tolerance": "pre-charge tolerance",
	"system_pressure": "system pressure",
}

SECTIONS = (
	"Setup",
	"Each Pump / Motor Group",
	"Each Adjustable Device",
	"Each Accumulator",
	"Final",
)
# step_key: (section, applies when, values). The generator decides when and in what order a step
# is used; the template decides its wording.
STEP_KEYS = {
	"setup.jha": ("Setup", "Always", UNIT_VALUES),
	"setup.schematics": ("Setup", "Always", UNIT_VALUES),
	"setup.fill": ("Setup", "Always", UNIT_VALUES),
	"setup.instruments": ("Setup", "Always", UNIT_VALUES),
	"setup.supply": ("Setup", "The unit has a supply or control voltage", UNIT_VALUES),
	"setup.prestart": ("Setup", "Always", UNIT_VALUES),
	"pmg.nameplate": ("Each Pump / Motor Group", "Always", PMG_VALUES),
	"pmg.max_amps": ("Each Pump / Motor Group", "Always", PMG_VALUES),
	"acc.rating": ("Each Accumulator", "Before the circuit's first start", ACCUMULATOR_VALUES),
	"acc.precharge": ("Each Accumulator", "Before the circuit's first start", ACCUMULATOR_VALUES),
	"pmg.rotation": ("Each Pump / Motor Group", "Always", PMG_VALUES),
	"pmg.prime": ("Each Pump / Motor Group", "Always", PMG_VALUES),
	"pmg.stop_by_flow": ("Each Pump / Motor Group", "Max volume stop set by flow", PMG_VALUES),
	"pmg.raise_compensator": ("Each Pump / Motor Group", "Relief and compensator", PMG_VALUES),
	"pmg.relief_dead_headed": (
		"Each Pump / Motor Group",
		"Relief and compensator; relief set by pressure",
		PMG_VALUES,
	),
	"pmg.relief_current_dead_headed": (
		"Each Pump / Motor Group",
		"Relief and compensator; relief set by motor current",
		PMG_VALUES,
	),
	"pmg.compensator": ("Each Pump / Motor Group", "Relief and compensator", PMG_VALUES),
	"pmg.relief": ("Each Pump / Motor Group", "Relief only; set by pressure", PMG_VALUES),
	"pmg.relief_current": ("Each Pump / Motor Group", "Relief only; set by motor current", PMG_VALUES),
	"pmg.compensator_only": ("Each Pump / Motor Group", "Compensator with no relief setting", PMG_VALUES),
	"pmg.case_drain": ("Each Pump / Motor Group", "Compensator and a case flow limit", PMG_VALUES),
	"pmg.stop_by_current": (
		"Each Pump / Motor Group",
		"Max volume stop set by motor current (no flow setting)",
		PMG_VALUES,
	),
	"device.set": ("Each Adjustable Device", "After the group's pressure settings", DEVICE_VALUES),
	"acc.charge": ("Each Accumulator", "After the circuit's pressure settings", ACCUMULATOR_VALUES),
	"pmg.flow_amps_voltage": ("Each Pump / Motor Group", "Always", PMG_VALUES),
	"pmg.heat_run": ("Each Pump / Motor Group", "New build", PMG_VALUES),
	"pmg.sound": ("Each Pump / Motor Group", "New build", PMG_VALUES),
	"pmg.leaks": ("Each Pump / Motor Group", "Always", PMG_VALUES),
	"acc.dump": ("Each Accumulator", "Accumulator has a dump valve; at shutdown", ACCUMULATOR_VALUES),
	"final.functions": ("Final", "Always", UNIT_VALUES),
	"final.proof": ("Final", "The unit has proof test items or a hydrostatic test", UNIT_VALUES),
	"final.recheck": ("Final", "Always", UNIT_VALUES),
	"final.lockout": ("Final", "Always", UNIT_VALUES),
}

# Steps a template lists itself: what a step can repeat for, and the values its wording can use.
OWN_UNIT_VALUES = {
	**UNIT_VALUES,
	"model": "model / part number",
	"serial_no": "serial number",
	"relief": "relief setting",
	"relief_tolerance": "relief tolerance",
	"max_operating": "max operating pressure",
	"flow": "design flow",
	"has_circuits": "flag: the unit has more than one circuit",
}
CIRCUIT_VALUES = {
	"circuit": "circuit",
	"circuit_no": "circuit number",
	"later_circuit": "flag: not the first circuit",
	"relief": "relief setting",
	"relief_tolerance": "relief tolerance",
}
HOSE_VALUES = {
	"hose": "hose tag",
	"hose_no": "hose number",
	"part_number": "hose part number",
	"working_pressure": "working pressure",
	"test_pressure": "test pressure",
	"hold_time": "hold time",
}
PROOF_ITEM_VALUES = {
	"item": "proof test item (description, BOM, SN)",
	"item_no": "item number",
	"p1": "proof pressure P1",
	"p2": "proof pressure P2",
}
ONCE = "Once"
EACH_CIRCUIT = "Each Circuit"
EACH_PMG = "Each Pump / Motor Group"
EACH_DEVICE = "Each Adjustable Device"
EACH_ACCUMULATOR = "Each Accumulator"
EACH_HOSE = "Each Hose"
EACH_PROOF_ITEM = "Each Proof Test Item"
REPEATS = {
	ONCE: OWN_UNIT_VALUES,
	EACH_CIRCUIT: {**OWN_UNIT_VALUES, **CIRCUIT_VALUES},
	EACH_PMG: {**OWN_UNIT_VALUES, **PMG_VALUES},
	EACH_DEVICE: {**OWN_UNIT_VALUES, **CIRCUIT_VALUES, **DEVICE_VALUES, "device_no": "device number"},
	EACH_ACCUMULATOR: {
		**OWN_UNIT_VALUES,
		**CIRCUIT_VALUES,
		**ACCUMULATOR_VALUES,
		"accumulator_no": "accumulator number",
		"volume": "accumulator volume",
	},
	EACH_HOSE: {**OWN_UNIT_VALUES, **HOSE_VALUES},
	EACH_PROOF_ITEM: {**OWN_UNIT_VALUES, **PROOF_ITEM_VALUES},
}


def psi(value) -> str:
	return f"{flt(value):,.0f} psi"


def num(value) -> str:
	return f"{flt(value):g}"


def num_or_blank(value) -> str:
	return num(value) if flt(value) else ""


def psi_or_blank(value) -> str:
	return psi(value) if flt(value) else ""


def plus_minus(value, tol) -> str:
	return f"{psi(value)} ± {num(tol)} psi" if flt(tol) else psi(value)


def join(*parts, sep=", ") -> str:
	return sep.join(cstr(p).strip() for p in parts if p and cstr(p).strip())


def pressure(text) -> float | None:
	"""The number in a pressure value such as "3,300 psi"; None when it is not one."""
	m = re.fullmatch(r"\s*([\d,]+(?:\.\d+)?)\s*(?:psi)?\s*", cstr(text), re.IGNORECASE)
	return flt(m.group(1).replace(",", "")) if m else None


def _is_label(text) -> bool:
	return text.startswith("[") and text.endswith("]")


def pct(value, percent) -> str:
	"""{{ pct(proof_pressure, 44) }}: that share of a pressure, to the nearest 50 psi (10 psi below
	500 psi)."""
	text = cstr(value).strip()
	if not text:
		return ""
	if _is_label(text):
		return f"[{num(percent)}% of {text[1:-1]}]"
	number = pressure(text)
	if number is None:
		frappe.throw(
			_("{0} is not a pressure, so {1}% of it cannot be worked out.").format(text, num(percent))
		)
	number = number * flt(percent) / 100
	step = 10 if number < 500 else 50
	return psi(math.floor(number / step + 0.5) * step)


def limits(value, minus=0, plus=0) -> str:
	"""{{ limits(relief, 3, 3) }}: a pressure's lowest and highest accepted reading, from percent
	tolerances. Rounded inward, so the range is never wider than the tolerance."""
	text = cstr(value).strip()
	if not text:
		return ""
	if _is_label(text):
		return f"[{text[1:-1]} -{num(minus)}% / +{num(plus)}%]"
	number = pressure(text)
	if number is None:
		frappe.throw(_("{0} is not a pressure, so its limits cannot be worked out.").format(text))
	low = math.ceil(round(number * (1 - flt(minus) / 100), 6))
	high = math.floor(round(number * (1 + flt(plus) / 100), 6))
	return f"{low:,} to {high:,} psi"


@lru_cache(maxsize=1)
def jinja_env():
	from jinja2.sandbox import SandboxedEnvironment

	env = SandboxedEnvironment(autoescape=False, keep_trailing_newline=False)
	env.globals.update(join=join, pct=pct, limits=limits)
	return env


def render(text, values: dict) -> str:
	text = cstr(text)
	if "{" not in text:
		return text.strip()
	return jinja_env().from_string(text).render(values).strip()


def placeholders_in(text) -> set[str]:
	from jinja2 import meta

	return meta.find_undeclared_variables(jinja_env().parse(cstr(text))) - set(jinja_env().globals)


class Steps(list):
	def add(self, key, circuit, values=None):
		self.append({"key": key, "circuit": circuit, "values": values or {}})


# ---- templates ----


def built_in_template() -> dict:
	rev = json.loads(REV_A.read_text())
	return {"name": BUILT_IN, "revision": rev["revision"], "steps_from": GROUP_STEPS, "steps": rev["steps"]}


def lists_own_steps(template) -> bool:
	return bool(template) and template.get("steps_from") == OWN_STEPS


def has_group_steps(unit) -> bool:
	"""Whether the generator can build this unit's steps from its Pump / Motor Groups."""
	return unit.product_type == POWER_UNIT and bool(unit.get("pump_motor_groups"))


def select_template(unit) -> dict | None:
	"""The template chosen on the unit (Use Template) when it is still Approved for the unit's
	product; otherwise the Approved template that fits the unit most closely (shop, then the
	longest model prefix). With none approved, a power unit with Pump / Motor Groups gets the
	built-in wording (Rev A) and any other unit gets None."""
	chosen = chosen_template(unit)
	if chosen:
		return template_dict(chosen)
	best, best_rank = None, None
	for t in frappe.get_all(
		TEMPLATE_DOCTYPE,
		filters={"status": APPROVED, "product_type": unit.product_type},
		fields=["name", "shop", "model_prefix", "steps_from"],
	):
		if not lists_own_steps(t) and not has_group_steps(unit):
			continue
		if t.shop and t.shop != unit.get("shop"):
			continue
		prefix = cstr(t.model_prefix).strip().upper()
		if prefix and not cstr(unit.get("model")).strip().upper().startswith(prefix):
			continue
		rank = (1 if t.shop else 0, len(prefix), 0 if lists_own_steps(t) else 1)
		if best_rank is None or rank > best_rank:
			best, best_rank = t.name, rank
	if best:
		return template_dict(best)
	return built_in_template() if has_group_steps(unit) else None


def chosen_template(unit) -> str | None:
	"""The unit's Use Template, if it is Approved for the unit's product type and its steps can be
	built for the unit."""
	name = unit.get("test_procedure_template_choice")
	if not name:
		return None
	t = frappe.db.get_value(TEMPLATE_DOCTYPE, name, ["status", "product_type", "steps_from"], as_dict=True)
	if (
		t
		and t.status == APPROVED
		and t.product_type == unit.product_type
		and (lists_own_steps(t) or has_group_steps(unit))
	):
		return name
	return None


def template_choice_error(unit) -> str | None:
	name = unit.get("test_procedure_template_choice")
	if name and not chosen_template(unit):
		return _(
			"Use Template {0} is not Approved for {1} units, or needs Pump / Motor Groups this unit does "
			"not list. Pick another Approved template or clear Use Template."
		).format(name, unit.product_type)
	return None


def template_dict(name) -> dict:
	doc = frappe.get_cached_doc(TEMPLATE_DOCTYPE, name)
	return {
		"name": doc.name,
		"revision": doc.revision,
		"steps_from": doc.get("steps_from") or GROUP_STEPS,
		"steps": [
			{f: r.get(f) for f in ("step_key", "insert_after", "section", "repeat_for", *TEXT_FIELDS)}
			for r in doc.steps
		],
	}


def apply_template(planned: Steps, template: dict) -> list[dict]:
	"""Word the planned steps from the template. A template row with a step key words that step;
	a row with no key is an added step, placed after each use of its Insert After step and worded
	with that step's values."""
	worded, added = {}, {}
	for row in template["steps"]:
		if row.get("step_key"):
			worded[row["step_key"]] = row
		elif row.get("insert_after"):
			added.setdefault(row["insert_after"], []).append(row)
	default = None
	out = []
	for p in planned:
		row = worded.get(p["key"])
		if row is None:  # a template saved before this step existed
			default = default or {r["step_key"]: r for r in built_in_template()["steps"]}
			row = default[p["key"]]
		for r in (row, *added.get(p["key"], [])):
			out.append(
				{
					"generated": 1,
					"circuit": p["circuit"],
					**{f: render(r.get(f), p["values"]) or None for f in TEXT_FIELDS},
				}
			)
	return [r for r in out if r["step"]]


def build_steps(unit, template: dict | None = None) -> list[dict]:
	"""The generated steps for a unit; [] when no template fits it."""
	template = template or select_template(unit)
	if not template:
		return []
	if lists_own_steps(template):
		return own_steps(unit, template)
	return apply_template(plan_steps(unit), template) if has_group_steps(unit) else []


# ---- steps a template lists itself ----


def step_blocks(rows) -> list[tuple[str, str, list]]:
	"""(section, repeat for, rows) for each run of steps that share both. A run repeats as a whole:
	circuit 1 goes through every step of the run, then circuit 2."""
	key = lambda r: (cstr(r.get("section")).strip(), r.get("repeat_for") or ONCE)  # noqa: E731
	return [(section, repeat, list(run)) for (section, repeat), run in groupby(rows or [], key=key)]


def own_steps(unit, template: dict) -> list[dict]:
	out = []
	for section, repeat, rows in step_blocks(template["steps"]):
		for label, values in repeat_items(unit, repeat):
			for r in rows:
				out.append(
					{
						"generated": 1,
						"circuit": join(section, label, sep=": ")[:140],
						**{f: render(r.get(f), values) or None for f in TEXT_FIELDS},
					}
				)
	return [r for r in out if r["step"]]


def circuits_of(unit) -> list[str]:
	"""The unit's circuits, in the order its groups, devices and accumulators name them."""
	rows = [
		*(unit.get("pump_motor_groups") or []),
		*(unit.get("circuit_devices") or []),
		*(unit.get("accumulators") or []),
	]
	return list(dict.fromkeys(cstr(r.pmg_tag).strip() for r in rows if cstr(r.pmg_tag).strip()))


def repeat_items(unit, repeat: str) -> list[tuple[str, dict]]:
	"""(label, values) for each thing a step repeats for; one unlabelled item for a Once step."""
	uv = own_unit_values(unit)
	circuits = circuits_of(unit)

	def circuit_values(tag) -> dict:
		from hse.shop_qc.doctype.qc_inspection.qc_inspection import circuit_relief

		tag = cstr(tag).strip()
		relief = circuit_relief(unit, tag)
		no = circuits.index(tag) + 1 if tag in circuits else 0
		return {
			**uv,
			"circuit": tag,
			"circuit_no": cstr(no or ""),
			"later_circuit": no > 1,
			"relief": psi_or_blank(relief),
			"relief_tolerance": num_or_blank(setting_tolerance(unit, relief)),
		}

	if repeat == EACH_CIRCUIT:
		return [(_("Circuit {0}").format(tag), circuit_values(tag)) for tag in circuits]
	if repeat == EACH_PMG:
		from hse.shop_qc.doctype.qc_inspection.qc_inspection import build_pmg_tests

		if unit.product_type != POWER_UNIT:
			return []
		lims = {r["pmg_tag"]: frappe._dict(r) for r in build_pmg_tests(unit)}
		return [
			(g.pmg_tag, {**uv, **pmg_values(unit, g, lims.get(g.pmg_tag) or frappe._dict())})
			for g in unit.get("pump_motor_groups") or []
		]
	if repeat == EACH_DEVICE:
		return [
			(
				f"{i}, {component_ref(d.description or _('device'), d.bom_item)}",
				{
					**circuit_values(d.pmg_tag),
					**device_values(d, cstr(d.pmg_tag)),
					"device_no": cstr(i),
				},
			)
			for i, d in enumerate(unit.get("circuit_devices") or [], 1)
		]
	if repeat == EACH_ACCUMULATOR:
		out = []
		for i, a in enumerate(unit.get("accumulators") or [], 1):
			cv = circuit_values(a.pmg_tag)
			values = {
				**cv,
				**accumulator_values(a, flt(unit.setting_tolerance_psi), pressure(cv["relief"])),
				"supplied_by": cstr(a.pmg_tag),
				"system_pressure": uv["max_operating"],
				"accumulator_no": cstr(i),
				"volume": f"{num(a.volume_gal)} gal" if flt(a.get("volume_gal")) else "",
			}
			out.append((f"{i}, {accumulator_ref(a)}", values))
		return out
	if repeat == EACH_HOSE:
		return [
			(
				cstr(h.hose_tag) or cstr(i),
				{
					**uv,
					"hose": cstr(h.hose_tag),
					"hose_no": cstr(i),
					"part_number": cstr(h.part_number),
					"working_pressure": psi_or_blank(h.working_pressure_psi),
					"test_pressure": psi_or_blank(h.test_pressure_psi),
					"hold_time": f"{num(h.hold_time_min)} min" if flt(h.hold_time_min) else "",
				},
			)
			for i, h in enumerate(unit.get("hoses") or [], 1)
		]
	if repeat == EACH_PROOF_ITEM:
		return [
			(
				f"{i}, {component_ref(p.description or _('item'), p.bom_item, p.serial_no)}",
				{
					**uv,
					"item": component_ref(p.description or _("item"), p.bom_item, p.serial_no),
					"item_no": cstr(i),
					"p1": psi_or_blank(p.p1_psi),
					"p2": psi_or_blank(p.p2_psi),
				},
			)
			for i, p in enumerate(unit.get("proof_test_items") or [], 1)
		]
	return [("", uv)]


def setting_tolerance(unit, setting) -> float:
	"""The unit's setting tolerance, else 3% of the setting (QM-165 A.4)."""
	from hse.shop_qc.doctype.qc_inspection.qc_inspection import PMG_SETTING_TOLERANCE_PCT

	return flt(unit.setting_tolerance_psi) or round(flt(setting) * PMG_SETTING_TOLERANCE_PCT / 100)


def own_unit_values(unit) -> dict:
	return {
		**unit_values(unit),
		"model": cstr(unit.get("model")),
		"serial_no": cstr(unit.get("serial_no")),
		"relief": psi_or_blank(unit.get("relief_setting_psi")),
		"relief_tolerance": num_or_blank(setting_tolerance(unit, unit.get("relief_setting_psi"))),
		"max_operating": psi_or_blank(unit.get("max_operating_psi")),
		"flow": f"{num(unit.get('flow_gpm'))} GPM" if flt(unit.get("flow_gpm")) else "",
		"has_circuits": len(circuits_of(unit)) > 1,
	}


def _tested_names(text) -> set[str]:
	"""Values a wording checks with {% if %}, so a blank one is expected."""
	return {
		n for cond in re.findall(r"{%-?\s*(?:el)?if\b(.*?)%}", cstr(text)) for n in re.findall(r"\w+", cond)
	}


def blank_values(unit, template: dict) -> list[str]:
	"""Values the template's own steps print that the unit leaves blank. A test step with a missing
	pressure must never reach the tester."""
	out = []
	for _section, repeat, rows in step_blocks(template["steps"]):
		labels = REPEATS.get(repeat) or {}
		for label, values in repeat_items(unit, repeat):
			for r in rows:
				for f in TEXT_FIELDS:
					for name in sorted(placeholders_in(r.get(f)) - _tested_names(r.get(f))):
						if labels.get(name, "").startswith("flag:") or cstr(values.get(name)).strip():
							continue
						out.append(join(label, labels.get(name, name), sep=": "))
	return list(dict.fromkeys(out))


def empty_repeats(unit, template: dict) -> list[str]:
	"""What the template has steps for but the unit lists none of."""
	repeats = dict.fromkeys(repeat for _section, repeat, _rows in step_blocks(template["steps"]))
	return [r for r in repeats if not repeat_items(unit, r)]


def plan_steps(unit) -> Steps:
	"""Which steps the unit needs, in test order, with the values for each."""
	from hse.shop_qc.doctype.qc_inspection.qc_inspection import build_pmg_tests

	limits = {r["pmg_tag"]: frappe._dict(r) for r in build_pmg_tests(unit)}
	devices, accumulators = {}, {}
	for d in unit.get("circuit_devices") or []:
		devices.setdefault(d.pmg_tag or UNASSIGNED, []).append(d)
	for a in unit.get("accumulators") or []:
		accumulators.setdefault(a.pmg_tag or UNASSIGNED, []).append(a)
	acc_tol = flt(unit.setting_tolerance_psi)

	steps = Steps()
	uv = unit_values(unit)
	setup_steps(steps, unit, uv)
	for g in unit.pump_motor_groups:
		pmg_steps(
			steps,
			unit,
			g,
			limits.get(g.pmg_tag) or frappe._dict(),
			devices.pop(g.pmg_tag, []),
			accumulators.pop(g.pmg_tag, []),
			acc_tol,
		)
	# Circuits of their own (e.g. ACC on an accumulator stand) and untagged devices.
	system_relief = flt(unit.relief_setting_psi)
	supplier = _("the pump group that supplies this circuit")
	for circuit in dict.fromkeys([*devices, *accumulators]):
		for a in accumulators.get(circuit, []):
			accumulator_pre_steps(steps, circuit, a, acc_tol, system_relief)
		for d in devices.get(circuit, []):
			device_step(steps, circuit, d, supplier)
		for a in accumulators.get(circuit, []):
			accumulator_charge_steps(steps, circuit, a, supplier, system_relief)
		for a in accumulators.get(circuit, []):
			accumulator_dump_step(steps, circuit, a)
	final_steps(steps, unit, uv)
	return steps


def unit_values(unit) -> dict:
	groups = unit.get("pump_motor_groups") or []
	return {
		"drawing_rev": cstr(unit.drawing_rev),
		"fluid": cstr(unit.fluid),
		"cleanliness": cstr(unit.target_cleanliness),
		"voltage": cstr(unit.voltage),
		"phase": cstr(unit.phase),
		"hz": cstr(unit.hz),
		"control_voltage": cstr(unit.control_voltage),
		"has_relief": any(flt(g.relief_setting_psi) for g in groups),
		"has_compensator": any(flt(g.compensator_setting_psi) for g in groups),
		"has_volume_stop": any(
			flt(g.get("max_volume_stop_gpm")) or flt(g.get("max_volume_stop_amps")) for g in groups
		),
		"has_devices": bool(unit.get("circuit_devices")),
		"has_accumulators": bool(unit.get("accumulators")),
		"proof_pressure": psi_or_blank(unit.proof_test_psi),
	}


def setup_steps(steps: Steps, unit, uv):
	for key in ("setup.jha", "setup.schematics", "setup.fill", "setup.instruments"):
		steps.add(key, SETUP, uv)
	if unit.voltage or unit.control_voltage:
		steps.add("setup.supply", SETUP, uv)
	steps.add("setup.prestart", SETUP, uv)


def pmg_values(unit, g, lim) -> dict:
	from hse.shop_qc.doctype.qc_inspection.qc_inspection import AMPS_IMBALANCE_MAX_PCT, parse_number

	relief, comp = flt(g.relief_setting_psi), flt(g.compensator_setting_psi)
	relief_tol = flt(lim.tolerance_psi)
	comp_tol = flt(lim.compensator_tolerance_psi) or relief_tol
	max_amps = flt(lim.amps_max)
	stop_gpm, stop_amps = flt(g.get("max_volume_stop_gpm")), flt(g.get("max_volume_stop_amps"))
	new_build = unit.job_type != "Repair"
	# Pressure for flow and current readings: below the pressure that would compensate the pump
	# or open its relief.
	limit, limit_name = (comp, _("compensator")) if comp else (relief, _("relief"))
	test_psi = flt(unit.max_operating_psi)
	below = bool(limit and (not test_psi or test_psi >= limit))
	load_setpoint = _("Below {0}").format(psi(limit)) if below else psi_or_blank(test_psi)
	# Motor current at the max volume stop needs pressure; it is read just below the compensator
	# setting, where the stroked pump loads the motor most.
	if comp:
		stop_below, stop_name, stop_setpoint = True, _("compensator"), _("Below {0}").format(psi(comp))
	else:
		stop_below, stop_name, stop_setpoint = below, limit_name, load_setpoint
	volts = parse_number(g.motor_voltage)
	return {
		"tag": cstr(g.pmg_tag),
		"service": cstr(g.service),
		"nameplate": nameplate_text(g),
		"rotation": cstr(g.pump_rotation),
		"rpm": cstr(g.motor_rpm or ""),
		"fla": num(g.motor_fla),
		"service_factor": num(flt(g.get("service_factor")) or 1),
		"max_amps": num_or_blank(max_amps),
		"amps_limit": f"{num(max_amps)} A" if max_amps else _("the max motor amps"),
		"relief": psi_or_blank(relief),
		"relief_tolerance": num_or_blank(relief_tol),
		"relief_max": psi(relief + relief_tol),
		"relief_search_max": psi(round(relief * (1 + RELIEF_SEARCH_MARGIN_PCT / 100))),
		"relief_by_pressure": g.get("relief_set_by") != MOTOR_CURRENT,
		"compensator": psi_or_blank(comp),
		"compensator_tolerance": num_or_blank(comp_tol),
		"stop_gpm": num_or_blank(stop_gpm),
		"stop_amps": num_or_blank(stop_amps),
		"has_volume_stop": bool(stop_gpm or stop_amps),
		"judge_flow": bool(new_build and flt(lim.flow_min_gpm) and flt(lim.flow_max_gpm)),
		"flow_min": num(lim.flow_min_gpm),
		"flow_max": num(lim.flow_max_gpm),
		"case_flow_max": num_or_blank(lim.case_flow_max_gpm),
		"load_below": below,
		"limit_name": limit_name,
		"load_setpoint": load_setpoint,
		"stop_load_below": stop_below,
		"stop_limit_name": stop_name,
		"stop_load_setpoint": stop_setpoint,
		"three_phase": cstr(unit.get("phase")).strip() != "1",
		"imbalance_max": num(AMPS_IMBALANCE_MAX_PCT),
		"volts_min": f"{volts * (1 - VOLTAGE_TOLERANCE_PCT / 100):,.0f}" if volts else "",
		"volts_max": f"{volts * (1 + VOLTAGE_TOLERANCE_PCT / 100):,.0f}" if volts else "",
		"temp_rise_max": num_or_blank(lim.temp_rise_max_f),
		"sound_limit": num_or_blank(lim.sound_limit_db),
	}


def pmg_steps(steps: Steps, unit, g, lim, devices, accumulators, acc_tol):
	tag = g.pmg_tag
	v = pmg_values(unit, g, lim)
	relief, comp = flt(g.relief_setting_psi), flt(g.compensator_setting_psi)
	by_current = not v["relief_by_pressure"]
	stop_gpm, stop_amps = flt(g.get("max_volume_stop_gpm")), flt(g.get("max_volume_stop_amps"))

	steps.add("pmg.nameplate", tag, v)
	steps.add("pmg.max_amps", tag, v)
	for a in accumulators:
		accumulator_pre_steps(steps, tag, a, acc_tol, relief or flt(unit.relief_setting_psi))
	steps.add("pmg.rotation", tag, v)
	steps.add("pmg.prime", tag, v)
	if stop_gpm:
		steps.add("pmg.stop_by_flow", tag, v)
	if relief and comp:
		steps.add("pmg.raise_compensator", tag, v)
		steps.add("pmg.relief_current_dead_headed" if by_current else "pmg.relief_dead_headed", tag, v)
		steps.add("pmg.compensator", tag, v)
	elif relief:
		steps.add("pmg.relief_current" if by_current else "pmg.relief", tag, v)
	elif comp:
		steps.add("pmg.compensator_only", tag, v)
	if comp and flt(lim.case_flow_max_gpm):
		steps.add("pmg.case_drain", tag, v)
	if stop_amps and not stop_gpm:
		steps.add("pmg.stop_by_current", tag, v)
	for d in devices:
		device_step(steps, tag, d, tag)
	for a in accumulators:
		accumulator_charge_steps(steps, tag, a, tag, comp or relief)
	# Running amps are recorded once, here, on every leg. Settings made by current above are
	# adjusted to the reading but not recorded.
	steps.add("pmg.flow_amps_voltage", tag, v)
	if unit.job_type != "Repair":
		steps.add("pmg.heat_run", tag, v)
		steps.add("pmg.sound", tag, v)
	steps.add("pmg.leaks", tag, v)
	# Shutting down ends the group's run, so the dump valve is proved last.
	for a in accumulators:
		accumulator_dump_step(steps, tag, a)


def component_ref(description, bom_item, serial_no=None) -> str:
	"""A component as the procedure names it: what it is (e.g. "relief valve"), then its BOM item
	and serial number. No brand or part number."""
	ids = [
		_("BOM {0}").format(cstr(bom_item).strip()) if cstr(bom_item).strip() else "",
		_("SN {0}").format(cstr(serial_no).strip()) if cstr(serial_no).strip() else "",
	]
	ids = ", ".join(x for x in ids if x) or _("no BOM number on the unit")
	return f"{cstr(description).strip()} ({ids})"


def nameplate_text(g) -> str:
	motor = component_ref(
		join(
			_("Motor"),
			flt(g.motor_hp) and f"{num(g.motor_hp)} HP",
			g.motor_rpm and f"{g.motor_rpm} RPM",
			g.motor_voltage and f"{g.motor_voltage} V",
			flt(g.motor_fla) and f"FLA {num(g.motor_fla)}",
		),
		g.motor_bom_item,
		g.motor_serial,
	)
	pump = component_ref(
		join(
			_("{0} pump").format(g.pump_type) if g.pump_type else _("Pump"),
			flt(g.displacement) and f"{num(g.displacement)} {g.displacement_uom or ''}".strip(),
		),
		g.pump_bom_item,
		g.pump_serial,
	)
	return f"{motor}; {pump}"


def device_values(d, supplied_by) -> dict:
	return {
		"supplied_by": supplied_by,
		"device": component_ref(d.description or _("device"), d.bom_item),
		"design_setting": cstr(d.design_setting),
		"comment": cstr(d.comment).strip(),
	}


def device_step(steps: Steps, circuit, d, supplied_by):
	steps.add("device.set", circuit, device_values(d, supplied_by))


def accumulator_ref(a) -> str:
	return component_ref(a.description or _("accumulator"), a.bom_item, a.serial_no)


def accumulator_values(a, tol, relief) -> dict:
	from hse.shop_qc.doctype.qc_inspection.qc_inspection import PMG_SETTING_TOLERANCE_PCT

	# Same tolerance as the Accumulators test row (QM-165 A.4).
	tol = tol or round(flt(a.precharge_psi) * PMG_SETTING_TOLERANCE_PCT / 100)
	return {
		"accumulator": accumulator_ref(a),
		"rated": psi_or_blank(a.get("rated_psi")),
		"protecting_relief": psi_or_blank(relief),
		"precharge": psi_or_blank(a.precharge_psi),
		"precharge_tolerance": num_or_blank(tol),
	}


def accumulator_pre_steps(steps: Steps, circuit, a, tol, relief):
	"""Before the circuit is charged: the accumulator's rating against the relief that protects it,
	then its gas pre-charge."""
	values = accumulator_values(a, tol, relief)
	steps.add("acc.rating", circuit, values)
	steps.add("acc.precharge", circuit, values)


def accumulator_charge_steps(steps: Steps, circuit, a, supplied_by, system_psi):
	"""After the circuit's pressures are set: charge the accumulator and check for leaks."""
	steps.add(
		"acc.charge",
		circuit,
		{
			"accumulator": accumulator_ref(a),
			"supplied_by": supplied_by,
			"system_pressure": psi_or_blank(system_psi),
		},
	)


def accumulator_dump_step(steps: Steps, circuit, a):
	"""At shutdown: prove the dump (bleed-down) valve discharges the accumulator."""
	if a.get("has_dump_valve"):
		steps.add("acc.dump", circuit, {"accumulator": accumulator_ref(a)})


def final_steps(steps: Steps, unit, uv):
	steps.add("final.functions", FINAL, uv)
	if unit.get("proof_test_items") or unit.get("test_hydrostatic"):
		steps.add("final.proof", FINAL, uv)
	steps.add("final.recheck", FINAL, uv)
	steps.add("final.lockout", FINAL, uv)


# ---- Work Instruction ----


def specimen(values: dict) -> dict:
	"""Values for printing a template as a Work Instruction: each value as its [label]; flags on."""
	return {k: True if label.startswith("flag:") else f"[{label}]" for k, label in values.items()}


def get_work_instruction(doc) -> list[dict]:
	"""The template's steps by section, worded with [labels] in place of the unit's values
	(Jinja method for the Test Procedure Work Instruction print format)."""
	if lists_own_steps(doc):
		return own_work_instruction(doc)
	added = {}
	for r in doc.steps:
		if not r.step_key and r.insert_after:
			added.setdefault(r.insert_after, []).append(r)
	sections = {s: [] for s in SECTIONS}
	for r in doc.steps:
		if not r.step_key or r.step_key not in STEP_KEYS:
			continue
		section, when, values = STEP_KEYS[r.step_key]
		for row, extra in ((r, False), *((a, True) for a in added.get(r.step_key, []))):
			sections[section].append(
				{
					"when": _("Added after the step above") if extra else when,
					**{f: render(row.get(f), specimen(values)) for f in TEXT_FIELDS},
				}
			)
	return [{"section": s, "steps": rows} for s, rows in sections.items() if rows]


def own_work_instruction(doc) -> list[dict]:
	out = []
	for section, repeat, rows in step_blocks(doc.steps):
		if not out or out[-1]["section"] != section:
			out.append({"section": section, "steps": []})
		sp = specimen(REPEATS[repeat])
		out[-1]["steps"] += [{"when": repeat, **{f: render(r.get(f), sp) for f in TEXT_FIELDS}} for r in rows]
	return out


def step_key(row) -> tuple:
	return tuple(cstr(row.get(f)).strip() for f in STEP_FIELDS)


def is_outdated(unit) -> bool:
	"""True when the generated steps no longer match the unit's groups, devices and settings, or
	the wording of the template that now applies."""
	current = [step_key(r) for r in unit.get("test_procedure_steps") or [] if r.generated]
	if not current:
		return False
	try:
		return current != [step_key(r) for r in build_steps(unit)]
	except frappe.ValidationError:  # a setting the wording works from can no longer be read
		return True


def set_test_procedure(unit):
	"""Replace the generated steps; hand-added steps are kept after them. A step whose wording is
	unchanged keeps its sign-off (Performed By, Signature)."""
	manual = [r.as_dict() for r in unit.get("test_procedure_steps") or [] if not r.generated]
	signed = {
		step_key(r): {f: r.get(f) for f in SIGN_OFF_FIELDS}
		for r in unit.get("test_procedure_steps") or []
		if r.generated and (r.get("performed_by") or r.get("signature"))
	}
	template = select_template(unit)
	if not template:
		frappe.throw(no_template_message(unit), title=_("No Test Procedure Template"))
	unit.set("test_procedure_steps", [])
	for row in build_steps(unit, template):
		row.update(signed.get(step_key(row)) or {})
		unit.append("test_procedure_steps", row)
	for row in manual:
		for f in ("name", "idx", "parent", "parentfield", "parenttype", "doctype"):
			row.pop(f, None)
		unit.append("test_procedure_steps", row)
	unit.test_procedure_generated_on = now_datetime()
	unit.test_procedure_generated_by = frappe.session.user
	unit.test_procedure_template = None if template["name"] == BUILT_IN else template["name"]
	unit.test_procedure_template_rev = _("{0}, Rev {1}").format(
		_("Built-in") if template["name"] == BUILT_IN else template["name"], template["revision"]
	)
	unit.test_procedure_outdated = 0


def validate_unit(unit):
	"""Flag a procedure whose generated steps no longer match the unit (QC Unit validate), and
	stamp optional step sign-offs."""
	# A template that was Approved when it was picked may be made Obsolete later; only a new pick
	# is refused, and generating says so (the unit falls back to the automatic choice meanwhile).
	if unit.has_value_changed("test_procedure_template_choice"):
		error = template_choice_error(unit)
		if error:
			frappe.throw(error)
	unit.test_procedure_outdated = 1 if is_outdated(unit) else 0
	stamp_sign_offs(unit)


def stamp_sign_offs(unit):
	"""Signed On is set when a step gets a signature (or Performed By) and cleared when both are
	removed. Performed By is an employee; it defaults to the employee of the user who signs, and
	Performed By Name is kept with it so the step shows a name, not an ID or email."""
	for row in unit.get("test_procedure_steps") or []:
		if row.get("signature") and not row.get("performed_by"):
			row.performed_by = session_employee()
		row.performed_by_name = employee_name(row.get("performed_by"))
		if row.get("performed_by") or row.get("signature"):
			row.signed_on = row.get("signed_on") or now_datetime()
		else:
			row.signed_on = None


def session_employee() -> str | None:
	return frappe.db.get_value("Employee", {"user_id": frappe.session.user, "status": "Active"}, "name")


def employee_name(employee) -> str | None:
	return frappe.db.get_value("Employee", employee, "employee_name") if employee else None


def no_template_message(unit) -> str:
	message = _(
		"No Approved test procedure template fits this {0} (shop {1}, model {2}). Approve a QC Test "
		"Procedure Template for it, with Steps Come From set to This Template."
	).format(unit.product_type, unit.get("shop") or "-", unit.get("model") or "-")
	if unit.product_type == POWER_UNIT:
		message += " " + _("If it has pumps, list its Pump / Motor Groups instead.")
	return message


@frappe.whitelist(methods=["POST"])
def generate_test_procedure(qc_unit: str) -> None:
	unit = frappe.get_doc("QC Unit", qc_unit)
	unit.check_permission("write")
	error = template_choice_error(unit)
	if error:
		frappe.throw(error)
	template = select_template(unit)
	if not template:
		frappe.throw(no_template_message(unit), title=_("No Test Procedure Template"))
	if lists_own_steps(template):
		if blank := blank_values(unit, template):
			frappe.throw(
				_("Template {0} needs these values, which are blank on this unit:").format(
					frappe.bold(template["name"])
				)
				+ "<br>"
				+ "<br>".join(frappe.utils.escape_html(b) for b in blank),
				title=_("Unit Values Missing"),
			)
		if empty := empty_repeats(unit, template):
			frappe.msgprint(
				_("Template {0} has steps for {1}, but this unit lists none, so they were left out.").format(
					frappe.bold(template["name"]), ", ".join(_(e) for e in empty)
				),
				title=_("Steps Left Out"),
				indicator="orange",
			)
	set_test_procedure(unit)
	unit.save()
