# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

from datetime import date, timedelta

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase
from frappe.utils import getdate, now_datetime

from hse.quality_metrics.metrics import (
	AT_LEAST,
	AT_MOST,
	FAILED,
	OPEN,
	PASSED,
	RECORD_ONLY,
	calculate,
	evaluate,
	fpy_summary,
	get_review_period,
	target_text,
)
from hse.testing_fixtures import ensure_company, ensure_gender

PROC = "_Test Quality Metrics Procedure"
CAPA_ACTION = {
	"title": "Add torque step",
	"action_type": "Corrective Action",
	"assigned_to": "Administrator",
	"date_done": "2026-10-18",
}
GOAL = "_Test NC Metrics Goal"


class UnitTestQualityMetrics(UnitTestCase):
	def test_business_hours_skip_weekends(self):
		from datetime import datetime

		from hse.quality_metrics.metrics import business_hours_between

		fri, mon = datetime(2026, 11, 20, 9, 0), datetime(2026, 11, 23, 9, 0)
		self.assertEqual(business_hours_between(fri, mon), 24.0)  # Friday 09:00 to midnight + Monday
		self.assertEqual(business_hours_between(mon, fri), 0.0)
		self.assertEqual(business_hours_between(fri, datetime(2026, 11, 24, 9, 0)), 48.0)

	def test_monthly_period_is_previous_month(self):
		self.assertEqual(get_review_period("Monthly", "2026-10-01"), (date(2026, 9, 1), date(2026, 9, 30)))
		self.assertEqual(get_review_period(None, "2026-03-15"), (date(2026, 2, 1), date(2026, 2, 28)))

	def test_weekly_period_is_previous_mon_to_sun(self):
		# 2026-10-01 is a Thursday
		self.assertEqual(get_review_period("Weekly", "2026-10-01"), (date(2026, 9, 21), date(2026, 9, 27)))

	def test_quarterly_and_daily(self):
		self.assertEqual(get_review_period("Quarterly", "2026-10-01"), (date(2026, 7, 1), date(2026, 9, 30)))
		self.assertEqual(get_review_period("Daily", "2026-10-01"), (date(2026, 9, 30), date(2026, 9, 30)))

	def test_evaluate(self):
		self.assertEqual(evaluate(92, AT_LEAST, 90), PASSED)
		self.assertEqual(evaluate(88, AT_LEAST, 90), FAILED)
		self.assertEqual(evaluate(0, AT_MOST, 0), PASSED)
		self.assertEqual(evaluate(1, AT_MOST, 0), FAILED)
		self.assertEqual(evaluate(None, AT_LEAST, 90), OPEN)
		self.assertEqual(evaluate(None, RECORD_ONLY, 0), PASSED)

	def test_target_text(self):
		self.assertEqual(target_text(AT_LEAST, 90, "Percent"), "≥ 90%")
		self.assertEqual(target_text(AT_MOST, 14, "Day"), "≤ 14 Day")
		self.assertEqual(target_text(AT_MOST, 0, "Nos"), "≤ 0")


class UnitTestStageFirstPassYield(UnitTestCase):
	def test_fpy_summary(self):
		rows = [
			frappe._dict(name="A", status="Accepted"),
			frappe._dict(name="B", status="Rejected"),
			frappe._dict(name="C", status="Accepted"),
			frappe._dict(name="D", status="Accepted"),
		]
		self.assertEqual(fpy_summary(rows), (3, 4, ["B"]))

	def test_stage_metric_needs_a_stage(self):
		value, detail = calculate("qc_stage_first_pass_yield", "2026-10-01", "2026-10-31")
		self.assertIsNone(value)
		self.assertIn("QC Stage", detail)


