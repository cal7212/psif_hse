# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_to_date, now_datetime, nowdate

from hse.mobile import api
from hse.patches.controlled_tool_serial_from_instrument import execute as fill_serials
from hse.testing_fixtures import ensure_employee
from hse.tool_control import locker, pin
from hse.tool_control.install import KIOSK_ROLE, make_roles

KIOSK = "_tool_kiosk@example.com"
WORKER = "_tool_worker@example.com"
BADGE = "_TJones"
BADGE_2 = "_TSmith"
BOX = "_Test Locker"
WRENCH = "_T-TW-01"
METER = "_T-MM-01"
GAUGE = "_T-GAUGE-01"
PIN = "4826"


def make_user(email, *roles):
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": email, "send_welcome_email": 0}
		).insert(ignore_permissions=True)
	if roles:
		frappe.get_doc("User", email).add_roles(*roles)


class IntegrationTestToolControl(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_roles()
		make_user(KIOSK, KIOSK_ROLE)
		make_user(WORKER)
		# Once per class: making a Company and rolling it back leaves caches behind.
		cls.jones = ensure_employee("_Tool Jones")
		cls.smith = ensure_employee("_Tool Smith")

	def setUp(self):
		frappe.db.savepoint("tool_control")
		frappe.db.set_value("Employee", self.jones, {"attendance_device_id": BADGE, "user_id": WORKER})
		frappe.db.set_value("Employee", self.smith, "attendance_device_id", BADGE_2)
		frappe.get_doc({"doctype": "Tool Locker", "locker_name": BOX, "loan_hours": 10}).insert()
		self.gauge = frappe.get_doc(
			{
				"doctype": "Measuring Instrument",
				"instrument_id": GAUGE,
				"instrument_type": "Multimeter",
				"status": "Active",
				"calibration_required": 1,
				"calibration_due": add_days(nowdate(), 30),
			}
		).insert()
		self.wrench = self.make_tool(WRENCH, "Wrench")
		self.meter = self.make_tool(METER, "Meter", measuring_instrument=GAUGE)
		frappe.set_user(KIOSK)
		patcher = patch.object(locker, "REPEAT_SECONDS", 0)
		patcher.start()
		self.addCleanup(patcher.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="tool_control")

	def make_tool(self, tool_id, tool_name, **values):
		return frappe.get_doc(
			{
				"doctype": "Controlled Tool",
				"tool_id": tool_id,
				"tool_name": tool_name,
				"home_locker": BOX,
				**values,
			}
		).insert()

	def change(self, doctype, name, **values):
		frappe.db.set_value(doctype, name, values)

	def scan(self, code, badge=BADGE, **values):
		return locker.scan(code, BOX, badge=badge, **values)

	def last(self, tool):
		return frappe.get_last_doc("Tool Transaction", {"tool": tool}, order_by="name desc")

	def test_badge_in_any_letter_case(self):
		for code in (BADGE, BADGE.upper(), BADGE.lower(), f" {BADGE} "):
			r = locker.scan(code, BOX)
			self.assertEqual((r["ok"], r["kind"]), (True, "badge"), code)
		self.assertFalse(locker.scan("_TNobody", BOX)["ok"])
		self.assertFalse(locker.scan("%", BOX)["ok"])

	def test_badge_of_someone_who_left(self):
		self.change("Employee", self.jones, status="Left")
		self.assertFalse(locker.scan(BADGE, BOX)["ok"])
		self.assertFalse(self.scan(f"T:{WRENCH}")["ok"])

	def test_out_and_in(self):
		r = self.scan(f"T:{WRENCH}", entry_method="Scanner")
		self.assertEqual(r["action"], "Check Out")
		tool = frappe.get_doc("Controlled Tool", WRENCH)
		self.assertEqual((tool.status, tool.holder), ("Checked Out", self.jones))
		self.assertTrue(tool.due_back > add_to_date(now_datetime(), hours=9))
		self.assertEqual(len(locker.scan(BADGE, BOX)["out"]), 1)
		self.assertEqual(len(locker.get_board(BOX)["out"]), 1)
		entry = self.last(WRENCH)
		self.assertEqual(
			(entry.employee, entry.entry_method, entry.recorded_by), (self.jones, "Scanner", KIOSK)
		)

		self.assertEqual(self.scan(WRENCH.lower())["action"], "Check In")
		tool.reload()
		self.assertEqual((tool.status, tool.holder, tool.due_back), ("Available", None, None))

	def test_returned_by_someone_else(self):
		self.scan(WRENCH)
		r = self.scan(WRENCH, badge=BADGE_2)
		self.assertEqual((r["action"], bool(r["returned_for"])), ("Check In", True))
		entry = self.last(WRENCH)
		self.assertEqual((entry.employee, entry.returned_for), (self.smith, self.jones))

	def test_double_scan_is_ignored(self):
		with patch.object(locker, "REPEAT_SECONDS", 5):
			self.assertTrue(self.scan(WRENCH)["ok"])
			self.assertTrue(self.scan(WRENCH)["repeat"])
		self.assertEqual(frappe.db.get_value("Controlled Tool", WRENCH, "status"), "Checked Out")

	def test_tool_needs_a_badge(self):
		self.assertFalse(self.scan(WRENCH, badge=None)["ok"])
		self.assertFalse(self.scan(WRENCH, badge="_TNobody")["ok"])

	def test_calibration_blocks_checkout_but_not_return(self):
		self.assertTrue(self.scan(f"G:{GAUGE}")["ok"])  # the instrument's own label works
		self.change("Measuring Instrument", GAUGE, calibration_due=add_days(nowdate(), -1))
		self.assertEqual(self.scan(METER)["action"], "Check In")
		self.assertFalse(self.scan(METER)["ok"])
		self.change("Measuring Instrument", GAUGE, calibration_due=None)
		self.assertFalse(self.scan(METER)["ok"])
		self.change("Measuring Instrument", GAUGE, calibration_required=0)
		self.assertTrue(self.scan(METER)["ok"])
		self.scan(METER)
		self.change("Measuring Instrument", GAUGE, status="Out for Calibration")
		self.assertFalse(self.scan(METER)["ok"])

	def test_required_skill(self):
		self.change("Controlled Tool", WRENCH, required_skill="_T Any Skill")
		target = "hse.shop_qc.doctype.qc_inspection.qc_inspection.active_authorization"
		with patch(target, return_value=None):
			self.assertFalse(self.scan(WRENCH)["ok"])
		with (
			patch(target, return_value="SA-1"),
			patch.object(frappe.model.document.Document, "_validate_links"),
		):
			self.assertTrue(self.scan(WRENCH)["ok"])

	def set_worker_pin(self):
		frappe.set_user(WORKER)
		pin.set_pin(PIN)
		frappe.set_user(KIOSK)

	def test_pin(self):
		self.change("Controlled Tool", WRENCH, pin_required=1)
		r = self.scan(WRENCH)
		self.assertFalse(r["ok"] or r.get("pin_needed"))  # no PIN set: refused, not asked
		self.set_worker_pin()
		self.assertTrue(self.scan(WRENCH)["pin_needed"])
		self.assertTrue(self.scan(WRENCH, pin_pass="made-up")["pin_needed"])
		self.assertFalse(locker.check_pin(BADGE, "0000")["ok"])
		token = locker.check_pin(BADGE, PIN)["pin_pass"]
		self.assertFalse(self.scan(WRENCH, badge=BADGE_2, pin_pass=token)["ok"])  # not someone else's
		self.assertTrue(self.scan(WRENCH, pin_pass=token)["ok"])
		self.assertTrue(self.last(WRENCH).pin_verified)
		self.assertTrue(self.scan(WRENCH)["ok"])  # a return never needs one

	def test_pin_rule_of_the_locker(self):
		self.set_worker_pin()
		self.assertTrue(self.scan(WRENCH)["ok"])
		self.scan(WRENCH)
		self.change("Tool Locker", BOX, pin_rule="Every Tool")
		self.assertTrue(self.scan(WRENCH)["pin_needed"])
		self.change("Tool Locker", BOX, pin_rule="Off")
		self.change("Controlled Tool", WRENCH, pin_required=1)
		self.assertTrue(self.scan(WRENCH)["ok"])

	def test_wrong_pins_lock(self):
		self.set_worker_pin()
		for _i in range(pin.MAX_TRIES):
			self.assertFalse(locker.check_pin(BADGE, "0000")["ok"])
		self.assertFalse(locker.check_pin(BADGE, PIN)["ok"])
		self.change("Tool Locker PIN", self.jones, locked_until=add_to_date(now_datetime(), minutes=-1))
		self.assertTrue(locker.check_pin(BADGE, PIN)["ok"])

	def test_who_can_set_a_pin(self):
		frappe.set_user(WORKER)
		self.assertRaises(frappe.PermissionError, pin.set_pin, PIN, self.smith)
		for bad in ("123", "123456789", "12a4", "1111", "1234", "4321", ""):
			self.assertRaises(frappe.ValidationError, pin.set_pin, bad)
		frappe.set_user("Administrator")
		pin.set_pin(PIN, self.smith)
		self.assertNotIn(PIN, frappe.as_json(frappe.get_doc("Tool Locker PIN", self.smith)))

	def test_damage(self):
		self.scan(WRENCH)
		self.assertFalse(locker.report_damage(WRENCH, BADGE, BOX)["ok"])  # still out
		self.scan(WRENCH)
		self.assertFalse(locker.report_damage(WRENCH, BADGE_2, BOX)["ok"])
		self.assertTrue(locker.report_damage(WRENCH, BADGE, BOX)["ok"])
		self.assertFalse(self.scan(WRENCH)["ok"])
		self.assertRaises(frappe.PermissionError, locker.change_status, WRENCH, "Available", "Fixed")
		frappe.set_user("Administrator")
		self.assertRaises(frappe.ValidationError, locker.change_status, WRENCH, "Available", " ")
		locker.change_status(WRENCH, "Available", "New head fitted")
		self.assertEqual(self.last(WRENCH).action, "Returned to Service")

	def test_status_and_log_cannot_be_edited(self):
		self.scan(WRENCH)
		frappe.set_user("Administrator")
		tool = frappe.get_doc("Controlled Tool", WRENCH)
		tool.status = "Available"
		self.assertRaises(frappe.ValidationError, tool.save)
		tool.reload()
		tool.notes = "Red handle"
		tool.save()
		self.assertRaises(frappe.ValidationError, tool.delete)
		entry = self.last(WRENCH)
		entry.note = "changed"
		self.assertRaises(frappe.PermissionError, entry.save)
		self.assertRaises(frappe.PermissionError, self.last(WRENCH).delete)

	def test_only_the_kiosk_or_a_tool_manager(self):
		frappe.set_user(WORKER)
		self.assertRaises(frappe.PermissionError, locker.scan, BADGE, BOX)
		self.assertRaises(frappe.PermissionError, locker.get_board, BOX)
		frappe.set_user(KIOSK)
		self.assertFalse(frappe.has_permission("Tool Transaction", "read"))
		self.assertFalse(frappe.has_permission("Employee", "read"))

	def test_serial_no_from_instrument(self):
		frappe.set_user("Administrator")
		self.meter.serial_no = "TYPED"
		self.meter.save()
		self.assertEqual(self.meter.serial_no, "TYPED")  # the instrument has none: keep it
		self.gauge.reload()
		self.gauge.serial_no = "SN-1"
		self.gauge.save()
		self.meter.reload()
		self.assertEqual(self.meter.serial_no, "SN-1")
		self.meter.serial_no = None
		self.meter.save()
		self.assertEqual(self.meter.serial_no, "SN-1")

		self.change("Controlled Tool", METER, serial_no=None)
		self.change("Controlled Tool", WRENCH, serial_no="KEEP")
		fill_serials()
		self.assertEqual(frappe.db.get_value("Controlled Tool", METER, "serial_no"), "SN-1")
		self.assertEqual(frappe.db.get_value("Controlled Tool", WRENCH, "serial_no"), "KEEP")

	def test_disabled_locker(self):
		self.change("Tool Locker", BOX, disabled=1)
		self.assertRaises(frappe.ValidationError, locker.scan, BADGE, BOX)

	def test_label(self):
		frappe.set_user("Administrator")
		self.assertEqual(api.get_ims_label_data("Controlled Tool", WRENCH)["code"], f"T:{WRENCH}")
		html = frappe.get_print("Controlled Tool", WRENCH, "IMS Tool Label 2x4")
		self.assertIn("data:image/png", html)
		self.assertEqual(api.lookup(f"T:{WRENCH}")["match"]["id"], WRENCH)
