# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, cint, cstr, flt, now_datetime, today

from hse.quality_metrics import repair
from hse.shop_qc import change_control, missing_parts, release, rfd, sub_assemblies, test_procedure
from hse.shop_qc.multi_unit import (
	hose_build_name,
	unit_base,
	unit_name,
	validate_hose_build,
	validate_unit_numbers,
)
from hse.shop_qc.repair_costing import SHOP_DEFAULTS, calc_repair_costing, load_shop_defaults
from hse.shop_qc.roles import QUALITY_ROLES
from hse.shop_qc.unit_stages import create_draft_inspections, note_stage_removals, set_qc_stages
from hse.shop_qc.utils import LOCKED_STATUSES, update_unit_status

REPAIR = "Repair"
CO_APPROVED = "Approved"
CO_APPROVER_ROLES = change_control.APPROVER_ROLES
CO_LOCKED_FIELDS = ("co_no", "affected_stages", *change_control.REVIEW_LOCKED_FIELDS)
PMG_TAG = re.compile(r"^PMG-?\d+$")
MAX_PMG = 10
PUMP_TYPES = ("Gear", "Vane", "Fixed Piston", "Variable Piston", "Screw", "Other")
SYSTEM_TYPES = ("Power Unit", "Manifold", "Valve Stand")
# PSIF System Construction Test Record: construction documentation and quality documents.
CONSTRUCTION_DOCUMENTS = (
	"Hydraulic Schematic",
	"Electrical Schematic",
	"Pneumatic Schematic",
	"Fabrication Drawing",
	"Mechanical Drawing",
	"Assembly Drawing",
	"General Arrangement",
	"Piping & Instrument Diagram",
	"Weld Specification",
	"Assembly Instructions",
	"Test Specification / F.A.T.",
	"Pipe Spool Drawing",
	"Bill of Materials",
	"Prior Project Photos",
	"Test Procedure",
	"Coating Specification",
	"Quality Specification",
	"Ship Loose Items List",
)
QUALITY_DOCUMENTS = (
	"Material Test Reports",
	"Safety Data Sheets",
	"Certificate of Conformance",
	"Calibration Certification",
	"Test Performance Records",
	"First Article Reports",
	"Dimensional Inspection",
	"Serial Number Records",
	"Test Procedure (F.A.T.)",
	"Standard Package - Data Sheets, Manual, Drawings",
)
REVIEW_AREAS = (
	"Design",
	"Documentation",
	"Layout",
	"Quality",
	"Logistics",
	"Scheduling",
	"Fabrication",
	"Plumbing",
	"Wiring",
	"Coatings",
	"Testing",
	"Non-Conformances",
	"Other",
)
# (table, template link, template category, built-in list used when no template exists)
DOCUMENT_TABLES = (
	("construction_documents", "construction_document_template", "Construction", CONSTRUCTION_DOCUMENTS),
	("quality_documents", "quality_document_template", "Quality", QUALITY_DOCUMENTS),
)
CC_PER_GAL = 3785.41
IN3_PER_GAL = 231.0