class IntegrationTestStageFpyGoals(IntegrationTestCase):
	STAGE = "_Test FPY Stage"

	def setUp(self):
		if not frappe.db.exists("QC Stage", self.STAGE):
			frappe.get_doc(
				{"doctype": "QC Stage", "stage_name": self.STAGE, "sequence": 999, "job_type": "Both"}
			).insert()

	def test_goal_per_shop_and_review_copies_stage(self):
		from hse.quality_metrics.events import create_stage_fpy_goals

		goal_name = "First Pass Yield by Stage - General"
		if frappe.db.exists("Quality Goal", goal_name):
			frappe.delete_doc("Quality Goal", goal_name, force=1)
		result = create_stage_fpy_goals(target=95, frequency="Monthly")
		self.assertIn(goal_name, result["created"])
		goal = frappe.get_doc("Quality Goal", goal_name)
		row = next(o for o in goal.objectives if o.qc_stage == self.STAGE)
		self.assertEqual(row.hse_metric, "qc_stage_first_pass_yield")
		self.assertEqual(row.target_operator, AT_LEAST)
		self.assertIn(self.STAGE, row.objective)
		self.assertEqual(row.target, "≥ 95%")

		# Running again adds nothing
		again = create_stage_fpy_goals(target=95, frequency="Monthly")
		self.assertNotIn(goal_name, again["created"] + again["updated"])

		review = frappe.get_doc(
			{
				"doctype": "Quality Review",
				"goal": goal_name,
				"date": "2026-10-01",
				"period_start": "2001-01-01",
				"period_end": "2001-01-31",
			}
		).insert()
		rrow = next(r for r in review.reviews if r.qc_stage == self.STAGE)
		self.assertEqual(rrow.hse_metric, "qc_stage_first_pass_yield")
		self.assertIn("No first inspections", rrow.metric_detail)
		self.assertEqual(rrow.status, OPEN)

	def test_stage_row_requires_stage(self):
		goal = frappe.get_doc(
			{
				"doctype": "Quality Goal",
				"goal": "_Test FPY Missing Stage",
				"frequency": "None",
				"objectives": [{"hse_metric": "qc_stage_first_pass_yield", "target_operator": AT_LEAST}],
			}
		)
		self.assertRaises(frappe.ValidationError, goal.insert)


