# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

"""Change Order: internal and customer changes to an order.

Internal   An engineering / design or production change (QM-165 4.13): change review, approval by the Quality or Production Manager (three sign-offs for a
           design change that affects pressure rating or safety), actions and re-inspection.
Customer   MAN-103: the same change review, plus pricing, schedule, commercial approval by order
           value, the customer's written acceptance, and closeout.

   Internal  Pending > Approved
   Customer  Pending > Awaiting Customer > Approved > Closed   (or Declined)

Change orders are kept apart from the QC Unit. The units listed here show a read-only line for the
change order (hse.change_orders.qc_unit_link). A customer change counts as Approved on the unit only when
the customer has accepted it.
"""

import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, cstr, flt, getdate, now_datetime, today

from hse.change_orders import qc_unit_link, review
from hse.shop_qc.roles import SENIOR_MANAGEMENT

INTERNAL, CUSTOMER = "Internal", "Customer"
PENDING, AWAITING, APPROVED = "Pending", "Awaiting Customer", "Approved"
REJECTED, DECLINED, CANCELLED, CLOSED = "Rejected", "Declined", "Cancelled", "Closed"
INTERNAL_STATUSES = (PENDING, APPROVED, REJECTED, CANCELLED)

# MAN-103 positions as module roles. A higher authority can approve what a lower one can.
PROJECT_MANAGER, TERRITORY_MANAGER = "Project Manager", "Territory Manager"
SENIOR = "Senior Management"
APPROVAL_ROLES = {
	PROJECT_MANAGER: ("Projects Manager", "Sales Manager", SENIOR_MANAGEMENT, "System Manager"),
	TERRITORY_MANAGER: ("Sales Manager", SENIOR_MANAGEMENT, "System Manager"),
	SENIOR: (SENIOR_MANAGEMENT, "System Manager"),
}
SALES_ROLES = ("Sales User", "Sales Manager", "System Manager")
FINANCE_ROLES = ("Accounts Manager", "Accounts User", "System Manager")

COST_CATEGORIES = (
	"Design",
	"Engineering",
	"Fabrication",
	"Materials",
	"Equipment",
	"Subcontractor Labor",
	"Field Labor",
	"Supplier Cancellation / Restocking",
	"Rework",
)
CLOSEOUT_STEPS = (
	(
		"Sales order updated in TrulinX, with the change order number in the header comments",
		"Inside Salesperson",
	),
	("Drawings, BOM and work order updated (QM-021)", "Project Manager"),
	("Supplier purchase orders updated or cancelled (WH-100)", "Technical Procurement Specialist"),
	("Invoicing, progress billing and payment schedule updated", "Finance"),
	("Change notice emailed to the departments", "Inside Salesperson"),
	("Hold released", "Project Manager"),
	("Customer acceptance and change order form filed (SAL-206)", "Inside Salesperson"),
)
# Written only by the actions below, never by editing the form.
SYSTEM_FIELDS = (
	"finance_reviewed_by",
	"finance_reviewed_on",
	"commercial_approved_by",
	"commercial_approved_on",
	"technical_approved_by",
	"technical_approved_on",
	"approved_by",
	"approved_on",
	"customer_response",
	"acceptance_method",
	"customer_response_by",
	"customer_response_date",
	"original_co_no",
	"raised_from",
	"closed_by",
	"closed_on",
)
FINANCE_FIELDS = ("finance_reviewed_by", "finance_reviewed_on")
APPROVAL_FIELDS = tuple(
	f
	for f in SYSTEM_FIELDS
	if f not in (*FINANCE_FIELDS, "original_co_no", "raised_from", "closed_by", "closed_on")
)
# What was reviewed, priced and approved. Changing it clears approvals; locked once approved.
CUSTOMER_LOCKED_FIELDS = (
	*review.REVIEW_LOCKED_FIELDS,
	"administrative",
	"customer_name",
	"customer_po",
	"from_rev",
	"to_rev",
	"current_ship_date",
	"revised_ship_date",
	"schedule_effect",
	"project_effect",
	"payment_effect",
	"customer_conditions",
	"risk_rating",
)
DEVIATION, MISSING_PART = "Deviation (QM-144)", "Missing Part"
NUMBER = re.compile(r"^CO-\d{4}-\d{3,}$")