class QCUnit(Document):
	def autoname(self):
		# New builds are named by TrulinX work order; repairs by RGA number.
		self.normalise_ids()
		self.set_repair_shop_job_type()
		if self.job_type == REPAIR:
			if not self.rga_number:
				frappe.throw(_("Enter the RA Number for a repair."))
		elif not self.trulinx_work_order:
			frappe.throw(_("Enter the TrulinX Work Order for a new build."))
		if self.parent_qc_unit:
			# Hose build for another unit: <parent>-H, on the parent's work order.
			self.name = hose_build_name(self.parent_qc_unit)
			return
		# Orders of more than one unit: one QC Unit per unit, named <order>-<unit no>.
		validate_unit_numbers(self)
		self.name = unit_name(unit_base(self), self.unit_no, self.unit_qty)

	def validate(self):
		self.normalise_ids()
		self.serial_no = cstr(self.serial_no).strip() or None
		self.set_repair_shop_job_type()
		self.validate_job_type_change()
		self.validate_unique_serial()
		validate_unit_numbers(self)
		validate_hose_build(self)
		sub_assemblies.validate_installed_in(self)
		self.set_test_pressures()
		self.validate_hoses()
		self.set_customer_spec_review()
		self.validate_pump_motor_groups()
		self.validate_circuit_items()
		test_procedure.validate_unit(self)  # QM-165 4.1.4: flags a procedure the unit has outgrown
		self.set_order_documents()
		set_qc_stages(self)
		self.set_post_shipment_review()
		self.set_repair_costing()
		self.validate_status_change()
		self.validate_cancelled_disposition()
		missing_parts.validate_unit(self)
		rfd.validate_unit(self)  # QM-144: pre-fills its Change Orders row
		self.validate_change_orders()
		release.validate_unit(self)  # QM-400 8.5.1 build package, 8.6 release, 8.5.2 weld trace
		repair.validate_qc_unit(self)  # link to the Quality and Repair Record for its RA Number

	def on_update(self):
		note_stage_removals(self)  # QM-165 4.1.5
		missing_parts.on_update_unit(self)
		repair.on_update_qc_unit(self)
		if self.flags.change_orders_approved and not self.flags.in_insert:
			# Approved change orders sent stages back: give each one a new draft inspection.
			create_draft_inspections(self)
		if self.has_value_changed("installed_in") and not self.flags.in_insert:
			# Linked or unlinked: its test stages now follow (or no longer follow) the parent unit.
			status = update_unit_status(self.name, update_modified=False)
			if status:
				self.update({"status": status})
		# Ticking or unticking Required QC can change Ready for Release. The status is written
		# without touching modified, so the open form can be saved again straight away.
		if not self.get("qc_stages") or self.flags.in_insert or self.status in LOCKED_STATUSES:
			return
		status = update_unit_status(self.name, update_modified=False)
		if status:
			self.update({"status": status})  # what the form shows after this save

	def after_insert(self):
		if self.get("qc_stages"):
			create_draft_inspections(self)

	def on_trash(self):
		"""Deleting a unit created by mistake: its draft and cancelled inspections go with it.
		Submitted inspections are QC records and must be cancelled first."""
		submitted = frappe.get_all(
			"QC Inspection", filters={"qc_unit": self.name, "docstatus": 1}, pluck="name"
		)
		if submitted:
			frappe.throw(
				_("Cancel the submitted QC Inspections of {0} first: {1}").format(
					frappe.bold(self.name), ", ".join(submitted)
				),
				title=_("Submitted Inspections"),
			)
		inspections = frappe.get_all(
			"QC Inspection",
			filters={"qc_unit": self.name, "docstatus": ("in", (0, 2))},
			pluck="name",
			order_by="creation desc",  # amendments and re-inspections before their originals
		)
		for row in self.get("qc_stages"):
			row.inspection = None
		for name in inspections:
			frappe.delete_doc("QC Inspection", name)
		if inspections:
			frappe.msgprint(_("Deleted QC Inspections: {0}").format(", ".join(inspections)), alert=True)
		repair.on_trash_qc_unit(self)

	def is_repair_shop(self) -> bool:
		return bool(self.shop and cint(frappe.db.get_value("Build Shop", self.shop, "is_repair_shop")))

	def set_repair_shop_job_type(self):
		"""Everything received into the Repair shop is a repair, normally at component level."""
		if not self.is_repair_shop():
			return
		self.job_type = REPAIR

	def set_repair_costing(self):
		if self.job_type != REPAIR:
			return
		if not self.costing_defaults_loaded and self.shop:
			values = frappe.db.get_value("Build Shop", self.shop, list(SHOP_DEFAULTS), as_dict=True) or {}
			load_shop_defaults(self, values)
		for table in ("repair_parts", "accessory_items"):
			for r in self.get(table):
				if flt(r.qty) < 0 or flt(r.list_price) < 0 or flt(r.multiplier) < 0:
					frappe.throw(
						_("{0} row {1}: quantity, list price and multiplier cannot be negative.").format(
							_(self.meta.get_label(table)), r.idx
						)
					)
		for f in ("parts_margin_pct", "accessories_margin_pct"):
			if flt(self.get(f)) >= 100:
				frappe.throw(_("{0} must be less than 100%.").format(_(self.meta.get_label(f))))
		calc_repair_costing(self)

	def set_order_documents(self):
		"""Load each document list from its template (or the default template) when it is empty."""
		if self.product_type not in SYSTEM_TYPES:
			return
		for table, link, category, fallback in DOCUMENT_TABLES:
			if self.get(table):
				continue
			template = self.get(link) or default_document_template(category, self.product_type)
			if (
				self.get(link)
				and frappe.db.get_value("QC Document Template", template, "category") != category
			):
				frappe.throw(_("{0} must be a {1} document template.").format(template, _(category)))
			if template:
				self.set(link, template)
				rows = get_document_template_rows(template)
			else:
				rows = [{"document": name} for name in fallback]
			for row in rows:
				self.append(table, row)

	def set_post_shipment_review(self):
		# QM-165 4.10.1: PM / Sales calls the customer about 30 days after shipment.
		if (self.status == "Shipped" or cint(self.shipped_under_concession)) and not self.feedback_due:
			self.feedback_due = add_days(self.trulinx_ship_date or today(), 30)
		if self.status == "Shipped" and not self.post_shipment_reviews:
			for area in REVIEW_AREAS:
				self.append("post_shipment_reviews", {"area": area})

	def set_customer_spec_review(self):
		"""QM-165 4.1.4: the Quality Manager reviews customer crimp values against the hose and
		fitting manufacturers' limits. A change to the customer values clears the review."""
		before = self.get_doc_before_save()
		old = {r.name: r for r in (before.get("hoses") if before else [])}
		is_quality = bool(set(frappe.get_roles()) & set(QUALITY_ROLES))
		for h in self.hoses:
			prev = old.get(h.name)
			was = cint(prev.customer_spec_reviewed) if prev else 0
			if h.spec_basis != CUSTOMER_SPEC:
				h.customer_spec_reviewed = 0
			elif cint(h.customer_spec_reviewed) != was and not is_quality:
				frappe.throw(
					_("Hose {0}: only the Quality Manager can set Customer Spec Reviewed.").format(
						h.hose_tag
					),
					frappe.PermissionError,
				)
			elif was and prev and customer_spec_changed(h, prev):
				h.customer_spec_reviewed = 0
				frappe.msgprint(
					_(
						"Hose {0}: the customer spec changed, so it needs the Quality Manager's review again."
					).format(h.hose_tag),
					indicator="orange",
					alert=True,
				)
			if not cint(h.customer_spec_reviewed):
				h.customer_spec_reviewed_by = None
			elif not was or not h.customer_spec_reviewed_by:
				h.customer_spec_reviewed_by = frappe.session.user

	def validate_cancelled_disposition(self):
		"""QM-165 A.1: the Quality Manager records what happened to a cancelled unit's product."""
		before = self.get_doc_before_save()
		self.cancelled_disposition_notes = cstr(self.cancelled_disposition_notes).strip() or None
		now = (self.cancelled_disposition or None, self.cancelled_disposition_notes)
		was = (
			(before.cancelled_disposition or None, cstr(before.cancelled_disposition_notes).strip() or None)
			if before
			else (None, None)
		)
		if now == was:
			return
		if not set(frappe.get_roles()) & set(QUALITY_ROLES):
			frappe.throw(
				_("Only the Quality Manager can record the Cancelled Unit Disposition."),
				frappe.PermissionError,
			)
		if self.cancelled_disposition and self.status != "Cancelled":
			frappe.throw(_("Cancelled Unit Disposition is only recorded on a Cancelled unit."))
		if self.cancelled_disposition:
			self.cancelled_disposition_by = frappe.session.user
			self.cancelled_disposition_on = now_datetime()
		else:
			self.cancelled_disposition_by = self.cancelled_disposition_on = None

	def validate_circuit_items(self):
		# A circuit is a pump/motor group tag (PMG-1) or a circuit of its own, e.g. ACC on an
		# accumulator stand. Only PMG-n tags must match a group, to catch typos.
		tags = {r.pmg_tag for r in self.pump_motor_groups}
		for table in ("circuit_devices", "accumulators"):
			for r in self.get(table):
				r.pmg_tag = cstr(r.pmg_tag).strip().upper() or None
				if r.pmg_tag and PMG_TAG.match(r.pmg_tag) and r.pmg_tag not in tags:
					frappe.throw(
						_(
							"{0} row {1}: {2} is not one of this unit's pump / motor groups. Use a PMG tag from the list, or a circuit name such as ACC."
						).format(_(self.meta.get_label(table)), r.idx, r.pmg_tag)
					)
		reliefs = {g.pmg_tag: flt(g.relief_setting_psi) for g in self.pump_motor_groups}
		for r in self.accumulators:
			if flt(r.precharge_psi) < 0 or flt(r.volume_gal) < 0 or flt(r.rated_psi) < 0:
				frappe.throw(_("Accumulators row {0}: values cannot be negative.").format(r.idx))
			relief = reliefs.get(r.pmg_tag) or flt(self.relief_setting_psi)
			if flt(r.rated_psi) and relief > flt(r.rated_psi):
				frappe.msgprint(
					_(
						"Accumulators row {0}: rated pressure {1} psi is below the relief setting "
						"{2} psi that protects its circuit. Check the design."
					).format(r.idx, r.rated_psi, relief),
					indicator="orange",
					alert=True,
				)
		for r in self.proof_test_items:
			if flt(r.p1_psi) < 0 or flt(r.p2_psi) < 0:
				frappe.throw(_("Proof Test Items row {0}: pressures cannot be negative.").format(r.idx))

	def normalise_ids(self):
		self.trulinx_work_order = normalise_wo(self.trulinx_work_order) or None
		self.rga_number = normalise_wo(self.rga_number) or None

	def validate_job_type_change(self):
		if self.is_new() or not self.has_value_changed("job_type"):
			return
		if frappe.db.exists("QC Inspection", {"qc_unit": self.name, "docstatus": ["<", 2]}):
			frappe.throw(_("Job Type cannot change after inspections have been recorded."))

	def validate_unique_serial(self):
		if not self.serial_no:
			return
		other = frappe.db.get_value(
			"QC Unit", {"serial_no": self.serial_no, "name": ("!=", self.name)}, "name"
		)
		if other:
			frappe.throw(_("Serial No {0} is already used by QC Unit {1}").format(self.serial_no, other))

	def get_shop_defaults(self) -> frappe._dict:
		if not self.shop:
			return frappe._dict()
		return frappe._dict(
			frappe.db.get_value(
				"Build Shop", self.shop, ["test_pressure_multiplier", "default_hold_time_min"], as_dict=True
			)
			or {}
		)

	def set_test_pressures(self):
		shop = self.get_shop_defaults()
		mult = flt(shop.test_pressure_multiplier)
		if mult and not flt(self.proof_test_psi) and flt(self.max_operating_psi):
			if self.product_type in ("Power Unit", "Manifold", "Valve Stand"):
				self.proof_test_psi = round(flt(self.max_operating_psi) * mult, 0)
		for h in self.hoses:
			if mult and not flt(h.test_pressure_psi) and flt(h.working_pressure_psi):
				h.test_pressure_psi = round(flt(h.working_pressure_psi) * mult, 0)
			if not flt(h.hold_time_min) and flt(shop.default_hold_time_min):
				h.hold_time_min = flt(shop.default_hold_time_min)

	def validate_pump_motor_groups(self):
		# The TrulinX sync sends one motor HP / pump type per work order: keep it in PMG-1.
		if self.product_type == "Power Unit" and (flt(self.motor_hp) or self.pump_type):
			if not self.pump_motor_groups:
				self.append("pump_motor_groups", {})
			first = self.pump_motor_groups[0]
			first.motor_hp = first.motor_hp or self.motor_hp
			if self.pump_type and not first.pump_type:
				if self.pump_type in PUMP_TYPES:
					first.pump_type = self.pump_type
				elif self.pump_type not in cstr(first.notes):
					note = _("Pump type: {0}").format(self.pump_type)
					first.notes = f"{first.notes}\n{note}" if first.notes else note

		self.pmg_count = len(self.pump_motor_groups)
		if self.pump_motor_groups and self.product_type != "Power Unit":
			frappe.throw(_("Pump / motor groups are only used when Product Type is Power Unit."))
		if self.pmg_count > MAX_PMG:
			frappe.throw(_("A power unit can have at most {0} pump / motor groups.").format(MAX_PMG))

		used = {cstr(r.pmg_tag).strip().upper() for r in self.pump_motor_groups if cstr(r.pmg_tag).strip()}
		seen = set()
		for r in self.pump_motor_groups:
			tag = cstr(r.pmg_tag).strip().upper()
			if not tag:
				n = r.idx
				while f"PMG-{n}" in used:
					n += 1
				tag = f"PMG-{n}"
				used.add(tag)
			if tag in seen:
				frappe.throw(_("PMG tag {0} is used more than once.").format(tag))
			seen.add(tag)
			r.pmg_tag = tag
			r.motor_voltage = r.motor_voltage or self.voltage
			r.motor_phase = r.motor_phase or self.phase
			r.motor_hz = r.motor_hz or self.hz
			if not flt(r.design_flow_gpm):
				r.design_flow_gpm = theoretical_flow(r)
			for field in (
				"relief_setting_psi",
				"compensator_setting_psi",
				"max_volume_stop_gpm",
				"max_volume_stop_amps",
				"motor_hp",
				"motor_fla",
			):
				if flt(r.get(field)) < 0:
					frappe.throw(_("{0}: {1} cannot be negative.").format(tag, r.meta.get_label(field)))
			if r.pump_type != "Variable Piston":
				# The fields only show for variable piston pumps: drop values left from another type.
				r.max_volume_stop_gpm = r.max_volume_stop_amps = 0
			amps_limit = flt(r.motor_fla) * (flt(r.service_factor) or 1)
			if (r.relief_set_by == "Motor Current" or flt(r.max_volume_stop_amps)) and not amps_limit:
				frappe.msgprint(
					_(
						"{0}: a setting made by motor current needs the motor's Full Load Amps (and "
						"Service Factor) for the max motor amps."
					).format(tag),
					indicator="orange",
					alert=True,
				)
			if flt(r.max_volume_stop_amps) and amps_limit and flt(r.max_volume_stop_amps) > amps_limit:
				frappe.throw(
					_(
						"{0}: max volume stop current ({1} A) is over the motor's FLA x service factor ({2} A)."
					).format(tag, r.max_volume_stop_amps, round(amps_limit, 1))
				)
			if flt(r.max_volume_stop_gpm) > flt(r.design_flow_gpm) > 0:
				frappe.msgprint(
					_(
						"{0}: max volume stop ({1} GPM) is above the theoretical flow ({2} GPM). "
						"Check the design values."
					).format(tag, r.max_volume_stop_gpm, r.design_flow_gpm),
					indicator="orange",
					alert=True,
				)
			if flt(r.compensator_setting_psi) and flt(r.relief_setting_psi):
				if flt(r.compensator_setting_psi) >= flt(r.relief_setting_psi):
					frappe.msgprint(
						_(
							"{0}: compensator setting ({1} psi) is at or above the relief setting ({2} psi). "
							"Check the design values."
						).format(tag, r.compensator_setting_psi, r.relief_setting_psi),
						indicator="orange",
						alert=True,
					)

	def validate_hoses(self):
		self.hose_count = len(self.hoses)
		if self.hoses and self.product_type != "Hose Assembly":
			frappe.throw(_("Hose rows are only used when Product Type is Hose Assembly."))
		seen = set()
		for h in self.hoses:
			h.hose_tag = cstr(h.hose_tag).strip().upper()
			if h.hose_tag in seen:
				frappe.throw(_("Row {0}: Hose Tag {1} is listed twice.").format(h.idx, h.hose_tag))
			seen.add(h.hose_tag)
			if flt(h.crimp_tolerance) < 0:
				frappe.throw(_("Row {0}: Crimp tolerance must be positive.").format(h.idx))
			h.hose_size, h.nominal_id_in = normalise_dash(h.hose_size)
			if cstr(h.fitting_a).strip() and not cstr(h.fitting_b).strip():
				h.fitting_b = h.fitting_a
			apply_crimp_chart(h)
			for field in ("crimp_diameter_spec", "customer_crimp_diameter"):
				warning = crimp_diameter_warning(h, field)
				if warning:
					frappe.msgprint(warning, indicator="orange", alert=True)
			for field in ("cleanliness_spec", "customer_cleanliness"):
				h.set(field, format_iso_code(h.get(field)))
			if (
				h.customer_cleanliness
				and (h.cleanliness_spec or self.target_cleanliness)
				and not iso_within(h.customer_cleanliness, h.cleanliness_spec or self.target_cleanliness)
			):
				frappe.msgprint(
					_(
						"Hose {0}: the customer cleanliness {1} is less strict than the PSIF standard {2}. The customer value will be used."
					).format(
						h.hose_tag, h.customer_cleanliness, h.cleanliness_spec or self.target_cleanliness
					),
					indicator="orange",
					alert=True,
				)
			if not h.spec_basis:
				h.spec_basis = PSIF_SPEC
			if h.spec_basis == CUSTOMER_SPEC:
				if not cstr(h.spec_reference).strip():
					frappe.throw(
						_("Hose {0}: enter the customer spec reference and revision.").format(h.hose_tag)
					)
				for psif, cust, label in (
					("test_pressure_psi", "customer_test_pressure_psi", _("test pressure")),
					("hold_time_min", "customer_hold_time_min", _("hold time")),
				):
					if flt(h.get(cust)) and flt(h.get(psif)) and flt(h.get(cust)) < flt(h.get(psif)):
						frappe.msgprint(
							_(
								"Hose {0}: the customer {1} ({2}) is lower than the PSIF standard ({3}). The customer value will be used."
							).format(h.hose_tag, label, flt(h.get(cust)), flt(h.get(psif))),
							indicator="orange",
							alert=True,
						)
		if seen:
			other = frappe.get_all(
				"QC Hose Assembly",
				filters={
					"parenttype": "QC Unit",
					"hose_tag": ["in", list(seen)],
					"parent": ["!=", self.name],
				},
				fields=["hose_tag", "parent"],
				limit=1,
			)
			if other:
				frappe.throw(
					_("Hose Tag {0} is already used on {1}.").format(other[0].hose_tag, other[0].parent)
				)

	def validate_change_orders(self):
		"""Change orders from the customer, engineering / design or production. Each one is reviewed
		before approval (ISO 9001 8.3.6 / 8.5.6, see change_control). Approving one sets aside the
		accepted inspections of the stages it affects, so those stages must be inspected again."""
		before = self.get_doc_before_save()
		old = {r.name: r for r in (before.get("change_orders") if before else [])}
		unit_stages = {r.stage for r in self.get("qc_stages")}
		if not unit_stages and not self.is_new():
			from hse.shop_qc.utils import get_stages

			unit_stages = {s.name for s in get_stages(self.name)}
		seen = set()
		approvals = []
		for row in self.get("change_orders"):
			row.co_no = cstr(row.co_no).strip()
			if row.co_no.upper() in seen:
				frappe.throw(_("Change order {0} is listed twice.").format(frappe.bold(row.co_no)))
			seen.add(row.co_no.upper())
			stages = list(
				dict.fromkeys(s.strip() for s in cstr(row.affected_stages).splitlines() if s.strip())
			)
			unknown = [s for s in stages if s not in unit_stages]
			if unknown:
				frappe.throw(
					_("Change order {0}: {1} is not a QC stage of this unit.").format(
						frappe.bold(row.co_no), ", ".join(unknown)
					)
				)
			row.affected_stages = "\n".join(stages) or None
			prev = old.get(row.name)
			was_approved = bool(prev and prev.status == CO_APPROVED)
			if was_approved:
				for field in CO_LOCKED_FIELDS:
					if cstr(row.get(field)) != cstr(prev.get(field)):
						frappe.throw(
							_(
								"Change order {0} is approved: set it back to Pending before changing {1}."
							).format(frappe.bold(row.co_no), _(row.meta.get_label(field)))
						)
			roles = change_control.approver_roles(row)
			if (row.status == CO_APPROVED) != was_approved:
				if not set(frappe.get_roles()) & set(roles):
					frappe.throw(
						_("Only a {0} can approve change order {1} or withdraw its approval.").format(
							" / ".join(_(r) for r in roles), frappe.bold(row.co_no)
						)
					)
			change_control.carry_signoffs(row, prev)
			if row.status == CO_APPROVED and not was_approved and change_control.needs_design_signoff(row):
				missing = change_control.record_signoff(row)
				if missing:
					# QM-165 4.13.3: stays Pending until Quality, Production and Design Team sign off.
					row.status = "Pending"
					frappe.msgprint(
						_("Change order {0}: sign-off recorded. Still needed: {1}.").format(
							frappe.bold(row.co_no), ", ".join(missing)
						),
						indicator="orange",
						alert=True,
					)
			change_control.validate_row(row, prev, approving=row.status == CO_APPROVED and not was_approved)
			if row.status != CO_APPROVED:
				row.approved_by = row.approved_on = row.superseded_inspections = None
			elif not was_approved:
				approvals.append((row, stages))
		for row, stages in approvals:
			row.approved_by = frappe.session.user
			row.approved_on = now_datetime()
			done = (
				frappe.get_all(
					"QC Inspection",
					filters={
						"qc_unit": self.name,
						"stage": ("in", stages),
						"docstatus": 1,
						"status": "Accepted",
					},
					pluck="name",
				)
				if stages and not self.is_new()
				else []
			)
			row.superseded_inspections = "\n".join(done) or None
			change_control.after_approval(self, row)
			if done:
				self.flags.change_orders_approved = True
				frappe.msgprint(
					_("Change order {0}: {1} must be inspected again.").format(
						frappe.bold(row.co_no), ", ".join(stages)
					),
					indicator="orange",
					alert=True,
				)
		latest = next(
			(
				r
				for r in sorted(self.get("change_orders"), key=lambda r: cstr(r.approved_on), reverse=True)
				if r.status == CO_APPROVED and r.to_rev
			),
			None,
		)
		if (
			approvals
			and latest
			and self.drawing_rev
			and cstr(latest.to_rev).strip() not in cstr(self.drawing_rev)
		):
			frappe.msgprint(
				_(
					"Change order {0} moves the drawing to Rev {1}, but Drawing / Rev is still {2}. Update it in TrulinX."
				).format(frappe.bold(latest.co_no), latest.to_rev, self.drawing_rev),
				indicator="orange",
				alert=True,
			)

	def validate_status_change(self):
		if self.status in ("Released", "Shipped") and (self.open_non_conformances or 0) > 0:
			frappe.throw(_("Cannot release a unit with open Nonconformance Reports."))


