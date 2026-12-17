# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""An open Retraining Assignment past its due date makes the matrix row Overdue (TRN-700 §4.10),
whatever the assignment's reason, until a passing Training Record dated on or after its effective
date is submitted or the assignment is cancelled."""

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_months, getdate, today

from hse.testing_fixtures import ensure_company, ensure_gender
from hse.training_matrix import status as st
from hse.training_matrix.matrix import sync_matrix
from hse.training_matrix.notifications import process_overdue
from hse.training_matrix.retraining import create_assignment

DESIGNATION, ROLE, COURSE = "_T Overdue Retrain Tech", "_T Overdue Retrain Role", "_T-ORT-WASTE"
BASELINE = -45  # last annual completion: 45 days ago, next annual due date ~10 months away


def ensure(doctype, name, **values):
	if not frappe.db.exists(doctype, name):
		doc = frappe.get_doc({"doctype": doctype, **values})
		doc.flags.skip_resync = True
		doc.insert()


class IntegrationTestRetrainingOverdue(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.setup.doctype.employee.test_employee import make_employee

		ensure("Designation", DESIGNATION, designation_name=DESIGNATION)
		ensure("Training Role", ROLE, role_name=ROLE, designations=[{"designation": DESIGNATION}])
		ensure(
			"Training Requirement",
			COURSE,
			course_id=COURSE,
			course_title=COURSE,
			avenue="Safety / EHS",
			refresher_frequency="Annually",
			roles=[{"training_role": ROLE, "requirement_code": "R"}],
		)
		cls.employee = make_employee(
			"_t_overdue_retrain@example.com",
			company=ensure_company(),
			gender=ensure_gender(),
			designation=DESIGNATION,
		)

	def setUp(self):
		# every case starts Completed, with the annual due date most of a year away
		matrix = sync_matrix(self.employee)
		for r in matrix.items:
			r.update(
				{
					"completed_on": add_days(today(), BASELINE),
					"training_record": None,
					"retrain_from": None,
					"retrain_due": None,
					"retraining_assignment": None,
					"overdue_since": None,
					"manager_notified_on": None,
					"escalated_on": None,
				}
			)
		matrix.save()
		self.assertEqual(self.row().status, st.COMPLETED)
		self.baseline_overdue = self.matrix().overdue_count

	# ------------------------------------------------------------ helpers
	def matrix(self):
		return frappe.get_doc("Employee Training Matrix", self.employee)

	def row(self):
		return next(r for r in self.matrix().items if r.training_requirement == COURSE)

	def assign(self, effective, due, reason_type="Other"):
		name = create_assignment(reason_type, [self.employee], [COURSE], effective, due, "test", notify=False)

		def cancel():
			doc = frappe.get_doc("Retraining Assignment", name)
			if doc.docstatus == 1:
				doc.cancel()

		self.addCleanup(cancel)
		return name

	def assign_overdue(self, reason_type="Other"):
		"""Case 2: effective 37 days ago, due 7 days ago."""
		return self.assign(add_days(today(), -37), add_days(today(), -7), reason_type)

	def record(self, result):
		doc = frappe.get_doc(
			{
				"doctype": "Training Record",
				"training_requirement": COURSE,
				"training_date": today(),
				"source": "LMS Course",
				"attendees": [{"employee": self.employee, "result": result, "acknowledged": 1}],
			}
		)
		doc.insert()
		doc.submit()
		self.addCleanup(lambda: frappe.get_doc("Training Record", doc.name).cancel())
		return doc

	# ------------------------------------------------------------ cases
	def test_1_not_yet_due_is_due(self):
		self.assign(today(), add_days(today(), 10))
		row, matrix = self.row(), self.matrix()
		self.assertEqual((row.status, row.qualification), (st.DUE, st.QUALIFIED))
		self.assertIsNone(row.overdue_since)
		self.assertGreaterEqual(matrix.due_count, 1)
		self.assertEqual(matrix.overdue_count, self.baseline_overdue)

	def test_2_past_due_is_overdue_and_notified(self):
		name = self.assign_overdue("Audit Finding")  # any reason, not only Annual Refresher Failure
		row, matrix = self.row(), self.matrix()
		self.assertEqual((row.status, row.qualification), (st.OVERDUE, st.NOT_QUALIFIED))
		self.assertEqual(row.retraining_assignment, name)
		self.assertEqual(getdate(row.overdue_since), getdate(add_days(today(), -6)))
		self.assertEqual(matrix.overdue_count, self.baseline_overdue + 1)
		# the daily refresh keeps it overdue, and the overdue job picks it up
		from hse.training_matrix.matrix import refresh_matrix_status

		refresh_matrix_status(matrix.name)
		self.assertEqual(self.row().status, st.OVERDUE)
		process_overdue(today())
		self.assertEqual(getdate(self.row().manager_notified_on), getdate(today()))

	def test_3_passing_retake_clears_it(self):
		self.assign_overdue()
		self.record("Pass")
		row, matrix = self.row(), self.matrix()
		self.assertEqual((row.status, row.qualification), (st.COMPLETED, st.QUALIFIED))
		self.assertEqual(getdate(row.due_date), getdate(add_months(today(), 12)))
		self.assertIsNone(row.overdue_since)
		self.assertIsNone(row.manager_notified_on)
		self.assertIsNone(row.escalated_on)
		self.assertEqual(matrix.overdue_count, self.baseline_overdue)

	def test_4_cancelled_assignment_reverts(self):
		name = self.assign_overdue()
		frappe.get_doc("Retraining Assignment", name).cancel()
		row = self.row()
		self.assertEqual((row.status, row.qualification), (st.COMPLETED, st.QUALIFIED))
		self.assertIsNone(row.overdue_since)
		self.assertEqual(self.matrix().overdue_count, self.baseline_overdue)

	def test_4b_cancelled_assignment_ignored_even_if_fields_linger(self):
		name = self.assign_overdue()
		# cancel without the matrix update (e.g. a failed background job): the refresh still reverts
		frappe.db.set_value("Retraining Assignment", name, "docstatus", 2)
		self.addCleanup(frappe.db.set_value, "Retraining Assignment", name, "docstatus", 1)
		self.matrix().save()
		row = self.row()
		self.assertEqual(row.status, st.COMPLETED)
		self.assertIsNone(row.retraining_assignment)

	def test_5_lapsed_annual_keeps_earlier_overdue_since(self):
		matrix = self.matrix()
		target = next(r for r in matrix.items if r.training_requirement == COURSE)
		target.completed_on = add_days(today(), -400)  # annual refresher lapsed 35 days ago
		target.overdue_since = add_days(today(), -34)
		matrix.save()
		self.assertEqual(self.row().status, st.OVERDUE)
		self.assign(today(), add_days(today(), 10))
		row = self.row()
		self.assertEqual((row.status, row.qualification), (st.OVERDUE, st.NOT_QUALIFIED))
		self.assertEqual(getdate(row.overdue_since), getdate(add_days(today(), -34)))

	def test_6_failed_retake_stays_overdue(self):
		self.assign_overdue()
		self.record("Fail")
		row = self.row()
		self.assertEqual((row.status, row.qualification), (st.OVERDUE, st.NOT_QUALIFIED))
		self.assertEqual(self.matrix().overdue_count, self.baseline_overdue + 1)

	def test_7_no_assignment_unchanged(self):
		row = self.row()
		self.assertEqual((row.status, row.qualification), (st.COMPLETED, st.QUALIFIED))
		self.assertEqual(getdate(row.due_date), getdate(add_months(add_days(today(), BASELINE), 12)))
		self.assertIsNone(row.overdue_since)