class ChangeOrder(Document):
	@property
	def co_no(self) -> str:
		"""The RFD or BOM number for one raised from a unit, otherwise the record's own number."""
		return self.original_co_no or self.name

	def autoname(self):
		wanted = cstr(self.flags.wanted_number)
		if NUMBER.match(wanted) and not frappe.db.exists("Change Order", wanted):
			self.name = wanted
		else:
			self.name = next_change_order_number(self.co_date)

	# ------------------------------------------------------------ validate
	def validate(self):
		before = self.get_doc_before_save()
		self.co_date = self.co_date or today()
		self.guard_system_fields(before)
		self.set_units()
		if self.order_type == CUSTOMER:
			self.validate_customer(before)
		else:
			self.validate_internal(before)

	def guard_system_fields(self, before):
		if self.flags.system_action:
			return
		for f in SYSTEM_FIELDS:
			self.set(f, before.get(f) if before else None)
		if not before and self.status != PENDING:
			self.status = PENDING

	def set_units(self):
		seen = set()
		for row in self.units:
			if row.qc_unit in seen:
				frappe.throw(_("QC Unit {0} is listed twice.").format(frappe.bold(row.qc_unit)))
			seen.add(row.qc_unit)
			row.affected_stages = qc_unit_link.clean_stages(row.affected_stages)
		if self.units and self.order_type == CUSTOMER:
			self.fill_from_unit(self.units[0].qc_unit)

	def fill_from_unit(self, qc_unit: str):
		"""Blank order details come from the first unit."""
		unit = frappe.db.get_value(
			"QC Unit",
			qc_unit,
			(
				"customer_name",
				"customer",
				"customer_po",
				"trulinx_sales_order",
				"trulinx_work_order",
				"project_name",
				"company",
				"promised_date",
			),
			as_dict=True,
		)
		if not unit:
			return
		for f in (
			"customer_name",
			"customer",
			"customer_po",
			"trulinx_sales_order",
			"project_name",
			"company",
		):
			if not self.get(f):
				self.set(f, unit.get(f))
		self.trulinx_work_orders = self.trulinx_work_orders or unit.trulinx_work_order
		if self.is_new():
			self.current_ship_date = self.current_ship_date or unit.promised_date

	def validate_locked(self, before, fields):
		for f in fields:
			if cstr(self.get(f)).strip() != cstr(before.get(f)).strip():
				self.throw_locked(_(self.meta.get_label(f)))

	def throw_locked(self, what: str):
		frappe.throw(
			_("Change order {0} is {1}: set it back to Pending before changing {2}.").format(
				frappe.bold(self.co_no), _(self.get_doc_before_save().status), what
			),
			title=_("Change Order Locked"),
		)

	# ------------------------------------------------------------ internal (QM-165 4.13)
	def validate_internal(self, before):
		if self.flags.migrating:
			return
		if self.source == CUSTOMER and self.raised_from != DEVIATION:
			frappe.throw(_("A change requested by the customer is a Customer change order (MAN-103)."))
		if not self.source:
			frappe.throw(_("Enter the {0}.").format(_(self.meta.get_label("source"))))
		if self.status not in INTERNAL_STATUSES:
			frappe.throw(_("An Internal change order cannot be {0}.").format(_(self.status)))
		self.administrative = 0
		was_approved = bool(before and before.status == APPROVED)
		if was_approved:
			self.validate_locked(before, review.REVIEW_LOCKED_FIELDS)
			self.validate_units_locked(before)
		roles = review.approver_roles(self)
		if (self.status == APPROVED) != was_approved and not set(frappe.get_roles()) & set(roles):
			frappe.throw(
				_("Only a {0} can approve change order {1} or withdraw its approval.").format(
					" / ".join(_(r) for r in roles), frappe.bold(self.co_no)
				)
			)
		approving = self.status == APPROVED and not was_approved
		review.carry_signoffs(self, before)
		if approving and review.needs_design_signoff(self):
			review.check_ready_to_approve(self)
			if self.record_design_signoff():
				self.status = PENDING
				approving = False
		review.validate_row(self, before, approving=approving)
		if self.status != APPROVED:
			self.approved_by = self.approved_on = None
		elif approving:
			self.approved_by = frappe.session.user
			self.approved_on = now_datetime()
		elif before:
			self.approved_by, self.approved_on = before.approved_by, before.approved_on

	def record_design_signoff(self) -> list[str]:
		missing = review.record_signoff(self)
		if missing:
			frappe.msgprint(
				_("Change order {0}: sign-off recorded. Still needed: {1}.").format(
					frappe.bold(self.co_no), ", ".join(missing)
				),
				indicator="orange",
				alert=True,
			)
		return missing

	def validate_units_locked(self, before):
		"""Units and stages are fixed once approved, except that an approver can add a unit."""
		old = {r.qc_unit: cstr(r.affected_stages) for r in before.units}
		new = {r.qc_unit: cstr(r.affected_stages) for r in self.units}
		added = new.keys() - old.keys()
		if any(new.get(unit) != stages for unit, stages in old.items()):
			self.throw_locked(_(self.meta.get_label("units")))
		if not added or self.flags.system_add:
			return
		reviewed = self.order_type == INTERNAL or self.administrative or self.technical_approved_by
		if self.status != APPROVED or not reviewed:
			# Also a customer change approved with no unit on it: it has no Quality / Production approval.
			self.throw_locked(_(self.meta.get_label("units")))
		if not review.is_approver():
			frappe.throw(
				_("Change order {0} is approved. Only a {1} can add a unit to it.").format(
					frappe.bold(self.co_no), " / ".join(_(r) for r in review.APPROVER_ROLES)
				),
				frappe.PermissionError,
			)

	# ------------------------------------------------------------ customer (MAN-103)
	def validate_customer(self, before):
		self.source = CUSTOMER
		self.change_type = self.change_type or review.default_change_type(CUSTOMER)
		self.customer_name = cstr(self.customer_name).strip() or None
		self.customer_po = cstr(self.customer_po).strip().upper() or None
		self.customer_id = cstr(self.customer_id).strip().upper() or None
		for f in ("customer_name", "customer_po"):
			if not self.get(f) and not self.flags.migrating:
				frappe.throw(_("Enter the {0}.").format(_(self.meta.get_label(f))))
		self.set_customer_number(before)
		self.set_costs(before)
		self.set_approval_level()
		self.set_file_names()
		if self.flags.migrating:
			return
		if (before.status if before else PENDING) != self.status and not self.flags.system_action:
			frappe.throw(_("Use the buttons on the change order to change its status."))
		if before and before.status != PENDING and self.status != PENDING:
			self.validate_locked(before, CUSTOMER_LOCKED_FIELDS)
			self.validate_units_locked(before)
			if cost_key(self) != cost_key(before):
				self.throw_locked(_(self.meta.get_label("cost_lines")))
		elif before and not self.flags.system_action:
			if self.changed_since(before):
				self.clear_approvals(notify=True)
			if cost_key(self) != cost_key(before) or cstr(self.payment_effect) != cstr(before.payment_effect):
				self.finance_reviewed_by = self.finance_reviewed_on = None
		self.review_results = cstr(self.review_results).strip() or None
		self.actions_required = cstr(self.actions_required).strip() or None
		review.set_review_stamp(self, before)
		self.carry_customer_signoffs(before)
		if self.status == CLOSED:
			if before and cint(self.actions_complete) != cint(before.actions_complete):
				self.throw_locked(_(self.meta.get_label("actions_complete")))
		else:
			review.set_action_verification(self, before)
		self.seed_closeout()
		self.stamp_closeout(before)

	def set_customer_number(self, before):
		"""MAN-103 3.3: C1, C2 ... on each customer PO."""
		if before and before.customer_po == self.customer_po and before.customer_name == self.customer_name:
			self.customer_co_no = before.customer_co_no
		else:
			self.customer_co_no = None
		if self.customer_co_no or not self.customer_po:
			return
		used = frappe.get_all(
			"Change Order",
			filters={
				"customer_po": self.customer_po,
				"customer_name": self.customer_name,
				"name": ("!=", self.name or ""),
			},
			pluck="customer_co_no",
		)
		last = max((cint(cstr(u)[1:]) for u in used if cstr(u)[1:].isdigit()), default=0)
		self.customer_co_no = f"C{last + 1}"

	def set_costs(self, before):
		if not before and not self.cost_lines and not self.administrative:
			for category in COST_CATEGORIES:
				self.append("cost_lines", {"description": category})
		total = 0
		for r in self.cost_lines:
			if flt(r.qty) and flt(r.unit_price):
				r.amount = flt(flt(r.qty) * flt(r.unit_price), r.precision("amount"))
			total += flt(r.amount)
		self.change_value = flt(total, self.precision("change_value"))
		self.finance_required = int(
			bool(self.change_value or any(flt(r.amount) for r in self.cost_lines))
			or bool(cstr(self.payment_effect).strip())
		)

	def set_approval_level(self):
		"""MAN-103 4.5. With no limit set, any change with a value goes to Senior Management."""
		limit = flt(frappe.db.get_single_value("Change Order Settings", "territory_manager_limit"))
		value = abs(flt(self.change_value))
		if self.risk_rating == "High" or value > limit:
			self.approval_level = SENIOR
		elif value:
			self.approval_level = TERRITORY_MANAGER
		else:
			self.approval_level = PROJECT_MANAGER

	def set_file_names(self):
		"""SAL-206 / MAN-103 4.8: CustomerID_PO#_Cx.pdf."""
		stem = "_".join(
			re.sub(r"[^A-Z0-9.-]+", "-", cstr(p)).strip("-")
			for p in (self.customer_id or "CUSTOMERID", self.customer_po, self.customer_co_no)
		)
		self.acceptance_file_name, self.form_file_name = f"{stem}.pdf", f"{stem}_CO.pdf"

	def needs_technical_approval(self) -> bool:
		"""QM-165 4.13.3 applies when the change reaches a QC Unit."""
		return bool(self.units) and not self.administrative

	def changed_since(self, before) -> bool:
		return (
			any(cstr(self.get(f)).strip() != cstr(before.get(f)).strip() for f in CUSTOMER_LOCKED_FIELDS)
			or cost_key(self) != cost_key(before)
			or units_key(self) != units_key(before)
		)

	def clear_approvals(self, notify=False):
		had = any(self.get(f) for f in (*APPROVAL_FIELDS, *review.SIGNOFF_FIELDS))
		for f in (*APPROVAL_FIELDS, *review.SIGNOFF_FIELDS):
			self.set(f, None)
		self.flags.approvals_cleared = True
		if had and notify:
			frappe.msgprint(
				_("The change order changed, so its approvals were cleared. Approve it again."),
				indicator="orange",
				alert=True,
			)

	def carry_customer_signoffs(self, before):
		if self.flags.system_action or self.flags.approvals_cleared:
			return
		for f in review.SIGNOFF_FIELDS:
			self.set(f, before.get(f) if before else None)

	def approval_gaps(self) -> list[str]:
		"""What MAN-103 4.1 to 4.4 and QM-165 4.13.2 need before internal approval."""

		def label(f):
			return _(self.meta.get_label(f))

		gaps = [label(f) for f in ("requested_by", "request_method") if not cstr(self.get(f)).strip()]
		if self.request_method == "Verbal" and not self.verbal_confirmed:
			gaps.append(label("verbal_confirmed"))
		if self.administrative:
			if not cstr(self.approval_reference).strip():
				gaps.append(label("approval_reference"))
			return gaps
		gaps += [
			label(f)
			for f in ("review_results", "risk_rating", "schedule_effect")
			if not cstr(self.get(f)).strip()
		]
		if review.has_impact(self) and not self.actions_required:
			gaps.append(label("actions_required"))
		if self.wip_affected and not self.hold_placed_on:
			gaps.append(label("hold_placed_on"))
		if self.finance_required and not self.finance_reviewed_by:
			gaps.append(_("Finance review"))
		return gaps

	def check_ready_for_approval(self):
		if self.administrative:
			effects = review.has_impact(self) or self.finance_required
			moved = self.revised_ship_date and getdate(self.revised_ship_date) != getdate(
				self.current_ship_date or self.revised_ship_date
			)
			if effects or moved or self.risk_rating == "High":
				frappe.throw(
					_(
						"This change affects price, scope or schedule, so it is not an Administrative Change (MAN-103 3.4). Untick it and complete the review."
					)
				)
		gaps = self.approval_gaps()
		if gaps:
			frappe.throw(
				_("Change order {0}: complete these before approving it: {1}").format(
					frappe.bold(self.co_no), ", ".join(gaps)
				),
				title=_("Change Review Incomplete"),
			)

	def seed_closeout(self):
		if self.status != APPROVED or self.closeout_steps:
			return
		for step, responsible in CLOSEOUT_STEPS:
			self.append(
				"closeout_steps",
				{
					"step": step,
					"responsible": responsible,
					"status": "N/A" if step == "Hold released" and not self.wip_affected else "Open",
				},
			)

	def stamp_closeout(self, before):
		old = {r.name: r for r in (before.closeout_steps if before else [])}
		if before and before.status == CLOSED and self.status == CLOSED:
			if [(r.step, r.status) for r in self.closeout_steps] != [
				(r.step, r.status) for r in before.closeout_steps
			]:
				self.throw_locked(_(self.meta.get_label("closeout_steps")))
		for r in self.closeout_steps:
			prev = old.get(r.name)
			if r.status == "Open":
				r.done_by = r.done_on = None
			elif not prev or prev.status != r.status:
				r.done_by = frappe.session.user if prev else None
				r.done_on = now_datetime() if prev else None
			else:
				r.done_by, r.done_on = prev.done_by, prev.done_on

	# ------------------------------------------------------------ after save
	def on_update(self):
		if self.flags.migrating:
			return
		qc_unit_link.sync_units(self)
		before = self.get_doc_before_save()
		if self.status == APPROVED and not (before and before.status == APPROVED):
			if self.impact_other_units and self.units:
				qc_unit_link.other_units_prompt(self)
			if self.impact_delivered:
				review.shipped_product_prompt(self.co_no)

	def on_trash(self):
		if self.status in qc_unit_link.DECIDED:
			frappe.throw(
				_("Change order {0} is {1} and is a retained record. It cannot be deleted.").format(
					frappe.bold(self.name), _(self.status)
				)
			)
		frappe.db.delete("QC Change Order", {"parenttype": "QC Unit", "change_order": self.name})