PSIF_SPEC = "PSIF Standard"
CUSTOMER_SPEC = "Customer Spec"
CUSTOMER_SPEC_FIELDS = ("spec_reference", "customer_cleanliness")
CUSTOMER_SPEC_VALUES = (
	"customer_test_pressure_psi",
	"customer_hold_time_min",
	"customer_crimp_diameter",
	"customer_crimp_tolerance",
)


def customer_spec_changed(row, prev) -> bool:
	return any(cstr(row.get(f)).strip() != cstr(prev.get(f)).strip() for f in CUSTOMER_SPEC_FIELDS) or any(
		flt(row.get(f)) != flt(prev.get(f)) for f in CUSTOMER_SPEC_VALUES
	)


def apply_crimp_chart(h):
	"""Fill crimp diameter, tolerance and die size from the Hose Crimp Spec chart.

	The chart entry is looked up from Hose Type + Dash Size + End A fitting (exact part number,
	else its coupling series). Values are
	copied when the row first matches an entry (or its key changes to a different entry),
	so a later manual override on the row is kept until the key changes again."""
	from hse.shop_qc.doctype.hose_crimp_spec.hose_crimp_spec import find_crimp_spec, normalise_fitting

	spec = find_crimp_spec(h.hose_type, h.hose_size, h.fitting_a)
	if not spec:
		if h.crimp_spec:
			h.crimp_spec = h.crimp_spec_source = None
		if h.hose_type and h.hose_size and h.fitting_a:
			frappe.msgprint(
				_(
					"Hose {0}: no crimp chart entry for {1} {2} {3}. Enter the crimp diameter, tolerance and die size."
				).format(h.hose_tag, h.hose_type, h.hose_size, h.fitting_a),
				indicator="orange",
				alert=True,
			)
		return
	if h.crimp_spec != spec.name or not flt(h.crimp_diameter_spec):
		h.crimp_spec = spec.name
		h.crimp_diameter_spec = spec.crimp_diameter
		h.crimp_tolerance = spec.crimp_tolerance
		h.die_size = spec.die_size
	source = " / ".join(x for x in (cstr(spec.source), cstr(spec.revision)) if x)
	if spec.matched_series:
		source = " / ".join(x for x in (source, _("{0} series").format(spec.matched_series)) if x)
	h.crimp_spec_source = source or None
	if normalise_fitting(h.fitting_b) != normalise_fitting(h.fitting_a):
		other = find_crimp_spec(h.hose_type, h.hose_size, h.fitting_b)
		if other and (
			flt(other.crimp_diameter) != flt(spec.crimp_diameter)
			or flt(other.crimp_tolerance) != flt(spec.crimp_tolerance)
		):
			frappe.msgprint(
				_(
					"Hose {0}: End B fitting {1} has a different crimp spec ({2} +/- {3} in) from End A. Both ends are judged against the End A spec."
				).format(h.hose_tag, h.fitting_b, other.crimp_diameter, other.crimp_tolerance or 0),
				indicator="orange",
				alert=True,
			)


