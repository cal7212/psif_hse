# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.model.mapper import get_mapped_doc
from frappe.model.naming import make_autoname
from frappe.utils import cint, cstr, escape_html, flt, get_datetime, getdate, now_datetime

from hse.change_orders import qc_unit_link
from hse.hse.instruments import (
	AMPS_TYPES,
	CLEANLINESS_TYPES,
	CRIMP_TYPES,
	FLOW_TYPES,
	PRESSURE_TYPES,
	SOUND_TYPES,
	TEMP_TYPES,
	add_used_instruments,
	check_listed_instruments,
	instrument_types,
	listed_instruments,
	needs_instrument,
	pick,
)
from hse.shop_qc import missing_parts, sub_assemblies
from hse.shop_qc.doctype.qc_stage.qc_stage import needs_inspector_skill, shop_requires_skill
from hse.shop_qc.doctype.qc_unit.qc_unit import CUSTOMER_SPEC, format_iso_code, hose_spec, iso_within
from hse.shop_qc.roles import CANCEL_REJECTED_ROLES, ENTER_FOR_OTHERS_ROLES
from hse.shop_qc.unit_stages import get_unit_stage_selection
from hse.shop_qc.utils import (
	LOCKED_STATUSES,
	count_open_ncs,
	get_accepted_by_stage,
	get_stages,
	get_unit_context,
	stage_applies,
	template_matches,
	update_unit_status,
)

PASS, FAIL, NA = "Pass", "Fail", "N/A"
CRIMP_IN, CRIMP_OUT = "In Spec", "Out of Spec"
TEMPLATE_ROW_FIELDS = (
	"check_item",
	"criteria",
	"is_critical",
	"requires_photo",
	"numeric",
	"record_text",
	"min_value",
	"max_value",
	"uom",
	"unit_spec_field",
	"unit_text_field",
)
SPEC_LABELS = {
	"relief_setting_psi": "Relief Setting (psi)",
	"max_operating_psi": "Max Operating Pressure (psi)",
	"proof_test_psi": "Proof Test Pressure (psi)",
	"flow_gpm": "Design Flow (GPM)",
	"motor_hp": "Motor HP",
	"reservoir_gal": "Reservoir (gal)",
}
# Unit values a checklist line can show in its criteria and, for a Record Text line, pre-fill
# as the recorded value. Keys are QC Unit fields, except the pmg_* summaries of the unit's
# Pump / Motor Groups. Keep in step with the unit_text_field options on QC Inspection
# Template Item.
UNIT_TEXT_LABELS = {
	"model": "Model / Part No.",
	"serial_no": "Unit Serial No",
	"item_code": "Item",
	"drawing_rev": "Drawing / Rev",
	"voltage": "Supply Voltage",
	"control_voltage": "Control Voltage",
	"fluid": "Hydraulic Fluid",
	"fluid_brand": "Fluid Brand",
	"fluid_viscosity": "Fluid Viscosity",
	"target_cleanliness": "Target Cleanliness (ISO 4406)",
	"valve_settings": "Valve / Cartridge Settings",
	"max_operating_psi": "Max Operating Pressure (psi)",
	"proof_test_psi": "Proof Test Pressure (psi)",
	"pmg_motor_nameplates": "Motor Nameplates (Pump / Motor Groups)",
	"pmg_pump_nameplates": "Pump Nameplates (Pump / Motor Groups)",
	"welding_standard": "Welding Standard",
}

# Pressure & Function Test limits applied to each pump/motor group on a new build. These were
# checklist readings on the HPU test template; they now live on the PMG test row so the value
# is entered once.
PMG_SETTING_TOLERANCE_PCT = (
	3  # relief, compensator and accumulator pre-charge, when the unit has no Setting Tolerance
)
PMG_FLOW_MINUS_PCT = 5
PMG_FLOW_PLUS_PCT = 10
PMG_TEMP_RISE_MAX_F = 40
PMG_SOUND_LIMIT_DB = 85  # when the unit's Noise Level Limit has no number in it
AMPS_IMBALANCE_MAX_PCT = 5  # current imbalance across the three legs (PSIF test limit)
AMPS_LEGS = ("amps_l1", "amps_l2", "amps_l3")


def _changed(field: str, new, old) -> bool:
	"""True when a checklist line value really changed (form values arrive as strings)."""
	if field == "reading_value":
		return flt(new) != flt(old)
	if field == "checked_on":
		new, old = (get_datetime(v).replace(microsecond=0) if v else None for v in (new, old))
		return new != old
	return cstr(new).strip() != cstr(old).strip()


def evaluate_numeric(reading_value, min_value=None, max_value=None):
	"""Pass/Fail against optional limits. A limit of 0/None is 'not set'."""
	value = flt(reading_value)
	if min_value and value < flt(min_value):
		return FAIL
	if max_value and value > flt(max_value):
		return FAIL
	return PASS


def crimp_status(row) -> str:
	"""In Spec / Out of Spec once both ends are measured; Out of Spec as soon as either end is."""
	if not (flt(row.crimp_min) or flt(row.crimp_max)):
		return ""
	measured = [flt(v) for v in (row.crimp_a, row.crimp_b) if flt(v)]
	if any(not (flt(row.crimp_min) <= v <= flt(row.crimp_max)) for v in measured):
		return CRIMP_OUT
	return CRIMP_IN if len(measured) == 2 else ""


def cleanliness_status(row) -> str:
	"""In Spec / Out of Spec once the actual ISO 4406 code is entered against a requirement."""
	if not cstr(row.cleanliness_spec).strip() or not cstr(row.cleanliness_actual).strip():
		return ""
	return CRIMP_IN if iso_within(row.cleanliness_actual, row.cleanliness_spec) else CRIMP_OUT


def evaluate_hose(row) -> str | None:
	"""Pass/Fail for one hose once every required entry is made; None while incomplete.
	An out-of-spec crimp or cleanliness fails the hose straight away."""
	crimp = crimp_status(row)
	clean = cleanliness_status(row)
	if CRIMP_OUT in (crimp, clean):
		return FAIL
	if not row.leak_check or not flt(row.pressure_reached):
		return None
	if cstr(row.cleanliness_spec).strip() and not clean:
		return None
	if (flt(row.crimp_min) or flt(row.crimp_max)) and not crimp:
		return None
	if flt(row.hold_spec_min) and not flt(row.hold_actual_min):
		return None
	ok = row.leak_check == "No Leak" and flt(row.pressure_reached) >= flt(row.test_pressure_spec)
	if flt(row.hold_spec_min):
		ok = ok and flt(row.hold_actual_min) >= flt(row.hold_spec_min)
	return PASS if ok else FAIL


def pmg_limit_failures(row) -> list[str]:
	"""Entered test readings outside the limits loaded on a PMG test row. Blank readings and
	blank limits are skipped; completeness is checked on submit."""
	failures = []
	flow = flt(row.actual_flow_gpm)
	if flow and flt(row.flow_min_gpm) and flow < flt(row.flow_min_gpm):
		failures.append(_("flow below {0} GPM").format(f"{flt(row.flow_min_gpm):g}"))
	if flow and flt(row.flow_max_gpm) and flow > flt(row.flow_max_gpm):
		failures.append(_("flow above {0} GPM").format(f"{flt(row.flow_max_gpm):g}"))
	begin, end = flt(row.fluid_temp_begin_f), flt(row.fluid_temp_end_f)
	if begin and end and flt(row.temp_rise_max_f) and end - begin > flt(row.temp_rise_max_f):
		failures.append(_("fluid temperature rise over {0} °F").format(f"{flt(row.temp_rise_max_f):g}"))
	sound = flt(row.sound_level_db)
	if sound and flt(row.sound_limit_db) and sound > flt(row.sound_limit_db):
		failures.append(_("sound level over {0} dB").format(f"{flt(row.sound_limit_db):g}"))
	# QM-165 A.4: amps (highest leg) and case flow against the unit's design data.
	amps = flt(row.get("motor_amps"))
	if amps and flt(row.get("amps_max")) and amps > flt(row.amps_max):
		failures.append(_("motor amps over {0} A").format(f"{flt(row.amps_max):g}"))
	if flt(row.get("amps_imbalance_pct")) > AMPS_IMBALANCE_MAX_PCT:
		failures.append(_("current imbalance over {0}%").format(AMPS_IMBALANCE_MAX_PCT))
	case = flt(row.get("case_flow_gpm"))
	if case and flt(row.get("case_flow_max_gpm")) and case > flt(row.case_flow_max_gpm):
		failures.append(_("case flow over {0} GPM").format(f"{flt(row.case_flow_max_gpm):g}"))
	return failures


def phase_count(row) -> int:
	return 1 if cint(row.get("phases")) == 1 else 3


def set_amps(row):
	"""Running amps are recorded on each leg (one on a single-phase motor). Running Amps is the
	highest leg, the one judged against FLA x service factor, and the imbalance is the largest
	leg's difference from the average, as a percentage of the average. A row with no legs keeps
	the single reading recorded before legs were added."""
	legs = [flt(row.get(f)) for f in AMPS_LEGS[: phase_count(row)]]
	entered = [a for a in legs if a]
	if not entered:
		row.amps_imbalance_pct = None
		return
	row.motor_amps = max(entered)
	if len(entered) == 3:
		avg = sum(entered) / 3
		row.amps_imbalance_pct = round(max(abs(a - avg) for a in entered) / avg * 100, 1)
	else:
		row.amps_imbalance_pct = None


def pmg_readings_missing(row) -> list[str]:
	"""Readings the row's design limits need before it can be judged (QM-165 A.4)."""
	missing = []
	if (flt(row.flow_min_gpm) or flt(row.flow_max_gpm)) and not flt(row.actual_flow_gpm):
		missing.append("actual_flow_gpm")
	if flt(row.get("amps_max")):
		legs = AMPS_LEGS[: phase_count(row)]
		if any(flt(row.get(f)) for f in AMPS_LEGS) or not flt(row.get("motor_amps")):
			missing += [f for f in legs if not flt(row.get(f))]
	if flt(row.get("case_flow_max_gpm")) and not flt(row.get("case_flow_gpm")):
		missing.append("case_flow_gpm")
	return missing


def evaluate_pmg(row) -> str | None:
	"""Pass/Fail for one pump/motor group. A "No" answer, or a reading outside the row's flow,
	temperature-rise, sound, amps or case-flow limit, always fails. Settings are judged against the design value
	only when the row has a setting tolerance; a relief set by motor current only must not be above
	it. Otherwise the inspector's result stands
	(None = leave it). "" = not complete yet."""
	if row.nameplate_verified == "No" or row.rotation_verified == "No":
		return FAIL
	if pmg_limit_failures(row):
		return FAIL
	tol = flt(row.tolerance_psi)
	comp_tol = flt(row.get("compensator_tolerance_psi")) or tol
	if not tol:
		return None
	pairs = [
		(flt(row.relief_spec), flt(row.relief_as_set), tol),
		(flt(row.compensator_spec), flt(row.compensator_as_set), comp_tol),
	]
	if not (row.nameplate_verified and row.rotation_verified):
		return ""
	if any(spec and not actual for spec, actual, _tol in pairs):
		return ""
	if pmg_readings_missing(row):
		return ""
	ok = all(abs(actual - spec) <= t for spec, actual, t in pairs[1:] if spec)
	relief_spec, relief_actual, _tol = pairs[0]
	if relief_spec:
		if row.get("relief_set_by") == "Motor Current":
			# Set to the motor's current limit: anywhere up to the design setting (amps are judged
			# in pmg_limit_failures).
			ok = ok and relief_actual <= relief_spec + tol
		else:
			ok = ok and abs(relief_actual - relief_spec) <= tol
	return PASS if ok else FAIL


def evaluate_proof(row) -> str | None:
	"""Pass when there is no leak and each required proof pressure is reached; None while incomplete."""
	if not row.leak_check or not flt(row.p1_psi):
		return None
	if flt(row.p2_spec) and not flt(row.p2_psi):
		return None
	ok = row.leak_check == "No Leak" and flt(row.p1_psi) >= flt(row.p1_spec)
	if flt(row.p2_spec):
		ok = ok and flt(row.p2_psi) >= flt(row.p2_spec)
	return PASS if ok else FAIL


