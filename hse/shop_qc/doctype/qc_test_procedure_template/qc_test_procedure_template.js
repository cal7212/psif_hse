// Copyright (c) 2026, Calvin Johnston and contributors
// For license information, please see license.txt

frappe.ui.form.on("QC Test Procedure Template", {
	refresh(frm) {
		const locked = frm.doc.status === "Approved" && !frm.is_dirty();
		frm.set_df_property("steps", "read_only", locked ? 1 : 0);
		frm.set_df_property("revision", "read_only", locked ? 1 : 0);
		if (locked) {
			frm.dashboard.add_comment(
				__(
					"Approved: used for every unit it fits. To change the wording, set the status to Draft and raise the revision."
				),
				"blue",
				true
			);
		}
		if (!frm.is_new() && frm.perm[0] && frm.perm[0].write && !locked) {
			frm.add_custom_button(__("Add Missing Steps"), () =>
				frm.call("add_missing_steps").then((r) => {
					frm.dirty();
					frappe.show_alert({
						message: r.message
							? __("{0} step(s) added with the built-in wording.", [r.message])
							: __("Every generated step is already worded."),
						indicator: "green",
					});
				})
			);
		}
		if (!frm.is_new()) {
			frm.add_custom_button(__("Work Instruction"), () =>
				frappe.set_route("print", frm.doctype, frm.doc.name, {
					format: "Test Procedure Work Instruction",
				})
			);
		}
	},
});
