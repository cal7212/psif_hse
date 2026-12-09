# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Welding Workmanship Standard, C. Vickers review: the sample Frame & Weld, Coating and Hydraulic
Plumbing checklists.

Frame & Weld: independent inspection before paint, dye penetrant on fittings welded below the oil
line and on lifting points, wetted welds clean (critical); the paint DFT check moves to Coating so the weld
inspection is completed before paint. Hydraulic Plumbing: pipe welds and weld-on fittings (Class A).

Only sample templates no inspection uses and only Administrator has touched are updated. Templates
in use are left for the Quality Manager to revise (QM-165 4.8.1); they are listed in the log.
"""

import frappe

from hse.shop_qc.install import create_sample_templates, sample_is_untouched

STAGES = ("Frame & Weld", "Coating", "Hydraulic Plumbing")


def execute():
	updated = create_sample_templates(update_unused=True, stages=STAGES)
	in_use = [
		name
		for name in frappe.get_all("QC Inspection Template", filters={"stage": ("in", STAGES)}, pluck="name")
		if name not in updated and not sample_is_untouched(name)
	]
	if in_use:
		print(
			"Welding Workmanship Standard review: revise these in-use templates by hand: "
			+ ", ".join(sorted(in_use))
		)