def normalise_dash(value) -> tuple[str, float]:
	"""'12', '-12' or '#12' -> ('-12', 0.75). Anything else is kept as entered, with no nominal ID."""
	text = cstr(value).strip()
	digits = text.lstrip("-#").strip()
	if digits.isdigit() and cint(digits):
		return f"-{cint(digits)}", round(cint(digits) / 16, 4)
	return text, 0.0


def crimp_diameter_warning(h, field: str) -> str | None:
	"""A crimp diameter is a measured ferrule OD: larger than the hose ID and not a dash number.
	Only warns; the limits come from the crimp chart."""
	diameter, nominal_id = flt(h.get(field)), flt(h.get("nominal_id_in"))
	if not (diameter and nominal_id):
		return None
	if diameter <= nominal_id or diameter > 3 * nominal_id + 1:
		return _(
			"Hose {0}: crimp diameter {1} in looks wrong for a {2} hose ({3} in ID). Enter the measured crimp diameter in inches from the crimp chart, not the dash size."
		).format(h.hose_tag, diameter, h.hose_size, nominal_id)
	return None


ISO_MAX_CODE = 30


def parse_iso_code(value) -> list | None:
	"""ISO 4406 code as a list of scale numbers ('-' = not specified), or None when blank.
	Accepts 18/16/13, 16/13 and -/16/13. Raises on anything else."""
	text = cstr(value).replace(" ", "")
	if not text:
		return None
	parts = text.split("/")
	codes = []
	for part in parts:
		if part in ("-", "*"):
			codes.append(None)
		elif part.isdigit() and int(part) <= ISO_MAX_CODE:
			codes.append(int(part))
		else:
			codes = []
			break
	if len(parts) not in (2, 3) or not codes or all(c is None for c in codes):
		frappe.throw(
			_("'{0}' is not an ISO 4406 code. Use the form 18/16/13 (or 16/13).").format(value),
			title=_("ISO Cleanliness"),
		)
	return codes


