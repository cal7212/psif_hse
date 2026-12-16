# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, today

from hse.testing_fixtures import ensure_company, ensure_gender
from hse.training_matrix import status as st
from hse.training_matrix.matrix import sync_matrix

TECH, OFFICE = "_T Training Tech", "_T Training Office"


def make_designation(name):
	if not frappe.db.exists("Designation", name):
		frappe.get_doc({"doctype": "Designation", "designation_name": name}).insert()


def make_role(name, designation):
	if frappe.db.exists("Training Role", name):
		return
	doc = frappe.get_doc(
		{"doctype": "Training Role", "role_name": name, "designations": [{"designation": designation}]}
	)
	doc.flags.skip_resync = True
	doc.insert()


def make_requirement(course_id, roles=(), all_employees=0, refresher="Annually", basis=st.ASSIGNED, days=0):
	if frappe.db.exists("Training Requirement", course_id):
		return
	doc = frappe.get_doc(
		{
			"doctype": "Training Requirement",
			"course_id": course_id,
			"course_title": f"Test course {course_id}",
			"avenue": "Safety / EHS",
			"all_employees": all_employees,
			"initial_due_basis": basis,
			"initial_due_days": days,
			"refresher_frequency": refresher,
			"roles": [{"training_role": r, "requirement_code": c} for r, c in roles],
		}
	)
	doc.flags.skip_resync = True
	doc.insert()


