// Copyright (c) 2026, Calvin Johnston and contributors
// For license information, please see license.txt

/* global hse */

frappe.listview_settings["SOP"] = {
	add_fields: ["workflow_state"],
	get_indicator(doc) {
		const colors = {
			Draft: "orange",
			"In Review": "blue",
			"Pending Approval": "orange",
			Approved: "blue",
			Issued: "green",
			Superseded: "gray",
			Withdrawn: "red",
		};
		const state = doc.workflow_state || "Draft";
		return [__(state), colors[state] || "gray", `workflow_state,=,${state}`];
	},
	onload(listview) {
		if (hse.sop_word.can_load()) {
			listview.page.add_inner_button(__("Load from Word"), () => hse.sop_word.start());
		}
	},
	// "Add SOP" writes one in IMS, which needs the SOP Approval workflow turned on
	primary_action() {
		if (frappe.workflow.get_state_fieldname("SOP")) {
			frappe.new_doc("SOP");
		} else {
			hse.sop_word.start();
		}
	},
};