def evaluate_accumulator(row) -> str | None:
	"""Pre-charge against design when the unit has a setting tolerance; None = inspector decides.
	A "No" on rating, charge / leaks or dump valve, or a rating below the circuit relief, always
	fails."""
	if "No" in (row.get("rating_verified"), row.get("charged_leak_free"), row.get("dump_verified")):
		return FAIL
	if flt(row.get("rated_psi")) and flt(row.get("relief_psi")) > flt(row.get("rated_psi")):
		return FAIL
	tol = flt(row.tolerance_psi)
	if not tol or not flt(row.precharge_spec):
		return None
	if not flt(row.precharge_actual):
		return ""
	return PASS if abs(flt(row.precharge_actual) - flt(row.precharge_spec)) <= tol else FAIL


# Checklist line fields whose change counts as a new check (stamps Checked On / By).
CHECK_FIELDS = ("result", "reading_value", "text_value", "finding")
STAMP_FIELDS = ("checked_on", "checked_by")

COATING_LAYERS = ("Surface Conditioning", "Base Coat / Primer", "Intermediate Coat", "Top Coat", "Sealer")


# Missing-part lines that name an inspection: the one a part was reported in, and found in.
MISSING_PART_INSPECTION_LINKS = ("reported_inspection", "found_inspection")
SELF = object()  # relink target: the inspection being saved


def live_amendment(name: str) -> str | None:
	"""The current (not cancelled) amendment of a cancelled inspection, or None."""
	seen = set()
	while name and name not in seen:
		seen.add(name)
		nxt = frappe.db.get_value(
			"QC Inspection",
			{"amended_from": name},
			["name", "docstatus"],
			as_dict=True,
			order_by="creation desc",
		)
		if not nxt:
			return None
		if nxt.docstatus != 2:
			return nxt.name
		name = nxt.name
	return None


