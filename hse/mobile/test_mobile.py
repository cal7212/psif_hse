# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import io
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase
from frappe.utils import add_days, nowdate
from PIL import Image
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from hse.mobile import api, incident
from hse.mobile.install import grant_permissions
from hse.testing_fixtures import ensure_company, ensure_gender

REPORTER = "_ims_reporter@example.com"
OUTSIDER = "_ims_outsider@example.com"
SAFETY = "_ims_safety@example.com"
KEY = "test-0000-0000-0000-0001"
PHOTO = "test-photo-0000-0001"


def picture(kind="JPEG"):
	out = io.BytesIO()
	Image.new("RGB", (8, 8), "red").save(out, kind)
	return out.getvalue()


JPEG = picture()


def entry(**values):
	return frappe._dict(
		{
			"request_id": KEY,
			"kind": "injury",
			"who": "me",
			"care": "first_aid",
			"date": nowdate(),
			"time": "09:20",
			"what_happened": "Cut a finger on <b>sheet</b> metal",
			**values,
		}
	)


class UnitTestMobile(UnitTestCase):
	def test_label_prefixes(self):
		self.assertEqual(api.split_code("U:90018253"), ("QC Unit", "90018253"))
		self.assertEqual(api.split_code(" g: PG-1 "), ("Measuring Instrument", "PG-1"))
		self.assertEqual(api.split_code("90018253"), (None, "90018253"))
		self.assertEqual(api.split_code("X:1"), (None, "X:1"))  # unknown prefix: part of the ID
		self.assertEqual(api.split_code("U:"), (None, "U:"))

	def test_every_prefix_can_be_searched(self):
		self.assertEqual(set(api.PREFIXES.values()), set(api.SOURCES))

	def test_searched_fields_exist(self):
		for doctype, (_kind, search_in, fields, filters) in api.SOURCES.items():
			meta = frappe.get_meta(doctype)
			for f in {*search_in, *fields, *filters} - {"name", "docstatus"}:
				self.assertTrue(meta.has_field(f), f"{doctype}.{f}")

	def test_links(self):
		self.assertEqual(api.new_url("QC Inspection", qc_unit="A B"), "/desk/qc-inspection/new?qc_unit=A+B")
		self.assertEqual(api.new_url("QC Inspection", qc_unit=None), "/desk/qc-inspection/new")
		self.assertEqual(api.form_url("QC Unit", "A/1"), "/desk/qc-unit/A%2F1")
		self.assertIn("status=%5B%22in%22", api.list_url("QC Unit", {"status": ["in", ["A", "B"]]}))

	def test_photo_type_is_read_from_the_content(self):
		self.assertEqual(incident.image_extension(JPEG), "jpg")
		self.assertEqual(incident.image_extension(picture("PNG")), "png")
		for bad in (b"", b"<svg onload=alert(1)>", JPEG[: len(JPEG) // 2], picture("GIF")):
			self.assertIsNone(incident.image_extension(bad))

	def test_report_fields_exist(self):
		meta = frappe.get_meta(incident.INJURY)
		for group in (incident.KINDS, incident.CARE):
			for item in group.values():
				for field, value in item["values"].items():
					self.assertTrue(meta.has_field(field), field)
					if meta.get_field(field).fieldtype == "Select":
						self.assertIn(value, incident._options(field))


class IntegrationTestMobile(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.company = ensure_company()
		cls.gender = ensure_gender()
		for email, roles in ((REPORTER, []), (OUTSIDER, []), (SAFETY, ["Safety Manager", "Employee"])):
			if not frappe.db.exists("User", email):
				user = frappe.get_doc(
					{
						"doctype": "User",
						"email": email,
						"first_name": email.split("@")[0],
						"send_welcome_email": 0,
					}
				).insert(ignore_permissions=True)
				if roles:
					user.add_roles(*roles)
		cls.boss = cls.employee("_IMS Boss")
		cls.reporter = cls.employee("_IMS Reporter", user_id=REPORTER, reports_to=cls.boss)

	@classmethod
	def employee(cls, first_name, **values):
		return (
			frappe.get_doc(
				{
					"doctype": "Employee",
					"first_name": first_name,
					"company": cls.company,
					"gender": cls.gender,
					"date_of_birth": "1990-01-01",
					"date_of_joining": "2020-01-01",
					"status": "Active",
					**values,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def setUp(self):
		self.key = frappe.generate_hash(length=20)  # one report per test

	def send(self, **values):
		with self.set_user(REPORTER):
			return incident.report(entry(**{"request_id": self.key, **values}))["name"]

	# ---------------------------------------------------------------- incident report
	def test_employee_reports_but_cannot_read(self):
		name = self.send()
		doc = frappe.get_doc(incident.INJURY, name)
		self.assertEqual((doc.docstatus, doc.status, doc.owner), (0, "To-Do", REPORTER))
		self.assertEqual((doc.reported_by, doc.employee_name), (self.reporter, self.reporter))
		self.assertEqual(doc.managers_name, self.boss)
		self.assertEqual(doc.first_aid_only, 1)
		self.assertEqual(str(doc.incident_time), "9:20:00")
		self.assertIn("&lt;b&gt;", doc.what_happened)  # typed text, not markup
		# classification is the Safety Manager's
		self.assertFalse(doc.is_recordable or doc.medical_treatment or doc.classification)
		self.assertFalse(frappe.has_permission(incident.INJURY, "read", doc=doc, user=REPORTER))

	def test_resend_does_not_duplicate(self):
		self.assertEqual(self.send(), self.send())
		self.assertEqual(frappe.db.count(incident.INJURY, {"mobile_request_id": self.key}), 1)

	def test_login_without_employee_is_refused(self):
		with self.set_user(OUTSIDER):
			self.assertRaises(frappe.PermissionError, incident.report, entry())
			self.assertRaises(frappe.PermissionError, incident.find_people, "IMS")
			self.assertRaises(frappe.PermissionError, incident.get_form)

	def test_what_is_required(self):
		for bad in (
			{"kind": "x"},
			{"what_happened": "  "},
			{"date": add_days(nowdate(), 1)},
			{"date": ""},
			{"care": ""},
			{"who": "other", "person_name": ""},
			{"who": "employee", "employee": "no-such-employee"},
			{"location": "no-such-location"},
			{"body_part": "Tail"},
			{"request_id": "short"},
		):
			with self.subTest(bad), self.assertRaises(frappe.ValidationError):
				self.send(**bad)

	def test_reporter_is_not_named_as_the_injured_person(self):
		doc = frappe.get_doc(incident.INJURY, self.send(kind="near_miss", who="", care=""))
		self.assertEqual((doc.near_miss, doc.employee_name, doc.reported_by), (1, None, self.reporter))
		self.key = frappe.generate_hash(length=20)
		doc = frappe.get_doc(incident.INJURY, self.send(who="other", person_name="A. Visitor"))
		self.assertEqual((doc.non_employee_name, doc.employee_name), ("A. Visitor", None))
		self.assertFalse(doc.managers_name or doc.completed_by)

	def test_safety_manager_gets_a_todo_without_medical_detail(self):
		name = self.send(care="hospital", body_part="Hand")
		todo = frappe.get_doc("ToDo", {"reference_name": name, "allocated_to": SAFETY})
		self.assertEqual(todo.priority, "High")
		self.assertIn("1904.39", todo.description)
		for private in ("Hand", "finger", "_IMS Reporter"):
			self.assertNotIn(private, todo.description)
		self.assertTrue(frappe.has_permission(incident.INJURY, "read", doc=name, user=SAFETY))

	def test_report_survives_a_failed_notification(self):
		with patch("hse.hse.assignments.assign", side_effect=Exception("mail")):
			self.assertTrue(frappe.db.exists(incident.INJURY, self.send()))

	def test_safety_manager_edits_but_does_not_complete_or_delete(self):
		grant_permissions()
		grant_permissions()  # running it again changes nothing
		rule = {"parent": incident.INJURY, "role": "Safety Manager", "permlevel": 0}
		self.assertEqual(frappe.db.count("Custom DocPerm", rule), 1)
		name = self.send()
		with self.set_user(SAFETY):
			doc = frappe.get_doc(incident.INJURY, name)
			doc.classification = incident._options("classification")[0]
			doc.save()
			for right in ("submit", "cancel", "delete"):
				self.assertFalse(frappe.has_permission(incident.INJURY, right, doc=doc), right)
		self.assertTrue(frappe.has_permission(incident.INJURY, "delete", user="Administrator"))

	def test_inspector_reads_assets_only(self):
		grant_permissions()
		user = frappe.get_doc("User", OUTSIDER)
		user.add_roles("Manufacturing User")
		self.assertTrue(frappe.has_permission("Asset", "read", user=OUTSIDER))
		for right in ("write", "create", "submit", "delete"):
			self.assertFalse(frappe.has_permission("Asset", right, user=OUTSIDER), right)
		user.remove_roles("Manufacturing User")

	# ---------------------------------------------------------------- photos
	def photo(self, content=JPEG, photo_id=PHOTO):
		upload = Request(
			EnvironBuilder(method="POST", data={"file": (io.BytesIO(content), "a.jpg")}).get_environ()
		)
		before = getattr(frappe.local, "request", None)
		frappe.local.request = upload
		try:
			return incident.add_photo.__wrapped__(self.key, photo_id)  # without the rate limit
		finally:
			frappe.local.request = before

	def test_photo_is_private_and_attached_once(self):
		name = self.send()
		with self.set_user(REPORTER):
			self.photo()
			self.photo()
			self.assertRaises(frappe.ValidationError, self.photo, b"<svg>", "test-photo-0000-0002")
		files = frappe.get_all("File", filters={"attached_to_name": name}, fields=["is_private"])
		self.assertEqual([f.is_private for f in files], [1])

	def test_only_the_reporter_adds_photos_and_only_to_a_draft(self):
		name = self.send()
		with self.set_user(SAFETY):
			self.assertRaises(frappe.PermissionError, self.photo)
		frappe.db.set_value(incident.INJURY, name, "docstatus", 1)
		with self.set_user(REPORTER):
			self.assertRaises(frappe.ValidationError, self.photo)

	# ---------------------------------------------------------------- home, search, unit
	def test_icons_follow_permissions(self):
		with self.set_user(OUTSIDER):
			self.assertEqual([t["key"] for t in api.get_home()["tiles"]], ["training"])
		with self.set_user(REPORTER):
			keys = [t["key"] for t in api.get_home()["tiles"]]
			self.assertIn("incident", keys)
			self.assertNotIn("qc", keys)
		home = api.get_home()  # Administrator
		self.assertTrue(home["supervisor"])
		self.assertIn("qc", [t["key"] for t in home["tiles"]])

	def test_search_and_scan(self):
		for n in ("_IMS-G1", "_IMS-G10"):
			frappe.get_doc(
				{"doctype": "Measuring Instrument", "instrument_id": n, "instrument_type": "Pressure Gauge"}
			).insert(ignore_permissions=True)
		self.assertEqual(api.search("_IMS-G1")[0]["id"], "_IMS-G1")  # exact first
		self.assertEqual(len(api.search("_IMS-G1")), 2)
		self.assertEqual(api.lookup("G:_IMS-G1")["match"]["id"], "_IMS-G1")
		self.assertEqual(api.lookup("_IMS-G10")["match"]["id"], "_IMS-G10")
		self.assertIsNone(api.lookup("U:_IMS-G1")["match"])
		self.assertEqual(api.search("_"), [])
		with self.set_user(OUTSIDER):
			self.assertEqual(api.search("_IMS-G1"), [])
			self.assertIsNone(api.lookup("G:_IMS-G1")["match"])

	def test_unit_needs_read_access(self):
		unit = frappe.get_doc(
			{
				"doctype": "QC Unit",
				"trulinx_work_order": "_IMSWO1",
				"company": self.company,
				"shop": frappe.db.get_value("Build Shop", {"disabled": 0}, "name"),
				"product_type": "Power Unit",
				"model": "_IMS-MODEL",
			}
		).insert(ignore_permissions=True)
		out = api.get_unit(unit.name)
		self.assertEqual(out["model"], "_IMS-MODEL")
		if out["next"]:
			self.assertFalse(out["next"]["accepted"])
			self.assertTrue(out["action"]["url"].startswith("/desk/qc-inspection/"))
		self.assertEqual(api.lookup("U:" + unit.name)["match"]["id"], unit.name)
		self.assertEqual(api.lookup("_IMSWO1")["match"]["id"], unit.name)
		with self.set_user(OUTSIDER):
			self.assertRaises(frappe.PermissionError, api.get_unit, unit.name)

	def test_labels_print(self):
		for letter, kind in {"U": "Unit", "A": "Asset", "G": "Instrument", "H": "Area"}.items():
			with self.subTest(kind):
				label = frappe.get_doc("Print Format", f"IMS {kind} Label 2x4")
				self.assertEqual(label.doc_type, api.PREFIXES[letter])
				html = frappe.render_template(label.html, {"doc": frappe._dict(name="_IMS-1")})
				self.assertIn("data:image/png;base64", html)
				self.assertIn(f"{letter}:_IMS-1", html)
