// Copyright (c) 2026, Calvin Johnston and contributors
// For license information, please see license.txt

/* global hse */

const SOP_PATH = "hse.document_control.doctype.sop.sop";
const SOP_LINE_TABLES = [
	"sop_roles",
	"definitions",
	"instructions",
	"related_documents",
	"records",
];

frappe.ui.form.on("SOP", {
	setup(frm) {
		frm.set_query("document_number", () => ({
			filters: { status: ["!=", "Obsolete"], origin: "Internal" },
		}));
		["author", "reviewer", "approver"].forEach((field) =>
			frm.set_query(field, () => ({ filters: { enabled: 1, user_type: "System User" } }))
		);
	},

	onload(frm) {
		if (frm.is_new() && frm.doc.document_number && !frm.doc.revision) {
			frm.trigger("document_number");
		}
	},

	refresh(frm) {
		const doc = frm.doc;
		if (doc.workflow_state === "Draft" && doc.return_reason) {
			frm.dashboard.set_headline(
				__("Returned: {0}", [frappe.utils.escape_html(doc.return_reason)]),
				"orange"
			);
		} else if (doc.workflow_state === "Approved") {
			frm.dashboard.set_headline(
				__(
					"Approved. Submit its Document Revision (under Connections) to issue it on the register."
				)
			);
		}
		if (doc.content) {
			hse.sop_word.style(frm.fields_dict.content.$wrapper);
			if (hse.sop_word.can_load() && doc.docstatus === 1) {
				frm.add_custom_button(__("Load Word File Again"), () => hse.sop_word.start(frm));
			}
		}
		// Writing in IMS is offered only while the SOP Approval workflow is turned on
		const writing = frappe.workflow.get_state_fieldname("SOP");
		if (writing && doc.workflow_state === "Issued" && frappe.model.can_create("SOP")) {
			frm.add_custom_button(__("New Revision"), () =>
				frappe.model.open_mapped_doc({ method: `${SOP_PATH}.make_new_revision`, frm })
			);
		}
	},

	document_number(frm) {
		if (!frm.doc.document_number || !frm.is_new()) return;
		frappe
			.call(`${SOP_PATH}.get_defaults`, { document_number: frm.doc.document_number })
			.then(({ message }) => {
				frm.set_value("department", message.department);
				if (!frm.doc.revision) frm.set_value("revision", message.revision);
				if (message.revision === "0" && !frm.doc.change_summary) {
					frm.set_value("change_summary", __("Initial Creation"));
				}
			});
	},

	before_workflow_action(frm) {
		if (frm.selected_workflow_action !== "Return to Author") return;
		// the page is frozen while an action runs: release it for the dialog
		frappe.dom.unfreeze();
		return new Promise((resolve, reject) => {
			let sent = false;
			const dialog = new frappe.ui.Dialog({
				title: __("Return to Author"),
				fields: [
					{
						fieldname: "reason",
						fieldtype: "Small Text",
						label: __("What needs to change"),
						reqd: 1,
					},
				],
				primary_action_label: __("Return"),
				primary_action({ reason }) {
					sent = true;
					dialog.hide();
					frappe.dom.freeze();
					frappe
						.xcall(`${SOP_PATH}.record_return_reason`, { name: frm.doc.name, reason })
						.then(resolve, reject);
				},
			});
			dialog.onhide = () => {
				if (!sent) {
					frappe.dom.freeze(); // the action's own handler unfreezes
					reject();
				}
			};
			dialog.show();
		});
	},
});

// First row of a section is an Item (4.1); the rows after it default to Steps.
frappe.ui.form.on(
	"SOP Line",
	Object.fromEntries(
		SOP_LINE_TABLES.map((table) => [
			`${table}_add`,
			(frm, cdt, cdn) => {
				const only_items = table !== "sop_roles" && table !== "instructions";
				if (only_items || locals[cdt][cdn].idx === 1) {
					frappe.model.set_value(cdt, cdn, "line_type", "Item");
				}
			},
		])
	)
);