# ---------------------------------------------------------------- helpers
def cost_key(doc) -> list:
	return [
		(cstr(r.description).strip(), flt(r.amount, 2))
		for r in doc.cost_lines
		if flt(r.amount) or flt(r.qty) or flt(r.unit_price)
	]


def units_key(doc) -> set:
	return {(r.qc_unit, cstr(r.affected_stages)) for r in doc.units}


def next_change_order_number(on=None) -> str:
	"""Next CO-YYYY-NNN, after those on Change Orders and those typed on QC Units."""
	prefix = f"CO-{getdate(on or today()).year}-"
	like = ("like", prefix + "%")
	used = frappe.get_all("Change Order", filters={"name": like}, pluck="name")
	used += frappe.get_all("QC Change Order", filters={"co_no": like}, pluck="co_no")
	last = max((cint(u[len(prefix) :]) for u in used if u[len(prefix) :].isdigit()), default=0)
	return f"{prefix}{last + 1:03d}"


def load(name: str, *statuses) -> ChangeOrder:
	doc = frappe.get_doc("Change Order", name)
	doc.check_permission("read")
	if statuses and doc.status not in statuses:
		frappe.throw(_("Change order {0} is {1}.").format(frappe.bold(doc.co_no), _(doc.status)))
	return doc


def require(roles, message: str):
	if not set(frappe.get_roles()) & set(roles):
		frappe.throw(message, frappe.PermissionError)