class QCInspection(Document):
	def _validate_links(self):
		# Runs before before_insert / validate, so stale links must be fixed here.
		self.relink_cancelled_inspections()
		super()._validate_links()

	def relink_cancelled_inspections(self):
		"""Missing-part lines are shared across the unit's checks and name the inspection a part
		was reported or found in. Once that inspection is cancelled (most often the one being
		amended), Frappe refuses the link: point it at the inspection's live amendment instead,
		or clear it when there is none. The unit's list is corrected in validate."""
		rows = self.get("missing_parts") or []
		names = {r.get(f) for r in rows for f in MISSING_PART_INSPECTION_LINKS if r.get(f)}
		if not names:
			return
		cancelled = frappe.get_all(
			"QC Inspection", filters={"name": ("in", list(names)), "docstatus": 2}, pluck="name"
		)
		relinks = self.flags.inspection_relinks = {}
		for old in cancelled:
			# This amendment is not named yet when new; None until validate fills it in.
			relinks[old] = SELF if old == self.amended_from else live_amendment(old)
		for row in rows:
			for field in MISSING_PART_INSPECTION_LINKS:
				if row.get(field) in relinks:
					new = relinks[row.get(field)]
					row.set(
						field,
						self.name if new is SELF and not self.is_new() else (None if new is SELF else new),
					)
					if new is SELF:
						row.flags.relink_to_self = [*(row.flags.relink_to_self or []), field]

	def apply_inspection_relinks(self):
		"""Finish relink_cancelled_inspections once this inspection has its name, and correct the
		unit's shared missing-parts list the same way so the next copy is clean."""
		for row in self.get("missing_parts") or []:
			for field in row.flags.pop("relink_to_self", None) or []:
				row.set(field, self.name)
		relinks = self.flags.pop("inspection_relinks", None) or {}
		for old, new in relinks.items():
			for field in MISSING_PART_INSPECTION_LINKS:
				frappe.db.set_value(
					"QC Missing Part",
					{"parenttype": "QC Unit", "parent": self.qc_unit, field: old},
					field,
					self.name if new is SELF else new,
					update_modified=False,
				)

	def autoname(self):
		shop = self.shop or frappe.db.get_value("QC Unit", self.qc_unit, "shop")
		prefix = frappe.db.get_value("Build Shop", shop, "inspection_prefix") if shop else None
		self.name = make_autoname(f"{(prefix or 'QCI').strip().upper()}-.YYYY.-.#####", doc=self)

	# ------------------------------------------------------------------ validate
	def validate(self):
		self.apply_inspection_relinks()
		self.validate_unit()
		self.validate_template()
		self.validate_reinspection()
		if not self.items:
			self.set_items_from_template()
		self.load_stage_tests()
		self.set_test_procedure_required()
		self.refresh_spec_limits()
		self.refresh_pmg_limits()
		self.refresh_hose_specs()
		self.round_whole_numbers()
		self.validate_photos()
		self.evaluate_numeric_readings()
		self.evaluate_hose_tests()
		self.evaluate_pmg_tests()
		self.evaluate_circuit_tests()
		self.sync_instruments()
		self.stamp_checked_lines()
		missing_parts.sync_from_inspection(self)
		if self.docstatus == 0:
			self.status = "Pending"
			self.snapshot_revisions()

	def snapshot_revisions(self):
		"""Record the drawing and checklist revisions the inspection is done to (QM-400 8.5.1,
		7.5.2); kept as they were at completion."""
		self.drawing_rev = frappe.db.get_value("QC Unit", self.qc_unit, "drawing_rev")
		self.template_revision = frappe.db.get_value("QC Inspection Template", self.template, "revision")

	def onload(self):
		if self.docstatus == 0 and self.qc_unit and self.stage:
			if frappe.get_cached_value("QC Stage", self.stage, "requires_all_parts"):
				self.set_onload("missing_parts_outstanding", len(missing_parts.outstanding(self.qc_unit)))
			stage = frappe.get_cached_doc("QC Stage", self.stage)
			if stage.requires_all_parts or stage.is_final_release:
				self.set_onload("sub_assembly_blockers", sub_assemblies.sub_unit_blockers(self.qc_unit))

	def stamp_checked_lines(self):
		"""Record when and by whom each checklist line was checked.

		A line is stamped when its result, reading, text or finding changes, unless Checked On
		or Checked By was edited by hand in the same save. Clearing the result clears the stamp,
		so checks spread over several days keep their own dates on the report."""
		before = self.get_doc_before_save()
		old_rows = {r.name: r for r in before.items} if before else {}
		checker = None
		names = {}
		for row in self.items:
			if not row.result:
				row.checked_on = row.checked_by = row.checked_by_name = None
				continue
			old = old_rows.get(row.name)
			if old and any(_changed(f, row.get(f), old.get(f)) for f in STAMP_FIELDS):
				continue  # corrected by hand
			if old:
				changed = any(_changed(f, row.get(f), old.get(f)) for f in CHECK_FIELDS)
			else:
				changed = not row.checked_on  # new row; keep stamps copied by an amendment
			if changed or not row.checked_on:
				if checker is None:
					checker = self.current_checker()
				row.checked_on = now_datetime()
				row.checked_by = checker or row.checked_by
			if row.checked_by:
				if row.checked_by not in names:
					names[row.checked_by] = frappe.db.get_value("Employee", row.checked_by, "employee_name")
				row.checked_by_name = names[row.checked_by]
			else:
				row.checked_by_name = None

	def current_checker(self) -> str:
		"""The session user's active Employee record, else Inspected By."""
		return (
			frappe.db.get_value("Employee", {"user_id": frappe.session.user, "status": "Active"}, "name")
			or self.inspected_by
			or ""
		)

	def fill_missing_check_stamps(self):
		"""On completion, lines without a stamp take the inspection date and inspector."""
		name = None
		for row in self.items:
			if not row.result:
				continue
			if not row.checked_on:
				row.checked_on = self.inspection_date
			if not row.checked_by:
				row.checked_by = self.inspected_by
				name = name or frappe.db.get_value("Employee", self.inspected_by, "employee_name")
				row.checked_by_name = name

	def load_stage_tests(self):
		"""Fill the stage's test tables from the unit when they are empty."""
		if not self.hose_tests and self.is_hose_test_stage():
			self.set_hose_tests()
		if not self.pmg_tests and self.is_pmg_test_stage():
			self.set_pmg_tests()
		if self.is_pmg_test_stage() and not (self.device_tests or self.accumulator_tests):
			self.set_circuit_tests()
		if not self.proof_tests and self.is_flag_stage("proof_test"):
			self.set_proof_tests()
		if not self.coating_layers and self.is_flag_stage("coating_record"):
			for layer in COATING_LAYERS:
				self.append("coating_layers", {"layer": layer})

	def validate_unit(self):
		status = frappe.db.get_value("QC Unit", self.qc_unit, "status")
		if status in LOCKED_STATUSES:
			frappe.throw(
				_("QC Unit {0} is {1}; no further build inspections can be recorded.").format(
					frappe.bold(self.qc_unit), status
				)
			)
		stage = frappe.get_cached_doc("QC Stage", self.stage)
		if stage.disabled:
			frappe.throw(_("QC Stage {0} is disabled.").format(frappe.bold(self.stage)))
		ctx = get_unit_context(self.qc_unit)
		if not stage_applies(stage, ctx.shop, ctx.job_type):
			frappe.throw(
				_("QC Stage {0} does not apply to {1} {2} units.").format(
					frappe.bold(self.stage), ctx.shop or "", (ctx.job_type or "").lower()
				)
			)
		selected = get_unit_stage_selection(self.qc_unit)
		if selected is not None and self.stage not in selected:
			frappe.throw(
				_(
					"QC Stage {0} is not required for {1}. Tick it under Required QC on the unit first."
				).format(frappe.bold(self.stage), frappe.bold(self.qc_unit))
			)
		self.stage_sequence = stage.sequence

	def validate_template(self):
		t = frappe.get_cached_doc("QC Inspection Template", self.template)
		if t.disabled:
			frappe.throw(_("Inspection Template {0} is disabled.").format(frappe.bold(self.template)))
		if t.stage != self.stage:
			frappe.throw(
				_("Template {0} is for stage {1}, not {2}.").format(
					frappe.bold(self.template), frappe.bold(t.stage), frappe.bold(self.stage)
				)
			)
		ctx = get_unit_context(self.qc_unit)
		if not template_matches(t, ctx.product_type, ctx.model):
			frappe.throw(
				_("Template {0} is for {1}; this unit is a {2}, model {3}.").format(
					frappe.bold(self.template),
					" ".join(x for x in (t.product_type, t.model_prefix and f"{t.model_prefix}*") if x),
					ctx.product_type,
					ctx.model,
				)
			)
		if not self.quality_procedure:
			self.quality_procedure = t.quality_procedure or (
				frappe.db.get_value("Build Shop", ctx.shop, "quality_procedure") if ctx.shop else None
			)

	def validate_reinspection(self):
		if not self.is_reinspection:
			self.reinspection_of = None
			return
		if not self.reinspection_of:
			frappe.throw(_("Select the original inspection in Re-inspection Of."))
		if self.reinspection_of == self.name:
			frappe.throw(_("An inspection cannot be a re-inspection of itself."))
		orig = frappe.db.get_value(
			"QC Inspection",
			self.reinspection_of,
			["qc_unit", "stage", "status", "docstatus"],
			as_dict=True,
		)
		if not orig or orig.docstatus != 1 or orig.status != "Rejected":
			frappe.throw(_("Re-inspection Of must be a submitted, Rejected inspection."))
		if orig.qc_unit != self.qc_unit or orig.stage != self.stage:
			frappe.throw(
				_("A re-inspection must be for the same QC Unit ({0}) and stage ({1}).").format(
					frappe.bold(orig.qc_unit), frappe.bold(orig.stage)
				)
			)

	def set_items_from_template(self):
		self.set("items", [])
		for row in build_items(self.template, self.qc_unit):
			self.append("items", row)

	def is_hose_test_stage(self) -> bool:
		return bool(self.stage and frappe.get_cached_value("QC Stage", self.stage, "hose_test"))

	def set_hose_tests(self):
		tags = None
		if self.is_reinspection and self.reinspection_of:
			# Re-test only the hoses that failed last time
			tags = set(
				frappe.get_all(
					"QC Hose Test",
					filters={"parent": self.reinspection_of, "parenttype": "QC Inspection", "result": FAIL},
					pluck="hose_tag",
				)
			)
		self.set("hose_tests", [])
		for row in build_hose_tests(self.qc_unit, tags):
			self.append("hose_tests", row)

	def validate_photos(self):
		items = {cstr(r.check_item).strip() for r in self.items}
		for p in self.photos or []:
			p.check_item = cstr(p.check_item).strip() or None
			if p.check_item and p.check_item not in items:
				frappe.throw(
					_("Photos row {0}: '{1}' is not a check item on this inspection.").format(
						p.idx, p.check_item
					)
				)

	def round_whole_numbers(self):
		"""psi, °F, dB and tolerance fields are set to precision 0: store them as whole numbers."""
		for table in ("hose_tests", "pmg_tests", "accumulator_tests", "proof_tests"):
			for row in self.get(table) or []:
				for field in whole_number_fields(row.doctype):
					if row.get(field) is not None:
						row.set(field, flt(row.get(field), 0))

	def is_pmg_test_stage(self) -> bool:
		return bool(self.stage and frappe.get_cached_value("QC Stage", self.stage, "pmg_test"))

	def refresh_spec_limits(self):
		"""While in draft, keep checklist limits and unit values that come from the unit's design
		data in step with the unit (drafts are often created before those values are entered).
		A pre-filled recorded value follows the unit until the inspector changes it."""
		if self.docstatus != 0 or not self.items or not self.template or not self.qc_unit:
			return
		if not any(r.unit_spec_field or r.unit_text_field for r in self.items):
			return
		specs = {
			r["check_item"]: r
			for r in build_items(self.template, self.qc_unit)
			if r.get("unit_spec_field") or r.get("unit_text_field")
		}
		for row in self.items:
			spec = specs.get(row.check_item)
			if not spec:
				continue
			if row.unit_spec_field:
				for field in ("min_value", "max_value", "criteria"):
					row.set(field, spec.get(field))
			if row.unit_text_field:
				row.criteria = spec.get("criteria")
				# Only lines not yet checked: a checked line keeps the value the inspector confirmed.
				untouched = not row.result and (
					not cstr(row.text_value).strip() or row.text_value == row.unit_text_value
				)
				if "text_value" in spec and untouched:
					row.text_value = spec["text_value"]
				row.unit_text_value = spec.get("unit_text_value")

	def set_test_procedure_required(self):
		"""A pump/motor group test on a power unit is performed to the unit's Test Procedure. So is
		any other unit's test, once a Test Procedure has been generated for that unit."""
		self.test_procedure_required = int(
			bool(self.qc_unit and self.is_test_stage() and self.unit_needs_test_procedure())
		)
		# The inspector usually performs the test: Tested By follows Inspected By unless changed.
		if self.test_procedure_required and self.inspected_by and not self.tested_by:
			self.tested_by = self.inspected_by
			self.tested_by_name = self.inspector_name

	def is_test_stage(self) -> bool:
		if not self.stage:
			return False
		stage = frappe.get_cached_doc("QC Stage", self.stage)
		return bool(stage.pmg_test or stage.proof_test or stage.hose_test)

	def unit_needs_test_procedure(self) -> bool:
		unit = frappe.db.get_value(
			"QC Unit", self.qc_unit, ["product_type", "test_procedure_generated_on"], as_dict=True
		)
		if not unit:
			return False
		if unit.product_type == "Power Unit" and frappe.db.exists(
			"QC Pump Motor Group", {"parent": self.qc_unit, "parenttype": "QC Unit"}
		):
			return self.is_pmg_test_stage()
		return bool(unit.test_procedure_generated_on)

	def check_test_procedure(self):
		"""QM-165 4.1.4: the test follows the unit's current Test Procedure, and the record says who
		performed it and which version of the procedure was used."""
		if not self.test_procedure_required:
			return
		if not self.tested_on and self.inspection_date:
			self.tested_on = getdate(self.inspection_date)
		unit = frappe.db.get_value(
			"QC Unit",
			self.qc_unit,
			["test_procedure_generated_on", "test_procedure_outdated"],
			as_dict=True,
		)
		errors = test_procedure_errors(self.qc_unit, unit, self.tested_by, self.tested_on)
		if errors:
			frappe.throw("<br>".join(errors), title=_("Test Procedure"))
		self.check_tester_skill()
		self.test_procedure_generated_on = unit.test_procedure_generated_on
		if getdate(unit.test_procedure_generated_on) > getdate(self.tested_on):
			frappe.msgprint(
				_(
					"The Test Procedure on QC Unit {0} was generated on {1}, after the Test Date {2}. "
					"Check that the test followed this version."
				).format(
					self.qc_unit,
					frappe.utils.format_datetime(unit.test_procedure_generated_on),
					frappe.utils.formatdate(self.tested_on),
				),
				indicator="orange",
				alert=True,
			)

	def check_tester_skill(self):
		"""QM-400 7.2: the tester holds the stage's Tester Skill Required, or its Inspector Skill
		Required (an authorized inspector may test), on the test date."""
		stage = frappe.get_cached_doc("QC Stage", self.stage)
		skills = tester_skills(stage, shop_requires_skill(self.shop))
		if not skills:
			return
		if any(active_authorization(self.tested_by, skill, self.tested_on) for skill in skills):
			return
		frappe.throw(
			_(
				"{0} has no active Skill Authorization for {1} on {2}, which testing at this stage requires."
			).format(
				frappe.bold(self.tested_by_name or self.tested_by),
				_(" or ").join(frappe.bold(s) for s in skills),
				frappe.utils.formatdate(self.tested_on),
			),
			title=_("Tester Not Authorized"),
		)

	def refresh_pmg_limits(self):
		"""While in draft, keep each pump/motor group row's design values and limits in step with
		the unit, so a setting changed after the rows were loaded is judged (and matches the Test
		Procedure). Readings are never touched."""
		if self.docstatus != 0 or not self.qc_unit or not (self.pmg_tests or self.accumulator_tests):
			return
		specs = {r["pmg_tag"]: r for r in build_pmg_tests(self.qc_unit)}
		for row in self.pmg_tests:
			spec = specs.get(row.pmg_tag)
			if not spec:
				continue
			for field in PMG_SPEC_FIELDS:
				row.set(field, spec.get(field))
		if self.accumulator_tests:
			accs = {accumulator_key(r): r for r in build_circuit_tests(self.qc_unit)[1]}
			for row in self.accumulator_tests:
				spec = accs.get(accumulator_key(row))
				if spec:
					for field in ACCUMULATOR_SPEC_FIELDS:
						row.set(field, spec.get(field))

	def refresh_hose_specs(self):
		"""While in draft, keep each hose row's limits in step with the unit, so a spec
		entered or corrected on the unit after the rows were loaded is picked up on save."""
		if self.docstatus != 0 or not self.hose_tests or not self.qc_unit:
			return
		specs = {r["hose_tag"]: r for r in build_hose_tests(self.qc_unit)}
		for row in self.hose_tests:
			spec = specs.get(row.hose_tag)
			if not spec:
				continue
			for field in HOSE_SPEC_FIELDS:
				row.set(field, spec.get(field))

	def set_pmg_tests(self):
		tags = None
		if self.is_reinspection and self.reinspection_of:
			# Re-test only the groups that failed last time
			tags = set(
				frappe.get_all(
					"QC PMG Test",
					filters={"parent": self.reinspection_of, "parenttype": "QC Inspection", "result": FAIL},
					pluck="pmg_tag",
				)
			)
		self.set("pmg_tests", [])
		for row in build_pmg_tests(self.qc_unit, tags):
			self.append("pmg_tests", row)

	def is_flag_stage(self, flag: str) -> bool:
		return bool(self.stage and frappe.get_cached_value("QC Stage", self.stage, flag))

	def previous_failures(self, child: str, field: str) -> set | None:
		"""Keys of rows that failed in the inspection this one re-inspects; None = load everything."""
		if not (self.is_reinspection and self.reinspection_of):
			return None
		return set(
			frappe.get_all(
				child,
				filters={"parent": self.reinspection_of, "parenttype": "QC Inspection", "result": FAIL},
				pluck=field,
			)
		)

	def set_circuit_tests(self):
		pmg_tags = {g.pmg_tag for g in self.pmg_tests}
		failed_devices = self.previous_failures("QC Device Test", "description")
		failed_accs = self.previous_failures("QC Accumulator Test", "description")
		devices, accumulators = build_circuit_tests(self.qc_unit)
		self.set("device_tests", [])
		self.set("accumulator_tests", [])
		for row in devices:
			if failed_devices is None or row["description"] in failed_devices or row["pmg_tag"] in pmg_tags:
				self.append("device_tests", row)
		for row in accumulators:
			if failed_accs is None or row["description"] in failed_accs or row["pmg_tag"] in pmg_tags:
				self.append("accumulator_tests", row)

	def set_proof_tests(self):
		failed = self.previous_failures("QC Proof Test", "description")
		for row in build_proof_tests(self.qc_unit):
			if failed is None or row["description"] in failed:
				self.append("proof_tests", row)

	def evaluate_circuit_tests(self):
		for row in self.accumulator_tests:
			if row.result == NA:
				continue
			result = evaluate_accumulator(row)
			if result is not None:
				row.result = result or None
		for row in self.proof_tests:
			row.result = evaluate_proof(row)

	def evaluate_pmg_tests(self):
		for row in self.pmg_tests:
			set_amps(row)
			if row.result == NA:
				continue
			result = evaluate_pmg(row)
			if result is not None:
				row.result = result or None

	def evaluate_hose_tests(self):
		for row in self.hose_tests:
			row.cleanliness_actual = format_iso_code(row.cleanliness_actual)
			row.crimp_status = crimp_status(row)
			row.cleanliness_status = cleanliness_status(row)
			row.result = evaluate_hose(row)

	def evaluate_numeric_readings(self):
		# Float fields default to 0, so a 0 reading is treated as "not entered".
		# A genuine zero reading should be marked Fail by the inspector.
		for row in self.items:
			if row.numeric and row.result != NA and flt(row.reading_value) != 0:
				row.result = evaluate_numeric(row.reading_value, row.min_value, row.max_value)

	# ------------------------------------------------------------------ submit
	def before_submit(self):
		if not self.inspected_by:
			frappe.throw(_("Enter Inspected By before completing the inspection."))
		self.check_inspected_by()
		self.check_readings_complete()
		self.fill_missing_check_stamps()
		self.check_test_equipment()
		self.check_hold_points()
		self.check_build_package()
		self.check_inspector_skill()
		self.check_weld_record()
		self.check_customer_spec_review()
		self.check_witness()
		self.check_test_procedure()
		missing_parts.check_all_parts_present(self)
		sub_assemblies.check_sub_assemblies(self)
		self.check_not_already_accepted()
		self.status = "Rejected" if self.failures_not_conceded() else "Accepted"
		if self.status == "Accepted" and self.is_final_release():
			self.check_release_allowed()
			self.check_customer_property()

	def check_inspected_by(self):
		"""QM-165 4.2.11: Inspected By is the person submitting. The Quality Manager or Production
		Manager may submit for another inspector, with a reason. Inspections are not signed: the
		submitting login identifies the inspector."""
		self.submitted_by = frappe.session.user
		own = frappe.db.get_value("Employee", {"user_id": frappe.session.user, "status": "Active"}, "name")
		if own and own == self.inspected_by:
			self.entered_for_reason = None
			return
		if not set(frappe.get_roles()) & set(ENTER_FOR_OTHERS_ROLES):
			frappe.throw(
				_("Inspected By must be you: complete the inspection under your own login (QM-165 4.2.11)."),
				title=_("Inspected By"),
			)
		if not cstr(self.entered_for_reason).strip():
			frappe.throw(
				_(
					"You are completing this inspection for {0}. Enter the reason under Entered for Another Inspector."
				).format(frappe.bold(self.inspector_name or self.inspected_by)),
				title=_("Inspected By"),
			)

	def check_readings_complete(self):
		errors = []
		photo_items = {cstr(p.check_item).strip() for p in self.photos or [] if p.photo}
		for row in self.items:
			label = row.check_item
			if not row.result:
				errors.append(_("Row {0}: Result is required for '{1}'.").format(row.idx, label))
				continue
			if row.result == FAIL and not cstr(row.finding).strip():
				errors.append(_("Row {0}: Finding is required for failed item '{1}'.").format(row.idx, label))
			if row.result == NA:
				continue
			if row.numeric and row.result == PASS and flt(row.reading_value) == 0:
				errors.append(_("Row {0}: Enter the reading for '{1}'.").format(row.idx, label))
			if row.numeric and row.unit_spec_field and not (row.min_value or row.max_value):
				errors.append(
					_(
						"Row {0}: '{1}' takes its limits from {2}, which is blank on QC Unit {3}. "
						"Enter the design value on the unit and reload the checklist."
					).format(
						row.idx,
						label,
						SPEC_LABELS.get(row.unit_spec_field, row.unit_spec_field),
						self.qc_unit,
					)
				)
			if row.record_text and not cstr(row.text_value).strip():
				if row.unit_text_field and not cstr(row.unit_text_value).strip():
					errors.append(
						_(
							"Row {0}: Record the value for '{1}'. {2} is blank on QC Unit {3}; "
							"enter it there to pre-fill this line, or type the value here."
						).format(
							row.idx,
							label,
							UNIT_TEXT_LABELS.get(row.unit_text_field, row.unit_text_field),
							self.qc_unit,
						)
					)
				else:
					errors.append(_("Row {0}: Record the value for '{1}'.").format(row.idx, label))
			if row.requires_photo and not row.photo and row.check_item not in photo_items:
				errors.append(
					_(
						"Row {0}: A photo is required for '{1}'. Attach it on the row or in the Photos table."
					).format(row.idx, label)
				)
		for row in self.hose_tests:
			if not flt(row.test_pressure_spec):
				errors.append(
					_(
						"Hose {0}: no test pressure on the unit. Enter it (or the shop's multiplier) and reload."
					).format(row.hose_tag)
				)
			elif not row.result:
				errors.append(
					_(
						"Hose {0}: enter both crimp diameters, the pressure reached, the hold time, the leak check and the ISO cleanliness when required."
					).format(row.hose_tag)
				)
			elif row.result == FAIL and not cstr(row.finding).strip():
				errors.append(_("Hose {0}: a finding is required for a failed hose.").format(row.hose_tag))
		if self.is_hose_test_stage() and not self.hose_tests:
			errors.append(_("This stage tests each hose, but the unit has no tagged hoses."))
		for row in self.pmg_tests:
			tag = row.pmg_tag
			if row.result == NA:
				if not cstr(row.finding).strip():
					errors.append(_("{0}: say why this pump/motor group is N/A in the finding.").format(tag))
				continue
			if not flt(row.relief_spec):
				errors.append(
					_("{0}: no relief valve setting on the unit. Enter it on the QC Unit and reload.").format(
						tag
					)
				)
			if not row.nameplate_verified:
				errors.append(_("{0}: confirm whether the nameplates match.").format(tag))
			if not row.rotation_verified:
				errors.append(_("{0}: confirm the rotation.").format(tag))
			if flt(row.relief_spec) and not flt(row.relief_as_set):
				errors.append(_("{0}: enter the relief as-set pressure.").format(tag))
			if flt(row.compensator_spec) and not flt(row.compensator_as_set):
				errors.append(_("{0}: enter the compensator as-set pressure.").format(tag))
			flow_needed = flt(row.flow_min_gpm) or flt(row.flow_max_gpm) or self.job_type != "Repair"
			if row.result != NA and flow_needed and not flt(row.actual_flow_gpm):
				errors.append(_("{0}: enter the actual flow.").format(tag))
			if row.result != NA:
				for field in pmg_readings_missing(row):
					if field in (*AMPS_LEGS, "case_flow_gpm"):
						errors.append(_("{0}: enter the {1}.").format(tag, _(row.meta.get_label(field))))
			if not row.result:
				errors.append(_("{0}: select the result.").format(tag))
			elif row.result == FAIL and not cstr(row.finding).strip():
				errors.append(_("{0}: a finding is required for a failed pump/motor group.").format(tag))
		errors += self.pmg_run_errors()
		errors += self.circuit_test_errors()
		if (
			self.is_pmg_test_stage()
			and not (self.pmg_tests or self.device_tests or self.accumulator_tests)
			and frappe.db.get_value("QC Unit", self.qc_unit, "product_type") == "Power Unit"
		):
			errors.append(
				_(
					"This stage tests pump/motor groups, circuit devices and accumulators, but the unit has none listed."
				)
			)
		if errors:
			frappe.throw("<br>".join(errors), title=_("Inspection Incomplete"))

	def pmg_run_errors(self) -> list:
		"""Fluid temperature and sound level are taken for the test run, not for every group:
		at least one tested group must carry them when the rows have those limits."""
		tested = [r for r in self.pmg_tests if r.result != NA]
		errors = []
		if any(flt(r.temp_rise_max_f) for r in tested) and not any(
			flt(r.fluid_temp_begin_f) and flt(r.fluid_temp_end_f) for r in tested
		):
			errors.append(_("Enter the fluid temperature at the beginning and end of the test run."))
		if any(flt(r.sound_limit_db) for r in tested) and not any(flt(r.sound_level_db) for r in tested):
			errors.append(_("Enter the sound level for the test run."))
		return errors

	def circuit_test_errors(self) -> list:
		errors = []
		for row in self.device_tests:
			label = row.description or row.bom_item or _("row {0}").format(row.idx)
			if row.result != NA and not cstr(row.as_set).strip():
				errors.append(_("Device {0}: enter the as-set adjustment.").format(label))
			if not row.result:
				errors.append(_("Device {0}: select the result.").format(label))
			elif row.result in (FAIL, NA) and not cstr(row.comment).strip():
				errors.append(_("Device {0}: a comment is required for {1}.").format(label, row.result))
		for row in self.accumulator_tests:
			label = row.description or row.bom_item or _("row {0}").format(row.idx)
			if row.result != NA and not flt(row.precharge_actual):
				errors.append(_("Accumulator {0}: enter the actual pre-charge.").format(label))
			if row.result != NA:
				for field in ("rating_verified", "charged_leak_free") + (
					("dump_verified",) if row.get("has_dump_valve") else ()
				):
					if not row.get(field):
						errors.append(
							_("Accumulator {0}: answer {1}.").format(label, row.meta.get_label(field))
						)
			if not row.result:
				errors.append(_("Accumulator {0}: select the result.").format(label))
			elif row.result in (FAIL, NA) and not cstr(row.comment).strip():
				errors.append(_("Accumulator {0}: a comment is required for {1}.").format(label, row.result))
		for row in self.proof_tests:
			label = row.description or _("row {0}").format(row.idx)
			missing = [
				row.meta.get_label(f)
				for f in ("p1_psi", "p1_media", "p1_duration_min", "leak_check")
				if not row.get(f)
			]
			if flt(row.p2_spec) and not flt(row.p2_psi):
				missing.append(row.meta.get_label("p2_psi"))
			if missing:
				errors.append(_("Proof test {0}: enter {1}.").format(label, ", ".join(missing)))
			elif row.result == FAIL and not cstr(row.finding).strip():
				errors.append(
					_("Proof test {0}: a finding is required for a failed proof test.").format(label)
				)
		if self.is_flag_stage("proof_test") and not self.proof_tests:
			if frappe.db.get_value("QC Unit", self.qc_unit, "test_hydrostatic"):
				errors.append(_("The order calls for a hydrostatic test: add the proof test record rows."))
		applied = 0
		for row in self.coating_layers:
			if not row.applied:
				errors.append(_("Coating {0}: mark it Applied or N/A.").format(row.layer))
				continue
			if row.applied != "Yes":
				continue
			applied += 1
			missing = [
				row.meta.get_label(f) for f in ("product_type", "brand", "product_code") if not row.get(f)
			]
			if row.layer != "Surface Conditioning" and not flt(row.mil_thickness):
				missing.append(row.meta.get_label("mil_thickness"))
			if missing:
				errors.append(_("Coating {0}: enter {1}.").format(row.layer, ", ".join(missing)))
		if self.coating_layers and not applied:
			errors.append(_("Coating Application Record: at least one layer must be applied."))
		return errors

	def check_test_equipment(self):
		"""Every reading names an instrument; every instrument is Active and in calibration."""
		needs = (
			self.hose_tests
			or self.pmg_tests
			or self.accumulator_tests
			or self.proof_tests
			or any(needs_instrument(r) for r in self.items)
		)
		if not needs and not self.instruments:
			return
		if not self.instruments:
			frappe.throw(_("Add the test equipment used for the numeric readings and pressure tests."))
		errors = check_listed_instruments(self, self.inspection_date)
		for r in self.items:
			if needs_instrument(r) and flt(r.reading_value) and not r.instrument:
				errors.append(_("Row {0}: select the instrument used for '{1}'.").format(r.idx, r.check_item))
		for h in self.hose_tests:
			if not h.instrument:
				errors.append(_("Hose {0}: select the pressure instrument.").format(h.hose_tag))
			if (flt(h.crimp_min) or flt(h.crimp_max)) and not h.crimp_instrument:
				errors.append(_("Hose {0}: select the crimp measuring instrument.").format(h.hose_tag))
		for g in self.pmg_tests:
			if g.result == NA:
				continue
			if (
				flt(g.relief_as_set) or flt(g.compensator_as_set) or flt(g.test_pressure_psi)
			) and not g.instrument:
				errors.append(_("{0}: select the pressure instrument.").format(g.pmg_tag))
			if flt(g.motor_amps) and not g.amps_instrument:
				errors.append(_("{0}: select the instrument used for running amps.").format(g.pmg_tag))
			if flt(g.actual_flow_gpm) and not g.flow_instrument:
				errors.append(_("{0}: select the flowmeter.").format(g.pmg_tag))
			if (flt(g.fluid_temp_begin_f) or flt(g.fluid_temp_end_f)) and not g.temp_instrument:
				errors.append(_("{0}: select the thermometer.").format(g.pmg_tag))
			if flt(g.sound_level_db) and not g.sound_instrument:
				errors.append(_("{0}: select the sound level meter.").format(g.pmg_tag))
		for a in self.accumulator_tests:
			if flt(a.precharge_actual) and not a.instrument:
				errors.append(
					_("Accumulator {0}: select the pre-charge gauge.").format(a.description or a.idx)
				)
		for p in self.proof_tests:
			if flt(p.p1_psi) and not p.instrument:
				errors.append(
					_("Proof test {0}: select the pressure instrument.").format(p.description or p.idx)
				)
		if errors:
			frappe.throw("<br>".join(errors), title=_("Test Equipment"))

	def sync_instruments(self):
		"""Default the per-reading instrument when the choice is obvious, and list every
		instrument a reading uses in the Test Equipment table."""
		names = listed_instruments(self)
		types = instrument_types(names)
		only = pick(names, types)
		for r in self.items:
			if needs_instrument(r) and not r.instrument and only:
				r.instrument = only
		for h in self.hose_tests:
			if not h.instrument:
				h.instrument = pick(names, types, PRESSURE_TYPES)
			if not h.crimp_instrument and (flt(h.crimp_min) or flt(h.crimp_max)):
				h.crimp_instrument = pick(names, types, CRIMP_TYPES)
			if not h.particle_counter and h.cleanliness_actual:
				h.particle_counter = pick(names, types, CLEANLINESS_TYPES)
		for g in self.pmg_tests:
			if not g.instrument and (
				flt(g.relief_as_set) or flt(g.compensator_as_set) or flt(g.test_pressure_psi)
			):
				g.instrument = pick(names, types, PRESSURE_TYPES)
			if not g.amps_instrument and flt(g.motor_amps):
				g.amps_instrument = pick(names, types, AMPS_TYPES)
			if not g.flow_instrument and flt(g.actual_flow_gpm):
				g.flow_instrument = pick(names, types, FLOW_TYPES)
			if not g.temp_instrument and (flt(g.fluid_temp_begin_f) or flt(g.fluid_temp_end_f)):
				g.temp_instrument = pick(names, types, TEMP_TYPES)
			if not g.sound_instrument and flt(g.sound_level_db):
				g.sound_instrument = pick(names, types, SOUND_TYPES)
		for row in self.accumulator_tests:
			if not row.instrument and flt(row.precharge_actual):
				row.instrument = pick(names, types, PRESSURE_TYPES)
		for row in self.proof_tests:
			if not row.instrument and flt(row.p1_psi):
				row.instrument = pick(names, types, PRESSURE_TYPES)
		used = [r.instrument for r in self.items]
		for h in self.hose_tests:
			used += [h.instrument, h.crimp_instrument, h.particle_counter]
		for g in self.pmg_tests:
			used += [
				g.instrument,
				g.amps_instrument,
				g.flow_instrument,
				g.temp_instrument,
				g.sound_instrument,
			]
		used += [r.instrument for r in self.accumulator_tests] + [r.instrument for r in self.proof_tests]
		add_used_instruments(self, used)

	def check_hold_points(self):
		stage = frappe.get_cached_doc("QC Stage", self.stage)
		# With Required QC on the unit, every ticked stage must be accepted before final release.
		final_gate = stage.is_final_release and get_unit_stage_selection(self.qc_unit) is not None
		if not (stage.hold_point or final_gate):
			return
		accepted = get_accepted_by_stage(self.qc_unit)
		missing = [
			s.name
			for s in get_stages(self.qc_unit, required_only=True)
			if s.sequence < stage.sequence and s.name not in accepted
		]
		if missing:
			frappe.throw(
				_("Hold point: these earlier stages must be Accepted first: {0}").format(", ".join(missing)),
				title=_("Hold Point"),
			)

	def check_build_package(self):
		"""QM-400 8.5.1: no floor build against an unreleased or superseded package."""
		if not frappe.get_cached_value("QC Stage", self.stage, "requires_build_package"):
			return
		unit = frappe.db.get_value(
			"QC Unit",
			self.qc_unit,
			[
				"build_package_released",
				"build_package_drawing_rev",
				"drawing_rev",
				"build_package_bom_rev",
				"bom_rev",
				"job_type",
			],
			as_dict=True,
		)
		if unit.job_type == "Repair":
			return
		if not unit.build_package_released:
			frappe.throw(
				_(
					"Operations has not released the build package for {0}. Tick Build Package Released on the unit first."
				).format(frappe.bold(self.qc_unit)),
				title=_("Build Package Not Released"),
			)
		released, current = cstr(unit.build_package_drawing_rev).strip(), cstr(unit.drawing_rev).strip()
		if released and current and released != current:
			frappe.throw(
				_(
					"The unit is now at Drawing / Rev {0}, but the build package was released at {1}. Operations must re-release it."
				).format(frappe.bold(current), frappe.bold(released)),
				title=_("Superseded Build Package"),
			)
		# QM-165 4.12.2: a BOM change after release needs a new BOM revision and a re-release.
		released, current = cstr(unit.build_package_bom_rev).strip(), cstr(unit.bom_rev).strip()
		if current and released != current:
			frappe.throw(
				_(
					"The unit's BOM is now at Rev {0}, but the build package was released at BOM Rev {1}. The Production Manager must re-release it."
				).format(frappe.bold(current), frappe.bold(released or _("(none)"))),
				title=_("Superseded Build Package"),
			)

	def check_inspector_skill(self):
		"""QM-400 7.2 / 8.5.1 e: the inspector holds the stage's required skill on the inspection date."""
		stage = frappe.get_cached_doc("QC Stage", self.stage)
		skill = stage.required_skill
		if not skill:
			if needs_inspector_skill(stage) and shop_requires_skill(self.shop):
				frappe.throw(
					_(
						"Stage {0} must name an Inspector Skill Required before it is inspected (QM-165 4.9.2)."
					).format(frappe.bold(self.stage)),
					title=_("Inspector Skill Required"),
				)
			return
		if not active_authorization(self.inspected_by, skill, self.inspection_date):
			frappe.throw(
				_("{0} has no active Skill Authorization for {1}, which this stage requires.").format(
					frappe.bold(self.inspector_name or self.inspected_by), frappe.bold(skill)
				),
				title=_("Inspector Not Authorized"),
			)

	def check_weld_record(self):
		"""QM-400 7.2 / 8.5.1 f: everyone who welded holds a welding authorization. When design or
		the customer requires a welding code, 4.2.1 / 8.5.2 also make material and filler-metal
		traceability and code qualification part of the job. PSIF workmanship (no code) needs
		only the in-house authorization."""
		from hse.shop_qc import welding
		from hse.shop_qc.release import NO_WELDING, code_required, welder_skills

		if not frappe.get_cached_value("QC Stage", self.stage, "weld_record"):
			return
		unit = frappe.get_doc("QC Unit", self.qc_unit)
		if not unit.get("welding_standard"):
			frappe.throw(
				_(
					"Set the Welding Standard on {0} (No Welding, PSIF Workmanship, or a code required by design or the customer) before completing this stage."
				).format(frappe.bold(self.qc_unit)),
				title=_("Welding Standard Not Set"),
			)
		if unit.welding_standard == NO_WELDING:
			return
		coded = code_required(unit)
		errors = []
		if coded:
			materials = unit.get("material_traceability") or []
			if not materials:
				errors.append(_("List the material and filler metal used, with heat / lot numbers."))
			for row in materials:
				if not row.mtr:
					errors.append(
						_("Material {0} (heat {1}): attach the MTR or cert.").format(
							row.part_number or row.description or row.idx, row.heat_lot_no
						)
					)
		welders = unit.get("welders") or []
		if not welders:
			errors.append(_("List the welders who worked on this unit."))
		elif welding.inspector_is_welder(unit, self.inspected_by):
			# Welding Workmanship Standard 4.9: the independent inspector did not make the welds.
			errors.append(
				_(
					"{0} welded on this unit: another QC Inspector makes the independent weld inspection."
				).format(self.inspector_name or self.inspected_by)
			)
		skills = welder_skills(unit)
		for row in welders:
			# Material group, process and filler on every row; under PSIF workmanship, the shop test
			# for that material group and process, not lapsed (Welding Workmanship Standard 4.3).
			errors += welding.row_errors(row, not coded, self.inspection_date)
			if not coded and welding.qualifying_skills(row.material_group, row.welding_process):
				continue
			if skills and not any(
				active_authorization(row.employee, skill, self.inspection_date) for skill in skills
			):
				errors.append(
					_("{0} has no active {1} authorization ({2}).").format(
						row.employee_name or row.employee,
						_("code welding") if coded else _("welding"),
						", ".join(skills),
					)
				)
		if errors:
			frappe.throw(
				_("Welding record on {0} ({1}):").format(
					frappe.bold(self.qc_unit),
					unit.weld_performance_code if coded else _("PSIF workmanship"),
				)
				+ "<br>"
				+ "<br>".join(errors),
				title=_("Weld Record Incomplete"),
			)

	def check_customer_spec_review(self):
		"""QM-165 4.1.4: customer crimp values are reviewed by the Quality Manager before testing."""
		if not self.is_hose_test_stage() or not self.get("hose_tests"):
			return
		tags = {h.hose_tag for h in self.hose_tests}
		unreviewed = frappe.get_all(
			"QC Hose Assembly",
			filters={
				"parenttype": "QC Unit",
				"parent": self.qc_unit,
				"spec_basis": CUSTOMER_SPEC,
				"customer_spec_reviewed": 0,
			},
			pluck="hose_tag",
			order_by="idx asc",
		)
		unreviewed = [t for t in unreviewed if t in tags]
		if unreviewed:
			frappe.throw(
				_(
					"The Quality Manager must review the customer spec values on these hoses (Customer Spec Reviewed): {0}"
				).format(", ".join(unreviewed)),
				title=_("Customer Spec Not Reviewed"),
			)

	def check_witness(self):
		"""QM-165 4.2.10: a test stage on a unit with F.A.T. records its witnesses, or the
		customer's written waiver."""
		if not cint(frappe.db.get_value("QC Unit", self.qc_unit, "test_operational")):
			return
		stage = frappe.get_cached_doc("QC Stage", self.stage)
		if not (stage.pmg_test or stage.proof_test or stage.hose_test):
			return
		if cint(self.witness_waived):
			if not self.witness_waiver:
				frappe.throw(_("Attach the customer's written witness waiver."), title=_("Witness Waiver"))
			return
		if not cstr(self.witnessed_by).strip() or not self.test_report:
			frappe.throw(
				_(
					"This unit has F.A.T. testing. Enter Witnessed By and attach the customer's signed acceptance as the Test Report, or tick Witness Waived and attach the customer's written waiver."
				),
				title=_("Witness Required"),
			)

	def check_customer_property(self):
		"""QM-400 8.5.3: every item of customer property is incorporated, returned (with its
		condition at return recorded) or reported lost or damaged before release."""
		errors = []
		for row in frappe.get_all(
			"QC Customer Property",
			filters={"parenttype": "QC Unit", "parent": self.qc_unit},
			fields=["idx", "description", "disposition", "returned_condition", "returned_photo", "remarks"],
		):
			label = row.description or row.idx
			if row.disposition in (None, "", "Pending"):
				errors.append(_("Customer property {0}: record its disposition.").format(label))
			elif row.disposition == "Returned" and not (row.returned_condition and row.returned_photo):
				errors.append(
					_("Customer property {0}: record its condition and a photo at return.").format(label)
				)
			elif row.disposition.startswith("Lost") and not cstr(row.remarks).strip():
				errors.append(_("Customer property {0}: say how the customer was notified.").format(label))
		if errors:
			frappe.throw("<br>".join(errors), title=_("Customer Property"))

	def check_not_already_accepted(self):
		accepted = get_accepted_by_stage(self.qc_unit).get(self.stage)
		existing = accepted.name if accepted and accepted.name != self.name else None
		if existing:
			frappe.throw(
				_(
					"Stage {0} is already Accepted for this unit ({1}). Cancel that inspection first if it must be repeated."
				).format(frappe.bold(self.stage), frappe.get_desk_link("QC Inspection", existing))
			)

	def check_release_allowed(self):
		unit = frappe.db.get_value(
			"QC Unit",
			self.qc_unit,
			["job_type", "failure_cause", "work_performed", "disposition", "scrap_authorization"],
			as_dict=True,
		)
		if unit.job_type == "Repair":
			missing = [
				label
				for field, label in (
					("failure_cause", _("Failure Cause")),
					("work_performed", _("Work Performed")),
					("disposition", _("Disposition")),
				)
				if not unit.get(field)
			]
			if unit.disposition == "Scrap" and not unit.scrap_authorization:
				missing.append(_("Scrap Authorization (the customer's written authorization)"))
			if missing:
				frappe.throw(
					_("Complete these on repair {0} before final release: {1}").format(
						frappe.bold(self.qc_unit), ", ".join(missing)
					),
					title=_("Release Blocked"),
				)
		qc_unit_link.check_release(self.qc_unit)  # ISO 9001 8.3.6 / 8.5.6: changes closed out
		self.check_required_documents()
		open_ncs = count_open_ncs(self.qc_unit)
		if open_ncs:
			frappe.throw(
				_(
					"QC Unit {0} has {1} open Nonconformance Report(s). Resolve them before final release."
				).format(frappe.bold(self.qc_unit), open_ncs),
				title=_("Release Blocked"),
			)

	def check_required_documents(self):
		"""QM-165 4.3.2: every Required document has its file path on the shared drive (or an attachment)."""
		rows = frappe.get_all(
			"QC Order Document",
			filters={"parenttype": "QC Unit", "parent": self.qc_unit, "required": "Yes"},
			fields=["document", "file_path", "attachment"],
			order_by="parentfield asc, idx asc",
		)
		missing = [r.document for r in rows if not (cstr(r.file_path).strip() or r.attachment)]
		if missing:
			frappe.throw(
				_(
					"Enter the File Path (or attach the file) for these Required documents before final release: {0}"
				).format(", ".join(missing)),
				title=_("Release Blocked"),
			)

	def on_submit(self):
		if self.status == "Rejected":
			if not self.add_failure_to_open_record():
				self.create_non_conformance()
		else:
			self.link_reinspection_to_original_nc()
		update_unit_status(self.qc_unit)

	def on_trash(self):
		"""Unlink the unit's Required QC row (its Draft Inspection), which would otherwise block
		deleting an unneeded draft. Runs before Frappe's linked-document check."""
		clear_unit_stage_links([self.name])

	def after_delete(self):
		update_unit_status(self.qc_unit, update_modified=False)

	def before_cancel(self):
		check_cancel_rejected(self)
		if frappe.db.get_value("QC Unit", self.qc_unit, "status") == "Shipped":
			frappe.throw(
				_("QC Unit {0} has shipped; its build inspections cannot be cancelled.").format(
					frappe.bold(self.qc_unit)
				)
			)
		if self.status == "Accepted":
			later = frappe.get_all(
				"QC Inspection",
				filters={
					"qc_unit": self.qc_unit,
					"docstatus": 1,
					"status": "Accepted",
					"stage_sequence": (">", self.stage_sequence or 0),
				},
				pluck="name",
			)
			if later:
				frappe.throw(
					_("Later stages were accepted after this one ({0}). Cancel those first.").format(
						", ".join(later)
					)
				)

	def on_cancel(self):
		# Must be set on the instance: lets the inspection be cancelled even though
		# its Nonconformance Report / re-inspection link back to it.
		self.ignore_linked_doctypes = ("Nonconformance Report", "QC Inspection", "QC Unit")
		self.db_set("status", "Pending")
		if self.non_conformance and self.shares_record_with_original():
			# QM-165 4.6.8: a failed re-inspection only added to the original record.
			nc = frappe.get_doc("Nonconformance Report", self.non_conformance)
			if nc.status == "Open":
				nc.failed_reinspections = max(cint(nc.get("failed_reinspections")) - 1, 0)
				nc.flags.ignore_permissions = True
				nc.save()
				nc.add_comment("Info", _("Failed re-inspection {0} was cancelled.").format(self.name))
		elif self.non_conformance:
			nc = frappe.get_doc("Nonconformance Report", self.non_conformance)
			if nc.status == "Open":
				nc.status = "Cancelled"
				nc.flags.ignore_permissions = True
				comment = _("Cancelled because QC Inspection {0} was cancelled.").format(self.name)
				if cstr(self.get("cancel_reason")).strip():
					comment += " " + _("Reason: {0}").format(escape_html(self.cancel_reason.strip()))
				nc.add_comment("Info", comment)
				nc.save()
		if self.is_reinspection and self.reinspection_of:
			orig_nc = frappe.db.get_value("QC Inspection", self.reinspection_of, "non_conformance")
			if (
				orig_nc
				and frappe.db.get_value("Nonconformance Report", orig_nc, "qc_reinspection") == self.name
			):
				if frappe.db.get_value("Nonconformance Report", orig_nc, "status") == "Resolved":
					frappe.throw(
						_(
							"Nonconformance Report {0} was resolved using this re-inspection. Reopen it before cancelling."
						).format(frappe.bold(orig_nc))
					)
				frappe.db.set_value("Nonconformance Report", orig_nc, "qc_reinspection", None)
		update_unit_status(self.qc_unit)

	# ------------------------------------------------------------------ helpers
	def is_final_release(self) -> bool:
		return bool(frappe.get_cached_value("QC Stage", self.stage, "is_final_release"))

	def failures_not_conceded(self):
		"""QM-165 4.6.8: on a re-inspection for a Use As-Is NCR whose disposition is authorized and
		whose customer concession is attached, lines that failed on the original inspection are
		accepted against the concession. Any other failure still rejects the inspection."""
		from hse.quality_metrics.dispositions import concession_accepts

		failed = self.get_failed_rows()
		self.accepted_under_concession = None
		if not failed or not (self.is_reinspection and self.reinspection_of):
			return failed
		ncr = frappe.db.get_value("QC Inspection", self.reinspection_of, "non_conformance")
		if not concession_accepts(ncr):
			return failed
		original = {
			failed_row_key(r) for r in frappe.get_doc("QC Inspection", self.reinspection_of).get_failed_rows()
		}
		conceded = [r for r in failed if failed_row_key(r) in original]
		if conceded:
			self.accepted_under_concession = _(
				"Accepted against the Use As-Is concession on {0} (QM-165 4.6.8): {1}"
			).format(ncr, "; ".join(failed_row_label(r) for r in conceded))
		return [r for r in failed if failed_row_key(r) not in original]

	def get_failed_rows(self):
		return (
			[r for r in self.items if r.result == FAIL]
			+ [h for h in self.hose_tests if h.result == FAIL]
			+ [g for g in self.pmg_tests if g.result == FAIL]
			+ [r for r in self.device_tests if r.result == FAIL]
			+ [r for r in self.accumulator_tests if r.result == FAIL]
			+ [r for r in self.proof_tests if r.result == FAIL]
		)

	def shares_record_with_original(self) -> bool:
		return bool(
			self.non_conformance
			and frappe.db.get_value("Nonconformance Report", self.non_conformance, "qc_inspection")
			!= self.name
		)

	def failure_is_critical(self) -> bool:
		"""Pressure-containing failures, and lines marked critical, are always critical."""
		return (
			any(r.result == FAIL and r.is_critical for r in self.items)
			or any(h.result == FAIL for h in self.hose_tests)
			or any(g.result == FAIL for g in self.pmg_tests)
			or any(r.result == FAIL for r in self.proof_tests)
		)

	def add_failure_to_open_record(self) -> bool:
		"""QM-165 4.6.8: a failed re-inspection keeps the original Rework or NCR open instead of
		raising a new one. A second failed re-inspection sends a Rework back to the Quality Manager
		for a new NCR Criteria Evaluation; a repeat failure counts toward "cannot be reworked to
		the drawing or specification" (QM-104 3.3)."""
		from hse.quality_metrics.rework import EVAL, REWORK

		if not (self.is_reinspection and self.reinspection_of):
			return False
		name = frappe.db.get_value("QC Inspection", self.reinspection_of, "non_conformance")
		if not name or frappe.db.get_value("Nonconformance Report", name, "status") != "Open":
			return False
		nc = frappe.get_doc("Nonconformance Report", name)
		nc.failed_reinspections = cint(nc.get("failed_reinspections")) + 1
		if self.failure_is_critical() and nc.severity != "Critical":
			nc.severity = "Critical"
			nc.flags.auto_severity = True
		reevaluate = nc.record_type == REWORK and nc.failed_reinspections >= 2
		if reevaluate:
			for field in EVAL:
				nc.set(field, None)
		nc.flags.ignore_permissions = True
		nc.save()
		self.db_set("non_conformance", nc.name)
		for h in self.hose_tests:
			if h.result == FAIL:
				h.db_set("non_conformance", nc.name)
		comment = _("Re-inspection {0} failed again; {1} stays open ({2} failed re-inspection(s)).").format(
			self.name, nc.name, nc.failed_reinspections
		)
		if reevaluate:
			comment += " " + _(
				"Second failure: complete the NCR Criteria Evaluation again. A repeat failure counts as a part that cannot be reworked to the drawing or specification (QM-104 3.3)."
			)
		nc.add_comment("Info", comment)
		frappe.msgprint(comment, indicator="red", alert=True)
		return True

	def create_non_conformance(self):
		failed = [r for r in self.items if r.result == FAIL]
		failed_hoses = [h for h in self.hose_tests if h.result == FAIL]
		failed_pmgs = [g for g in self.pmg_tests if g.result == FAIL]
		# A failed hose pressure test or a wrong relief/compensator setting is always critical.
		failed_other = (
			[
				(_("Device"), r.description, r.as_set, r.design_setting, r.comment)
				for r in self.device_tests
				if r.result == FAIL
			]
			+ [
				(_("Accumulator"), r.description, r.precharge_actual, r.precharge_spec, r.comment)
				for r in self.accumulator_tests
				if r.result == FAIL
			]
			+ [
				(_("Proof test"), r.description, f"{r.p1_psi} / {r.leak_check}", r.p1_spec, r.finding)
				for r in self.proof_tests
				if r.result == FAIL
			]
		)
		critical = self.failure_is_critical()

		def reading(r):
			if r.numeric:
				return escape_html(cstr(r.reading_value)) + (
					f" ({cstr(r.min_value or '')}-{cstr(r.max_value or '')})"
					if (r.min_value or r.max_value)
					else ""
				)
			return escape_html(cstr(r.text_value))

		rows = "".join(
			"<tr><td>{0}</td><td>{1}</td><td>{2}</td><td>{3}</td></tr>".format(
				escape_html(cstr(r.check_item)),
				_("Yes") if r.is_critical else _("No"),
				reading(r),
				escape_html(cstr(r.finding)),
			)
			for r in failed
		)
		details = (
			f"<p>{_('QC Unit')}: <b>{escape_html(self.qc_unit)}</b> ({escape_html(cstr(self.shop))}) - {escape_html(cstr(self.model))}"
			f" {_('S/N')} {escape_html(cstr(self.serial_no))}<br>"
			f"{_('Stage')}: <b>{escape_html(self.stage)}</b><br>"
			f"{_('Inspection')}: <b>{self.name}</b> - {self.inspection_date}<br>"
			f"{_('Inspected By')}: {escape_html(cstr(self.inspector_name or self.inspected_by))}</p>"
			f"<table class='table table-bordered'><thead><tr><th>{_('Check Item')}</th><th>{_('Critical')}</th>"
			f"<th>{_('Reading')}</th><th>{_('Finding')}</th></tr></thead><tbody>{rows}</tbody></table>"
		)
		if failed_hoses:
			hose_rows = "".join(
				"<tr><td>{0}</td><td>{1}</td><td>{2} / {3} ({4} - {5}) {6}</td><td>{7} ({8})</td><td>{9} ({10})</td><td>{11}</td><td>{13} ({14}) {15}</td><td>{12}</td></tr>".format(
					escape_html(cstr(h.hose_tag)),
					escape_html(" ".join(x for x in (cstr(h.spec_basis), cstr(h.spec_reference)) if x)),
					cstr(h.crimp_a or ""),
					cstr(h.crimp_b or ""),
					cstr(h.crimp_min or ""),
					cstr(h.crimp_max or ""),
					escape_html(_(h.crimp_status) if h.crimp_status else ""),
					cstr(h.pressure_reached or ""),
					cstr(h.test_pressure_spec or ""),
					cstr(h.hold_actual_min or ""),
					cstr(h.hold_spec_min or ""),
					escape_html(cstr(h.leak_check)),
					escape_html(cstr(h.finding)),
					escape_html(cstr(h.cleanliness_actual)),
					escape_html(cstr(h.cleanliness_spec)),
					escape_html(_(h.cleanliness_status) if h.cleanliness_status else ""),
				)
				for h in failed_hoses
			)
			details += (
				f"<p><b>{_('Failed hoses')}</b></p><table class='table table-bordered'><thead><tr>"
				f"<th>{_('Hose Tag')}</th><th>{_('Spec')}</th><th>{_('Crimp A / B (limits)')}</th>"
				f"<th>{_('Pressure psi (required)')}</th><th>{_('Hold min (required)')}</th>"
				f"<th>{_('Leak Check')}</th><th>{_('ISO Cleanliness (required)')}</th>"
				f"<th>{_('Finding')}</th></tr></thead><tbody>{hose_rows}</tbody></table>"
			)
		if failed_pmgs:
			pmg_rows = "".join(
				"<tr><td>{0}</td><td>{1} / {2}</td><td>{3} / {4}</td><td>{5}</td><td>{6}</td><td>{7}</td></tr>".format(
					escape_html(cstr(g.pmg_tag)),
					cstr(g.relief_as_set or ""),
					cstr(g.relief_spec or ""),
					cstr(g.compensator_as_set or ""),
					cstr(g.compensator_spec or ""),
					escape_html(cstr(g.nameplate_verified)),
					escape_html(cstr(g.rotation_verified)),
					escape_html(cstr(g.finding)),
				)
				for g in failed_pmgs
			)
			details += (
				f"<p><b>{_('Failed pump / motor groups')}</b></p><table class='table table-bordered'><thead><tr>"
				f"<th>{_('PMG')}</th><th>{_('Relief as-set / design')}</th><th>{_('Compensator as-set / design')}</th>"
				f"<th>{_('Nameplates')}</th><th>{_('Rotation')}</th><th>{_('Finding')}</th></tr></thead>"
				f"<tbody>{pmg_rows}</tbody></table>"
			)
		if failed_other:
			other_rows = "".join(
				"<tr>"
				+ "".join(f"<td>{escape_html(cstr(v if v is not None else ''))}</td>" for v in row)
				+ "</tr>"
				for row in failed_other
			)
			details += (
				f"<p><b>{_('Failed devices, accumulators and proof tests')}</b></p>"
				f"<table class='table table-bordered'><thead><tr><th>{_('Type')}</th><th>{_('Description')}</th>"
				f"<th>{_('As found / as-set')}</th><th>{_('Design')}</th><th>{_('Finding')}</th></tr></thead>"
				f"<tbody>{other_rows}</tbody></table>"
			)
		if self.remarks:
			details += f"<p>{_('Remarks')}: {escape_html(self.remarks)}</p>"

		# QM-104 Rev. 3: every failure starts as a Rework. The NCR criteria are answered on the
		# Rework as it is evaluated; any Yes forces Escalate to NCR.
		from hse.quality_metrics.rework import REWORK

		nc = frappe.get_doc(
			{
				"doctype": "Nonconformance Report",
				"record_type": REWORK,
				"subject": f"{self.shop or 'QC'} QC rework - {self.qc_unit} {self.stage} ({self.name})",
				"procedure": self.quality_procedure,
				"status": "Open",
				"details": details,
				"rw_requirement": details,
				"qc_unit": self.qc_unit,
				"qc_inspection": self.name,
				"severity": "Critical" if critical else "Medium",
				"interim_control": (
					_(
						"Unit on QC Hold; do not pressurize, install or ship until resolved, except for a controlled re-test directed by the Quality Manager."
					)
					if critical
					else _("Unit on QC Hold pending corrective action.")
				)
				+ " "
				+ _("Yellow QC Rework Tag detailing the quality requirement."),
			}
		)
		nc.flags.ignore_permissions = True
		nc.insert()
		self.db_set("non_conformance", nc.name)
		for h in failed_hoses:
			h.db_set("non_conformance", nc.name)
		frappe.msgprint(
			_(
				"Rework {0} created and {1} placed on QC Hold. Complete its NCR Criteria Evaluation: any Yes needs an NCR."
			).format(frappe.get_desk_link("Nonconformance Report", nc.name), self.qc_unit),
			indicator="red",
			alert=True,
		)

	def link_reinspection_to_original_nc(self):
		if not (self.is_reinspection and self.reinspection_of):
			return
		orig_nc = frappe.db.get_value("QC Inspection", self.reinspection_of, "non_conformance")
		if orig_nc:
			frappe.db.set_value("Nonconformance Report", orig_nc, "qc_reinspection", self.name)
			frappe.msgprint(
				_(
					"Re-inspection linked to {0}. Complete verification and resolve it to clear the QC Hold."
				).format(frappe.get_desk_link("Nonconformance Report", orig_nc)),
				indicator="green",
				alert=True,
			)