class IntegrationTestEmployeeTrainingMatrix(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from erpnext.setup.doctype.employee.test_employee import make_employee

		for d in (TECH, OFFICE):
			make_designation(d)
		make_role("_T Technician", TECH)
		make_role("_T Office", OFFICE)
		make_requirement("_T-ALL", all_employees=1, basis=st.HIRE, days=30)
		make_requirement("_T-LOTO", roles=[("_T Technician", "R")])
		make_requirement("_T-70E", roles=[("_T Technician", "C"), ("_T Office", "C")])
		make_requirement("_T-CPR", roles=[("_T Technician", "R")], refresher=st.PER_CERTIFICATION)
		make_requirement("_T-RECORDS", roles=[("_T Office", "R")])
		cls.employee = make_employee(
			"_t_training_matrix@example.com",
			company=ensure_company(),
			gender=ensure_gender(),
			designation=TECH,
			date_of_joining=add_days(today(), -10),
		)

	def matrix(self):
		return sync_matrix(self.employee)

	def codes(self, matrix):
		return {r.training_requirement: r.requirement_code for r in matrix.items}

	def test_rows_follow_role_and_all_employees(self):
		frappe.db.set_value("Employee", self.employee, "designation", TECH)
		matrix = self.matrix()
		self.assertEqual([r.training_role for r in matrix.roles], ["_T Technician"])
		codes = self.codes(matrix)
		self.assertEqual(codes.get("_T-ALL"), st.REQUIRED)
		self.assertEqual(codes.get("_T-LOTO"), st.REQUIRED)
		self.assertEqual(codes.get("_T-70E"), st.CONDITIONAL)
		self.assertNotIn("_T-RECORDS", codes)
		row = next(r for r in matrix.items if r.training_requirement == "_T-70E")
		self.assertEqual(row.status, st.CONFIRM)
		self.assertGreaterEqual(matrix.confirm_count, 1)

	def test_job_change_keeps_history_and_drops_untrained_rows(self):
		frappe.db.set_value("Employee", self.employee, "designation", TECH)
		matrix = self.matrix()
		next(r for r in matrix.items if r.training_requirement == "_T-LOTO").completed_on = today()
		matrix.save()

		frappe.db.set_value("Employee", self.employee, "designation", OFFICE)
		matrix = self.matrix()
		codes = self.codes(matrix)
		self.assertEqual(codes.get("_T-LOTO"), st.NOT_REQUIRED)  # trained, kept as history
		self.assertNotIn("_T-CPR", codes)  # never trained, removed
		self.assertEqual(codes.get("_T-RECORDS"), st.REQUIRED)
		loto = next(r for r in matrix.items if r.training_requirement == "_T-LOTO")
		self.assertEqual((loto.status, loto.qualification), (st.NOT_APPLICABLE, st.QUALIFIED))

	def test_completion_makes_row_qualified(self):
		frappe.db.set_value("Employee", self.employee, "designation", TECH)
		matrix = self.matrix()
		row = next(r for r in matrix.items if r.training_requirement == "_T-ALL")
		row.completed_on = today()
		matrix.save()
		row = next(r for r in matrix.items if r.training_requirement == "_T-ALL")
		self.assertEqual((row.status, row.qualification), (st.COMPLETED, st.QUALIFIED))
		self.assertEqual(str(row.first_completed_on), str(today()))
		self.assertGreater(matrix.percent_complete, 0)

	def test_certificate_needs_expiry(self):
		frappe.db.set_value("Employee", self.employee, "designation", TECH)
		matrix = self.matrix()
		row = next(r for r in matrix.items if r.training_requirement == "_T-CPR")
		row.completed_on = today()
		row.expires_on = None
		self.assertRaises(frappe.ValidationError, matrix.save)

	def test_future_completion_rejected(self):
		matrix = self.matrix()
		matrix.items[0].completed_on = add_days(today(), 5)
		self.assertRaises(frappe.ValidationError, matrix.save)

	def test_conditional_course_decided_by_manager(self):
		"""TRN-700 4.9.3: the employee's Manager decides whether a C course applies; HR or the
		Training Coordinator records it, naming the Manager. Applicability is not edited directly."""
		from erpnext.setup.doctype.employee.test_employee import make_employee

		from hse.training_matrix.skills import set_applicability

		manager_user = "_t_tm_decider@example.com"
		manager = make_employee(
			manager_user, company=ensure_company(), gender=ensure_gender(), designation=OFFICE
		)
		frappe.get_doc("User", manager_user).add_roles("Employee")
		frappe.db.set_value("Employee", self.employee, {"designation": TECH, "reports_to": manager})
		self.addCleanup(frappe.db.set_value, "Employee", self.employee, "reports_to", None)
		matrix = self.matrix()
		# The class shares one matrix: leave the conditional course unconfirmed for later tests.
		row_name = next(r.name for r in matrix.items if r.training_requirement == "_T-70E")
		self.addCleanup(
			frappe.db.set_value,
			"Employee Training Matrix Item",
			row_name,
			{
				"applicability": None,
				"applicability_decided_by": None,
				"applicability_recorded_by": None,
				"applicability_recorded_on": None,
			},
		)

		# Direct edits are refused: they would not record who decided.
		next(r for r in matrix.items if r.training_requirement == "_T-70E").applicability = st.APPLIES
		with self.assertRaisesRegex(frappe.ValidationError, "Confirm Conditional Courses"):
			matrix.save()

		# Recorded by HR / Training Coordinator (Administrator here): the Manager must be named.
		with self.assertRaisesRegex(frappe.ValidationError, "Decided By"):
			set_applicability(self.employee, "_T-70E", st.APPLIES)
		with self.assertRaisesRegex(frappe.ValidationError, "own conditional courses"):
			set_applicability(self.employee, "_T-70E", st.APPLIES, decided_by=self.employee)
		set_applicability(self.employee, "_T-70E", st.APPLIES, decided_by=manager)
		row = next(
			r
			for r in frappe.get_doc("Employee Training Matrix", self.employee).items
			if r.training_requirement == "_T-70E"
		)
		self.assertEqual(
			(row.applicability, row.applicability_decided_by, row.applicability_recorded_by),
			(st.APPLIES, manager, "Administrator"),
		)
		self.assertEqual(str(row.applicability_recorded_on), str(today()))
		self.assertNotEqual(row.status, st.CONFIRM)

		# The Manager enters it themselves: recorded as the decider without naming anyone.
		frappe.set_user(manager_user)
		try:
			set_applicability(self.employee, "_T-70E", st.DOES_NOT_APPLY)
		finally:
			frappe.set_user("Administrator")
		row = next(
			r
			for r in frappe.get_doc("Employee Training Matrix", self.employee).items
			if r.training_requirement == "_T-70E"
		)
		self.assertEqual(
			(row.applicability, row.applicability_decided_by, row.applicability_recorded_by),
			(st.DOES_NOT_APPLY, manager, manager_user),
		)

	def test_unconfirmed_conditional_course_reminder(self):
		"""TRN-700 4.9.3: still unconfirmed 5 business days after assignment, the Manager and the
		Training Coordinator get one ToDo."""
		from erpnext.setup.doctype.employee.test_employee import make_employee

		from hse.training_matrix.notifications import remind_unconfirmed

		manager = make_employee(
			"_t_tm_decider@example.com", company=ensure_company(), gender=ensure_gender(), designation=OFFICE
		)
		frappe.db.set_value("Employee", self.employee, {"designation": TECH, "reports_to": manager})
		self.addCleanup(frappe.db.set_value, "Employee", self.employee, "reports_to", None)
		matrix = self.matrix()
		row = next(r for r in matrix.items if r.training_requirement == "_T-70E")
		self.assertEqual(row.status, st.CONFIRM)
		frappe.db.set_value(
			"Employee Training Matrix Item",
			row.name,
			{"assigned_on": "2026-12-01", "confirm_reminded_on": None},  # a Tuesday
		)
		remind_unconfirmed("2026-12-07")  # 4 business days later: not yet
		self.assertFalse(
			frappe.db.get_value("Employee Training Matrix Item", row.name, "confirm_reminded_on")
		)
		remind_unconfirmed("2026-12-08")  # 5 business days
		self.assertEqual(
			str(frappe.db.get_value("Employee Training Matrix Item", row.name, "confirm_reminded_on")),
			"2026-12-08",
		)
		self.assertTrue(
			frappe.db.exists(
				"ToDo",
				{
					"reference_type": "Employee Training Matrix",
					"reference_name": matrix.name,
					"status": "Open",
				},
			)
		)


class IntegrationTestEmployeeGroupMapping(IntegrationTestCase):
	def test_group_membership_assigns_role(self):
		from erpnext.setup.doctype.employee.test_employee import make_employee

		make_designation(OFFICE)  # created by the other class, but rolled back after it
		employee = make_employee(
			"_t_group_member@example.com",
			company=ensure_company(),
			gender=ensure_gender(),
			designation=OFFICE,
		)
		if not frappe.db.exists("Employee Group", "_T Respirator Users"):
			frappe.get_doc(
				{"doctype": "Employee Group", "employee_group_name": "_T Respirator Users"}
			).insert()
		if not frappe.db.exists("Training Role", "_T Respirator"):
			role = frappe.get_doc(
				{
					"doctype": "Training Role",
					"role_name": "_T Respirator",
					"employee_groups": [{"employee_group": "_T Respirator Users"}],
				}
			)
			role.flags.skip_resync = True
			role.insert()
		make_requirement("_T-RESP", roles=[("_T Respirator", "R")])

		group = frappe.get_doc("Employee Group", "_T Respirator Users")
		group.append("employee_list", {"employee": employee})
		group.save()
		matrix = frappe.get_doc("Employee Training Matrix", employee)
		self.assertIn("_T Respirator", [r.training_role for r in matrix.roles])
		self.assertIn("_T-RESP", {r.training_requirement for r in matrix.items})

		group.set("employee_list", [r for r in group.employee_list if r.employee != employee])
		group.save()
		matrix = frappe.get_doc("Employee Training Matrix", employee)
		self.assertNotIn("_T Respirator", [r.training_role for r in matrix.roles])
		self.assertNotIn("_T-RESP", {r.training_requirement for r in matrix.items})


class IntegrationTestLegacyNames(IntegrationTestCase):
	"""Older matrices and skill maps are not named after the Employee ID (e.g. "4", "13")."""

	def test_records_found_by_employee_not_name(self):
		from erpnext.setup.doctype.employee.test_employee import make_employee

		from hse.training_matrix.evidence import recalculate
		from hse.training_matrix.lookups import matrix_name, skill_map_name
		from hse.training_matrix.skills import sync_hr_skill_map

		MATRIX = "Employee Training Matrix"
		make_requirement("_T-ALL", all_employees=1, basis=st.HIRE, days=30)
		employee = make_employee(
			"_t_legacy_names@example.com",
			company=ensure_company(),
			gender=ensure_gender(),
			date_of_joining=add_days(today(), -10),
		)
		sync_matrix(employee)
		frappe.rename_doc(MATRIX, employee, "_T legacy 4", force=True)
		# Renaming a "field:employee" doc also rewrites the employee field; legacy records kept theirs.
		frappe.db.set_value(MATRIX, "_T legacy 4", "employee", employee)
		self.assertEqual(matrix_name(employee), "_T legacy 4")

		# Saving a "field:employee" doc whose name differs may rename it back to the Employee ID,
		# so follow the matrix by either name. What matters: no second matrix, no failed sync.
		def current():
			return employee if frappe.db.exists(MATRIX, employee) else "_T legacy 4"

		matrices = frappe.db.count(MATRIX)

		# A name change on the Employee reaches the legacy matrix instead of failing as a duplicate.
		emp = frappe.get_doc("Employee", employee)
		emp.first_name = "_T Renamed"
		emp.save()
		self.assertEqual(frappe.db.count(MATRIX), matrices)
		self.assertFalse(
			frappe.db.exists("Error Log", {"method": f"Training Matrix sync failed: {employee}"})
		)
		self.assertEqual(
			frappe.db.get_value(MATRIX, current(), "employee_name"),
			frappe.db.get_value("Employee", employee, "employee_name"),
		)

		# Evidence recalculation (Training Record submit) saves the legacy matrix too.
		recalculate(employee, "_T-ALL")
		self.assertEqual(frappe.db.count(MATRIX), matrices)

		if not frappe.db.exists("DocType", "Employee Skill Map"):
			return
		frappe.get_doc({"doctype": "Employee Skill Map", "employee": employee}).insert(
			ignore_permissions=True
		)
		legacy_map = frappe.db.get_value("Employee Skill Map", {"employee": employee}, "name")
		if legacy_map == employee:
			frappe.rename_doc("Employee Skill Map", employee, "_T legacy 13", force=True)
			frappe.db.set_value("Employee Skill Map", "_T legacy 13", "employee", employee)
			legacy_map = "_T legacy 13"
		self.assertEqual(skill_map_name(employee), legacy_map)
		maps = frappe.db.count("Employee Skill Map")
		sync_hr_skill_map(frappe.get_doc(MATRIX, current()))  # used to insert a duplicate and fail
		self.assertEqual(frappe.db.count("Employee Skill Map"), maps)


class IntegrationTestMatrixPermissions(IntegrationTestCase):
	def make_user(self, email, roles):
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": email.split("@")[0],
					"send_welcome_email": 0,
				}
			).insert(ignore_permissions=True)
		user = frappe.get_doc("User", email)
		user.add_roles(*roles)
		return email

	def test_role_with_read_permission_sees_every_matrix(self):
		from frappe.permissions import add_permission

		from hse.training_matrix.permissions import matrix_query_conditions

		role = "_T Training Manager"
		if not frappe.db.exists("Role", role):
			frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert()
		add_permission("Employee Training Matrix", role, 0, "read")  # as Role Permission Manager does
		manager = self.make_user("_t_training_manager@example.com", [role])
		employee = self.make_user("_t_plain_employee@example.com", ["Employee"])
		self.assertEqual(matrix_query_conditions(manager), "")
		self.assertIn("reports_to", matrix_query_conditions(employee))  # own and direct reports only

	def test_qualified_trainer_role_stays_scoped(self):
		from hse.training_matrix.permissions import record_query_conditions

		trainer = self.make_user("_t_scoped_trainer@example.com", ["Employee", "Qualified Trainer"])
		self.assertNotEqual(record_query_conditions(trainer), "")
