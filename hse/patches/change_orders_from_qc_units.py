# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Change orders used to be entered on the QC Unit. Make each one a Change Order record.

The number, status, review, approvals and actions are kept as they were. The review fields are no
longer on the QC Change Order table, but their columns stay in the database, so they are read from
there. Rows already linked are skipped, so the patch can run again."""

import frappe
from frappe import _
from frappe.utils import cstr

from hse.change_orders.doctype.change_order.change_order import (
	APPROVED,
	CLOSED,
	CUSTOMER,
	DEVIATION,
	INTERNAL,
	MISSING_PART,
)

SKIP = ("status", "affected_stages", "superseded_inspections", "change_order")


def execute():
	rows = frappe.db.sql(
		"""select * from `tabQC Change Order`
		where parenttype = 'QC Unit' and ifnull(change_order, '') = ''
		order by creation, parent, idx""",
		as_dict=True,
	)
	for row in rows:
		if frappe.db.exists("QC Unit", row.parent):
			convert(row)


def convert(row) -> str:
	number = cstr(row.co_no).strip()
	co = frappe.new_doc("Change Order")
	valid = {f.fieldname for f in co.meta.fields} - set(SKIP)
	co.update({k: v for k, v in row.items() if k in valid})
	rfd = cstr(frappe.db.get_value("QC Unit", row.parent, "rfd_change_order")).strip().upper()
	if rfd and rfd == number.upper():
		co.raised_from = DEVIATION
	elif number.upper().startswith("BOM-"):
		co.raised_from = MISSING_PART
	co.order_type = CUSTOMER if row.source == CUSTOMER and not co.raised_from else INTERNAL
	co.original_co_no = number
	co.status = row.status or "Pending"
	if (
		co.order_type == CUSTOMER
		and co.status == APPROVED
		and (row.actions_complete or not cstr(row.actions_required).strip())
	):
		co.status = CLOSED  # finished before there was a closeout checklist
	co.append(
		"units",
		{
			"qc_unit": row.parent,
			"affected_stages": row.affected_stages,
			"superseded_inspections": row.superseded_inspections,
		},
	)
	co.flags.wanted_number = number
	co.flags.migrating = co.flags.system_action = True
	co.flags.ignore_permissions = co.flags.ignore_mandatory = True
	co.insert()
	if co.name == number:
		co.db_set("original_co_no", None, update_modified=False)
	co.add_comment("Info", _("Moved from change order {0} on QC Unit {1}.").format(number, row.parent))
	frappe.db.set_value("QC Change Order", row.name, "change_order", co.name, update_modified=False)
	return co.name