def format_iso_code(value) -> str:
	codes = parse_iso_code(value)
	return "/".join("-" if c is None else str(c) for c in codes) if codes else ""


def iso_within(actual, required) -> bool:
	"""True when every scale the requirement sets is at or below it in the actual code.
	Codes are compared from the right (14 um, 6 um, then 4 um)."""
	act, req = parse_iso_code(actual), parse_iso_code(required)
	if not req:
		return True
	if not act:
		return False
	act, req = list(reversed(act)), list(reversed(req))
	for i, limit in enumerate(req):
		if limit is None:
			continue
		if i >= len(act) or act[i] is None or act[i] > limit:
			return False
	return True


def hose_spec(h, unit_cleanliness: str | None = None) -> frappe._dict:
	"""Governing test limits for one hose: customer values replace PSIF values where entered.
	PSIF cleanliness falls back to the unit's Target Cleanliness."""
	customer = h.get("spec_basis") == CUSTOMER_SPEC

	def pick(cust, psif):
		return flt(h.get(cust)) if customer and flt(h.get(cust)) else flt(h.get(psif))

	psif_clean = cstr(h.get("cleanliness_spec")).strip() or cstr(unit_cleanliness).strip()
	cust_clean = cstr(h.get("customer_cleanliness")).strip()

	return frappe._dict(
		basis=h.get("spec_basis") or PSIF_SPEC,
		reference=h.get("spec_reference"),
		crimp_diameter=pick("customer_crimp_diameter", "crimp_diameter_spec"),
		crimp_tolerance=pick("customer_crimp_tolerance", "crimp_tolerance"),
		test_pressure=pick("customer_test_pressure_psi", "test_pressure_psi"),
		hold_min=pick("customer_hold_time_min", "hold_time_min"),
		cleanliness=cust_clean if customer and cust_clean else psif_clean,
	)


