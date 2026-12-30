# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Asset Maintenance Log -> Measuring Instrument.

Submitting a completed Calibration log adds a Calibration History row to the instrument linked to the
log's asset. The instrument then works out Last Calibrated and Calibration Due, and opens the impact
NCR when the result was Out of Tolerance, exactly as for a row typed in by hand (QM-400 7.1.5,
QM-165 4.7.2). Cancelling the log takes the row out again.
"""

import frappe
from frappe import _
from frappe.utils import cint, cstr, formatdate, getdate

CALIBRATION = "Calibration"
COMPLETED = "Completed"
INSTRUMENT = "Measuring Instrument"
# An asset can keep the records of instruments that are gone.
NOT_IN_USE = ("Retired", "Lost")
# Instrument field <- Calibration History field, both holding the latest calibration's details.
LATEST_DETAILS = {
	"calibrated_by": "calibrated_by",
	"calibration_certificate": "certificate",
	"calibration_certificate_location": "certificate_location",
}


def is_calibration(log) -> bool:
	return log.maintenance_type == CALIBRATION


def missing_results(log) -> list[str]:
	"""Labels of the calibration results still to be entered before the log can be submitted."""
	if not is_calibration(log):
		return []
	fields = {"calibration_as_found": _("As Found"), "calibration_as_left": _("As Left")}
	return [label for field, label in fields.items() if not log.get(field)]


def instruments_of(asset: str | None) -> list[str]:
	if not asset:
		return []
	return frappe.get_all(
		INSTRUMENT,
		filters={"asset": asset, "status": ("not in", NOT_IN_USE)},
		pluck="name",
		order_by="name",
	)


# --------------------------------------------------------------------------- doc events
def validate(log, method=None):
	"""Fill in the instrument. Never throws: ERPNext saves open logs whenever the plan is saved."""
	if not is_calibration(log):
		log.measuring_instrument = None
		return
	found = instruments_of(log.asset_name)
	if log.get("measuring_instrument") not in found:
		log.measuring_instrument = found[0] if len(found) == 1 else None


def before_submit(log, method=None):
	if not is_calibration(log) or log.maintenance_status != COMPLETED:
		return
	missing = missing_results(log)
	if missing:
		frappe.throw(
			_("Enter {0} from the calibration certificate before submitting.").format(
				frappe.bold(", ".join(missing))
			),
			title=_("Calibration Result"),
		)
	if not log.measuring_instrument:
		found = instruments_of(log.asset_name)
		if found:
			frappe.throw(
				_("Asset {0} has several Measuring Instruments ({1}). Select the one calibrated.").format(
					frappe.bold(log.asset_name), ", ".join(found)
				),
				title=_("Measuring Instrument"),
			)


def on_submit(log, method=None):
	if not is_calibration(log) or log.maintenance_status != COMPLETED:
		return
	if not log.measuring_instrument:
		frappe.msgprint(
			_(
				"No Measuring Instrument is linked to asset {0}, so no calibration date was updated. "
				"Set the Asset on the instrument and add this calibration to its Calibration History."
			).format(frappe.bold(log.asset_name)),
			title=_("Measuring Instrument"),
			indicator="orange",
		)
		return

	doc = frappe.get_doc(INSTRUMENT, log.measuring_instrument, for_update=True)
	if already_entered(doc, log):
		return
	keep_typed_calibration(doc, log)
	doc.append(
		"calibrations",
		{
			"calibration_date": log.completion_date,
			"as_found": log.calibration_as_found,
			"as_left": log.calibration_as_left,
			"calibrated_by": log.calibration_by,
			"certificate": log.certificate_attachement,
			"maintenance_log": log.name,
		},
	)
	# People who complete maintenance logs only read instruments; the submitted log is the authority.
	doc.save(ignore_permissions=True)
	report(doc)


def on_cancel(log, method=None):
	parent = frappe.db.get_value(
		"Measuring Instrument Calibration",
		{"maintenance_log": log.name, "parenttype": INSTRUMENT},
		"parent",
	)
	if not parent:
		return
	doc = frappe.get_doc(INSTRUMENT, parent, for_update=True)
	removed = [r for r in doc.calibrations if r.maintenance_log == log.name]
	doc.calibrations = [r for r in doc.calibrations if r.maintenance_log != log.name]
	for row in removed:
		for field, source in LATEST_DETAILS.items():
			if row.get(source) and doc.get(field) == row.get(source):
				doc.set(field, None)
	if not doc.calibrations:
		doc.last_calibrated = None
		doc.calibration_due = None
	doc.save(ignore_permissions=True)

	message = _("The calibration was removed from {0}. Check its status and Calibration Due.").format(
		frappe.get_desk_link(INSTRUMENT, doc.name)
	)
	for row in removed:
		if row.impact_ncr:
			message += "<br>" + _("{0} was opened by this calibration and stays open. Review it.").format(
				frappe.get_desk_link("Nonconformance Report", row.impact_ncr)
			)
	frappe.msgprint(message, title=_("Measuring Instrument"), indicator="orange")


# --------------------------------------------------------------------------- helpers
def already_entered(doc, log) -> bool:
	"""The same calibration may have been typed on the instrument first; do not count it twice."""
	for row in doc.calibrations:
		if row.maintenance_log or getdate(row.calibration_date) != getdate(log.completion_date):
			continue
		if (row.as_found, row.as_left) != (log.calibration_as_found, log.calibration_as_left):
			frappe.throw(
				_(
					"{0} already has a calibration on {1} with As Found {2} and As Left {3}. "
					"Correct whichever record is wrong, then submit."
				).format(
					frappe.get_desk_link(INSTRUMENT, doc.name),
					formatdate(row.calibration_date),
					frappe.bold(_(row.as_found)),
					frappe.bold(_(row.as_left)),
				),
				title=_("Calibration Result"),
			)
		frappe.msgprint(
			_("{0} already has this calibration in its history, so it was not added again.").format(
				frappe.get_desk_link(INSTRUMENT, doc.name)
			),
			alert=True,
		)
		return True
	return False


def keep_typed_calibration(doc, log):
	"""Last Calibrated typed on an instrument with no history becomes its first row. Otherwise the
	date would be lost, and an impact NCR could not tell when the last good calibration was."""
	if doc.calibrations or not doc.last_calibrated:
		return
	if getdate(doc.last_calibrated) == getdate(log.completion_date):
		return
	doc.append(
		"calibrations",
		{
			"calibration_date": doc.last_calibrated,
			"as_found": "Not Recorded",
			"as_left": "In Tolerance",
			"calibrated_by": doc.calibrated_by,
			"certificate": doc.calibration_certificate,
			"certificate_location": doc.calibration_certificate_location,
			"notes": _("Carried over from Last Calibrated on the instrument record."),
		},
	)


def report(doc):
	link = frappe.get_desk_link(INSTRUMENT, doc.name)
	if not cint(doc.calibration_required):
		message = _(
			"The calibration was added to {0}, but Calibration Required is off, so its dates are not tracked."
		)
	elif not cint(doc.calibration_interval_months):
		message = _(
			"The calibration was added to {0}, but it has no Calibration Interval. "
			"Set the interval or the Calibration Due date."
		)
	elif doc.status != "Active":
		message = _("The calibration was added to {0}. Its status is still {1}.")
	else:
		frappe.msgprint(
			_("{0} updated: calibration due {1}.").format(link, formatdate(doc.calibration_due)),
			indicator="green",
			alert=True,
		)
		return
	frappe.msgprint(
		message.format(link, frappe.bold(_(cstr(doc.status)))),
		title=_("Measuring Instrument"),
		indicator="orange",
	)
