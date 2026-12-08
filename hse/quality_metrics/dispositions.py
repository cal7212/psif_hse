# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""QM-165 Appendix A.6 disposition table for product NCRs (QM-104 form, QM-403).

For each disposition: who authorizes it, when the customer must approve it, what else must be
recorded, and whether the NCR closes on an Accepted QC re-inspection.

| Disposition             | Authorized by                  | Customer approval              | Closes on                      |
|-------------------------|--------------------------------|--------------------------------|--------------------------------|
| Rework to Specification | QM + Production Manager        | No                             | Re-inspection Accepted         |
| Repair                  | QM + Production Manager        | Yes                            | Re-inspection Accepted         |
| Use As-Is               | QM + Production Manager + PM   | Yes                            | Re-inspection Accepted against |
|                         |                                |                                | the concession                 |
| Scrap and Remake        | QM + Production Manager        | If it affects the customer     | Scrap recorded; re-inspection, |
|                         |                                | (requirement, safety, ship     | or a replacement unit inspected|
|                         |                                | date)                          | from its first stage           |
| Return to Supplier      | QM + Purchasing                | No                             | Vendor RA; re-inspection of    |
|                         |                                |                                | the replacement part           |
| Other                   | QM                             | Yes, unless the QM records why | As defined on the record       |
|                         |                                | not                            |                                |

The Production Manager signs in the QM-104 Operations Manager box (the Operations Manager on an
NCR raised outside production, QM-165 2.2.3). Other NCRs (asset and housekeeping findings) keep
the QM-104 form's rule: Use As-Is and Repair need customer approval.
"""

import frappe
from frappe import _
from frappe.utils import cstr

QM, OPS, PM, PURCHASING = (
	"auth_quality_manager",
	"auth_operations_manager",
	"auth_project_manager",
	"auth_purchasing",
)
YES, NO, IF_CUSTOMER_AFFECTED, UNLESS_WAIVED = "yes", "no", "if_customer_affected", "unless_waived"
REINSPECT, NO_REINSPECTION, UNLESS_REPLACEMENT = "reinspect", "none", "unless_replacement"

TABLE = {
	"Rework to Specification": {"auth": (QM, OPS), "customer": NO, "closes": REINSPECT},
	"Repair": {"auth": (QM, OPS), "customer": YES, "closes": REINSPECT},
	"Use As-Is": {"auth": (QM, OPS, PM), "customer": YES, "closes": REINSPECT},
	"Scrap and Remake": {
		"auth": (QM, OPS),
		"customer": IF_CUSTOMER_AFFECTED,
		"closes": UNLESS_REPLACEMENT,
		"fields": ("scrap_reference",),
	},
	"Return to Supplier": {
		"auth": (QM, PURCHASING),
		"customer": NO,
		"closes": REINSPECT,
		"fields": ("vendor_ra_number",),
	},
	"Other": {"auth": (QM,), "customer": UNLESS_WAIVED, "closes": NO_REINSPECTION},
}
# The QM-104 form's own rule, for NCRs the table does not cover.
FORM_CUSTOMER_APPROVAL = ("Use As-Is", "Repair")


def is_product_ncr(doc) -> bool:
	from hse.quality_metrics.ncr import is_product_ncr as product

	return product(doc)


def rule(doc) -> dict | None:
	return TABLE.get(doc.get("disposition")) if is_product_ncr(doc) else None


def customer_approval_required(doc) -> bool:
	r = rule(doc)
	if not r:
		return doc.get("disposition") in FORM_CUSTOMER_APPROVAL
	if r["customer"] == YES:
		return True
	if r["customer"] == IF_CUSTOMER_AFFECTED:
		return bool(doc.get("crit_customer_safety"))
	if r["customer"] == UNLESS_WAIVED:
		return not cstr(doc.get("customer_approval_waived_reason")).strip()
	return False


def disposition_gaps(doc) -> list[str]:
	"""What the disposition table still needs before a product NCR can be resolved."""
	r = rule(doc)
	if not r:
		return []
	label = doc.meta.get_label
	missing = [
		_("{0} authorization of the disposition").format(_(label(f))) for f in r["auth"] if not doc.get(f)
	]
	missing += [_(label(f)) for f in r.get("fields", ()) if not cstr(doc.get(f)).strip()]
	return missing


def reinspection_required(doc) -> bool:
	"""Does this NCR close on an Accepted QC re-inspection? A Rework always does."""
	if doc.get("record_type") == "Rework":
		return True
	r = rule(doc)
	if not r:
		return True
	if r["closes"] == NO_REINSPECTION:
		return False
	if r["closes"] == UNLESS_REPLACEMENT:
		return not doc.get("replacement_qc_unit")
	return True


def concession_accepts(ncr: str | None) -> bool:
	"""QM-165 4.6.8: a Use As-Is NCR whose disposition is authorized and whose customer concession
	is attached lets its re-inspection accept the same failed lines against that concession."""
	if not ncr:
		return False
	nc = frappe.db.get_value(
		"Nonconformance Report",
		ncr,
		["record_type", "disposition", "auth_quality_manager", "customer_concession", "status"],
		as_dict=True,
	)
	return bool(
		nc
		and nc.record_type == "NCR"
		and nc.disposition == "Use As-Is"
		and nc.auth_quality_manager
		and nc.customer_concession
		and nc.status == "Open"
	)