def failed_row_label(row) -> str:
	return " ".join(
		cstr(v)
		for v in (row.get("pmg_tag"), row.get("hose_tag"), row.get("check_item"), row.get("description"))
		if v
	)


def failed_row_key(row) -> tuple:
	"""The same test line on the original inspection and its re-inspection."""
	return (row.doctype, failed_row_label(row).strip().lower())


def can_cancel_rejected(user: str | None = None) -> bool:
	return bool(set(frappe.get_roles(user)) & set(CANCEL_REJECTED_ROLES))


def check_cancel_rejected(doc) -> None:
	"""QM-165 4.5.3: cancelling a Rejected inspection also cancels its Rework or NCR, so only the
	Quality Manager or Production Manager may do it, and only with a reason."""
	if doc.get("status") != "Rejected" or frappe.flags.in_install or frappe.flags.in_migrate:
		return
	if not can_cancel_rejected():
		frappe.throw(
			_(
				"Only the Quality Manager or Production Manager can cancel a Rejected inspection (QM-165 4.5.3)."
			),
			frappe.PermissionError,
			title=_("Not Permitted"),
		)
	if not cstr(doc.get("cancel_reason")).strip():
		frappe.throw(
			_("Enter a Cancel Reason before cancelling a Rejected inspection (QM-165 4.5.3)."),
			title=_("Cancel Reason Required"),
		)