def save_action(doc, comment: str | None = None) -> str:
	doc.flags.system_action = True
	doc.flags.ignore_permissions = True
	doc.save()
	if comment:
		doc.add_comment("Info", comment)
	return doc.status


def customer_only(doc):
	if doc.order_type != CUSTOMER:
		frappe.throw(_("This step is only for Customer change orders."))


# ---------------------------------------------------------------- actions
@frappe.whitelist(methods=["POST"])
def approve(name: str, approval: str = "Technical") -> str:
	"""Internal: the QM-165 approval or design sign-off. Customer: the Commercial approval
	(MAN-103 4.5) or, when QC Units are affected, the Technical approval (QM-165 4.13.3)."""
	doc = load(name, PENDING)
	if doc.order_type == INTERNAL:
		doc.status = APPROVED
		return save_action(doc)
	doc.set_costs(doc)
	doc.set_approval_level()
	if approval == "Commercial":
		require(
			APPROVAL_ROLES[doc.approval_level],
			_("This change order needs approval by {0} (MAN-103 4.5).").format(_(doc.approval_level)),
		)
		doc.check_ready_for_approval()
		doc.commercial_approved_by, doc.commercial_approved_on = frappe.session.user, now_datetime()
		if doc.administrative and not cstr(doc.review_results).strip():
			doc.review_results = _("Administrative change: no effect on price, scope or schedule.")
	elif approval == "Technical":
		if not doc.needs_technical_approval():
			frappe.throw(_("No QC Unit is affected, so no Quality / Production approval is needed."))
		roles = review.approver_roles(doc)
		require(roles, _("Only a {0} can give this approval.").format(" / ".join(_(r) for r in roles)))
		doc.check_ready_for_approval()
		if not (review.needs_design_signoff(doc) and doc.record_design_signoff()):
			doc.technical_approved_by, doc.technical_approved_on = frappe.session.user, now_datetime()
	else:
		frappe.throw(_("Unknown approval {0}.").format(approval))
	if doc.commercial_approved_by and (doc.technical_approved_by or not doc.needs_technical_approval()):
		doc.status = AWAITING
		if doc.administrative:
			set_approved(doc)
	return save_action(doc)


