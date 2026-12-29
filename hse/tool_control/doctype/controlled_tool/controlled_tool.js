// Copyright (c) 2026, Calvin Johnston and contributors
// For license information, please see license.txt

frappe.ui.form.on("Controlled Tool", {
	refresh(frm) {
		if (frm.is_new()) return;
		frm.add_custom_button(__("History"), () =>
			frappe.set_route("List", "Tool Transaction", { tool: frm.doc.name })
		);
		if (!frm.perm[0].write) return;
		const actions = {
			Available: __("Return to Service"),
			Damaged: __("Mark Damaged"),
			Lost: __("Mark Lost"),
			Retired: __("Retire"),
		};
		Object.entries(actions).forEach(([status, label]) => {
			if (status === frm.doc.status) return;
			frm.add_custom_button(label, () => change_status(frm, status, label), __("Status"));
		});
	},
	// Shown right away; the server sets it again on save.
	async measuring_instrument(frm) {
		const instrument = frm.doc.measuring_instrument;
		if (!instrument) return;
		const { message } = await frappe.db.get_value(
			"Measuring Instrument",
			instrument,
			"serial_no"
		);
		if (message && message.serial_no && frm.doc.measuring_instrument === instrument) {
			frm.set_value("serial_no", message.serial_no);
		}
	},
});

function change_status(frm, status, label) {
	const intro = frm.doc.holder
		? __("{0} has this tool now. This ends that checkout.", [
				frappe.utils.escape_html(frm.doc.holder_name || frm.doc.holder),
		  ])
		: "";
	frappe.prompt(
		[
			...(intro ? [{ fieldtype: "HTML", options: `<p>${intro}</p>` }] : []),
			{ fieldname: "note", fieldtype: "Small Text", label: __("Note"), reqd: 1 },
		],
		({ note }) =>
			frappe
				.call("hse.tool_control.locker.change_status", {
					tool: frm.doc.name,
					status,
					note,
				})
				.then(() => frm.reload_doc()),
		label,
		label
	);
}
