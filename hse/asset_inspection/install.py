import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.permissions import add_permission, update_permission_property

MODULE = "Asset Inspection"
IS_CALIBRATION = "eval:doc.maintenance_type=='Calibration'"
CALIBRATION_DONE = "eval:doc.maintenance_type=='Calibration' && doc.maintenance_status=='Completed'"


def get_custom_fields():
	return {
		"Asset": [
			{
				"fieldname": "safety_status",
				"label": "Safety Status",
				"fieldtype": "Select",
				"options": "In Service\nOut of Service",
				"default": "In Service",
				"insert_after": "status",
				"read_only": 1,
				"allow_on_submit": 1,
				"in_list_view": 1,
				"in_standard_filter": 1,
				"no_copy": 1,
				"description": "Set automatically by Asset Inspections and Nonconformance Report.",
			},
		],
		"Asset Maintenance Task": [
			{
				"fieldname": "inspection_template",
				"label": "Inspection Template",
				"fieldtype": "Link",
				"options": "Asset Inspection Template",
				"insert_after": "maintenance_type",
			},
		],
		"Asset Maintenance Log": [
			{
				"fieldname": "asset_inspection",
				"label": "Asset Inspection",
				"fieldtype": "Link",
				"options": "Asset Inspection",
				"insert_after": "maintenance_status",
				"read_only": 1,
				"allow_on_submit": 1,
				"no_copy": 1,
			},
			# Calibration tasks: copied to the Measuring Instrument on submit (hse/hse/calibration_log.py)
			{
				"fieldname": "calibration_section",
				"label": "Calibration Result",
				"fieldtype": "Section Break",
				"insert_after": "description",
				"depends_on": IS_CALIBRATION,
			},
			{
				"fieldname": "measuring_instrument",
				"label": "Measuring Instrument",
				"fieldtype": "Link",
				"options": "Measuring Instrument",
				"insert_after": "calibration_section",
				"description": "Filled in from the asset. Its Calibration History is updated when this log is submitted.",
			},
			{
				"fieldname": "calibration_by",
				"label": "Calibrated By",
				"fieldtype": "Data",
				"insert_after": "measuring_instrument",
				"description": "Calibration lab or person, as on the certificate.",
			},
			{
				"fieldname": "calibration_column",
				"fieldtype": "Column Break",
				"insert_after": "calibration_by",
			},
			{
				"fieldname": "calibration_as_found",
				"label": "As Found",
				"fieldtype": "Select",
				"options": "\nIn Tolerance\nOut of Tolerance\nNot Recorded",
				"insert_after": "calibration_column",
				"mandatory_depends_on": CALIBRATION_DONE,
				"description": "Condition before any adjustment. Out of Tolerance opens an NCR to evaluate the measurements taken since the last good calibration.",
			},
			{
				"fieldname": "calibration_as_left",
				"label": "As Left",
				"fieldtype": "Select",
				"options": "\nIn Tolerance\nAdjusted to Tolerance\nFailed - Removed from Service",
				"insert_after": "calibration_as_found",
				"mandatory_depends_on": CALIBRATION_DONE,
			},
		],
		# Vehicles: tie HR Vehicle / Vehicle Log (odometer, fuel) to the Asset
		"Vehicle": [
			{
				"fieldname": "asset",
				"label": "Asset",
				"fieldtype": "Link",
				"options": "Asset",
				"insert_after": "model",
				"unique": 1,
				"in_list_view": 1,
				"in_standard_filter": 1,
				"description": "Fixed asset used for pre-trip inspections. Fuel and mileage logs show on the Asset.",
			},
		],
		"Vehicle Log": [
			{
				"fieldname": "asset",
				"label": "Asset",
				"fieldtype": "Link",
				"options": "Asset",
				"insert_after": "make",
				"fetch_from": "license_plate.asset",
				"read_only": 1,
				"in_standard_filter": 1,
			},
		],
	}


def make_custom_fields():
	fields = get_custom_fields()
	for rows in fields.values():
		for row in rows:
			row["module"] = MODULE
	create_custom_fields(fields, update=True)


def grant_calibration_log_access():
	"""The Quality Manager handles calibration, but ERPNext opens maintenance logs only to
	Manufacturing User. Set once (on install, and by a patch on an existing site), so a later change
	in Role Permission Manager is kept."""
	doctype, role = "Asset Maintenance Log", "Quality Manager"
	if not frappe.db.exists("Role", role):
		return
	if not frappe.db.exists(
		"Custom DocPerm", {"parent": doctype, "role": role, "permlevel": 0, "if_owner": 0}
	):
		add_permission(doctype, role, 0)
	for right in ("read", "write", "create", "submit", "cancel", "amend"):
		update_permission_property(doctype, role, 0, right, 1, validate=False)
	frappe.clear_cache(doctype=doctype)


def after_install():
	make_custom_fields()
	grant_calibration_log_access()


def after_migrate():
	make_custom_fields()