@frappe.whitelist(methods=["POST"])
def set_cancel_reason(name: str, reason: str) -> None:
	"""Record why a submitted, Rejected inspection is about to be cancelled (QM-165 4.5.3)."""
	doc = frappe.get_doc("QC Inspection", name)
	doc.check_permission("cancel")
	if doc.docstatus != 1 or doc.status != "Rejected":
		frappe.throw(_("A Cancel Reason is entered only on a submitted, Rejected inspection."))
	if not can_cancel_rejected():
		frappe.throw(
			_(
				"Only the Quality Manager or Production Manager can cancel a Rejected inspection (QM-165 4.5.3)."
			),
			frappe.PermissionError,
			title=_("Not Permitted"),
		)
	reason = cstr(reason).strip()
	if not reason:
		frappe.throw(_("Enter a Cancel Reason."))
	doc.db_set("cancel_reason", reason)


def active_authorization(employee: str | None, skill: str, on_date=None) -> str | None:
	"""The employee's submitted Skill Authorization for the skill that is valid on the date."""
	if not employee:
		return None
	on = getdate(on_date) if on_date else getdate()
	for row in frappe.get_all(
		"Skill Authorization",
		filters={"employee": employee, "skill": skill, "docstatus": 1, "authorization_date": ("<=", on)},
		fields=["name", "expires_on"],
		order_by="authorization_date desc",
	):
		if not row.expires_on or getdate(row.expires_on) >= on:
			return row.name
	return None


