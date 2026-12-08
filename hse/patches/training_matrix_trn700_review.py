# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""TRN-700 Rev 1 Appendix A after the T. Smith review: the Outside Sales Training Role, and the
Manager codes from 4.9.6 (a Manager completes the training Required for the employees they supervise).

Runs only where Appendix A has been loaded. Outside Sales starts with no Designations or
Departments: the Training Coordinator maps it, then the matrices pick it up.
"""

import frappe

from hse.training_matrix.matrix import enqueue_resync
from hse.training_matrix.setup.appendix_a import apply_review_codes


def execute():
	if not frappe.db.exists("Training Role", "Manager"):
		return  # Appendix A not loaded on this site; Load TRN-700 Appendix A creates these codes directly
	if apply_review_codes():
		enqueue_resync()
