# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""QM-145 Approved Supplier List (QM-007).

One entry per supplier, as on the QM-145 Smartsheet: tier, approval status and basis, the Key
supplier criteria, the evaluation scores, the QM-155 survey, insurance and on-site records.
The SCAR / SPAR tab of a Nonconformance Report links here (hse.quality_metrics.supplier_links),
and the open NCR, SCAR and SPAR counts are kept from those links.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_years, cint, cstr, flt, nowdate

from hse.quality_metrics.ncr import has_quality_role, system_save
from hse.quality_metrics.supplier_links import action_counts

KEY, MISCELLANEOUS = "Key", "Miscellaneous"
APPROVED, PENDING_SETUP, RESTRICTED, REMOVED = "Approved", "Pending Setup", "Restricted", "Removed"
QUALITY_DECISIONS = (RESTRICTED, REMOVED)
KEY_ONLY_FIELDS = (
	"crit_oem",
	"crit_outsourced",
	"crit_spend",
	"crit_sole_source",
	"quality_mgr_approval_required",
)
SCORE_FIELDS = {"quality_score": "Quality (0-5)", "responsiveness_score": "Responsiveness & Support (0-5)"}
# Vendor OTD % above each mark -> On Time Delivery score; matches the QM-145 sheet.
OTD_BANDS = ((80, 5), (70, 4), (60, 3), (50, 2), (40, 1))
# Total score at or above each mark -> risk category; below the last is HIGH.
RISK_BANDS = ((10, "LOW"), (7, "MEDIUM"))
HIGH_RISK = "HIGH"


def otd_score(otd_pct) -> int:
	pct = flt(otd_pct)
	return next((score for mark, score in OTD_BANDS if pct > mark), 0)


def risk_category(total) -> str:
	return next((cat for mark, cat in RISK_BANDS if cint(total) >= mark), HIGH_RISK)


class ApprovedSupplier(Document):
	def validate(self):
		self.supplier_name = cstr(self.supplier_name).strip()
		self.validate_status()
		if self.tier != KEY:
			for field in KEY_ONLY_FIELDS:
				self.set(field, 0)
		if self.tier == KEY and self.approval_date and not self.next_review_date:
			self.next_review_date = add_years(self.approval_date, 1)
		self.set_scores()
		if not self.is_new():
			self.update(action_counts(self.name))

	def validate_status(self):
		"""Restricting, removing or reinstating a supplier is a Quality Manager decision."""
		before = None if self.is_new() else self.get_doc_before_save()
		old = before.status if before else None
		if (
			self.status != old
			and (self.status in QUALITY_DECISIONS or old in QUALITY_DECISIONS)
			and not (system_save() or has_quality_role())
		):
			frappe.throw(
				_("Only a Quality Manager can restrict or remove a supplier, or reinstate one."),
				title=_("Quality Manager Decision"),
			)
		if self.status in QUALITY_DECISIONS and not cstr(self.status_reason).strip():
			frappe.throw(_("Enter the Reason Restricted / Removed."))
		if self.status == APPROVED and not self.approval_date and not system_save():
			self.approval_date = nowdate()  # not on import: the sheet's date is unknown

	def set_scores(self):
		for field, label in SCORE_FIELDS.items():
			if not 0 <= cint(self.get(field)) <= 5:
				frappe.throw(_("{0} must be from 0 to 5.").format(label))
		if not 0 <= flt(self.vendor_otd_pct) <= 100:
			frappe.throw(_("Vendor OTD % must be from 0 to 100."))
		self.otd_score = otd_score(self.vendor_otd_pct)
		self.total_score = cint(self.quality_score) + cint(self.responsiveness_score) + self.otd_score
		self.risk_category = risk_category(self.total_score)