class IntegrationTestQualityMetrics(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Quality Procedure", PROC):
			frappe.get_doc({"doctype": "Quality Procedure", "quality_procedure_name": PROC}).insert()
		company = ensure_company()
		cls.employee = frappe.db.get_value("Employee", {"status": "Active", "company": company}, "name")
		if not cls.employee:
			cls.employee = (
				frappe.get_doc(
					{
						"doctype": "Employee",
						"first_name": "_Test CAPA Owner",
						"gender": ensure_gender(),
						"date_of_birth": "1990-01-01",
						"date_of_joining": "2020-01-01",
						"company": company,
						"status": "Active",
					}
				)
				.insert()
				.name
			)

	def make_nc(self, severity="Critical", days_old=0, status="Open"):
		nc = frappe.get_doc(
			{
				"doctype": "Nonconformance Report",
				"subject": f"_Test metrics NC {frappe.generate_hash(length=6)}",
				"procedure": PROC,
				"status": "Open",
				"severity": severity,
			}
		).insert()
		if days_old:
			frappe.db.set_value(
				"Nonconformance Report",
				nc.name,
				"creation",
				now_datetime() - timedelta(days=days_old),
				update_modified=False,
			)
		if status != "Open":
			nc.reload()
			nc.status = status
			if status == "Resolved":
				nc.update(
					{
						"disposition": "Rework to Specification",
						"quality_verification": "Accept",
						"auth_quality_manager": self.employee,
						"auth_operations_manager": self.employee,  # QM-165 A.6
					}
				)
			nc.save()
		return nc

	def test_ncr_header_defaults_and_closure_rules(self):
		nc = self.make_nc(severity="Low")
		self.assertTrue(nc.ncr_date)
		self.assertEqual(nc.initiator, frappe.session.user)
		nc.status = "Resolved"
		self.assertRaises(frappe.ValidationError, nc.save)  # no disposition or QA acceptance
		nc.reload()
		nc.update({"status": "Resolved", "disposition": "Use As-Is", "quality_verification": "Accept"})
		self.assertRaises(frappe.ValidationError, nc.save)  # customer approval required
		nc.reload()
		nc.update(
			{
				"status": "Resolved",
				"disposition": "Repair",
				"auth_customer": "J. Buyer",
				"quality_verification": "Reject",
			}
		)
		self.assertRaises(frappe.ValidationError, nc.save)  # QA rejected the correction
		nc.reload()
		nc.update({"status": "Resolved", "disposition": "Other", "quality_verification": "Accept"})
		self.assertRaises(frappe.ValidationError, nc.save)  # Other needs a description
		nc.reload()
		nc.update(
			{
				"status": "Resolved",
				"disposition": "Other",
				"disposition_other": "Return to customer",
				"quality_verification": "Accept",
			}
		)
		self.assertRaises(frappe.ValidationError, nc.save)  # QM-400 8.7.2 d: no deciding authority
		nc.reload()
		nc.update(
			{
				"status": "Resolved",
				"disposition": "Other",
				"disposition_other": "Return to customer",
				"quality_verification": "Accept",
				"auth_quality_manager": self.employee,
			}
		)
		# QM-165 A.6: Other needs customer approval unless the Quality Manager records why not.
		self.assertRaisesRegex(frappe.ValidationError, "Customer", nc.save)
		nc.reload()
		nc.update(
			{
				"status": "Resolved",
				"disposition": "Other",
				"disposition_other": "Return to customer",
				"customer_approval_waived_reason": "Customer's own part, returned unchanged at their request",
				"quality_verification": "Accept",
				"auth_quality_manager": self.employee,
			}
		)
		nc.save()
		self.assertEqual(nc.status, "Resolved")
		self.assertTrue(nc.ncr_due_date)
		nc.lot_qty, nc.reject_qty = 2, 3
		self.assertRaises(frappe.ValidationError, nc.save)

	def test_disposition_table(self):
		"""QM-165 A.6: who authorizes each disposition and what else it needs before it closes."""
		from hse.quality_metrics import dispositions

		nc = self.make_nc(severity="Low")
		base = {"status": "Resolved", "quality_verification": "Accept", "auth_quality_manager": self.employee}
		cases = (
			("Rework to Specification", {}, "Operations Manager"),
			("Return to Supplier", {"auth_operations_manager": self.employee}, "Purchasing"),
			("Return to Supplier", {"auth_purchasing": self.employee}, "Vendor RA Number"),
			("Scrap and Remake", {"auth_operations_manager": self.employee}, "Scrap Record"),
			(
				"Use As-Is",
				{"auth_operations_manager": self.employee, "auth_customer": "J. Buyer"},
				"Project Manager",
			),
		)
		for disposition, extra, expected in cases:
			nc.reload()
			nc.update({**base, "disposition": disposition, **extra})
			with self.assertRaisesRegex(frappe.ValidationError, expected, msg=disposition):
				nc.save()
		nc.reload()
		nc.update(
			{
				**base,
				"disposition": "Return to Supplier",
				"auth_purchasing": self.employee,
				"vendor_ra_number": "MAT005-1234",
			}
		)
		nc.save()
		self.assertEqual(nc.status, "Resolved")
		# Scrap and Remake needs the customer only when it affects them.
		doc = frappe._dict(record_type="NCR", disposition="Scrap and Remake", crit_customer_safety=0)
		self.assertFalse(dispositions.customer_approval_required(doc))
		doc.crit_customer_safety = 1
		self.assertTrue(dispositions.customer_approval_required(doc))
		# Asset and housekeeping findings keep the QM-104 form rule.
		self.assertFalse(
			dispositions.customer_approval_required(frappe._dict(disposition="Other", asset_inspection="X"))
		)

	def test_capa_numbering_due_dates_and_closure(self):
		from frappe.utils import add_days, getdate

		other = self.make_nc(severity="Low")
		nc = self.make_nc(severity="Low")
		nc.update(
			{
				"details": "<p>Ground lug loose</p>",
				"capa_required": 1,
				"capa_no": f"_T-CAPA-{frappe.generate_hash(length=6)}",
				"capa_initiated_date": "2026-10-01",
				"capa_related_ncrs": [{"non_conformance": other.name}],
			}
		)
		nc.save()
		self.assertTrue(nc.capa_no.startswith("_T-CAPA-"))
		auto = self.make_nc(severity="Low")
		auto.capa_required = 1
		auto.save()  # a blank CAPA # is assigned
		self.assertRegex(auto.capa_no, rf"^CAPA-{getdate(auto.capa_initiated_date).year}-\d{{3}}$")
		# log numbers are unique across NCRs
		other.reload()
		other.update({"capa_required": 1, "capa_no": nc.capa_no})
		self.assertRaises(frappe.ValidationError, other.save)
		other.reload()
		ncr_no = f"_T-NCR-{frappe.generate_hash(length=6)}"
		frappe.db.set_value("Nonconformance Report", nc.name, "ncr_no", ncr_no, update_modified=False)
		other.ncr_no = f" {ncr_no} "
		self.assertRaises(frappe.ValidationError, other.save)
		other.reload()
		self.assertEqual(nc.capa_status, "Open")
		self.assertEqual(nc.capa_source, "NCR Trend")
		self.assertEqual(nc.capa_scar_reference, nc.capa_no)
		self.assertIn("Ground lug loose", nc.capa_finding)
		self.assertEqual(nc.why_problem, nc.subject)
		self.assertEqual(getdate(nc.capa_containment_due), getdate("2026-10-08"))
		self.assertEqual(getdate(nc.capa_correction_due), getdate("2026-10-31"))
		self.assertEqual(getdate(nc.capa_closure_due), getdate("2026-11-30"))
		# an extension needs an approver and a justification, and moves correction and closure
		nc.capa_extended_until = "2026-12-15"
		self.assertRaises(frappe.ValidationError, nc.save)
		nc.reload()
		nc.update(
			{
				"capa_extended_until": "2026-12-15",
				"capa_extension_approved_by": self.employee,
				"capa_extension_justification": "Supplier lead time",
			}
		)
		nc.save()
		self.assertEqual(getdate(nc.capa_closure_due), getdate("2026-12-15"))
		# closing needs the whys, root cause, corrective action and an Effective verification
		nc.capa_status = "Closed"
		self.assertRaises(frappe.ValidationError, nc.save)
		nc.reload()
		nc.update(
			{
				"capa_status": "Closed",
				"why_1": "Lug not torqued",
				"why_2": "Torque step missing from traveler",
				"capa_actions": [dict(CAPA_ACTION)],
				"capa_quality_verification": "Not Effective",
				"capa_verified_by": self.employee,
				"capa_verification_date": add_days("2026-10-01", 20),
				"capa_closed_by": self.employee,
			}
		)
		self.assertRaises(frappe.ValidationError, nc.save)
		nc.reload()
		nc.update(
			{
				"capa_status": "Closed",
				"why_1": "Lug not torqued",
				"why_2": "Torque step missing from traveler",
				"capa_actions": [dict(CAPA_ACTION)],
				"capa_quality_verification": "Effective",
				"capa_verified_by": self.employee,
				"capa_verification_date": add_days("2026-10-01", 20),
				"capa_closed_by": self.employee,
			}
		)
		self.assertRaises(frappe.ValidationError, nc.save)  # completion dates required
		closing = {
			k: nc.get(k)
			for k in (
				"capa_status",
				"why_1",
				"why_2",
				"capa_quality_verification",
				"capa_verified_by",
				"capa_verification_date",
				"capa_closed_by",
			)
		}
		closing["capa_actions"] = [dict(CAPA_ACTION)]
		nc.reload()
		nc.update(closing)
		nc.update({"capa_containment_done": "2026-10-05", "capa_correction_done": "2026-10-18"})
		self.assertRaises(frappe.ValidationError, nc.save)  # verified before the run-in period
		nc.reload()
		nc.update(closing)
		nc.update(
			{
				"capa_containment_done": "2026-10-05",
				"capa_correction_done": "2026-10-18",
				"capa_verification_date": "2026-11-20",
			}
		)
		self.assertRaises(frappe.ValidationError, nc.save)  # lessons learned and risk review missing
		nc.reload()
		nc.update(closing)
		nc.update(
			{
				"capa_containment_done": "2026-10-05",
				"capa_correction_done": "2026-10-18",
				"capa_verification_date": "2026-11-20",
				"capa_lessons_learned": "<p>Torque steps belong on every traveler</p>",
				"capa_risk_review_note": "Assembly risk matrix already covers loose terminations",
			}
		)
		nc.save()
		self.assertEqual(str(nc.capa_effectiveness_due), "2026-11-17")
		self.assertEqual(nc.capa_status, "Closed")
		self.assertEqual(nc.capa_root_cause, "Torque step missing from traveler")
		self.assertTrue(nc.capa_closure_date)
		# a CAPA cannot list its own NCR as related
		nc.append("capa_related_ncrs", {"non_conformance": nc.name})
		self.assertRaises(frappe.ValidationError, nc.save)

	def test_resolved_ncr_is_locked_and_quality_only_fields(self):
		nc = self.make_nc(severity="High", status="Resolved")
		user = "test-qms-employee@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": user,
					"first_name": "QMS Employee",
					"send_welcome_email": 0,
					"roles": [{"role": "Employee"}],
				}
			).insert()
		other = self.make_nc(severity="Low")
		# The rules are role checks in validate, so permission checks are bypassed here: the
		# test user only needs the Employee role, not an employee record behind it.
		frappe.set_user(user)
		try:
			doc = frappe.get_doc("Nonconformance Report", nc.name)
			doc.details = "<p>Edited after closure</p>"
			with self.assertRaises(frappe.ValidationError):
				doc.save(ignore_permissions=True)  # locked while resolved
			doc.reload()
			doc.status = "Open"
			doc.reopen_reason = "Customer reported recurrence"
			with self.assertRaises(frappe.ValidationError):
				doc.save(ignore_permissions=True)  # only Quality reopens
			other = frappe.get_doc("Nonconformance Report", other.name)
			other.quality_verification = "Accept"
			with self.assertRaises(frappe.ValidationError):
				other.save(ignore_permissions=True)  # QA verification is Quality's
		finally:
			frappe.set_user("Administrator")
		doc = frappe.get_doc("Nonconformance Report", nc.name)
		doc.status = "Open"
		self.assertRaises(frappe.ValidationError, doc.save)  # a reason is required
		doc.reload()
		doc.update({"status": "Open", "reopen_reason": "Customer reported recurrence"})
		doc.save()
		self.assertEqual(doc.status, "Open")
		self.assertFalse(frappe.has_permission("Nonconformance Report", "delete", doc, user=user))

	def test_customer_ncr_needs_notification_and_acknowledgment(self):
		nc = self.make_nc(severity="Medium")
		nc.update(
			{
				"source": "Customer",
				"status": "Resolved",
				"disposition": "Rework to Specification",
				"quality_verification": "Accept",
				"auth_quality_manager": self.employee,
				"auth_operations_manager": self.employee,
			}
		)
		self.assertRaises(frappe.ValidationError, nc.save)
		nc.reload()
		nc.update(
			{
				"source": "Customer",
				"status": "Resolved",
				"disposition": "Use As-Is",
				"auth_customer": "J. Buyer",
				"quality_verification": "Accept",
				"auth_quality_manager": self.employee,
				"auth_operations_manager": self.employee,
				"auth_project_manager": self.employee,
				"complaint_received_on": "2026-11-02 09:00:00",
				"complaint_acknowledged_on": "2026-11-03 10:00:00",
				"customer_notified_on": "2026-11-03",
			}
		)
		self.assertRaises(frappe.ValidationError, nc.save)  # concession attachment for Use As-Is
		nc.reload()
		nc.update(
			{
				"source": "Customer",
				"status": "Resolved",
				"disposition": "Rework to Specification",
				"quality_verification": "Accept",
				"auth_quality_manager": self.employee,
				"auth_operations_manager": self.employee,
				"complaint_received_on": "2026-11-02 09:00:00",
				"complaint_acknowledged_on": "2026-11-03 10:00:00",
				"customer_notified_on": "2026-11-03",
			}
		)
		nc.save()
		self.assertEqual(nc.status, "Resolved")

	def test_scar_numbering_defaults_and_approval(self):
		nc = self.make_nc(severity="Low")
		nc.update({"lot_qty": 10, "reject_qty": 3, "drawing_no": "D-100 Rev B", "details": "Burr on bore"})
		nc.scar_required = 1
		self.assertRaises(frappe.ValidationError, nc.save)  # supplier name required
		nc.reload()
		nc.update({"lot_qty": 10, "reject_qty": 3, "drawing_no": "D-100 Rev B", "details": "Burr on bore"})
		nc.update({"scar_required": 1, "scar_supplier_name": "_Test Supplier Co"})
		nc.save()
		year = getdate(nc.scar_issued_date).year
		self.assertRegex(nc.scar_no, rf"^SCAR-{year}-\d{{3}}$")  # numbered on save
		scar_no = nc.scar_no
		self.assertEqual(nc.scar_status, "Issued")
		self.assertTrue(nc.scar_issued_date)
		self.assertEqual(nc.scar_qty_received, 10)
		self.assertEqual(nc.scar_qty_rejected, 3)
		self.assertEqual(nc.scar_drawing_rev, "D-100 Rev B")
		self.assertIn("Burr on bore", nc.scar_discrepancy)

		nxt = self.make_nc(severity="Low")
		nxt.update({"scar_required": 1, "scar_supplier_name": "_Test Supplier Co"})
		nxt.save()
		self.assertEqual(int(nxt.scar_no[-3:]), int(scar_no[-3:]) + 1)  # next in the sequence
		nxt.scar_type = "Preventive (SPAR)"
		nxt.save()
		self.assertRegex(nxt.scar_no, rf"^SPAR-{year}-\d{{3}}$")  # SPARs have their own sequence

		other = self.make_nc(severity="Low")
		other.update({"scar_required": 1, "scar_no": scar_no, "scar_supplier_name": "_Test Supplier Co"})
		self.assertRaises(frappe.ValidationError, other.save)  # SCAR numbers are unique

		nc.reload()
		nc.scar_status = "Rejected"
		self.assertRaises(frappe.ValidationError, nc.save)  # reason and rejected by required
		nc.reload()
		nc.update(
			{
				"scar_status": "Rejected",
				"scar_rejection_reason": "Root cause not supported",
				"scar_rejected_by": self.employee,
			}
		)
		nc.save()
		self.assertTrue(nc.scar_rejected_date)

		nc.scar_status = "Approved"
		self.assertRaises(frappe.ValidationError, nc.save)  # supplier response incomplete
		approval = {
			"scar_status": "Approved",
			"scar_analysis_method": "5 Whys",
			"scar_root_cause": "Worn deburr tool",
			"scar_containment": "Verified Complete",
			"scar_containment_actions": "3 pcs quarantined at receiving and returned",
			"scar_return": 1,
			"scar_approved_by": self.employee,
		}
		nc.reload()
		nc.update({**approval, "scar_actions": [{"title": "Tool life limit added"}]})
		self.assertRaises(frappe.ValidationError, nc.save)  # the action has no Person Responsible
		nc.reload()
		nc.update({**approval, "scar_analysis_method": "FMEA"})
		self.assertRaises(frappe.ValidationError, nc.save)  # FMEA is a SPAR (risk) method
		nc.reload()
		nc.update(
			{
				**approval,
				"scar_actions": [
					{"title": "Tool life limit added", "responsible_party": "J. Supplier"},
					{"title": "Deburr check added to final inspection", "responsible_party": "QA Lead"},
				],
			}
		)
		nc.save()
		self.assertEqual(nc.scar_type, "Corrective (SCAR)")
		self.assertEqual([a.action_type for a in nc.scar_actions], ["Corrective Action"] * 2)
		self.assertTrue(nc.scar_approved_date)
		self.assertTrue(nc.scar_response_received)

		html = frappe.get_print("Nonconformance Report", nc.name, print_format="QM-134 SCAR Report")
		self.assertIn(scar_no, html)
		self.assertIn("_Test Supplier Co", html)
		self.assertIn("Supplier Corrective / Preventive Action Report", html)
		self.assertIn("Deburr check added to final inspection", html)
		self.assertIn("Returned to Supplier", html)

	def test_spar_has_no_containment_and_uses_risk_analysis(self):
		nc = self.make_nc(severity="Low")
		nc.update({"lot_qty": 10, "reject_qty": 3, "details": "Supplier scrap rate trending up"})
		nc.update(
			{
				"scar_required": 1,
				"scar_type": "Preventive (SPAR)",
				"scar_no": f"_T-SPAR-{frappe.generate_hash(length=6)}",
				"scar_supplier_name": "_Test Supplier Co",
				"scar_containment": "Verified Complete",
				"scar_quarantine": 1,
			}
		)
		nc.save()
		self.assertEqual(nc.scar_containment, "N/A")  # no nonconforming product yet
		self.assertFalse(nc.scar_quarantine)
		self.assertFalse(nc.scar_qty_rejected)
		nc.update({"scar_analysis_method": "5 Whys"})
		self.assertRaises(frappe.ValidationError, nc.save)  # root cause methods are for a SCAR
		nc.reload()
		nc.update(
			{
				"scar_status": "Approved",
				"scar_analysis_method": "Process Capability Review",
				"scar_root_cause": "Cpk 0.9 on bore diameter",
				"scar_actions": [{"title": "Add SPC to bore op", "responsible_party": "Supplier QE"}],
				"scar_approved_by": self.employee,
			}
		)
		nc.save()
		self.assertEqual(nc.scar_actions[0].action_type, "Preventive Action")
		html = frappe.get_print("Nonconformance Report", nc.name, print_format="QM-134 SCAR Report")
		self.assertIn("no nonconforming product exists yet", html)
		self.assertIn("Add SPC to bore op", html)

	def test_legacy_non_conformance_is_moved_and_blocked(self):
		from hse.patches.move_non_conformance_to_nonconformance_report import execute

		self.assertRaises(
			frappe.ValidationError,
			frappe.get_doc(
				{
					"doctype": "Non Conformance",
					"subject": "_Test blocked",
					"procedure": PROC,
					"status": "Open",
				}
			).insert,
		)
		frappe.flags.in_migrate = True
		try:
			old = frappe.get_doc(
				{
					"doctype": "Non Conformance",
					"subject": "_Test legacy NC",
					"procedure": PROC,
					"status": "Open",
				}
			).insert()
		finally:
			frappe.flags.in_migrate = False
		comment = old.add_comment("Comment", "_Test legacy comment")
		execute()
		new = frappe.get_doc("Nonconformance Report", old.name)
		self.assertEqual(new.subject, "_Test legacy NC")
		self.assertEqual(new.owner, old.owner)
		self.assertEqual(
			frappe.db.get_value("Comment", comment.name, "reference_doctype"), "Nonconformance Report"
		)
		execute()  # running again does not duplicate
		self.assertEqual(frappe.db.count("Nonconformance Report", {"name": old.name}), 1)

	def test_resolved_on_stamped_and_cleared(self):
		nc = self.make_nc(severity="Low", status="Resolved")
		self.assertTrue(nc.resolved_on)
		nc.status = "Open"
		nc.reopen_reason = "Recurred at the customer"  # QM-400 7.5.3: reopening needs a reason
		nc.save()
		self.assertFalse(nc.resolved_on)

	def test_open_critical_metric(self):
		nc = self.make_nc(days_old=10)
		value, detail = calculate("nc_open_critical_over_7_days", "2000-01-01", "2000-01-31")
		self.assertGreaterEqual(value, 1)
		self.assertIn(nc.name, detail)

	def test_capa_completion_dates_move_status_and_clear_overdue(self):
		from frappe.utils import add_days, nowdate

		from hse.quality_metrics.capa import containment_late, correction_late

		nc = self.make_nc(severity="Low")
		start = add_days(nowdate(), -40)
		nc.update(
			{
				"capa_required": 1,
				"capa_no": f"_T-CAPA-{frappe.generate_hash(length=6)}",
				"capa_initiated_date": start,
				"capa_status": "Containment",
			}
		)
		nc.save()
		today = frappe.utils.getdate()
		self.assertTrue(containment_late(nc, today))
		self.assertTrue(correction_late(nc, today))
		# correction cannot be recorded before containment, or in the future
		nc.capa_correction_done = add_days(start, 20)
		self.assertRaises(frappe.ValidationError, nc.save)
		nc.reload()
		nc.capa_containment_done = add_days(nowdate(), 1)
		self.assertRaises(frappe.ValidationError, nc.save)
		nc.reload()
		nc.update({"capa_containment_done": add_days(start, 5), "capa_containment_done_by": self.employee})
		nc.save()
		self.assertEqual(nc.capa_status, "Investigation")
		self.assertFalse(containment_late(nc, today))
		self.assertTrue(correction_late(nc, today))
		nc.capa_correction_done = add_days(start, 3)
		self.assertRaises(frappe.ValidationError, nc.save)  # before containment
		nc.reload()
		nc.capa_correction_done = add_days(start, 35)
		nc.save()
		self.assertEqual(nc.capa_status, "Verification")
		self.assertFalse(correction_late(nc, today))
		# a date never moves the status backwards
		nc.capa_containment_done = add_days(start, 6)
		nc.save()
		self.assertEqual(nc.capa_status, "Verification")

	def test_rework_ncr_capa_metrics(self):
		"""Values are set directly (no validation) in a 2001 period no other test uses."""
		from datetime import datetime

		def nc(**values):
			doc = self.make_nc(severity="Low")
			frappe.db.set_value("Nonconformance Report", doc.name, values, update_modified=False)
			return doc.name

		jan = datetime(2001, 1, 10, 9, 0)
		target = nc(creation=jan)
		nc(record_type="Rework", creation=jan, escalated_to=target)
		nc(record_type="Rework", creation=jan)
		self.assertEqual(calculate("rework_escalation_pct", "2001-01-01", "2001-01-31")[0], 50.0)

		nc(record_type="Rework", rw_quality_verification="Accept", rw_inspected_date="2001-01-12")
		nc(record_type="Rework", rw_quality_verification="Reject", rw_inspected_date="2001-01-13")
		value, detail = calculate("rework_accept_pct", "2001-01-01", "2001-01-31")
		self.assertEqual(value, 50.0)
		self.assertIn("Rejected", detail)

		capa = {"capa_required": 1, "capa_status": "Closed", "capa_initiated_date": "2001-02-01"}
		nc(
			**capa,
			capa_no="_T-M-1",
			capa_closure_date="2001-02-11",
			capa_closure_due="2001-04-01",
			capa_quality_verification="Effective",
			capa_verification_date="2001-02-11",
		)
		nc(
			**capa,
			capa_no="_T-M-2",
			capa_closure_date="2001-02-21",
			capa_closure_due="2001-02-15",
			capa_quality_verification="Not Effective",
			capa_verification_date="2001-02-21",
		)
		value, detail = calculate("capa_closed_on_time_pct", "2001-02-01", "2001-02-28")
		self.assertEqual(value, 50.0)
		self.assertIn("_T-M-2", detail)
		nc(
			capa_required=1,
			capa_status="Verification",
			capa_no="_T-M-4",
			capa_containment_due="2001-03-08",
			capa_containment_done="2001-03-05",
			capa_correction_due="2001-03-31",
			capa_correction_done="2001-03-20",
		)
		nc(
			capa_required=1,
			capa_status="Investigation",
			capa_no="_T-M-5",
			capa_containment_due="2001-03-08",
			capa_containment_done="2001-03-12",
		)
		value, detail = calculate("capa_containment_on_time_pct", "2001-03-01", "2001-03-31")
		self.assertEqual(value, 50.0)
		self.assertIn("_T-M-5", detail)
		self.assertEqual(calculate("capa_correction_on_time_pct", "2001-03-01", "2001-03-31")[0], 100.0)
		self.assertIsNone(calculate("capa_correction_on_time_pct", "2001-04-01", "2001-04-30")[0])
		self.assertEqual(calculate("capa_effective_pct", "2001-02-01", "2001-02-28")[0], 50.0)
		self.assertEqual(calculate("capa_avg_days_to_close", "2001-02-01", "2001-02-28")[0], 15.0)

		nc(capa_required=1, capa_status="Investigation", capa_no="_T-M-3", capa_closure_due="2001-01-01")
		count, detail = calculate("capa_overdue", None, None)
		self.assertGreaterEqual(count, 1)
		self.assertIn("_T-M-3", detail)

	def test_review_calculates_and_failed_review_creates_action(self):
		self.make_nc(days_old=10)
		if frappe.db.exists("Quality Goal", GOAL):
			frappe.delete_doc("Quality Goal", GOAL, force=1)
		goal = frappe.get_doc(
			{
				"doctype": "Quality Goal",
				"goal": GOAL,
				"frequency": "None",
				"objectives": [
					{
						"hse_metric": "nc_open_critical_over_7_days",
						"target_operator": AT_MOST,
						"target_value": 0,
					},
					{"hse_metric": "nc_opened", "target_operator": RECORD_ONLY},
				],
			}
		).insert()
		self.assertEqual(goal.objectives[0].target, "≤ 0")
		self.assertTrue(goal.objectives[0].objective)

		review = frappe.get_doc({"doctype": "Quality Review", "goal": GOAL, "date": "2026-10-01"}).insert()
		self.assertEqual(str(review.period_start), "2026-09-01")
		self.assertEqual(str(review.period_end), "2026-09-30")
		rows = {r.hse_metric: r for r in review.reviews}
		self.assertEqual(rows["nc_open_critical_over_7_days"].status, FAILED)
		self.assertEqual(rows["nc_opened"].status, PASSED)
		self.assertEqual(review.status, FAILED)
		self.assertTrue(review.metrics_calculated_on)

		action = frappe.db.get_value(
			"Quality Action", {"review": review.name}, ["name", "corrective_preventive"]
		)
		self.assertTrue(action)
		self.assertEqual(action[1], "Corrective")

		# Saving again does not create a second action
		review.save()
		self.assertEqual(frappe.db.count("Quality Action", {"review": review.name}), 1)


