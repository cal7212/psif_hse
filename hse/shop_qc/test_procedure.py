# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Unit Test Procedure (QM-165 4.1.4, A.4): step-by-step test instructions for a power unit, built
from its Pump / Motor Groups, Adjustable Devices and Accumulators.

Setpoints and acceptance limits come from the same source as the QC Inspection's PMG test rows
(build_pmg_tests), so the procedure and the test record never disagree. Generated steps are
replaced each time the procedure is generated; steps added by hand are kept after them."""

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
SIGN_OFF_FIELDS = ("performed_by", "signature", "signed_on")


def psi(value) -> str:
	return f"{flt(value):,.0f} psi"


def num(value) -> str:
	return f"{flt(value):g}"


def plus_minus(value, tol) -> str:
	return f"{psi(value)} ± {num(tol)} psi" if flt(tol) else psi(value)


def join(*parts) -> str:
	return ", ".join(cstr(p).strip() for p in parts if p and cstr(p).strip())


class Steps(list):
	def add(self, circuit, step, setpoint="", acceptance="", record_on=""):
		self.append(
			{
				"generated": 1,
				"circuit": circuit,
				"step": step,
				"setpoint": setpoint or None,
				"acceptance": acceptance or None,
				"record_on": record_on or None,
			}
		)


def build_steps(unit) -> list[dict]:
	"""The generated steps for a power unit; [] for any other product or a unit with no groups."""
	from hse.shop_qc.doctype.qc_inspection.qc_inspection import build_pmg_tests

	if unit.product_type != "Power Unit" or not unit.get("pump_motor_groups"):
		return []
	limits = {r["pmg_tag"]: frappe._dict(r) for r in build_pmg_tests(unit)}
	devices, accumulators = {}, {}
	for d in unit.get("circuit_devices") or []:
		devices.setdefault(d.pmg_tag or UNASSIGNED, []).append(d)
	for a in unit.get("accumulators") or []:
		accumulators.setdefault(a.pmg_tag or UNASSIGNED, []).append(a)
	acc_tol = flt(unit.setting_tolerance_psi)

	steps = Steps()
	setup_steps(steps, unit)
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
	final_steps(steps, unit)
	return list(steps)


def setup_steps(steps: Steps, unit):
	groups = unit.pump_motor_groups
	steps.add(
		SETUP,
		_(
			"Review the test bench JHA and wear the required PPE. Keep clear of pressurized lines and "
			"rotating parts while the unit runs."
		),
	)
	steps.add(
		SETUP,
		_(
			"Review the hydraulic and electrical schematics. Confirm the build package is released "
			"and the Pre-Test Preparation stage is Accepted."
		),
		setpoint=_("Drawing / Rev {0}").format(unit.drawing_rev) if unit.drawing_rev else "",
		acceptance=_("Released at the current revision"),
	)
	steps.add(
		SETUP,
		_(
			"Fill the reservoir to the operating level. Confirm the unit was flushed to the target cleanliness."
		),
		setpoint=join(
			unit.fluid,
			unit.target_cleanliness and _("ISO {0}").format(unit.target_cleanliness),
		),
		acceptance=_("Level at sight gauge; cleanliness within target"),
	)
	steps.add(
		SETUP,
		_(
			"Install a calibrated pressure gauge at each pump outlet, a flowmeter on the outlet of the "
			"group under test (and on the case drain where a limit is given), a clamp-on ammeter on the "
			"motor leads, a thermometer at the reservoir and a sound level meter."
		),
		acceptance=_("Every instrument in calibration"),
		record_on=_("Test Equipment; instrument fields on each PMG test row"),
	)
	if unit.voltage or unit.control_voltage:
		steps.add(
			SETUP,
			_("Connect the supply and verify voltage at the starter and at the control circuit."),
			setpoint=join(
				unit.voltage and _("{0} V").format(unit.voltage),
				unit.phase and _("{0} phase").format(unit.phase),
				unit.hz and _("{0} Hz").format(unit.hz),
				unit.control_voltage and _("control {0}").format(unit.control_voltage),
			),
			acceptance=_("Matches nameplates"),
		)
	prestart = [_("open every load / test valve fully")]
	if any(flt(g.relief_setting_psi) for g in groups):
		prestart.append(_("back each relief valve out (CCW) to minimum"))
	if any(flt(g.compensator_setting_psi) for g in groups):
		prestart.append(_("back each compensator out (CCW) to minimum"))
	if any(flt(g.get("max_volume_stop_gpm")) or flt(g.get("max_volume_stop_amps")) for g in groups):
		prestart.append(_("back each max volume stop out to full displacement"))
	if unit.get("circuit_devices"):
		prestart.append(_("set each adjustable circuit device to its minimum (vented) setting"))
	steps.add(
		SETUP,
		_("Before the first start: {0}.").format("; ".join(prestart)),
		acceptance=_("Pump starts unloaded"),
	)


def pmg_steps(steps: Steps, unit, g, lim, devices, accumulators, acc_tol):
	tag = g.pmg_tag
	service = f" ({g.service})" if g.service else ""
	relief, comp = flt(g.relief_setting_psi), flt(g.compensator_setting_psi)
	by_current = g.get("relief_set_by") == MOTOR_CURRENT
	stop_gpm, stop_amps = flt(g.get("max_volume_stop_gpm")), flt(g.get("max_volume_stop_amps"))
	relief_tol = flt(lim.tolerance_psi)
	comp_tol = flt(lim.compensator_tolerance_psi) or relief_tol
	max_amps = flt(lim.amps_max)
	amps_text = f"{num(max_amps)} A" if max_amps else _("the max motor amps")
	new_build = unit.job_type != "Repair"
	# Pressure for flow and current readings: below the pressure that would compensate the pump
	# or open its relief.
	limit, limit_name = (comp, _("compensator")) if comp else (relief, _("relief"))
	test_psi = flt(unit.max_operating_psi)
	below = bool(limit and (not test_psi or test_psi >= limit))
	load_text = _(", just below the {0} setting").format(limit_name) if below else ""
	load_setpoint = _("Below {0}").format(psi(limit)) if below else (psi(test_psi) if test_psi else "")

	steps.add(
		tag,
		_("{0}{1}: verify the motor and pump nameplates against the unit design data.").format(tag, service),
		setpoint=nameplate_text(g),
		acceptance=_("Nameplates match"),
		record_on=_("PMG Test: Nameplates Match"),
	)
	max_amps_step(steps, tag, g, max_amps)
	for a in accumulators:
		accumulator_pre_steps(steps, tag, a, acc_tol, relief or flt(unit.relief_setting_psi))
	steps.add(
		tag,
		_("Jog the motor and check pump rotation from the shaft end."),
		setpoint=g.pump_rotation or "",
		acceptance=_("Rotation correct"),
		record_on=_("PMG Test: Rotation Correct"),
	)
	steps.add(
		tag,
		_(
			"Start the motor with the load valve open. Run unloaded until the pump is primed and air is "
			"bled from the circuit. Check for noise and leaks."
		),
		acceptance=_("Steady pressure and flow; no leaks"),
	)

	if stop_gpm:
		steps.add(
			tag,
			_(
				"Set the max volume stop by flow: with the load valve open and pressure below the "
				"compensator setting, read the flowmeter at rated motor speed. Loosen the stop's jam nut "
				"and turn the stop screw in (CW reduces displacement) until the flowmeter reads the "
				"setpoint. Tighten the jam nut and mark the adjustment."
			),
			setpoint=f"{num(stop_gpm)} GPM"
			+ (" " + _("at {0} RPM").format(g.motor_rpm) if g.motor_rpm else ""),
			acceptance=flow_acceptance(lim, new_build),
			record_on=_("PMG Test: Actual Flow"),
		)

	watch = _(
		" Watch running amps while pressure rises; if they reach {0} before the setpoint, stop and "
		"report to the Production Manager."
	).format(amps_text)
	if relief and comp:
		cap = round(relief * (1 + RELIEF_SEARCH_MARGIN_PCT / 100))
		steps.add(
			tag,
			_(
				"Set the relief valve above the compensator. Close the load valve slowly to dead-head the "
				"pump. Loosen the compensator jam nut and turn the compensator in (CW) slowly until the "
				"pressure stops rising and the relief valve passes flow. Do not go above the limit shown."
			)
			+ ("" if by_current else watch),
			setpoint=_("Above {0}, not over {1}").format(psi(relief), psi(cap)),
			acceptance=_("Relief valve opens (pressure stops rising)"),
		)
		relief_step(steps, tag, relief, relief_tol, by_current, amps_text, max_amps, cycle_only=True)
		steps.add(
			tag,
			_(
				"Set the compensator. With the load valve still closed, turn the compensator out (CCW) "
				"until the gauge reads the setpoint. Tighten the jam nut. Confirm the pump destrokes and "
				"the relief valve no longer passes flow (relief return line stays cool)."
			),
			setpoint=plus_minus(comp, comp_tol),
			acceptance=_("{0}; below the relief setting").format(tolerance_text(comp_tol)),
			record_on=_("PMG Test: Compensator As-Set"),
		)
	elif relief:
		relief_step(steps, tag, relief, relief_tol, by_current, amps_text, max_amps, cycle_only=False)
	elif comp:
		steps.add(
			tag,
			_(
				"Set the compensator. This group has no relief setting on the unit, so raise pressure "
				"slowly and stop at the setpoint. Close the load valve slowly, loosen the compensator jam "
				"nut and turn it in (CW raises) until the gauge reads the setpoint. Tighten the jam nut "
				"and confirm the pump destrokes."
			)
			+ watch,
			setpoint=plus_minus(comp, comp_tol),
			acceptance=tolerance_text(comp_tol),
			record_on=_("PMG Test: Compensator As-Set"),
		)
	if comp and flt(lim.case_flow_max_gpm):
		steps.add(
			tag,
			_("With the pump dead-headed at the compensator setting, measure case drain flow."),
			acceptance=_("Not over {0} GPM").format(num(lim.case_flow_max_gpm)),
			record_on=_("PMG Test: Case Flow"),
		)

	# Motor current at the max volume stop needs pressure, so it follows the pressure settings. It
	# is read just below the compensator setting, where the stroked pump loads the motor most.
	if comp:
		stop_load_text = _(", just below the compensator setting")
		stop_load_setpoint = _("Below {0}").format(psi(comp))
	else:
		stop_load_text, stop_load_setpoint = load_text, load_setpoint
	if stop_amps and not stop_gpm:
		steps.add(
			tag,
			_(
				"Set the max volume stop by motor current: open the load valve, then close it to load the "
				"pump{0}. Loosen the stop's jam nut and turn the stop screw in (CW reduces displacement) "
				"until running amps on the highest leg read the setpoint. Tighten the jam nut, mark the "
				"adjustment."
			).format(stop_load_text),
			setpoint=join(f"{num(stop_amps)} A", stop_load_setpoint),
			acceptance=_("At the setpoint; not over {0}").format(amps_text),
		)

	for d in devices:
		device_step(steps, tag, d, tag)
	for a in accumulators:
		accumulator_charge_steps(steps, tag, a, tag, comp or relief)

	# Running amps are recorded once, here, on every leg. Settings made by current above are
	# adjusted to the reading but not recorded.
	from hse.shop_qc.doctype.qc_inspection.qc_inspection import AMPS_IMBALANCE_MAX_PCT

	three_phase = cstr(unit.get("phase")).strip() != "1"
	legs = _("L1, L2 and L3") if three_phase else _("L1")
	stop_note = (
		_(
			" If the amps are over the limit with the max volume stop set, do not move the stop; report "
			"to the Production Manager (the flow setting and motor size disagree)."
		)
		if stop_gpm or stop_amps
		else ""
	)
	steps.add(
		tag,
		_(
			"Flow, amps and voltage: open the load valve, then close it to load the pump to the test "
			"pressure{0}. At full motor speed, read flow, running amps on {1} and the voltage at the "
			"motor terminals (each phase pair).{2}"
		).format(load_text, legs, stop_note),
		setpoint=join(load_setpoint, stop_amps and _("about {0} A (volume stop)").format(num(stop_amps))),
		acceptance="; ".join(
			x
			for x in (
				flow_acceptance(lim, new_build),
				max_amps and _("Highest leg not over {0} A (FLA x service factor)").format(num(max_amps)),
				three_phase and _("Imbalance not over {0}%").format(AMPS_IMBALANCE_MAX_PCT),
				voltage_acceptance(g.motor_voltage),
			)
			if x
		),
		record_on=_("PMG Test: Test Pressure, Actual Flow, Running Amps {0}, Voltage at Motor").format(
			"L1 / L2 / L3" if three_phase else "L1"
		),
	)
	if new_build:
		steps.add(
			tag,
			_(
				"Heat run: run at test pressure until the fluid temperature is stable. Read the reservoir "
				"temperature at the start and the end."
			),
			acceptance=_("Rise not over {0} °F").format(num(lim.temp_rise_max_f))
			if flt(lim.temp_rise_max_f)
			else "",
			record_on=_("PMG Test: Fluid Temp Begin / End"),
		)
		steps.add(
			tag,
			_("Measure the sound level 1 m from the unit with the group running at test pressure."),
			acceptance=_("Not over {0} dBA").format(num(lim.sound_limit_db))
			if flt(lim.sound_limit_db)
			else "",
			record_on=_("PMG Test: Sound Level"),
		)
	steps.add(
		tag,
		_("Inspect every joint, fitting and seal on this circuit under pressure."),
		acceptance=_("No leaks"),
	)
	# Shutting down ends the group's run, so the dump valve is proved last.
	for a in accumulators:
		accumulator_dump_step(steps, tag, a)


def max_amps_step(steps: Steps, tag, g, max_amps):
	"""Max motor amps = nameplate FLA x service factor: the limit for every current reading and the
	target when a relief or volume stop is set by motor current."""
	fla, sf = flt(g.motor_fla), flt(g.get("service_factor")) or 1
	steps.add(
		tag,
		_(
			"Determine the max motor amps: read the full load amps (FLA) and service factor (SF) from the "
			"motor nameplate at the connected voltage (not the catalog), and multiply FLA x SF. Use a "
			"calibrated clamp-on ammeter, read every leg and use the highest for every current check "
			"below. If the supply voltage at the motor is below the nameplate voltage, amps run higher: "
			"never go over this limit."
		),
		setpoint=_("{0} A (FLA {1} x SF {2})").format(num(max_amps), num(fla), num(sf)) if max_amps else "",
		acceptance=_("Matches the Amps Limit on the PMG test row")
		if max_amps
		else _("Enter FLA and SF on the QC Unit before testing"),
		record_on=_("PMG Test: Amps Limit, Amps Instrument"),
	)


def relief_step(steps: Steps, tag, relief, tol, by_current, amps_text, max_amps, cycle_only):
	"""The relief valve adjustment. With cycle_only the load valve is already closed (the pump is
	dead-headed with the compensator raised above the relief)."""
	start = "" if cycle_only else _("Close the load valve slowly so all flow passes over the relief. ")
	hold = "" if cycle_only else _(" Do not hold the pump over relief longer than needed to read the gauge.")
	if by_current:
		steps.add(
			tag,
			_(
				"Set the relief valve by motor current. {0}Loosen the jam nut and turn the relief in (CW) "
				"slowly while watching running amps on the highest leg. Stop when the amps reach the "
				"setpoint or the pressure reaches the relief design maximum, whichever comes first. "
				"Tighten the jam nut. Open and close the load valve three times and re-read amps and "
				"pressure.{1}"
			).format(start, hold),
			setpoint=_("{0}; not over {1}").format(amps_text, psi(relief)),
			acceptance=_("Amps not over {0}; relief not over {1}").format(amps_text, psi(relief + flt(tol))),
			record_on=_("PMG Test: Relief As-Set"),
		)
		return
	steps.add(
		tag,
		_(
			"Set the relief valve. {0}Loosen the jam nut and adjust the relief (CW raises) to the "
			"setpoint. Tighten the jam nut. Open and close the load valve three times and re-read the "
			"cracking pressure.{1} Watch running amps; if they reach {2} before the setpoint, stop and "
			"report to the Production Manager."
		).format(start, hold, amps_text),
		setpoint=plus_minus(relief, tol),
		acceptance=tolerance_text(tol),
		record_on=_("PMG Test: Relief As-Set"),
	)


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


def device_step(steps: Steps, circuit, d, supplied_by):
	steps.add(
		circuit,
		_("With {0} running, adjust the {1} to its setting. Lock the adjustment and mark it.{2}").format(
			supplied_by,
			component_ref(d.description or _("device"), d.bom_item),
			f" {d.comment}" if cstr(d.comment).strip() else "",
		),
		setpoint=d.design_setting or "",
		acceptance=_("As-set at the design setting"),
		record_on=_("Device Settings: As-Set"),
	)


def accumulator_pre_steps(steps: Steps, circuit, a, tol, relief):
	"""Before the circuit is charged: the accumulator's rating against the relief that protects it,
	then its gas pre-charge."""
	from hse.shop_qc.doctype.qc_inspection.qc_inspection import PMG_SETTING_TOLERANCE_PCT

	ref = component_ref(a.description or _("accumulator"), a.bom_item, a.serial_no)
	rated = flt(a.get("rated_psi"))
	steps.add(
		circuit,
		_(
			"Verify the nameplate of the {0}: its maximum working pressure must not be below the "
			"relief setting that protects this circuit."
		).format(ref),
		setpoint="; ".join(
			x
			for x in (
				rated and _("Rated {0}").format(psi(rated)),
				flt(relief) and _("relief {0}").format(psi(relief)),
			)
			if x
		),
		acceptance=_("Rating at or above the relief setting"),
		record_on=_("Accumulators: Rating Verified"),
	)
	# Same tolerance as the Accumulators test row (QM-165 A.4).
	tol = tol or round(flt(a.precharge_psi) * PMG_SETTING_TOLERANCE_PCT / 100)
	steps.add(
		circuit,
		_(
			"Check the pre-charge of the {0} before the circuit is charged: system at 0 psi, "
			"accumulator isolated and discharged. Use a charging kit and dry nitrogen only, never air "
			"or oxygen. If it is low, charge to the setpoint; if high, vent nitrogen. Let the "
			"temperature settle and read again."
		).format(ref),
		setpoint=plus_minus(a.precharge_psi, tol) if flt(a.precharge_psi) else "",
		acceptance=tolerance_text(tol) if flt(a.precharge_psi) else _("Record"),
		record_on=_("Accumulators: Actual Pre-Charge"),
	)


def accumulator_charge_steps(steps: Steps, circuit, a, supplied_by, system_psi):
	"""After the circuit's pressures are set: charge the accumulator and check for leaks."""
	ref = component_ref(a.description or _("accumulator"), a.bom_item, a.serial_no)
	steps.add(
		circuit,
		_(
			"Charge the {0}: with {1} running, open the accumulator isolation valve and let it charge "
			"to system pressure. Check the gas valve, fittings and shell for leaks and confirm the "
			"pressure holds."
		).format(ref, supplied_by),
		setpoint=psi(system_psi) if flt(system_psi) else "",
		acceptance=_("Charges to system pressure; no leaks"),
		record_on=_("Accumulators: Charged, No Leaks"),
	)


