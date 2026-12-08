# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""QM-165 4.18: the Field build shop, its two stages and their sample checklists."""

from hse.shop_qc.install import (
	DEFAULT_STAGES,
	create_sample_templates,
	make_default_stages,
	make_shops,
)


def execute():
	make_shops()
	make_default_stages()
	field_stages = tuple(name for name, *_ in DEFAULT_STAGES[("Field", "New Build")])
	create_sample_templates(stages=field_stages)