# ---------------------------------------------------------------------- API
def build_hose_tests(qc_unit: str, only_tags: set | None = None) -> list[dict]:
	"""One test row per tagged hose on the unit, with limits from the hose line."""
	unit = frappe.get_doc("QC Unit", qc_unit)
	rows = []
	for h in unit.hoses:
		if only_tags is not None and h.hose_tag not in only_tags:
			continue
		spec = hose_spec(h, unit.target_cleanliness)
		diameter, tol = spec.crimp_diameter, spec.crimp_tolerance
		rows.append(
			{
				"hose_tag": h.hose_tag,
				"part_number": h.part_number,
				"hose_type": h.hose_type,
				"die_size": h.die_size,
				"spec_basis": spec.basis,
				"spec_reference": spec.reference,
				"crimp_min": round(diameter - tol, 4) if diameter else None,
				"crimp_max": round(diameter + tol, 4) if diameter else None,
				"test_pressure_spec": spec.test_pressure,
				"hold_spec_min": spec.hold_min,
				"cleanliness_spec": spec.cleanliness,
			}
		)
	return rows


# QC PMG Test fields that come from the unit (build_pmg_tests); everything else is a reading.
PMG_SPEC_FIELDS = (
	"service",
	"relief_spec",
	"relief_set_by",
	"compensator_spec",
	"tolerance_psi",
	"compensator_tolerance_psi",
	"motor_fla",
	"amps_max",
	"phases",
	"theoretical_flow_gpm",
	"flow_min_gpm",
	"flow_max_gpm",
	"temp_rise_max_f",
	"sound_limit_db",
	"case_flow_max_gpm",
)