def set_approved(doc):
	doc.status = APPROVED
	doc.approved_by = doc.technical_approved_by or doc.commercial_approved_by
	doc.approved_on = now_datetime()


@frappe.whitelist(methods=["POST"])
def finance_review(name: str) -> str:
	"""MAN-103 4.4: Finance reviews any change to price, payment terms or progress billing."""
	doc = load(name, PENDING)
	customer_only(doc)
	require(FINANCE_ROLES, _("Only Finance can record this review."))
	doc.finance_reviewed_by, doc.finance_reviewed_on = frappe.session.user, now_datetime()
	return save_action(doc)


@frappe.whitelist(methods=["POST"])
def record_customer_response(
	name: str,
	response: str,
	contact: str,
	date: str,
	method: str | None = None,
	reference: str | None = None,
	attachment: str | None = None,
	notes: str | None = None,
) -> str:
	"""MAN-103 4.6: written acceptance, or the customer declines and the original order stands."""
	doc = load(name, AWAITING)
	require(SALES_ROLES, _("Only Sales can record the customer's response."))
	if response not in ("Accepted", "Declined"):
		frappe.throw(_("Unknown response {0}.").format(response))
	if not cstr(contact).strip() or not date:
		frappe.throw(_("Enter who at the customer responded, and when."))
	if getdate(date) > getdate(today()):
		frappe.throw(_("The response date cannot be in the future."))
	doc.customer_response = response
	doc.customer_response_by = cstr(contact).strip()
	doc.customer_response_date = getdate(date)
	if response == "Accepted":
		if method not in ("Revised PO", "Signed Change Order Form", "Confirming Email"):
			frappe.throw(_("Acceptance must be in writing: choose how the customer accepted."))
		if not cstr(reference).strip():
			frappe.throw(_("Enter the Approval Reference, e.g. the customer PO revision."))
		doc.acceptance_method = method
		doc.approval_reference = cstr(reference).strip()
		doc.acceptance_attachment = attachment or doc.acceptance_attachment
		set_approved(doc)
	else:
		doc.status = DECLINED
		if doc.wip_affected and not doc.hold_released_on:
			frappe.msgprint(
				_("The original order stands. Tell the Project Manager to release the hold (MAN-103 4.6)."),
				indicator="orange",
			)
	comment = _("Customer response: {0}").format(_(response))
	if cstr(notes).strip():
		comment += f". {frappe.utils.escape_html(cstr(notes).strip())}"
	return save_action(doc, comment)


