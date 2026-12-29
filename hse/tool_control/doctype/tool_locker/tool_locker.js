// Copyright (c) 2026, Calvin Johnston and contributors
// For license information, please see license.txt

frappe.ui.form.on("Tool Locker", {
	refresh(frm) {
		if (frm.is_new()) return;
		if (frm.perm[0].write && !frm.doc.disabled) {
			frm.add_custom_button(__("Open Locker Screen"), () =>
				window.open("/tool-locker?locker=" + encodeURIComponent(frm.doc.name), "_blank")
			);
		}
		frm.add_custom_button(__("Tools"), () =>
			frappe.set_route("List", "Controlled Tool", { home_locker: frm.doc.name })
		);
	},
});