def tester_skills(stage, shop_requires: bool) -> list[str]:
	"""Skills any one of which qualifies the tester: the stage's Tester Skill Required and its
	Inspector Skill Required. With no tester skill, testers are only checked when the shop
	requires inspector skills, against the inspector skill."""
	tester, inspector = stage.get("tester_skill"), stage.get("required_skill")
	if tester:
		return [s for s in (tester, inspector) if s]
	return [inspector] if inspector and shop_requires else []


def test_procedure_errors(qc_unit: str, unit, tested_by, tested_on) -> list[str]:
	"""Why a test cannot be completed against the unit's Test Procedure."""
	errors = []
	if not unit or not unit.get("test_procedure_generated_on"):
		errors.append(
			_(
				"QC Unit {0} has no Test Procedure. Generate it in the unit's Test Procedure section "
				"and test to it."
			).format(qc_unit)
		)
	elif unit.get("test_procedure_outdated"):
		errors.append(
			_(
				"The Test Procedure on QC Unit {0} is out of date: a setting it uses or its template "
				"changed. Generate it again and test to the new version."
			).format(qc_unit)
		)
	if not tested_by:
		errors.append(_("Enter Tested By: who performed the test to the Test Procedure."))
	if tested_on and getdate(tested_on) > getdate():
		errors.append(_("Test Date cannot be in the future."))
	return errors


def build_pmg_tests(qc_unit, only_tags: set | None = None) -> list[dict]:
	"""One test row per pump/motor group on the unit, with its design settings and the limits that
	come from the unit's design data (QM-165 A.4): amps (FLA x service factor), case flow, and a
	default tolerance on the relief and compensator settings when the unit has no Setting
	Tolerance. A new build also gets the test-run limits (flow, temperature rise, sound).
	qc_unit is the unit's name or the unit itself (the Test Procedure builds from the form)."""
	unit = frappe.get_doc("QC Unit", qc_unit) if isinstance(qc_unit, str) else qc_unit
	if unit.product_type != "Power Unit":
		return []
	new_build = unit.job_type != "Repair"
	single = len(unit.pump_motor_groups) == 1
	sound_limit = parse_number(unit.env_noise_level) or PMG_SOUND_LIMIT_DB
	rows = []
	for g in unit.pump_motor_groups:
		if only_tags is not None and g.pmg_tag not in only_tags:
			continue
		row = {
			"pmg_tag": g.pmg_tag,
			"phases": 1 if cstr(unit.get("phase")).strip() == "1" else 3,
			"service": g.service,
			"relief_spec": g.relief_setting_psi,
			"relief_set_by": g.get("relief_set_by") or "Pressure",
			"compensator_spec": g.compensator_setting_psi,
			"tolerance_psi": unit.setting_tolerance_psi,
			"motor_fla": g.motor_fla,
			"theoretical_flow_gpm": g.design_flow_gpm,
		}
		# QM-165 A.4: every unit, new build or repair, is judged against its own design data.
		if flt(g.motor_fla):
			row["amps_max"] = round(flt(g.motor_fla) * (flt(g.get("service_factor")) or 1), 1)
		if flt(g.get("case_flow_max_gpm")):
			row["case_flow_max_gpm"] = g.case_flow_max_gpm
		if not flt(row["tolerance_psi"]) and flt(g.relief_setting_psi):
			row["tolerance_psi"] = round(flt(g.relief_setting_psi) * PMG_SETTING_TOLERANCE_PCT / 100)
			# 3% of the compensator's own setting, not of the relief setting.
			if flt(g.compensator_setting_psi):
				row["compensator_tolerance_psi"] = round(
					flt(g.compensator_setting_psi) * PMG_SETTING_TOLERANCE_PCT / 100
				)
		if new_build:
			# A max volume stop sets the group's flow; otherwise its own design flow, and a
			# single-group unit falls back to the unit's design flow. A stop set by motor current
			# alone leaves the flow wherever that current puts it: recorded, not judged.
			if flt(g.get("max_volume_stop_amps")) and not flt(g.get("max_volume_stop_gpm")):
				flow = 0
			else:
				flow = (
					flt(g.get("max_volume_stop_gpm"))
					or flt(g.design_flow_gpm)
					or (flt(unit.flow_gpm) if single else 0)
				)
			if flow:
				row["flow_min_gpm"] = round(flow * (1 - PMG_FLOW_MINUS_PCT / 100), 2)
				row["flow_max_gpm"] = round(flow * (1 + PMG_FLOW_PLUS_PCT / 100), 2)
			row["temp_rise_max_f"] = PMG_TEMP_RISE_MAX_F
			row["sound_limit_db"] = sound_limit
		rows.append(row)
	return rows