def accumulator_dump_step(steps: Steps, circuit, a):
	"""At shutdown: prove the dump (bleed-down) valve discharges the accumulator."""
	if a.get("has_dump_valve"):
		steps.add(
			circuit,
			_(
				"Shut the pump down and confirm the dump (bleed-down) valve opens and discharges the "
				"{0}. Watch the accumulator gauge."
			).format(component_ref(a.description or _("accumulator"), a.bom_item, a.serial_no)),
			acceptance=_("Accumulator gauge falls to 0 psi"),
			record_on=_("Accumulators: Dump Valve Discharges"),
		)


def final_steps(steps: Steps, unit):
	steps.add(
		FINAL,
		_("Operate every function per the schematic and sequence of operation."),
		acceptance=_("All functions operate"),
		record_on=_("Checklist: Valve and control functions"),
	)
	if unit.get("proof_test_items") or unit.get("test_hydrostatic"):
		steps.add(
			FINAL,
			_("Proof test each item on the Proof Test Items list."),
			setpoint=psi(unit.proof_test_psi) if flt(unit.proof_test_psi) else "",
			acceptance=_("Pressure reached and held; no leaks"),
			record_on=_("Proof Tests"),
		)
	steps.add(
		FINAL,
		_(
			"Re-check any relief, compensator or device setting that was disturbed. Confirm every "
			"adjustment is locked, marked and recorded."
		),
		acceptance=_("Settings unchanged"),
	)
	steps.add(
		FINAL,
		_(
			"Shut down and lock out. Relieve all stored pressure{0} and confirm every gauge reads 0 psi."
		).format(_(", including the accumulators,") if unit.get("accumulators") else ""),
		acceptance=_("0 psi on every gauge"),
	)


