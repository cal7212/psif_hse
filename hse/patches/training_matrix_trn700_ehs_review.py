# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""TRN-700 Rev 1, T. Smith review: the EHS Manager's decisions on the Appendix A safety rows.

Safety Orientation and NFPA 70E get their SAF numbers (SAF-0001, SAF-0025); Forklift (Technician,
Logistics), Respirator, H2S and NFPA 70E become Conditional for Technician; Subcontractor Management
becomes Conditional for Manager; QMS-06 Internal Auditor is Conditional for every role; delivery and
verification are set for the courses that had none. Runs only where Appendix A has been loaded.
"""

import frappe

from hse.training_matrix.matrix import enqueue_resync
from hse.training_matrix.setup.appendix_a import apply_ehs_review


def execute():
	if not frappe.db.exists("Training Role", "Manager"):
		return  # Appendix A not loaded; Load TRN-700 Appendix A creates these values directly
	if apply_ehs_review():
		enqueue_resync()
