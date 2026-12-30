# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_months, getdate, nowdate

from hse.asset_inspection.install import grant_calibration_log_access, make_custom_fields

ASSET = "_T-CAL-ASSET"
WRENCH = "_T-CAL-TW"
PASSED = {"calibration_as_found": "In Tolerance", "calibration_as_left": "In Tolerance"}


class IntegrationTestCalibrationLog(IntegrationTestCase):
	"""ERPNext's own part (task schedule, asset status) needs a full Asset with accounts, so the
	asset, plan and task are bare rows and the log's ERPNext submit steps are switched off."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_custom_fields()

	def setUp(self):
		frappe.db.savepoint("calibration_log")
		frappe.get_doc({"doctype": "Asset", "name": ASSET, "asset_name": ASSET, "docstatus": 1}).db_insert()
		frappe.get_doc({"doctype": "Asset Maintenance", "name": ASSET, "asset_name": ASSET}).db_insert()
		self.tasks = {}
		for kind in ("Calibration", "Preventive Maintenance"):
			task = frappe.get_doc(
				{
					"doctype": "Asset Maintenance Task",
					"name": f"_T-CAL {kind}",
					"parent": ASSET,
					"parenttype": "Asset Maintenance",
					"parentfield": "asset_maintenance_tasks",
					"maintenance_task": kind,
					"maintenance_type": kind,
					"periodicity": "Yearly",
					"next_due_date": nowdate(),
				}
			)
			task.db_insert()
			self.tasks[kind] = task.name
		self.instrument = self.make_instrument(WRENCH, last_calibrated=add_days(nowdate(), -400))

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="calibration_log")

	def make_instrument(self, name, **values):
		return frappe.get_doc(
			{
				"doctype": "Measuring Instrument",
				"instrument_id": name,
				"instrument_type": "Torque Wrench",
				"status": "Active",
				"asset": ASSET,
				"calibration_required": 1,
				"calibration_interval_months": 12,
				**values,
			}
		).insert()

	def make_log(self, kind="Calibration", **values):
		log = frappe.get_doc(
			{
				"doctype": "Asset Maintenance Log",
				"asset_maintenance": ASSET,
				"asset_name": ASSET,
				"task": self.tasks[kind],
				"maintenance_type": kind,
				"maintenance_status": "Completed",
				"completion_date": nowdate(),
				"due_date": nowdate(),
				**values,
			}
		)
		log.update_maintenance_task = log.update_asset_status = log.revert_maintenance_task = lambda: None
		return log.insert()

	def test_completed_log_updates_the_instrument(self):
		self.instrument.db_set("status", "Calibration Overdue")
		log = self.make_log(calibration_by="Cal Lab", certificate_attachement="/files/tw.pdf", **PASSED)
		self.assertEqual(log.measuring_instrument, WRENCH)
		log.submit()
		doc = self.instrument.reload()
		self.assertEqual(getdate(doc.last_calibrated), getdate())
		self.assertEqual(getdate(doc.calibration_due), getdate(add_months(nowdate(), 12)))
		self.assertEqual(doc.status, "Active")
		self.assertEqual(doc.calibrated_by, "Cal Lab")
		self.assertEqual(doc.calibration_certificate, "/files/tw.pdf")
		# the typed date is kept as the first row
		self.assertEqual([r.maintenance_log for r in doc.calibrations], [None, log.name])
		self.assertEqual(getdate(doc.calibrations[0].calibration_date), getdate(add_days(nowdate(), -400)))

	def test_results_are_required_to_submit(self):
		log = self.make_log(calibration_as_found="In Tolerance")
		self.assertRaisesRegex(frappe.ValidationError, "As Left", log.submit)

	def test_out_of_tolerance_opens_the_impact_ncr(self):
		self.make_log(
			calibration_as_found="Out of Tolerance", calibration_as_left="Failed - Removed from Service"
		).submit()
		doc = self.instrument.reload()
		ncr = doc.calibrations[-1].impact_ncr
		self.assertEqual(frappe.db.get_value("Nonconformance Report", ncr, "source"), "Calibration")
		self.assertEqual(doc.status, "Out for Calibration")

	def test_cancelling_the_log_takes_the_calibration_out(self):
		log = self.make_log(calibration_by="Cal Lab", certificate_attachement="/files/tw.pdf", **PASSED)
		log.submit()
		log.cancel()
		doc = self.instrument.reload()
		self.assertEqual(len(doc.calibrations), 1)
		self.assertEqual(getdate(doc.last_calibrated), getdate(add_days(nowdate(), -400)))
		self.assertLess(getdate(doc.calibration_due), getdate())
		self.assertFalse(doc.calibrated_by)
		self.assertFalse(doc.calibration_certificate)

	def test_cancelling_the_only_calibration_clears_the_dates(self):
		self.instrument.update({"last_calibrated": None, "calibration_due": None}).save()
		log = self.make_log(**PASSED)
		log.submit()
		log.cancel()
		doc = self.instrument.reload()
		self.assertFalse(doc.calibrations or doc.last_calibrated or doc.calibration_due)

	def test_calibration_already_typed_is_not_doubled(self):
		self.instrument.append(
			"calibrations",
			{"calibration_date": nowdate(), "as_found": "In Tolerance", "as_left": "In Tolerance"},
		)
		self.instrument.save()
		self.make_log(**PASSED).submit()
		self.assertEqual(len(self.instrument.reload().calibrations), 1)
		conflicting = self.make_log(**{**PASSED, "calibration_as_found": "Out of Tolerance"})
		self.assertRaisesRegex(frappe.ValidationError, "already has a calibration", conflicting.submit)

	def test_several_instruments_must_be_chosen(self):
		self.make_instrument("_T-CAL-TW2")
		log = self.make_log(**PASSED)
		self.assertFalse(log.measuring_instrument)
		self.assertRaisesRegex(frappe.ValidationError, "several Measuring Instruments", log.submit)
		log = self.make_log(measuring_instrument="_T-CAL-TW2", **PASSED)
		log.submit()
		self.assertEqual(
			getdate(frappe.db.get_value("Measuring Instrument", "_T-CAL-TW2", "last_calibrated")), getdate()
		)
		self.assertFalse(self.instrument.reload().calibrations)

	def test_other_logs_and_unlinked_assets_change_nothing(self):
		log = self.make_log("Preventive Maintenance")
		log.submit()
		self.assertFalse(log.measuring_instrument)
		self.instrument.db_set("asset", None)
		self.make_log(**PASSED).submit()  # warns, but the maintenance is still recorded
		self.assertFalse(self.instrument.reload().calibrations)

	def test_quality_manager_can_open_and_submit_logs(self):
		grant_calibration_log_access()
		grant_calibration_log_access()  # running it again changes nothing
		rules = frappe.get_all(
			"Custom DocPerm",
			filters={"parent": "Asset Maintenance Log"},
			fields=["role", "read", "write", "create", "submit", "cancel", "amend", "delete"],
		)
		rights = {r.pop("role"): tuple(r.values()) for r in rules}
		self.assertEqual(len(rules), 2)
		self.assertEqual(rights["Quality Manager"], (1, 1, 1, 1, 1, 1, 0))
		self.assertEqual(rights["Manufacturing User"], (1, 1, 1, 1, 1, 1, 1))  # kept
