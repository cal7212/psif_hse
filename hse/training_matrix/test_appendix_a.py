# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""TRN-700 Rev 2 Appendix A: the role columns and the codes the loader and the migrate patch use."""

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase

from hse.training_matrix.notifications import business_days_between
from hse.training_matrix.setup import appendix_a as aa

R, C, NA = aa.R, aa.C, aa.NA


def codes(course) -> dict:
	return dict(zip(aa.ROLES, course[-1], strict=True))


class UnitTestAppendixA(UnitTestCase):
	def test_five_roles_in_appendix_order(self):
		self.assertEqual(
			aa.ROLES, ("Technician", "Logistics", "Customer Service", "Outside Sales", "Manager")
		)
		for course in aa.COURSES:
			self.assertEqual(len(course[-1]), len(aa.ROLES), course[0])

	def test_outside_sales_follows_customer_service(self):
		for course in aa.COURSES:
			c = codes(course)
			self.assertEqual(c[aa.OUTSIDE_SALES], c[aa.CUSTOMER_SERVICE], course[0])

	def test_manager_takes_the_training_of_the_employees_they_supervise(self):
		"""4.9.6: wherever another role is R, the Manager is at least C; R where every other role is R."""
		for course in aa.COURSES:
			c = codes(course)
			others = [c[r] for r in aa.ROLES if r != aa.MANAGER]
			if all(code == R for code in others):
				self.assertEqual(c[aa.MANAGER], R, course[0])
			elif R in others:
				self.assertIn(c[aa.MANAGER], (R, C), course[0])
		manager = {course[0]: codes(course)[aa.MANAGER] for course in aa.COURSES}
		for course_id in ("SAF-0005", "SAF-0007", "SAF-0009", "SAF-0013"):
			self.assertEqual(manager[course_id], R)
		for course_id in ("SAF-0002", "SAF-0024", "SAF-0008"):
			self.assertEqual(manager[course_id], C)

	def test_business_days(self):
		self.assertEqual(business_days_between("2026-12-04", "2026-12-11"), 5)  # Fri to Fri
		self.assertEqual(business_days_between("2026-12-05", "2026-12-07"), 1)  # Sat to Mon


class IntegrationTestAppendixARev2(IntegrationTestCase):
	def test_apply_rev2_adds_outside_sales_and_raises_manager(self):
		"""The migrate patch: Outside Sales copies Customer Service, Manager codes are raised and
		never lowered."""
		aa.create_roles()
		for course_id, roles in (
			("SAF-0009", [("Customer Service", R)]),
			("SAF-0002", [("Technician", R)]),
			("QMS-03", [("Customer Service", C), ("Manager", R)]),
		):
			if frappe.db.exists("Training Requirement", course_id):
				doc = frappe.get_doc("Training Requirement", course_id)
				doc.set("roles", [{"training_role": r, "requirement_code": code} for r, code in roles])
				doc.flags.skip_resync = True
				doc.save()
				continue
			course = next(x for x in aa.COURSES if x[0] == course_id)
			doc = frappe.get_doc(
				{
					"doctype": "Training Requirement",
					"course_id": course_id,
					"course_title": course[1],
					"avenue": course[2],
					"initial_due_basis": course[5],
					"refresher_frequency": course[7],
					"roles": [{"training_role": r, "requirement_code": code} for r, code in roles],
				}
			)
			doc.flags.skip_resync = True
			doc.insert()

		changed = aa.apply_rev2()
		self.assertIn("SAF-0009", changed)

		def role_codes(name):
			return {
				r.training_role: r.requirement_code
				for r in frappe.get_doc("Training Requirement", name).roles
			}

		self.assertTrue(frappe.db.exists("Training Role", aa.OUTSIDE_SALES))
		self.assertEqual(role_codes("SAF-0009")[aa.OUTSIDE_SALES], R)
		self.assertEqual(role_codes("SAF-0009")[aa.MANAGER], R)
		self.assertEqual(role_codes("SAF-0002")[aa.MANAGER], C)
		self.assertNotIn(aa.OUTSIDE_SALES, role_codes("SAF-0002"))
		self.assertEqual(role_codes("QMS-03")[aa.OUTSIDE_SALES], C)
		self.assertEqual(role_codes("QMS-03")[aa.MANAGER], R)  # never lowered
		self.assertNotIn("QMS-03", aa.apply_rev2())  # nothing left to raise
