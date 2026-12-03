# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase

from hse.quality_metrics.actions import action_row, has_action, open_actions, prepare_actions, unassigned
from hse.quality_metrics.doctype.approved_supplier.approved_supplier import otd_score, risk_category
from hse.quality_metrics.supplier_links import get_supplier_actions

PROC = "_Test Quality Metrics Procedure"


class UnitTestApprovedSupplier(UnitTestCase):
	def test_otd_score_matches_the_qm145_sheet(self):
		# Vendor OTD % and On Time Delivery score pairs taken from the QM-145 sheet
		for pct, score in (
			(97.1, 5),
			(82.6, 5),
			(63.2, 3),
			(60, 2),
			(53.6, 2),
			(50, 1),
			(40.2, 1),
			(38.2, 0),
			(0, 0),
		):
			self.assertEqual(otd_score(pct), score, pct)
		self.assertEqual(otd_score(75), 4)

	def test_risk_category(self):
		self.assertEqual(risk_category(10), "LOW")
		self.assertEqual(risk_category(15), "LOW")
		self.assertEqual(risk_category(8), "MEDIUM")
		self.assertEqual(risk_category(6), "HIGH")
		self.assertEqual(risk_category(0), "HIGH")

	def test_action_rows(self):
		rows = [
			frappe._dict(idx=1, title=" Add SPC ", responsible_party="QE", date_done="2026-01-05"),
			frappe._dict(idx=2, title="Train operators", assigned_to=None, responsible_party=""),
		]
		prepare_actions(rows, "Corrective Action", "Actions")
		self.assertEqual(rows[0].title, "Add SPC")
		self.assertEqual({r.action_type for r in rows}, {"Corrective Action"})
		self.assertEqual([r.idx for r in unassigned(rows)], [2])
		self.assertEqual([r.idx for r in open_actions(rows)], [2])
		self.assertTrue(has_action(rows, "Corrective Action"))
		self.assertFalse(has_action(rows, "Preventive Action"))
		bad = [frappe._dict(idx=1, title="X", date_done="2026-01-05", date_verify="2026-01-01")]
		self.assertRaises(frappe.ValidationError, prepare_actions, bad, "Corrective Action", "Actions")
		row = action_row("<p>Add torque step</p><p>to every traveler</p>", "Corrective Action")
		self.assertEqual(row["title"], "Add torque step")
		self.assertIn("to every traveler", row["task_description"])
		self.assertIsNone(action_row("<p> </p>", "Corrective Action"))


class IntegrationTestApprovedSupplier(IntegrationTestCase):
	def setUp(self):
		if not frappe.db.exists("Quality Procedure", PROC):
			frappe.get_doc({"doctype": "Quality Procedure", "quality_procedure_name": PROC}).insert()
		name = f"_Test ASL {frappe.generate_hash(length=6)}"
		self.asl = frappe.get_doc(
			{
				"doctype": "Approved Supplier",
				"supplier_name": name,
				"tier": "Key",
				"status": "Approved",
				"crit_oem": 1,
				"quality_score": 5,
				"vendor_otd_pct": 83.3,
			}
		).insert()

	def test_scores_dates_and_tier(self):
		asl = self.asl
		self.assertEqual((asl.otd_score, asl.total_score, asl.risk_category), (5, 10, "LOW"))
		self.assertTrue(asl.approval_date)
		self.assertTrue(asl.next_review_date)  # Key: a year after approval
		asl.tier = "Miscellaneous"
		asl.save()
		self.assertFalse(asl.crit_oem)  # Key criteria apply to Key suppliers only
		asl.quality_score = 6
		self.assertRaises(frappe.ValidationError, asl.save)

	def test_restricting_needs_a_reason(self):
		self.asl.status = "Restricted"
		self.assertRaises(frappe.ValidationError, self.asl.save)
		self.asl.reload()
		self.asl.update({"status": "Restricted", "status_reason": "Repeat late deliveries"})
		self.asl.save()  # as Administrator, a Quality role

	def test_scar_and_spar_link_and_counts(self):
		def raise_action(kind):
			return frappe.get_doc(
				{
					"doctype": "Nonconformance Report",
					"subject": f"_Test ASL {kind}",
					"procedure": PROC,
					"status": "Open",
					"severity": "Low",
					"scar_required": 1,
					"scar_type": kind,
					"scar_no": f"_T-{frappe.generate_hash(length=8)}",
					"scar_supplier_name": self.asl.supplier_name,  # found by name
				}
			).insert()

		scar = raise_action("Corrective (SCAR)")
		spar = raise_action("Preventive (SPAR)")
		self.assertEqual(scar.scar_approved_supplier, self.asl.name)
		self.assertEqual(spar.scar_approved_supplier, self.asl.name)
		self.asl.reload()
		self.assertEqual(
			(self.asl.open_ncr_count, self.asl.open_scar_count, self.asl.open_spar_count), (2, 1, 1)
		)
		actions = get_supplier_actions(self.asl.name)["actions"]
		self.assertEqual(sorted(a["type"] for a in actions), ["SCAR", "SPAR"])
		frappe.db.set_value("Nonconformance Report", spar.name, "scar_status", "Cancelled")
		spar.reload()
		spar.save()
		self.asl.reload()
		self.assertEqual(self.asl.open_spar_count, 0)
		frappe.delete_doc("Nonconformance Report", scar.name, force=1)
		self.asl.reload()
		self.assertEqual((self.asl.open_ncr_count, self.asl.open_scar_count), (1, 0))
