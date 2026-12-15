# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import frappe
from frappe.tests import UnitTestCase
from frappe.utils import getdate

from hse.training_matrix.expiry_reminders import (
	by_department,
	cycle,
	parse_thresholds,
	reminder_stage,
	renewed,
	reopened,
)

POINTS = [90, 60, 30]
TODAY = getdate("2027-01-04")


class UnitTestExpiryReminders(UnitTestCase):
	def test_parse_thresholds(self):
		self.assertEqual(parse_thresholds("30, 90,60"), [90, 60, 30])
		self.assertEqual(parse_thresholds("90;60; 60"), [90, 60])
		self.assertEqual(parse_thresholds(""), [])
		self.assertEqual(parse_thresholds("90, soon"), [])
		self.assertEqual(parse_thresholds("90, 0"), [])

	def test_each_point_once(self):
		self.assertIsNone(reminder_stage(91, POINTS, None, None, TODAY))
		self.assertEqual(reminder_stage(90, POINTS, None, None, TODAY), 90)
		self.assertIsNone(reminder_stage(89, POINTS, 90, "2027-01-03", TODAY))
		self.assertEqual(reminder_stage(60, POINTS, 90, "2026-12-05", TODAY), 60)
		self.assertIsNone(reminder_stage(45, POINTS, 60, "2026-12-20", TODAY))

	def test_first_reminder_late_sends_nearest_point_only(self):
		# entered the window at 40 days (e.g. a new hire's course): the 60 point, not 90 then 60
		self.assertEqual(reminder_stage(40, POINTS, None, None, TODAY), 60)
		# 25 days left, last sent at 90: straight to 30
		self.assertEqual(reminder_stage(25, POINTS, 90, "2026-11-01", TODAY), 30)

	def test_weekly_inside_last_point_and_after_expiry(self):
		self.assertIsNone(reminder_stage(24, POINTS, 30, "2026-12-29", TODAY))  # 6 days ago
		self.assertEqual(reminder_stage(23, POINTS, 30, "2026-12-28", TODAY), 30)  # 7 days ago
		self.assertEqual(reminder_stage(-10, POINTS, 30, "2026-12-20", TODAY), 30)
		self.assertIsNone(reminder_stage(-10, POINTS, 30, "2027-01-02", TODAY))

	def test_new_cycle_after_renewal(self):
		row = frappe._dict(
			due_date="2028-01-10",
			expiry_reminder_for="2027-01-10",
			expiry_reminder_stage=30,
			expiry_reminded_on="2027-01-03",
		)
		self.assertEqual(cycle(row), (None, None))
		row.expiry_reminder_for = "2028-01-10"
		self.assertEqual(cycle(row), (30, "2027-01-03"))

	def test_renewed(self):
		row = frappe._dict(due_date="2028-01-02", expiry_reminder_for="2027-01-10", completed_on="2027-01-02")
		self.assertTrue(renewed(row, TODAY))
		self.assertFalse(renewed(frappe._dict(row, completed_on="2026-12-20"), TODAY))
		self.assertFalse(renewed(frappe._dict(row, due_date="2027-01-10"), TODAY))

	def test_reopened_since_completion(self):
		self.assertFalse(reopened(frappe._dict(completed_on="2026-01-05", lms_reset_on=None)))
		self.assertFalse(reopened(frappe._dict(completed_on="2026-01-05", lms_reset_on="2025-12-01")))
		self.assertTrue(reopened(frappe._dict(completed_on="2026-01-05", lms_reset_on="2026-10-07")))

	def test_by_department(self):
		rows = [
			frappe._dict(department="Shop", employee_name="B", due_date="2027-02-01"),
			frappe._dict(department=None, employee_name="A", due_date="2027-02-01"),
			frappe._dict(department="Shop", employee_name="A", due_date="2027-03-01"),
		]
		grouped = by_department(rows)
		self.assertEqual([r.employee_name for r in grouped["Shop"]], ["A", "B"])
		self.assertEqual(len(grouped["No Department"]), 1)
