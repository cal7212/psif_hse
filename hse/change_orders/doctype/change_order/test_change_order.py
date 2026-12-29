# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""bench --site <test-site> run-tests --module hse.change_orders.doctype.change_order.test_change_order"""

import json
import re
from pathlib import Path

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase
from frappe.utils import add_days, today

from hse.change_orders import qc_unit_link
from hse.change_orders.doctype.change_order import change_order as co_api
from hse.change_orders.qc_unit_link import open_change_orders
from hse.patches import change_orders_from_qc_units
from hse.testing_fixtures import ensure_company

SHOP = "_T CO Shop"
WO, WO2 = "_TEST-CO-1", "_TEST-CO-2"
STAGE, FINAL = "_T CO Assembly", "_T CO Release"
CUSTOMER, PO = "_T CO Customer", "_T-PO-9"
APP = Path(__file__).parents[3]


class UnitTestChangeOrder(UnitTestCase):
	def test_unit_line_fields(self):
		"""Every field shown on the QC Unit is on the Change Order too, and none can be typed in."""

		def fields(path):
			d = json.loads((APP / path).read_text())
			self.assertEqual(d["field_order"], [f["fieldname"] for f in d["fields"]])
			return {f["fieldname"]: f for f in d["fields"]}

		order = fields("change_orders/doctype/change_order/change_order.json")
		line = fields("shop_qc/doctype/qc_change_order/qc_change_order.json")
		for f in qc_unit_link.LINE_FIELDS:
			self.assertEqual(order[f]["fieldtype"], line[f]["fieldtype"], f)
			self.assertEqual(order[f].get("options"), line[f].get("options"), f)
		for f in line.values():
			if f["fieldtype"] not in ("Section Break", "Column Break"):
				self.assertTrue(f.get("read_only"), f["fieldname"])

	def test_print_format_uses_existing_fields(self):
		order = json.loads(
			(APP / "change_orders" / "doctype" / "change_order" / "change_order.json").read_text()
		)
		html = json.loads(
			(
				APP / "change_orders" / "print_format" / "change_order_form" / "change_order_form.json"
			).read_text()
		)["html"]
		used = set(re.findall(r"doc\.(\w+)", html))
		self.assertFalse(used - {f["fieldname"] for f in order["fields"]} - {"name"})


