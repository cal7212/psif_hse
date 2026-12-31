// Copyright (c) 2026, Calvin Johnston and contributors
// For license information, please see license.txt

const OWN_STEPS = "This Template";

frappe.ui.form.on("QC Test Procedure Template", {
	product_type(frm) {
		// Only power units have Pump / Motor Groups to build steps from.
		if (frm.doc.product_type !== "Power Unit") frm.set_value("steps_from", OWN_STEPS);
	},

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
		if (
			!frm.is_new() &&
			frm.perm[0] &&
			frm.perm[0].write &&
			!locked &&
			frm.doc.steps_from !== OWN_STEPS
		) {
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

// A template's own steps: a new row carries on the section above it.
frappe.ui.form.on("QC Test Procedure Template Step", {
	steps_add(frm, cdt, cdn) {
		if (frm.doc.steps_from !== OWN_STEPS) return;
		const row = locals[cdt][cdn];
		const above = (frm.doc.steps || []).find((r) => r.idx === row.idx - 1);
		if (!above) return;
		frappe.model.set_value(cdt, cdn, "section", above.section);
		frappe.model.set_value(cdt, cdn, "repeat_for", above.repeat_for);
	},
});
