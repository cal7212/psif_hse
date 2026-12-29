# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import io

import frappe
from frappe.tests import IntegrationTestCase
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from hse.change_orders.doctype.change_order import change_order as co_api
from hse.mobile import api, change_order
from hse.mobile.test_mobile import JPEG
from hse.testing_fixtures import ensure_company

ROLES = (
	"Quality Manager",
	"Design Team",
	"Projects User",
	"Manufacturing User",
	"Sales Manager",
	"Accounts User",
)


class IntegrationTestMobileChangeOrder(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.users = {}
		for role in (*ROLES, None):
			email = f"_ims_co_{frappe.scrub(role or 'none')}@example.com"
			cls.users[role] = email
			if not frappe.db.exists("User", email):
				frappe.get_doc(
					{
						"doctype": "User",
						"email": email,
						"first_name": role or "None",
						"send_welcome_email": 0,
						"roles": [{"role": role}] if role else [],
					}
				).insert(ignore_permissions=True)
		cls.unit = (
			frappe.get_doc(
				{
					"doctype": "QC Unit",
					"trulinx_work_order": "_IMSCO1",
					"company": ensure_company(),
					"shop": frappe.db.get_value("Build Shop", {"disabled": 0}, "name"),
					"product_type": "Power Unit",
					"model": "_IMS-CO",
					"customer_name": "_IMS Customer",
					"customer_po": "_IMSPO",
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def setUp(self):
		self.key = frappe.generate_hash(length=20)

	def create(self, role="Projects User", **values):
		data = {
			"request_id": self.key,
			"order_type": "Internal",
			"source": "Production",
			"description": "Move the filter",
			"qc_unit": self.unit,
			**values,
		}
		with self.set_user(self.users[role]):
			return change_order.create(data)["name"]

	def steps(self, role, name):
		with self.set_user(self.users[role]):
			return [s["key"] for s in change_order.get(name)["steps"]]

	def act(self, role, name, step, reason=None):
		with self.set_user(self.users[role]):
			modified = change_order.get(name)["modified"]
			return change_order.act(name, step, modified, reason)

	def test_raise_once_and_see_it_on_the_unit(self):
		name = self.create()
		self.assertEqual(self.create(), name)  # a retry
		doc = frappe.get_doc("Change Order", name)
		self.assertEqual((doc.status, doc.change_type), ("Pending", "Production"))
		self.assertEqual(doc.requested_by, "Projects User")
		self.assertIn(name, [c["name"] for c in api.get_unit(self.unit)["changes"]])
		self.assertEqual(api.lookup(f"C:{name}")["match"]["url"], f"#/change/{name}")
		with self.set_user(self.users["Quality Manager"]), self.assertRaises(frappe.PermissionError):
			change_order.create({"request_id": self.key})

	def test_what_is_required(self):
		for bad in (
			{"order_type": ""},
			{"description": " "},
			{"source": ""},
			{"request_id": "short"},
			{"order_type": "Customer", "requested_by": "Pat"},
			{"order_type": "Customer", "request_method": "Email"},
		):
			with self.subTest(bad), self.assertRaises(frappe.ValidationError):
				self.create(**bad)

	def test_customer_request_takes_the_order_from_the_unit(self):
		name = self.create(order_type="Customer", requested_by="Pat", request_method="Verbal")
		doc = frappe.get_doc("Change Order", name)
		self.assertEqual((doc.customer_name, doc.customer_po), ("_IMS Customer", "_IMSPO"))
		out = change_order.get(name)
		self.assertEqual(out["steps"], [])
		self.assertIn("Verbal Request Confirmed by Email", out["gaps"])

	def test_who_can_see_and_raise(self):
		name = self.create()
		with self.set_user(self.users[None]):
			self.assertRaises(frappe.PermissionError, change_order.get_list)
			self.assertRaises(frappe.PermissionError, change_order.get, name)
			self.assertNotIn("change", [t["key"] for t in api.get_home()["tiles"]])
		self.key = frappe.generate_hash(length=20)
		with self.assertRaises(frappe.PermissionError):
			self.create(role="Manufacturing User")  # reads, but does not raise
		with self.set_user(self.users["Manufacturing User"]):
			self.assertFalse(change_order.get_list()["can_create"])
			self.assertEqual(change_order.get(name)["steps"], [])

	def test_approve_and_finish_the_actions(self):
		name = self.create()
		self.assertEqual(self.steps("Quality Manager", name), [])
		self.assertTrue(change_order.get(name)["gaps"])
		frappe.get_doc("Change Order", name).update(
			{"impact_function": 1, "review_results": "OK", "actions_required": "Update drawing"}
		).save()
		self.assertEqual(self.steps("Quality Manager", name), ["approve"])
		self.assertEqual(self.steps("Projects User", name), [])
		with self.set_user(self.users["Quality Manager"]):
			self.assertGreaterEqual(api.get_home()["changes"], 1)
			self.assertIn(name, [r["name"] for r in change_order.get_list()["waiting"]])
		with self.assertRaises(frappe.ValidationError):
			self.act("Projects User", name, "approve")  # the button is hidden, and so is the right
		self.assertEqual(self.act("Quality Manager", name, "approve")["status"], "Approved")
		self.assertEqual(self.steps("Quality Manager", name), ["actions_done"])
		out = self.act("Quality Manager", name, "actions_done")
		self.assertEqual(out["steps"], [])
		self.assertEqual(
			frappe.db.get_value("Change Order", name, "actions_verified_by"), self.users["Quality Manager"]
		)

	def test_design_signoff_offered_once_per_person(self):
		name = self.create(source="Engineering & Design")
		frappe.get_doc("Change Order", name).update(
			{"impact_safety": 1, "review_results": "OK", "actions_required": "Update settings"}
		).save()
		self.assertEqual(self.steps("Design Team", name), ["approve"])
		self.assertEqual(self.act("Design Team", name, "approve")["steps"], [])
		self.assertEqual(self.steps("Quality Manager", name), ["approve"])

	def test_customer_steps_follow_the_order(self):
		name = self.create(order_type="Customer", requested_by="Pat", request_method="Email")
		frappe.db.set_single_value("Change Order Settings", "territory_manager_limit", 5000)
		doc = frappe.get_doc("Change Order", name)
		doc.update({"review_results": "OK", "risk_rating": "Low", "schedule_effect": "None"})
		doc.cost_lines[0].amount = 100
		doc.save()
		self.assertEqual(self.steps("Sales Manager", name), [])
		self.assertEqual(self.act("Accounts User", name, "finance")["steps"], [])
		self.assertEqual(self.steps("Sales Manager", name), ["commercial"])
		self.act("Sales Manager", name, "commercial")
		self.assertEqual(self.steps("Quality Manager", name), ["technical"])
		self.assertEqual(self.act("Quality Manager", name, "technical")["status"], "Awaiting Customer")

	def test_not_approved_if_it_changed_after_opening(self):
		name = self.create()
		seen = change_order.get(name)["modified"]
		frappe.get_doc("Change Order", name).update({"review_results": "OK"}).save()
		with self.assertRaisesRegex(frappe.ValidationError, "changed since"):
			change_order.act(name, "approve", seen)
		self.assertEqual(frappe.db.get_value("Change Order", name, "status"), "Pending")

	def test_reject_needs_a_reason(self):
		name = self.create()
		with self.assertRaisesRegex(frappe.ValidationError, "reason"):
			self.act("Quality Manager", name, "reject")
		with self.assertRaises(frappe.PermissionError):
			self.act("Projects User", name, "reject", "No")
		self.assertEqual(self.act("Quality Manager", name, "reject", "Not needed")["status"], "Rejected")
		self.assertEqual(co_api.REJECTED, frappe.db.get_value("Change Order", name, "status"))

	def test_photo(self):
		name = self.create()

		def send():
			body = EnvironBuilder(method="POST", data={"file": (io.BytesIO(JPEG), "a.jpg")})
			before = getattr(frappe.local, "request", None)
			frappe.local.request = Request(body.get_environ())
			try:
				return change_order.add_photo.__wrapped__(self.key, "test-photo-0000-0009")
			finally:
				frappe.local.request = before

		with self.set_user(self.users["Projects User"]):
			send()
			send()
		self.assertEqual(len(change_order.get(name)["photos"]), 1)
		with self.set_user(self.users["Quality Manager"]):
			self.assertRaises(frappe.PermissionError, send)