def voltage_acceptance(nameplate) -> str:
	"""NEMA MG 1 motors run within ±10% of nameplate voltage."""
	from hse.shop_qc.doctype.qc_inspection.qc_inspection import parse_number

	rated = parse_number(nameplate)
	if not rated:
		return _("Record voltage")
	return _("Voltage {0} to {1} V (nameplate ±10%)").format(
		f"{rated * (1 - VOLTAGE_TOLERANCE_PCT / 100):,.0f}",
		f"{rated * (1 + VOLTAGE_TOLERANCE_PCT / 100):,.0f}",
	)


def flow_acceptance(lim, new_build: bool) -> str:
	if new_build and flt(lim.flow_min_gpm) and flt(lim.flow_max_gpm):
		return _("Flow {0} to {1} GPM").format(num(lim.flow_min_gpm), num(lim.flow_max_gpm))
	return _("Record flow")


def tolerance_text(tol) -> str:
	return _("Within ± {0} psi").format(num(tol)) if flt(tol) else _("At the setpoint")


def step_key(row) -> tuple:
	return tuple(cstr(row.get(f)).strip() for f in STEP_FIELDS)


def is_outdated(unit) -> bool:
	"""True when the generated steps no longer match the unit's groups, devices and settings."""
	current = [step_key(r) for r in unit.get("test_procedure_steps") or [] if r.generated]
	if not current:
		return False
	return current != [step_key(r) for r in build_steps(unit)]


