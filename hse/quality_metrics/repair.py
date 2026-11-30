# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Repair records on the Quality and Repair Record (Nonconformance Report doctype).

A Repair is a Quality and Repair Record with Record Type = Repair. It is the intake for a
customer return: the RA Number, customer, unit and reported problem. It has its own name
series (QA-RP-#####) and its own Repair tab.

The repair work itself (evaluation, parts, labor, costing, QC stages and release) is done on a
QC Unit with Job Type = Repair. Open QC Unit Repair Form on the Repair tab creates that unit
from the intake the first time and opens it after that. The two are linked both ways:

- the record's repair_qc_unit points at the unit;
- the unit's repair_record points at the record.

When the repair finds a nonconformance, Raise NCR creates a formal NCR from the Repair. The NCR
links back through raised_from_repair, carries the repair QC Unit as its qc_unit (so the unit
is on QC Hold until the NCR is resolved), and the Repair keeps the latest one in repair_ncr.
The Repair stays open and the repair work carries on.

The record links to the unit through repair_qc_unit, not qc_unit, so a repair intake does not
count as an open NCR and does not put the unit on QC Hold. The NCR closure rules and the NCR
metrics do not apply to a Repair. It can be resolved once its QC Unit is released, shipped or
cancelled.
"""

import frappe
from frappe import _
from frappe.model.naming import make_autoname
from frappe.utils import cstr, escape_html, nowdate

REPAIR = "Repair"
REPAIR_SERIES = "QA-RP-.#####"
DOCTYPE = "Nonconformance Report"
# QC Unit statuses at which the repair work is finished and the record can be resolved.
UNIT_DONE = ("Released", "Shipped", "Cancelled")
DEFAULT_PRODUCT_TYPE = "Component"

# Repair tab field -> QC Unit field, copied when the QC Unit repair form is created.
TO_QC_UNIT = {
	"repair_customer": "customer",
	"repair_contact_name": "contact_name",
	"repair_customer_po": "customer_po",
	"repair_trulinx_work_order": "trulinx_work_order",
	"repair_model": "model",
	"repair_manufacturer": "manufacturer",
	"repair_customer_item_no": "customer_item_no",
	"repair_received_date": "received_date",
	"repair_reported_problem": "reported_problem",
	"repair_warranty_status": "warranty_status",
	"repair_as_received_photo": "as_received_photo",
}


def is_repair(doc_or_name) -> bool:
	if isinstance(doc_or_name, str):
		return frappe.db.get_value(DOCTYPE, doc_or_name, "record_type") == REPAIR
	return doc_or_name.get("record_type") == REPAIR


def normalise_ra(value) -> str | None:
	"""Matched as the QC Unit matches its RGA Number: trimmed, upper-case, no inner spaces."""
	from hse.shop_qc.doctype.qc_unit.qc_unit import normalise_wo

	return normalise_wo(value) or None


# ---------------------------------------------------------------- document events
def before_insert(doc, method=None):
	if is_repair(doc):
		doc.name = make_autoname(REPAIR_SERIES, doc=doc)
		doc.flags.name_set = True


def validate(doc, method=None):
	"""Runs from ncr.validate, before the NCR rules (which skip a Repair)."""
	doc.ra_number = normalise_ra(doc.get("ra_number"))
	if not is_repair(doc):
		return
	if not doc.ra_number:
		frappe.throw(_("Enter the RA Number for a repair."), title=_("RA Number Required"))
	other = frappe.db.get_value(
		DOCTYPE,
		{
			"record_type": REPAIR,
			"ra_number": doc.ra_number,
			"status": ("!=", "Cancelled"),
			"name": ("!=", doc.name or ""),
		},
		"name",
	)
	if other and doc.status != "Cancelled":
		frappe.throw(
			_("RA Number {0} is already on repair record {1}.").format(
				frappe.bold(doc.ra_number), frappe.bold(other)
			),
			title=_("Duplicate RA Number"),
		)
	if not doc.get("repair_received_date"):
		doc.repair_received_date = nowdate()
	if not doc.get("repair_product_type"):
		doc.repair_product_type = DEFAULT_PRODUCT_TYPE
	doc.repair_serial_no = cstr(doc.get("repair_serial_no")).strip() or None
	if doc.get("repair_customer") and not doc.get("repair_customer_name"):
		doc.repair_customer_name = frappe.db.get_value("Customer", doc.repair_customer, "customer_name")
	if doc.status == "Resolved" and (doc.is_new() or doc.has_value_changed("status")):
		validate_closure(doc)


def validate_closure(doc) -> None:
	"""A repair is resolved when its QC Unit repair form is finished."""
	if not doc.get("repair_qc_unit"):
		frappe.throw(
			_(
				"Cannot resolve this repair until it has a QC Unit repair form. Use Open QC Unit Repair Form on the Repair tab."
			),
			title=_("Resolution Blocked"),
		)
	status = frappe.db.get_value("QC Unit", doc.repair_qc_unit, "status")
	if status not in UNIT_DONE:
		frappe.throw(
			_(
				"Cannot resolve this repair while QC Unit {0} is {1}. Release, ship or cancel the unit first."
			).format(frappe.bold(doc.repair_qc_unit), _(status or "missing")),
			title=_("Resolution Blocked"),
		)


# ---------------------------------------------------------------- QC Unit repair form
@frappe.whitelist(methods=["POST"])
def make_qc_unit_repair(name: str) -> str:
	"""The QC Unit repair form for a repair record: the linked one, an existing repair unit
	with the same RA Number, or a new one created from the Repair tab. Returns its name."""
	rec = frappe.get_doc(DOCTYPE, name)
	rec.check_permission("write")
	if not is_repair(rec):
		frappe.throw(_("Only a Repair record has a QC Unit repair form."))
	if rec.repair_qc_unit and frappe.db.exists("QC Unit", rec.repair_qc_unit):
		return rec.repair_qc_unit
	if rec.status != "Open":
		frappe.throw(_("Reopen this repair record to start its QC Unit repair form."))

	existing = frappe.get_all(
		"QC Unit",
		filters={"job_type": REPAIR, "rga_number": rec.ra_number},
		fields=["name", "repair_record"],
		order_by="creation asc",
	)
	existing = [u for u in existing if not u.repair_record or u.repair_record == rec.name]
	if len(existing) > 1:
		frappe.throw(
			_(
				"RA Number {0} has several QC Units: {1}. Set the Quality and Repair Record on the one to use and it links back here."
			).format(rec.ra_number, ", ".join(u.name for u in existing)),
			title=_("Several QC Units"),
		)
	if existing:
		unit = frappe.get_doc("QC Unit", existing[0].name)
		unit.check_permission("write")
		unit.repair_record = rec.name
		unit.save()
	else:
		frappe.has_permission("QC Unit", "create", throw=True)
		unit = frappe.get_doc(qc_unit_values(rec))
		unit.insert()
		unit.add_comment("Info", _("Created from repair record {0}.").format(rec.name))

	rec.reload()
	rec.repair_qc_unit = unit.name
	rec.save()
	rec.add_comment("Info", _("QC Unit repair form {0}.").format(unit.name))
	return unit.name


def qc_unit_values(rec) -> dict:
	missing = []
	shop = rec.get("repair_shop") or default_repair_shop()
	company = default_company()
	if not shop:
		missing.append(_("Repair Shop"))
	if not cstr(rec.get("repair_model")).strip():
		missing.append(_("Model / Part No."))
	if not company:
		missing.append(_("a default Company (set it in Global Defaults)"))
	if missing:
		frappe.throw(
			_("Enter these on the Repair tab first: {0}").format(", ".join(missing)),
			title=_("Repair Intake Incomplete"),
		)
	values = {
		"doctype": "QC Unit",
		"shop": shop,
		"company": company,
		"job_type": REPAIR,
		"product_type": rec.get("repair_product_type") or DEFAULT_PRODUCT_TYPE,
		"rga_number": rec.ra_number,
		"repair_record": rec.name,
		"description": rec.subject,
	}
	for src, target in TO_QC_UNIT.items():
		if rec.get(src):
			values[target] = rec.get(src)
	if rec.get("repair_customer_name") and not rec.get("repair_customer"):
		values["customer_name"] = rec.repair_customer_name
	serial = rec.get("repair_serial_no")
	if serial:
		# Serial numbers are unique across QC Units: a unit PSIF built keeps its serial on
		# the original build, so the repair form carries it in the customer reference instead.
		if frappe.db.exists("QC Unit", {"serial_no": serial}):
			values["customer_reference"] = _("Serial No {0}").format(serial)
		else:
			values["serial_no"] = serial
	return values


def default_repair_shop() -> str | None:
	shops = frappe.get_all("Build Shop", filters={"is_repair_shop": 1, "disabled": 0}, pluck="name")
	return shops[0] if len(shops) == 1 else None


def default_company() -> str | None:
	return (
		frappe.defaults.get_user_default("Company")
		or frappe.db.get_single_value("Global Defaults", "default_company")
		or (frappe.get_all("Company", pluck="name", limit=2) or [None])[0]
	)


# ---------------------------------------------------------------- NCR from a repair
NCR_SOURCES = ("Customer", "In-Process Inspection", "Final Inspection", "Supplier", "Other")


@frappe.whitelist(methods=["POST"])
def raise_ncr(name: str, source: str = "Customer", description: str | None = None) -> str:
	"""Raise a formal NCR from an open Repair record. The NCR links back to the Repair and to
	its QC Unit (which goes on QC Hold until the NCR is resolved). The Repair stays open."""
	rec = frappe.get_doc(DOCTYPE, name)
	rec.check_permission("write")
	frappe.has_permission(DOCTYPE, "create", throw=True)
	if not is_repair(rec) or rec.status != "Open":
		frappe.throw(_("An NCR can be raised only from an open Repair record."))
	if source not in NCR_SOURCES:
		source = "Customer"

	details = ""
	if cstr(rec.get("repair_reported_problem")).strip():
		details += "<p><b>{0}</b> {1}</p>".format(
			_("Customer reported problem:"), escape_html(rec.repair_reported_problem.strip())
		)
	if cstr(description).strip():
		details += "<p>{0}</p>".format(escape_html(description.strip()).replace("\n", "<br>"))
	details += "<p>{0}</p>".format(
		_("Raised from repair {0} (RA Number {1}).").format(rec.name, rec.ra_number)
	)
	values = {
		"doctype": DOCTYPE,
		"record_type": "NCR",
		"status": "Open",
		"raised_from_repair": rec.name,
		"subject": rec.subject,
		"ra_number": rec.ra_number,
		"source": source,
		"ncr_date": nowdate(),
		"initiator": frappe.session.user,
		"details": details,
		"contract": rec.get("repair_customer_po"),
	}
	unit = rec.get("repair_qc_unit")
	if unit and frappe.db.exists("QC Unit", unit):
		values["qc_unit"] = unit
	nc = frappe.get_doc({k: v for k, v in values.items() if v is not None})
	nc.insert()

	rec.reload()
	rec.repair_ncr = nc.name
	rec.save()
	rec.add_comment("Info", _("NCR {0} raised from this repair.").format(nc.name))
	nc.add_comment("Info", _("Raised from repair {0}.").format(rec.name))
	return nc.name


# ---------------------------------------------------------------- QC Unit side
def validate_qc_unit(unit) -> None:
	"""QC Unit validate: a repair unit links to its repair record, found by RA Number when it
	is not set by hand."""
	if unit.job_type != REPAIR:
		if unit.get("repair_record"):
			frappe.throw(_("Only a Repair QC Unit can link to a Quality and Repair Record."))
		return
	if not unit.get("repair_record") and unit.rga_number:
		found = frappe.get_all(
			DOCTYPE,
			filters={"record_type": REPAIR, "ra_number": unit.rga_number, "status": ("!=", "Cancelled")},
			pluck="name",
			limit=2,
		)
		if len(found) == 1:
			unit.repair_record = found[0]
	if not unit.get("repair_record"):
		return
	rec = frappe.db.get_value(DOCTYPE, unit.repair_record, ["record_type", "ra_number"], as_dict=True)
	if not rec or rec.record_type != REPAIR:
		frappe.throw(
			_("{0} is not a Repair record.").format(frappe.bold(unit.repair_record)),
			title=_("Not a Repair"),
		)
	if rec.ra_number and unit.rga_number and rec.ra_number != unit.rga_number:
		frappe.throw(
			_("Repair record {0} is for RA Number {1}, not {2}.").format(
				frappe.bold(unit.repair_record), rec.ra_number, unit.rga_number
			),
			title=_("RA Number Mismatch"),
		)


def on_update_qc_unit(unit) -> None:
	"""Link the repair record back to its unit when it has none yet (the first unit of a
	multi-unit RA keeps the link)."""
	if unit.job_type != REPAIR or not unit.get("repair_record"):
		return
	current = frappe.db.get_value(DOCTYPE, unit.repair_record, "repair_qc_unit")
	if not current or not frappe.db.exists("QC Unit", current):
		frappe.db.set_value(DOCTYPE, unit.repair_record, "repair_qc_unit", unit.name, update_modified=False)


def on_trash_qc_unit(unit) -> None:
	"""Deleting a repair QC Unit made by mistake: its repair record can start a new one."""
	frappe.db.set_value(DOCTYPE, {"repair_qc_unit": unit.name}, "repair_qc_unit", None, update_modified=False)
