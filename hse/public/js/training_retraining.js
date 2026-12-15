// Copyright (c) 2026, Calvin Johnston and contributors
// For license information, please see license.txt
// Training Matrix: "Retraining Required" on incidents and NCR / CAPA (TRN-700 Rev 1 §4.10).

const TM_RETRAINING_TRIGGER = {
	"Injury_Illness Report": {
		reason_type: "Incident or Near Miss",
		employee_fields: ["employee_name"],
		actions: "corrective_actions",
	},
	"Nonconformance Report": {
		reason_type: "Nonconformance or CAPA",
		employee_fields: [],
		actions: "capa_actions",
	},
};

Object.keys(TM_RETRAINING_TRIGGER).forEach((doctype) => {
	frappe.ui.form.on(doctype, {
		refresh(frm) {
			if (frm.is_new() || !frappe.model.can_create("Retraining Assignment")) return;
			frm.add_custom_button(
				__("Retraining Required"),
				() => tm_pick_training_action(frm, TM_RETRAINING_TRIGGER[doctype]),
				__("Create")
			);
		},
	});
});

// The retraining completes a Training action on this report: an open one the user picks, or a
// new one added on submit.
function tm_pick_training_action(frm, trigger) {
	const open = (frm.doc[trigger.actions] || []).filter(
		(r) => r.action_type === "Training" && !r.date_done && !r.retraining_assignment
	);
	if (!open.length) {
		tm_new_retraining(frm, trigger, null);
		return;
	}
	const NEW = __("Add a new Training action");
	frappe.prompt(
		{
			fieldname: "action",
			fieldtype: "Select",
			label: __("Corrective action this retraining completes"),
			reqd: 1,
			options: open.map((r) => `${r.idx}: ${r.title || __("Training")}`).concat([NEW]),
		},
		(values) => {
			const row = open.find((r) => values.action.startsWith(`${r.idx}:`));
			tm_new_retraining(frm, trigger, row ? row.name : null);
		},
		__("Retraining Required")
	);
}

function tm_new_retraining(frm, trigger, action_row) {
	frappe.model.with_doctype("Retraining Assignment", () => {
		const doc = frappe.model.get_new_doc("Retraining Assignment");
		doc.reason_type = trigger.reason_type;
		doc.reference_doctype = frm.doctype;
		doc.reference_name = frm.doc.name;
		doc.reason = __("Retraining required following {0} {1}.", [__(frm.doctype), frm.doc.name]);
		doc.corrective_action = action_row;
		trigger.employee_fields
			.map((field) => frm.doc[field])
			.filter(Boolean)
			.forEach((employee) => {
				frappe.model.add_child(doc, "employees").employee = employee;
			});
		frappe.set_route("Form", doc.doctype, doc.name);
	});
}