class IntegrationTestStarterGoalsButton(IntegrationTestCase):
	def test_button_creates_missing_goals_once(self):
		from hse.quality_metrics.events import create_starter_goals, get_missing_starter_goals
		from hse.quality_metrics.starter_goals import STARTER_GOALS

		names = [g["goal"] for g in STARTER_GOALS]
		for n in names:
			if frappe.db.exists("Quality Goal", n):
				frappe.delete_doc("Quality Goal", n, force=1)
		self.assertEqual(sorted(get_missing_starter_goals()), sorted(names))

		result = create_starter_goals()
		self.assertEqual(sorted(result["created"]), sorted(names))
		self.assertEqual(get_missing_starter_goals(), [])
		goal = frappe.get_doc("Quality Goal", "Housekeeping")
		self.assertEqual(goal.frequency, "Monthly")
		self.assertTrue(all(o.hse_metric for o in goal.objectives))

		again = create_starter_goals()
		self.assertEqual(again["created"], [])
		self.assertEqual(sorted(again["existing"]), sorted(names))

	def test_button_requires_quality_role(self):
		from hse.quality_metrics.events import create_starter_goals

		user = "test-no-quality-role@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc(
				{"doctype": "User", "email": user, "first_name": "No Quality Role", "send_welcome_email": 0}
			).insert()
		frappe.set_user(user)
		try:
			with self.assertRaises(frappe.PermissionError):
				create_starter_goals()
		finally:
			frappe.set_user("Administrator")
