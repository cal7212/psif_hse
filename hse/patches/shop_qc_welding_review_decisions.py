# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Welding Workmanship Standard, decisions on the C. Vickers review (9 Dec 2026): PSIF does not build
reservoirs, so the HPU Frame & Weld leak test line becomes dye penetrant (PT) on fittings welded below
the oil line; lifting points get PT in-house instead of MT or PT; criteria cite the renumbered
standard. Updates the same sample templates as shop_qc_welding_standard_review, again only those no
inspection uses, and lists the in-use ones for the Quality Manager.
"""

from hse.patches.shop_qc_welding_standard_review import execute as update_sample_templates


def execute():
	update_sample_templates()