def parse_number(value) -> float:
	"""The first number in a free-text value such as "85 dBA"; 0 when there is none."""
	match = re.search(r"\d+(?:\.\d+)?", cstr(value))
	return flt(match.group()) if match else 0


def unit_text_value(unit, field: str) -> str:
	"""A unit value as checklist text; the pmg_* keys summarise the Pump / Motor Groups."""
	if field == "welding_standard":
		if unit.get("welding_standard") in ("Required by Design", "Required by Customer"):
			code = cstr(unit.get("weld_performance_code")).strip()
			return f"{code} ({unit.welding_standard.lower()})" if code else ""
		if unit.get("welding_standard") == "No Welding":
			return _("No welding")
		return "PSIF Welding Workmanship Standard" if unit.get("welding_standard") else ""
	if field == "pmg_motor_nameplates":
		parts = [
			(
				g.pmg_tag,
				[
					" ".join(x for x in (g.motor_manufacturer, g.motor_model) if x),
					g.motor_serial and f"SN {g.motor_serial}",
					flt(g.motor_hp) and f"{flt(g.motor_hp):g} HP",
					g.motor_voltage and f"{g.motor_voltage} V",
					g.motor_frame,
					g.motor_enclosure,
				],
			)
			for g in unit.pump_motor_groups
		]
	elif field == "pmg_pump_nameplates":
		parts = [
			(
				g.pmg_tag,
				[
					" ".join(x for x in (g.pump_manufacturer, g.pump_model) if x),
					g.pump_serial and f"SN {g.pump_serial}",
					g.pump_type,
					flt(g.displacement) and f"{flt(g.displacement):g} {g.displacement_uom or ''}".strip(),
				],
			)
			for g in unit.pump_motor_groups
		]
	else:
		value = unit.get(field)
		if isinstance(value, float | int):
			return f"{flt(value):g}" if flt(value) else ""
		return cstr(value).strip()
	lines = []
	for tag, bits in parts:
		text = ", ".join(cstr(b) for b in bits if b)
		if text:
			lines.append(f"{tag}: {text}")
	return "; ".join(lines)


def build_items(template: str, qc_unit: str | None = None) -> list[dict]:
	"""Template rows with spec-linked limits and unit values resolved from the QC Unit."""
	doc = frappe.get_cached_doc("QC Inspection Template", template)
	unit = frappe.db.get_value("QC Unit", qc_unit, list(SPEC_LABELS), as_dict=True) if qc_unit else None
	unit_doc = None
	if qc_unit and any(t.unit_text_field for t in doc.items):
		unit_doc = frappe.get_doc("QC Unit", qc_unit)
	rows = []
	for t in doc.items:
		row = {f: t.get(f) for f in TEMPLATE_ROW_FIELDS}
		if t.unit_text_field and not t.numeric:
			label = UNIT_TEXT_LABELS.get(t.unit_text_field, t.unit_text_field)
			value = unit_text_value(unit_doc, t.unit_text_field) if unit_doc else ""
			row["unit_text_value"] = value or None
			if value:
				row["criteria"] = f"{cstr(t.criteria)} [{label}: {value}]".strip()
			elif unit_doc:
				row["criteria"] = f"{cstr(t.criteria)} [{label} blank on the unit]".strip()
			if t.record_text and t.prefill_text_value and value:
				row["text_value"] = value
		elif t.unit_text_field:
			row["unit_text_field"] = None
		if t.numeric and t.unit_spec_field:
			nominal = flt((unit or {}).get(t.unit_spec_field))
			if nominal:
				row["min_value"] = round(nominal * (1 - flt(t.tolerance_minus_pct) / 100), 3)
				row["max_value"] = round(nominal * (1 + flt(t.tolerance_plus_pct) / 100), 3)
				row["criteria"] = f"{cstr(t.criteria)} [nominal {nominal:g}]".strip()
			else:
				row["min_value"] = row["max_value"] = None
				row["criteria"] = (
					f"{cstr(t.criteria)} [design value {SPEC_LABELS.get(t.unit_spec_field)} missing on the unit]".strip()
				)
		rows.append(row)
	return rows


HOSE_SPEC_FIELDS = (
	"part_number",
	"hose_type",
	"die_size",
	"spec_basis",
	"spec_reference",
	"crimp_min",
	"crimp_max",
	"test_pressure_spec",
	"hold_spec_min",
	"cleanliness_spec",
)
STAGE_TABLES = (
	"hose_tests",
	"pmg_tests",
	"device_tests",
	"accumulator_tests",
	"proof_tests",
	"coating_layers",
)


@frappe.whitelist()
def get_stage_test_rows(
	qc_unit: str, stage: str, is_reinspection: int = 0, reinspection_of: str | None = None
) -> dict:
	"""Test rows a new inspection of this stage starts with, so the form can show them before
	the first save. Uses the same loaders as validate()."""
	frappe.has_permission("QC Inspection", "create", throw=True)
	frappe.has_permission("QC Unit", "read", qc_unit, throw=True)
	doc = frappe.new_doc("QC Inspection")
	doc.update(
		{
			"qc_unit": qc_unit,
			"stage": stage,
			"is_reinspection": cint(is_reinspection),
			"reinspection_of": reinspection_of,
		}
	)
	doc.load_stage_tests()
	return {table: [row.as_dict(no_default_fields=True) for row in doc.get(table)] for table in STAGE_TABLES}


@frappe.whitelist()
def get_template_items(template: str, qc_unit: str | None = None) -> list:
	frappe.get_cached_doc("QC Inspection Template", template).check_permission("read")
	return build_items(template, qc_unit)


@frappe.whitelist()
def get_template_instructions(template: str) -> str:
	doc = frappe.get_cached_doc("QC Inspection Template", template)
	doc.check_permission("read")
	return doc.instructions or ""


@frappe.whitelist()
def whole_number_fields(doctype: str) -> list[str]:
	"""Float fields of a test table that are set to precision 0."""
	return [
		df.fieldname
		for df in frappe.get_meta(doctype).fields
		if df.fieldtype == "Float" and cstr(df.precision) == "0"
	]


def circuit_relief(unit, circuit: str | None) -> float:
	"""The relief setting that protects a circuit: its pump/motor group's relief, else the
	unit's system relief."""
	group = next((g for g in unit.get("pump_motor_groups") or [] if g.pmg_tag == circuit), None)
	return flt(group.relief_setting_psi if group else 0) or flt(unit.get("relief_setting_psi"))


ACCUMULATOR_SPEC_FIELDS = ("precharge_spec", "tolerance_psi", "rated_psi", "relief_psi", "has_dump_valve")


def accumulator_key(row) -> tuple:
	return tuple(cstr(row.get(f)).strip() for f in ("pmg_tag", "bom_item", "description", "serial_no"))


def build_circuit_tests(qc_unit: str) -> tuple[list[dict], list[dict]]:
	"""Device and accumulator test rows from the unit's circuit lists."""
	unit = frappe.get_doc("QC Unit", qc_unit)
	if unit.product_type != "Power Unit":
		return [], []
	devices = [
		{
			"pmg_tag": d.pmg_tag,
			"bom_item": d.bom_item,
			"description": d.description,
			"design_setting": d.design_setting,
		}
		for d in unit.circuit_devices
	]
	accumulators = [
		{
			"pmg_tag": a.pmg_tag,
			"bom_item": a.bom_item,
			"description": a.description,
			"serial_no": a.serial_no,
			"volume_gal": a.volume_gal,
			"precharge_spec": a.precharge_psi,
			# QM-165 A.4: judged against design; 3% of the pre-charge when the unit has no tolerance.
			"tolerance_psi": flt(unit.setting_tolerance_psi)
			or round(flt(a.precharge_psi) * PMG_SETTING_TOLERANCE_PCT / 100),
			"rated_psi": a.get("rated_psi"),
			"relief_psi": circuit_relief(unit, a.pmg_tag),
			"has_dump_valve": a.get("has_dump_valve") or 0,
		}
		for a in unit.accumulators
	]
	return devices, accumulators


def build_proof_tests(qc_unit: str) -> list[dict]:
	unit = frappe.get_doc("QC Unit", qc_unit)
	return [
		{
			"bom_item": p.bom_item,
			"description": p.description or p.bom_item,
			"serial_no": p.serial_no,
			"p1_spec": p.p1_psi,
			"p2_spec": p.p2_psi,
		}
		for p in unit.proof_test_items
	]


def make_reinspection(source_name: str, target_doc: str | dict | None = None):
	def postprocess(source, target):
		target.is_reinspection = 1
		target.reinspection_of = source.name
		target.status = "Pending"
		target.set("items", [])
		for row in build_items(target.template, target.qc_unit):
			target.append("items", row)
		target.set("hose_tests", [])
		if target.is_hose_test_stage():
			target.set_hose_tests()
		target.set("pmg_tests", [])
		if target.is_pmg_test_stage():
			target.set_pmg_tests()
		for table in ("device_tests", "accumulator_tests", "proof_tests", "coating_layers"):
			target.set(table, [])
		if target.is_pmg_test_stage():
			target.set_circuit_tests()
		if target.is_flag_stage("proof_test"):
			target.set_proof_tests()
		target.inspected_by = frappe.db.get_value("Employee", {"user_id": frappe.session.user}, "name")

	return get_mapped_doc(
		"QC Inspection",
		source_name,
		{
			"QC Inspection": {
				"doctype": "QC Inspection",
				"validation": {"docstatus": ["=", 1], "status": ["=", "Rejected"]},
				"field_no_map": [
					"status",
					"non_conformance",
					"entered_for_reason",
					"submitted_by",
					"remarks",
					"inspection_date",
					"inspected_by",
					"inspector_name",
					"is_reinspection",
					"reinspection_of",
					"amended_from",
					"test_report",
					"items",
					"hose_tests",
					"pmg_tests",
					"device_tests",
					"accumulator_tests",
					"proof_tests",
					"coating_layers",
					"naming_series",
				],
			}
		},
		target_doc,
		postprocess,
	)


@frappe.whitelist()
def make_reinspection_from_nc(non_conformance: str):
	source = frappe.db.get_value("Nonconformance Report", non_conformance, "qc_inspection")
	if not source:
		frappe.throw(_("This Nonconformance Report is not linked to a QC Inspection."))
	return make_reinspection(source)


def clear_unit_stage_links(inspections: list[str]) -> None:
	"""Empty the Draft Inspection link on QC Unit Required QC rows pointing at these inspections."""
	if not inspections:
		return
	for row in frappe.get_all("QC Unit Stage", filters={"inspection": ("in", inspections)}, pluck="name"):
		frappe.db.set_value("QC Unit Stage", row, "inspection", None, update_modified=False)