@frappe.whitelist(methods=["POST"])
def set_back_to_pending(name: str, reason: str) -> str:
	doc = load(name, AWAITING, APPROVED, REJECTED, DECLINED, CANCELLED)
	if not cstr(reason).strip():
		frappe.throw(_("Give a reason."))
	if doc.order_type == INTERNAL:
		if doc.status != APPROVED:
			doc.check_permission("write")
	else:
		roles = {*review.APPROVER_ROLES, *APPROVAL_ROLES[PROJECT_MANAGER]}
		if doc.status == APPROVED and doc.units:
			roles = set(review.APPROVER_ROLES)
		require(roles, _("You cannot set change order {0} back to Pending.").format(doc.co_no))
		doc.clear_approvals()
		doc.approval_reference = None
		doc.closeout_steps = []
	doc.status = PENDING
	return save_action(
		doc, _("Set back to Pending: {0}").format(frappe.utils.escape_html(cstr(reason).strip()))
	)


@frappe.whitelist(methods=["POST"])
def stop(name: str, status: str, reason: str) -> str:
	"""Reject (an approver) or cancel (anyone who can edit it) an undecided change order."""
	doc = load(name, PENDING, AWAITING)
	if status not in (REJECTED, CANCELLED):
		frappe.throw(_("Unknown status {0}.").format(status))
	if not cstr(reason).strip():
		frappe.throw(_("Give a reason."))
	if status == REJECTED:
		roles = review.approver_roles(doc)
		if doc.order_type == CUSTOMER:
			roles = (*roles, *APPROVAL_ROLES[PROJECT_MANAGER])
		require(roles, _("You cannot reject change order {0}.").format(doc.co_no))
	else:
		doc.check_permission("write")
	doc.status = status
	return save_action(doc, _("{0}: {1}").format(_(status), frappe.utils.escape_html(cstr(reason).strip())))


@frappe.whitelist(methods=["POST"])
def close(name: str) -> str:
	"""MAN-103 4.9: closed once every record is updated and the files are saved."""
	doc = load(name, APPROVED)
	customer_only(doc)
	require(SALES_ROLES, _("Only Sales can close a change order."))
	gaps = [_(r.step) for r in doc.closeout_steps if r.status == "Open"]
	if cstr(doc.actions_required).strip() and not doc.actions_complete:
		gaps.append(_(doc.meta.get_label("actions_complete")))
	if doc.wip_affected and not doc.hold_released_on:
		gaps.append(_(doc.meta.get_label("hold_released_on")))
	if gaps:
		frappe.throw(
			_("Finish these before closing:") + "<br>" + "<br>".join(gaps), title=_("Closeout Incomplete")
		)
	doc.status = CLOSED
	doc.closed_by, doc.closed_on = frappe.session.user, now_datetime()
	return save_action(doc)
