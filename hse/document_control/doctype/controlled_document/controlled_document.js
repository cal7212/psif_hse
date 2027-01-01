// Copyright (c) 2026, Calvin Johnston and contributors
// For license information, please see license.txt

/* global hse */

frappe.ui.form.on("Controlled Document", {
	refresh(frm) {
		if (frm.is_new()) return;
		const doc = frm.doc;
		if (doc.status !== "Obsolete" && frappe.model.can_create("Document Revision")) {
			frm.add_custom_button(__("New Revision"), () =>
				frappe.new_doc("Document Revision", { document_number: doc.name })
			);
		}
		if (doc.status !== "Obsolete" && doc.origin === "Internal") {
			if (hse.sop_word.can_load()) {
				frm.add_custom_button(__("Load SOP from Word"), () => hse.sop_word.start(frm));
			}
			// offered only while the SOP Approval workflow is turned on
			if (frappe.model.can_create("SOP") && frappe.workflow.get_state_fieldname("SOP")) {
				frm.add_custom_button(__("Write SOP"), () => write_sop(doc.name));
			}
		}
		const can_review =
			doc.status === "Issued" &&
			(frappe.session.user === doc.process_owner || frm.perm[0].write);
		if (can_review) {
			frm.add_custom_button(__("Record Review"), () => record_review(frm));
		}
		if (doc.pending_document_revision) {
			frm.dashboard.set_headline(
				__("Rev {0} is approved and becomes current on {1}.", [
					doc.pending_revision,
					frappe.datetime.str_to_user(doc.pending_effective_date),
				])
			);
		} else if (doc.status === "Issued" && doc.next_review_date) {
			const days = frappe.datetime.get_day_diff(
				doc.next_review_date,
				frappe.datetime.get_today()
			);
			if (days <= 30) {
				frm.dashboard.set_headline(
					days < 0
						? __("Periodic review overdue since {0}.", [
								frappe.datetime.str_to_user(doc.next_review_date),
						  ])
						: __("Periodic review due {0}.", [
								frappe.datetime.str_to_user(doc.next_review_date),
						  ]),
					days < 0 ? "red" : "orange"
				);
			}
		}
	},
});

// Opens the SOP in progress, or starts the next revision from the issued one, or a new SOP.
function write_sop(document_number) {
	frappe.db
		.get_list("SOP", {
			filters: { document_number, docstatus: ["<", 2] },
			fields: ["name", "workflow_state"],
		})
		.then((sops) => {
			const open = sops.find((s) => !["Issued", "Superseded"].includes(s.workflow_state));
			const issued = sops.find((s) => s.workflow_state === "Issued");
			if (open) {
				frappe.set_route("Form", "SOP", open.name);
			} else if (issued) {
				frappe.model.open_mapped_doc({
					method: "hse.document_control.doctype.sop.sop.make_new_revision",
					source_name: issued.name,
				});
			} else {
				frappe.new_doc("SOP", { document_number });
			}
		});
}

function record_review(frm) {
	frappe.prompt(
		{
			fieldname: "review_date",
			fieldtype: "Date",
			label: __("Review Date"),
			default: frappe.datetime.get_today(),
			reqd: 1,
			description: __(
				"The document was reviewed and needs no change. To change it, use New Revision instead."
			),
		},
		({ review_date }) =>
			frappe
				.call(
					"hse.document_control.doctype.controlled_document.controlled_document.record_review",
					{ name: frm.doc.name, review_date }
				)
				.then(() => frm.reload_doc()),
		__("Record Review"),
		__("Record")
	);
}