class IntegrationTestChangeOrder(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.flags.skip_required_qc = True
		cls.company = ensure_company()
		if not frappe.db.exists("Build Shop", SHOP):
			frappe.get_doc({"doctype": "Build Shop", "shop_name": SHOP, "inspection_prefix": "TCO"}).insert()
		for name, seq, final in ((STAGE, 10, 0), (FINAL, 20, 1)):
			if not frappe.db.exists("QC Stage", name):
				frappe.get_doc(
					{
						"doctype": "QC Stage",
						"stage_name": name,
						"sequence": seq,
						"shop": SHOP,
						"job_type": "Both",
						"is_required": 1,
						"is_final_release": final,
					}
				).insert()
		cls.users = {
			role: cls.user_with(role)
			for role in (
				"Projects Manager",
				"Sales Manager",
				"Sales User",
				"Senior Management",
				"Accounts User",
				"Quality Manager",
				"Production Manager",
				"Design Team",
			)
		}

	@classmethod
	def user_with(cls, role):
		email = f"_t_co_{frappe.scrub(role)}@example.com"
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": role,
					"send_welcome_email": 0,
					"roles": [{"role": role}],
				}
			).insert(ignore_permissions=True)
		return email

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Change Order Settings", "territory_manager_limit", 5000)
		for name in frappe.get_all("Change Order", pluck="name"):
			for child in ("Change Order Unit", "Change Order Closeout Step", "QC RFD Cost Line"):
				frappe.db.delete(child, {"parent": name})
			frappe.db.delete("Change Order", {"name": name})
		for wo in (WO, WO2):
			frappe.db.delete("QC Inspection", {"qc_unit": wo})
			frappe.db.delete("QC Change Order", {"parent": wo})
			if frappe.db.exists("QC Unit", wo):
				frappe.delete_doc("QC Unit", wo, force=1)
			frappe.get_doc(
				{
					"doctype": "QC Unit",
					"shop": SHOP,
					"product_type": "Other",
					"job_type": "New Build",
					"trulinx_work_order": wo,
					"model": "CO-TEST",
					"company": self.company,
					"customer_name": CUSTOMER,
					"customer_po": PO,
					"promised_date": "2027-01-15",
				}
			).insert()

	def tearDown(self):
		frappe.set_user("Administrator")

	def as_user(self, role, fn, *args, **kwargs):
		frappe.set_user(self.users[role])
		try:
			return fn(*args, **kwargs)
		finally:
			frappe.set_user("Administrator")

	def internal(self, **kw):
		return frappe.get_doc(
			{
				"doctype": "Change Order",
				"order_type": "Internal",
				"source": "Engineering & Design",
				"description": "Move the filter",
				"units": [{"qc_unit": WO, "affected_stages": STAGE}],
				**kw,
			}
		).insert()

	def customer(self, reviewed=True, value=1200, **kw):
		values = {
			"doctype": "Change Order",
			"order_type": "Customer",
			"customer_name": CUSTOMER,
			"customer_po": PO,
			"customer_id": "geo001",
			"description": "Add a second return filter",
			"units": [{"qc_unit": WO, "affected_stages": STAGE}],
		}
		if reviewed:
			values.update(
				requested_by="Pat Buyer",
				request_method="Email",
				review_results="Fits the return manifold; drawing and BOM change only.",
				risk_rating="Low",
				schedule_effect="Ship date moves one week.",
				revised_ship_date="2027-01-22",
			)
		if value:
			values["cost_lines"] = [{"description": "Materials", "amount": value}]
		return frappe.get_doc({**values, **kw}).insert()

	def row(self, unit=WO):
		return frappe.get_doc("QC Unit", unit).change_orders[0]

	def fake_accepted_inspection(self, unit=WO):
		name = f"_T-CO-INSP-{unit}"
		frappe.db.delete("QC Inspection", {"name": name})
		doc = frappe.new_doc("QC Inspection")
		doc.update({"qc_unit": unit, "stage": STAGE, "status": "Accepted", "docstatus": 1})
		doc.name = name
		doc.db_insert()
		return name

	def status(self, co):
		return frappe.db.get_value("Change Order", co.name, "status")

	# ------------------------------------------------------------ internal
	def test_internal_fills_unit_row_and_sends_stage_back(self):
		insp = self.fake_accepted_inspection()
		co = self.internal(impact_function=1)
		self.assertRegex(co.name, r"^CO-\d{4}-\d{3}$")
		row = self.row()
		self.assertEqual(
			(row.change_order, row.co_no, row.status, row.description, row.affected_stages),
			(co.name, co.name, "Pending", "Move the filter", STAGE),
		)
		self.assertEqual(open_change_orders(WO), [f"{co.name} (pending approval)"])
		with self.assertRaisesRegex(frappe.ValidationError, "Review Results.*Actions Required"):
			co_api.approve(co.name)
		co.reload()
		co.review_results = "Same element; no flow impact."
		co.actions_required = "Update drawing to Rev C."
		co.save()
		with self.assertRaises(frappe.PermissionError):
			self.as_user("Accounts User", co.reload().save)
		with self.assertRaisesRegex(frappe.ValidationError, "Only a"):
			self.as_user("Projects Manager", co_api.approve, co.name)
		self.assertEqual(self.as_user("Production Manager", co_api.approve, co.name), "Approved")
		row = self.row()
		self.assertEqual((row.status, row.approved_by), ("Approved", self.users["Production Manager"]))
		self.assertEqual(row.superseded_inspections, insp)
		co.reload()
		self.assertEqual(co.units[0].superseded_inspections, insp)
		self.assertEqual(open_change_orders(WO), [f"{co.name} (actions not complete)"])

		co.review_results = "Rewritten"
		with self.assertRaisesRegex(frappe.ValidationError, "set it back to Pending"):
			co.save()
		co.reload()
		co.units[0].affected_stages = None
		with self.assertRaisesRegex(frappe.ValidationError, "set it back to Pending"):
			co.save()
		co.reload()
		co.actions_complete = 1
		co.save()
		self.assertEqual(open_change_orders(WO), [])
		self.assertEqual(self.row().superseded_inspections, insp)  # kept by later saves

		co_api.set_back_to_pending(co.name, "Wrong rev")
		row = self.row()
		self.assertEqual((row.status, row.approved_by, row.superseded_inspections), ("Pending", None, None))

	def test_internal_design_safety_needs_three_signoffs(self):
		co = self.internal(
			impact_safety=1, review_results="Rating confirmed.", actions_required="Update settings sheet."
		)
		self.assertEqual(self.as_user("Quality Manager", co_api.approve, co.name), "Pending")
		self.assertEqual(self.as_user("Design Team", co_api.approve, co.name), "Pending")
		self.assertEqual(self.as_user("Production Manager", co_api.approve, co.name), "Approved")
		co.reload()
		self.assertEqual(
			(co.approval_quality_by, co.approval_design_by, co.approval_operations_by),
			(self.users["Quality Manager"], self.users["Design Team"], self.users["Production Manager"]),
		)

	def test_internal_cannot_be_customer_source(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Customer change order"):
			self.internal(source="Customer")

	def test_stamps_cannot_be_typed_in(self):
		co = self.customer(commercial_approved_by="Administrator", status="Approved")
		self.assertFalse(co.commercial_approved_by)
		self.assertEqual(co.status, "Pending")
		co.finance_reviewed_by = "Administrator"
		co.save()
		self.assertFalse(co.reload().finance_reviewed_by)
		co.status = "Approved"
		with self.assertRaisesRegex(frappe.ValidationError, "Use the buttons"):
			co.save()

	# ------------------------------------------------------------ the QC Unit only shows them
	def test_unit_table_is_read_only(self):
		co = self.internal()
		unit = frappe.get_doc("QC Unit", WO)
		unit.append("change_orders", {"co_no": "CO-X", "description": "Typed on the unit"})
		with self.assertRaisesRegex(frappe.ValidationError, "Open Change Orders"):
			unit.save()
		unit.reload()
		unit.change_orders = []
		with self.assertRaisesRegex(frappe.ValidationError, "Open Change Orders"):
			unit.save()
		unit.reload()
		unit.change_orders[0].update({"status": "Approved", "description": "Edited on the unit"})
		unit.save()
		row = self.row()
		self.assertEqual(
			(row.change_order, row.status, row.description), (co.name, "Pending", "Move the filter")
		)

	def test_open_unit_form_cannot_overwrite(self):
		unit = frappe.get_doc("QC Unit", WO)
		self.internal()
		with self.assertRaises(frappe.TimestampMismatchError):
			unit.save()

	def test_unknown_stage(self):
		with self.assertRaisesRegex(frappe.ValidationError, "not a QC stage"):
			self.internal(units=[{"qc_unit": WO, "affected_stages": "No Such Stage"}])

	def test_decided_change_order_is_kept(self):
		co = self.internal(review_results="OK")
		co_api.approve(co.name)
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc("Change Order", co.name)
		with self.assertRaises(frappe.ValidationError):
			frappe.delete_doc("QC Unit", WO)

	def test_unit_added_after_approval(self):
		insp = self.fake_accepted_inspection(WO2)
		co = self.internal(review_results="OK")
		co_api.approve(co.name)
		co.reload()
		co.append("units", {"qc_unit": WO2, "affected_stages": STAGE})
		with self.assertRaises(frappe.PermissionError):
			self.as_user("Projects Manager", co.save)
		co.reload()
		co.append("units", {"qc_unit": WO2, "affected_stages": STAGE})
		self.as_user("Quality Manager", co.save)
		row = self.row(WO2)
		self.assertEqual((row.status, row.superseded_inspections), ("Approved", insp))

	def test_unit_removed_on_change_order(self):
		co = self.internal(units=[{"qc_unit": WO}, {"qc_unit": WO2}])
		co.units = [r for r in co.units if r.qc_unit == WO]
		co.save()
		self.assertFalse(frappe.get_doc("QC Unit", WO2).change_orders)
		self.assertTrue(self.row().change_order)

	def test_copied_unit_is_on_the_same_change_orders(self):
		from hse.shop_qc.multi_unit import make_missing_units

		co = self.internal(review_results="OK")
		co_api.approve(co.name)
		stopped = self.internal()
		co_api.stop(stopped.name, "Cancelled", "Not needed")
		unit = frappe.get_doc("QC Unit", WO)
		unit.unit_qty, unit.unit_no = 2, 1
		unit.save()
		created = make_missing_units(unit)
		self.addCleanup(lambda: [frappe.delete_doc("QC Unit", n, force=1) for n in (*created, f"{WO}-1")])
		rows = frappe.get_doc("QC Unit", created[0]).change_orders
		self.assertEqual([(r.change_order, r.status) for r in rows], [(co.name, "Approved")])
		self.assertIn(created[0], [r.qc_unit for r in co.reload().units])

	def test_deviation_raises_change_order(self):
		"""QM-165 4.13.7, and its review and approval rules (ISO 9001 8.3.6)."""
		unit = frappe.get_doc("QC Unit", WO)
		unit.update(
			{
				"rfd_source": "Customer",
				"rfd_to": "Pat Buyer",
				"rfd_from": "PSIF",
				"rfd_description": "Use a 60 gal reservoir",
			}
		)
		unit.save()
		self.assertEqual(len(unit.change_orders), 1)
		co = frappe.get_doc("Change Order", unit.change_orders[0].change_order)
		self.assertEqual(
			(co.order_type, co.source, co.raised_from, co.co_no, co.requested_by),
			("Internal", "Customer", co_api.DEVIATION, unit.rfd_number, "Pat Buyer"),
		)
		self.assertEqual(unit.rfd_change_order, unit.rfd_number)
		unit.rfd_description = "Use an 80 gal reservoir"
		unit.save()  # the same form saves again with no conflict
		co.reload()
		self.assertEqual(co.description, "Use an 80 gal reservoir")
		self.assertEqual(len(unit.change_orders), 1)
		co.update({"impact_function": 1, "review_results": "Frame and lifting lugs re-checked."})
		co.save()
		with self.assertRaisesRegex(frappe.ValidationError, "Actions Required.*Approval Reference"):
			co_api.approve(co.name)
		co.reload()
		co.update({"actions_required": "Update drawing", "approval_reference": "Signed RFD"})
		co.save()
		co_api.approve(co.name)
		unit.reload()
		unit.rfd_description = "Changed after approval"
		unit.save()
		self.assertEqual(co.reload().description, "Use an 80 gal reservoir")

	def test_rows_entered_on_units_are_converted(self):
		"""The patch keeps the number, status and stamps of change orders typed on a QC Unit."""
		year = today()[:4]
		base = {"doctype": "QC Change Order", "parenttype": "QC Unit", "parentfield": "change_orders"}
		for i, row in enumerate(
			(
				{"co_no": f"CO-{year}-001", "source": "Production", "status": "Approved", "parent": WO},
				{"co_no": "BOM-01", "source": "Engineering & Design", "status": "Pending", "parent": WO},
				{"co_no": "Rev 2", "source": "Customer", "status": "Approved", "parent": WO},
			),
			1,
		):
			frappe.get_doc(
				{
					**base,
					"idx": i,
					"co_date": today(),
					"description": f"Row {i}",
					"approved_by": "Administrator" if row["status"] == "Approved" else None,
					"approved_on": "2026-12-01 08:00:00" if row["status"] == "Approved" else None,
					**row,
				}
			).db_insert()
		self.assertEqual(self.internal(units=[]).name, f"CO-{year}-002")  # typed numbers are not reused
		change_orders_from_qc_units.execute()
		rows = frappe.get_doc("QC Unit", WO).change_orders
		cos = [frappe.get_doc("Change Order", r.change_order) for r in rows]
		self.assertEqual([c.co_no for c in cos], [f"CO-{year}-001", "BOM-01", "Rev 2"])
		self.assertEqual(cos[0].name, f"CO-{year}-001")
		self.assertEqual([c.status for c in cos], ["Approved", "Pending", "Closed"])
		self.assertEqual([c.order_type for c in cos], ["Internal", "Internal", "Customer"])
		self.assertEqual(cos[1].raised_from, co_api.MISSING_PART)
		self.assertEqual(str(cos[0].approved_on), "2026-12-01 08:00:00")
		change_orders_from_qc_units.execute()  # nothing left to do
		self.assertEqual(frappe.db.count("Change Order"), 4)
		cos[1].review_results = "BOM corrected"
		cos[1].save()
		co_api.approve(cos[1].name)
		self.assertEqual(frappe.get_doc("QC Unit", WO).change_orders[1].status, "Approved")
		frappe.get_doc("QC Unit", WO).save()

	# ------------------------------------------------------------ customer (MAN-103)
	def test_customer_full_flow(self):
		insp = self.fake_accepted_inspection()
		co = self.customer()
		self.assertEqual(co.customer_co_no, "C1")
		self.assertEqual(co.form_file_name, "GEO001_T-PO-9_C1_CO.pdf")
		self.assertEqual((co.change_value, co.approval_level), (1200, "Territory Manager"))
		self.assertEqual(str(co.current_ship_date), "2027-01-15")
		self.assertEqual(self.row().customer_reference, f"{PO} C1")

		with self.assertRaisesRegex(frappe.ValidationError, "Finance review"):
			self.as_user("Sales Manager", co_api.approve, co.name, "Commercial")
		self.as_user("Accounts User", co_api.finance_review, co.name)
		with self.assertRaises(frappe.PermissionError):
			self.as_user("Projects Manager", co_api.approve, co.name, "Commercial")
		self.assertEqual(
			self.as_user("Sales Manager", co_api.approve, co.name, "Commercial"), "Pending"
		)  # a QC Unit is affected: QM-165 approval still needed
		self.assertEqual(
			self.as_user("Quality Manager", co_api.approve, co.name, "Technical"), "Awaiting Customer"
		)
		row = self.row()
		self.assertEqual((row.status, row.superseded_inspections), ("Pending", None))
		self.assertEqual(open_change_orders(WO), [f"{co.name} (awaiting customer acceptance)"])

		co.reload()
		co.cost_lines[0].amount = 900
		with self.assertRaisesRegex(frappe.ValidationError, "set it back to Pending"):
			co.save()

		respond = dict(response="Accepted", contact="Pat Buyer", date=today())
		with self.assertRaisesRegex(frappe.ValidationError, "in writing"):
			self.as_user("Sales User", co_api.record_customer_response, co.name, **respond)
		respond.update(method="Revised PO", reference="PO rev 2")
		with self.assertRaisesRegex(frappe.ValidationError, "future"):
			self.as_user(
				"Sales User",
				co_api.record_customer_response,
				co.name,
				**{**respond, "date": add_days(today(), 1)},
			)
		self.as_user("Sales User", co_api.record_customer_response, co.name, **respond)
		row = self.row()
		self.assertEqual(
			(row.status, row.approval_reference, row.superseded_inspections, row.approved_by),
			("Approved", "PO rev 2", insp, self.users["Quality Manager"]),
		)

		with self.assertRaisesRegex(frappe.ValidationError, "Finish these"):
			self.as_user("Sales User", co_api.close, co.name)
		co.reload()
		self.assertEqual(len(co.closeout_steps), 7)
		for step in co.closeout_steps:
			step.status = "Done" if step.status == "Open" else step.status
		co.save()
		self.assertEqual(co.closeout_steps[0].done_by, "Administrator")
		self.assertEqual(self.as_user("Sales User", co_api.close, co.name), "Closed")
		row = self.row()
		self.assertEqual((row.status, row.superseded_inspections), ("Approved", insp))

	def test_customer_decline_leaves_order_as_is(self):
		insp = self.fake_accepted_inspection()
		co = self.customer(value=0)
		co_api.approve(co.name, "Commercial")
		co_api.approve(co.name, "Technical")
		co_api.record_customer_response(co.name, "Declined", "Pat Buyer", today())
		row = self.row()
		self.assertEqual((self.status(co), row.status), ("Declined", "Rejected"))
		self.assertFalse(row.superseded_inspections)
		self.assertTrue(insp)
		self.assertEqual(open_change_orders(WO), [])

	def test_approval_level(self):
		self.assertEqual(self.customer(value=0).approval_level, "Project Manager")
		self.assertEqual(self.customer(value=5000).approval_level, "Territory Manager")
		self.assertEqual(self.customer(value=-5000.01).approval_level, "Senior Management")
		self.assertEqual(self.customer(value=0, risk_rating="High").approval_level, "Senior Management")
		frappe.db.set_single_value("Change Order Settings", "territory_manager_limit", 0)
		co = self.customer(value=10)
		self.assertEqual(co.approval_level, "Senior Management")
		self.assertEqual(co.customer_co_no, "C5")

	def test_change_after_approval_clears_it(self):
		co = self.customer()
		co_api.finance_review(co.name)
		co_api.approve(co.name, "Commercial")
		co.reload()
		co.schedule_effect = "Two weeks"
		co.save()
		self.assertFalse(co.commercial_approved_by)
		self.assertTrue(co.finance_reviewed_by)  # the price did not change
		co.cost_lines[0].amount = 1500
		co.save()
		self.assertFalse(co.finance_reviewed_by)

	def test_customer_review_gaps(self):
		co = self.customer(reviewed=False, value=0, request_method="Verbal", wip_affected=1)
		with self.assertRaisesRegex(
			frappe.ValidationError, "Requested By.*Verbal Request.*Review Results.*Risk.*Schedule.*Hold"
		):
			co_api.approve(co.name, "Commercial")

	def test_customer_order_without_units(self):
		"""Field / service work: no QC Unit, so only the commercial approval applies."""
		co = self.customer(units=[], value=0)
		self.assertEqual(
			self.as_user("Projects Manager", co_api.approve, co.name, "Commercial"), "Awaiting Customer"
		)
		co_api.record_customer_response(co.name, "Accepted", "Pat", today(), "Confirming Email", "Email 1/4")
		co.reload()
		co.append("units", {"qc_unit": WO})  # it has no Quality / Production approval
		with self.assertRaisesRegex(frappe.ValidationError, "set it back to Pending"):
			co.save()

	def test_administrative_change(self):
		co = self.customer(
			reviewed=False, value=0, administrative=1, requested_by="Pat", request_method="Email"
		)
		with self.assertRaisesRegex(frappe.ValidationError, "Approval Reference"):
			co_api.approve(co.name, "Commercial")
		co.reload()
		co.approval_reference = "Email 12/29"
		co.save()
		self.assertEqual(self.as_user("Projects Manager", co_api.approve, co.name, "Commercial"), "Approved")
		self.assertEqual(
			frappe.db.get_value("Change Order", co.name, "commercial_approved_by"),
			self.users["Projects Manager"],
		)
		self.assertEqual(self.row().status, "Approved")
		costly = self.customer(administrative=1, approval_reference="Email")
		with self.assertRaisesRegex(frappe.ValidationError, "not an Administrative Change"):
			co_api.approve(costly.name, "Commercial")

	# ------------------------------------------------------------ register and print
	def test_register_and_print(self):
		from hse.change_orders.report.change_order_register.change_order_register import execute

		internal, field = self.internal(), self.customer(units=[], print_internal_review=1)
		_cols, data = execute({"only_open": 1})
		found = {r.change_order: r for r in data}
		self.assertEqual(found[internal.name].qc_unit, WO)
		self.assertIsNone(found[field.name].get("qc_unit"))
		self.assertEqual(found[field.name].change_value, 1200)
		self.assertEqual({r.order_type for r in execute({"order_type": "Internal"})[1]}, {"Internal"})
		for co, title in ((internal, "Internal Change Order"), (field, "Internal Review")):
			html = frappe.get_print("Change Order", co.name, "Change Order Form")
			self.assertIn(title, html)
			self.assertIn(co.name, html)

	def test_delete_unit_with_open_change_order(self):
		co = self.internal()
		frappe.delete_doc("QC Unit", WO)
		self.assertFalse(co.reload().units)
