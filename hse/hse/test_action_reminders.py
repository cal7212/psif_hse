# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import frappe
from frappe.tests import UnitTestCase
from frappe.utils import getdate

from hse.hse.action_reminders import cycle, first_overdue

TODAY = getdate("2027-01-04")


class UnitTestActionReminders(UnitTestCase):
	def test_new_due_date_starts_again(self):
		row = frappe._dict(
			date_due="2027-01-20", reminder_for="2027-01-10", reminder_stage=3, reminded_on="2027-01-07"
		)
		self.assertEqual(cycle(row), (None, None))
		row.reminder_for = "2027-01-20"
		self.assertEqual(cycle(row), (3, "2027-01-07"))

	def test_first_overdue_copies_the_manager_once(self):
		row = frappe._dict(date_due="2027-01-02", reminder_for="2027-01-02", reminder_stage=3)
		row.reminded_on = "2026-12-30"  # last reminded before it went overdue
		self.assertTrue(first_overdue(row, TODAY))
		row.reminded_on = "2027-01-03"  # already reminded since
		self.assertFalse(first_overdue(row, TODAY))
		self.assertFalse(first_overdue(frappe._dict(date_due="2027-01-05"), TODAY))
