# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Quality Manager: read, write, create, submit, cancel and amend Asset Maintenance Logs."""

from hse.asset_inspection.install import grant_calibration_log_access


def execute():
	grant_calibration_log_access()