def default_document_template(category: str, product_type: str | None) -> str | None:
	"""Default template for this product type, else the default for all system types."""
	filters = {"category": category, "is_default": 1, "disabled": 0}
	if product_type:
		name = frappe.db.get_value("QC Document Template", {**filters, "product_type": product_type})
		if name:
			return name
	return frappe.db.get_value("QC Document Template", {**filters, "product_type": ("is", "not set")})


@frappe.whitelist()
def get_document_template_rows(template: str) -> list[dict]:
	"""Rows to copy from a QC Document Template into a unit's document table."""
	frappe.has_permission("QC Document Template", "read", template, throw=True)
	doc = frappe.get_cached_doc("QC Document Template", template)
	return [{"document": r.document, "required": r.required, "reference": r.reference} for r in doc.documents]


def theoretical_flow(r) -> float:
	"""Displacement x rated RPM, in GPM. 0 when either is missing."""
	per_gal = {"cc/rev": CC_PER_GAL, "in³/rev": IN3_PER_GAL}.get(r.displacement_uom)
	if not per_gal or not flt(r.displacement) or not flt(r.motor_rpm):
		return 0
	return flt(flt(r.displacement) * flt(r.motor_rpm) / per_gal, 2)


def normalise_wo(value) -> str:
	"""TrulinX WO and RGA numbers are matched as text: trim, upper-case, drop inner spaces.
	Adjust here if TrulinX pads with leading zeros (e.g. keep or strip them consistently)."""
	return cstr(value).strip().upper().replace(" ", "")


@frappe.whitelist(methods=["POST"])
def sign_off_change_order(qc_unit: str, co_no: str) -> str:
	"""QM-165 4.13.3: the Quality Manager, the Production Manager or the Design team signs off a
	design change that affects pressure rating or safety. Returns the change order's status."""
	frappe.has_permission("QC Unit", "read", qc_unit, throw=True)
	unit = frappe.get_doc("QC Unit", qc_unit)
	row = next((r for r in unit.get("change_orders") if r.co_no == co_no), None)
	if not row:
		frappe.throw(_("Change order {0} is not on {1}.").format(co_no, qc_unit))
	if not change_control.needs_design_signoff(row):
		frappe.throw(_("Change order {0} does not need a design sign-off.").format(co_no))
	if row.status != "Pending":
		frappe.throw(_("Change order {0} is {1}.").format(co_no, row.status))
	if not set(frappe.get_roles()) & set(change_control.approver_roles(row)):
		frappe.throw(_("You cannot sign off change order {0}.").format(co_no), frappe.PermissionError)
	row.status = CO_APPROVED
	unit.flags.ignore_permissions = True
	unit.save()
	return next(r.status for r in unit.get("change_orders") if r.co_no == co_no)
