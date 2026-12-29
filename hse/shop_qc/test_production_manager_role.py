# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""bench --site <test-site> run-tests --module hse.shop_qc.test_production_manager_role

QM-165 §2.2 / Appendix A.1: the Production Manager role has the Shop QC rights of Manufacturing
Manager, and the release-controlling settings (QM-165 4.8.2) stay with the Quality Manager.
"""

import json
from pathlib import Path

from frappe.tests import UnitTestCase

from hse.change_orders import review
from hse.quality_metrics import ncr
from hse.shop_qc import release
from hse.shop_qc.roles import MANUFACTURING_MANAGER, OPERATIONS_MANAGER, PRODUCTION_MANAGER

APP = Path(__file__).parent.parent
RIGHTS = ("read", "write", "create", "delete", "submit", "cancel", "amend", "report", "export", "print")
RELEASE_FLAGS = {
	"QC Stage": {
		"is_required",
		"hold_point",
		"is_final_release",
		"requires_all_parts",
		"requires_build_package",
		"weld_record",
		"required_skill",
		"tester_skill",
	},
	"Build Shop": {"cross_functional_release", "require_inspector_skill"},
}
LEVEL1_WRITERS = {"System Manager", "Quality Manager"}


def doctypes_with(role: str) -> dict[str, dict]:
	found = {}
	for path in APP.glob("*/doctype/*/*.json"):
		d = json.loads(path.read_text())
		if d.get("doctype") == "DocType" and any(p["role"] == role for p in d.get("permissions", [])):
			found[d["name"]] = d
	return found


def rights(d: dict, role: str, permlevel: int = 0) -> dict:
	row = next((p for p in d["permissions"] if p["role"] == role and p.get("permlevel", 0) == permlevel), {})
	return {r: row.get(r, 0) for r in RIGHTS}


class UnitTestProductionManagerRole(UnitTestCase):
	def test_every_manufacturing_manager_doctype_has_production_manager(self):
		mm, pm = doctypes_with(MANUFACTURING_MANAGER), doctypes_with(PRODUCTION_MANAGER)
		self.assertEqual(set(mm), set(pm))
		for name, d in mm.items():
			self.assertEqual(rights(d, PRODUCTION_MANAGER), rights(d, MANUFACTURING_MANAGER), name)

	def test_operations_manager_has_production_manager_rights(self):
		"""QM-165 §2.3 / A.1: the Operations Manager has the same Shop QC rights."""
		pm, om = doctypes_with(PRODUCTION_MANAGER), doctypes_with(OPERATIONS_MANAGER)
		shop_qc = {n for n, d in pm.items() if d.get("module") in ("Shop QC",)} | {"Measuring Instrument"}
		self.assertTrue(shop_qc <= set(om), shop_qc - set(om))
		for name in shop_qc:
			for level in (0, 1):
				self.assertEqual(
					rights(om[name], OPERATIONS_MANAGER, level),
					rights(pm[name], PRODUCTION_MANAGER, level),
					name,
				)
		self.assertIn(OPERATIONS_MANAGER, ncr.OPERATIONS_AUTH_ROLES)

	def test_measuring_instruments_read_only(self):
		d = doctypes_with(PRODUCTION_MANAGER)["Measuring Instrument"]
		for role in (PRODUCTION_MANAGER, MANUFACTURING_MANAGER):
			r = rights(d, role)
			self.assertEqual((r["read"], r["write"], r["create"], r["delete"]), (1, 0, 0, 0), role)

	def test_production_manager_can_edit_inspection_templates(self):
		"""QM-165 4.8.1; checklist lines stay Quality Manager only in qc_inspection_template.py."""
		d = doctypes_with(PRODUCTION_MANAGER)["QC Inspection Template"]
		self.assertEqual(rights(d, PRODUCTION_MANAGER)["write"], 1)

	def test_reports_include_production_manager(self):
		for path in APP.glob("*/report/*/*.json"):
			d = json.loads(path.read_text())
			roles = {r["role"] for r in d.get("roles", [])}
			if MANUFACTURING_MANAGER in roles:
				self.assertIn(PRODUCTION_MANAGER, roles, d["name"])

	def test_release_flags_need_quality_manager(self):
		"""QM-165 4.8.2: only Quality Manager (and System Manager) can write the release flags."""
		doctypes = doctypes_with(PRODUCTION_MANAGER)
		for name, flags in RELEASE_FLAGS.items():
			d = doctypes[name]
			level1 = {f["fieldname"] for f in d["fields"] if f.get("permlevel") == 1}
			self.assertEqual(level1, flags, name)
			writers = {p["role"] for p in d["permissions"] if p.get("permlevel") == 1 and p.get("write")}
			self.assertEqual(writers, LEVEL1_WRITERS, name)
			for role in (PRODUCTION_MANAGER, MANUFACTURING_MANAGER, "Manufacturing User"):
				self.assertEqual(rights(d, role, 1)["read"], 1, f"{name}: {role} must still see the flags")

	def test_role_checks_include_production_manager(self):
		self.assertIn(PRODUCTION_MANAGER, release.CONFIRM_ROLES[release.OPERATIONS])
		self.assertIn(PRODUCTION_MANAGER, release.BUILD_PACKAGE_ROLES)
		self.assertIn(PRODUCTION_MANAGER, review.APPROVER_ROLES)
		self.assertIn(PRODUCTION_MANAGER, ncr.OPERATIONS_AUTH_ROLES)
		self.assertNotIn(PRODUCTION_MANAGER, ncr.QUALITY_ROLES)