def set_test_procedure(unit):
	"""Replace the generated steps; hand-added steps are kept after them. A step whose wording is
	unchanged keeps its sign-off (Performed By, Signature)."""
	manual = [r.as_dict() for r in unit.get("test_procedure_steps") or [] if not r.generated]
	signed = {
		step_key(r): {f: r.get(f) for f in SIGN_OFF_FIELDS}
		for r in unit.get("test_procedure_steps") or []
		if r.generated and (r.get("performed_by") or r.get("signature"))
	}
	unit.set("test_procedure_steps", [])
	for row in build_steps(unit):
		row.update(signed.get(step_key(row)) or {})
		unit.append("test_procedure_steps", row)
	for row in manual:
		for f in ("name", "idx", "parent", "parentfield", "parenttype", "doctype"):
			row.pop(f, None)
		unit.append("test_procedure_steps", row)
	unit.test_procedure_generated_on = now_datetime()
	unit.test_procedure_generated_by = frappe.session.user
	unit.test_procedure_outdated = 0


def validate_unit(unit):
	"""Flag a procedure whose generated steps no longer match the unit (QC Unit validate), and
	stamp optional step sign-offs."""
	unit.test_procedure_outdated = 1 if is_outdated(unit) else 0
	stamp_sign_offs(unit)


def stamp_sign_offs(unit):
	"""Signed On is set when a step gets a signature (or Performed By) and cleared when both are
	removed. Performed By defaults to the user who signs."""
	for row in unit.get("test_procedure_steps") or []:
		if row.get("signature") and not row.get("performed_by"):
			row.performed_by = frappe.session.user
		if row.get("performed_by") or row.get("signature"):
			row.signed_on = row.get("signed_on") or now_datetime()
		else:
			row.signed_on = None


@frappe.whitelist(methods=["POST"])
def generate_test_procedure(qc_unit: str) -> None:
	unit = frappe.get_doc("QC Unit", qc_unit)
	unit.check_permission("write")
	if unit.product_type != "Power Unit":
		frappe.throw(_("The Test Procedure is built for power units only."))
	if not unit.pump_motor_groups:
		frappe.throw(_("List the Pump / Motor Groups before generating the Test Procedure."))
	set_test_procedure(unit)
	unit.save()
