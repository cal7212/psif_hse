// Copyright (c) 2026, Calvin Johnston and contributors
// For license information, please see license.txt

frappe.ui.form.on("Retraining Assignment", {
	refresh(frm) {
		if (frm.doc.docstatus === 0) {
			frm.add_custom_button(__("Get Employees"), () => tm_get_employees(frm));
		}
		if (frm.doc.docstatus === 1 && frm.doc.reference_doctype && frm.doc.corrective_action) {
			frm.add_custom_button(__("Corrective Action"), () =>
				frappe.set_route("Form", frm.doc.reference_doctype, frm.doc.reference_name)
			);
		}
	},
});

function tm_get_employees(frm) {
	const dialog = new frappe.ui.Dialog({
		title: __("Get Employees"),
		fields: [
			{
				fieldname: "basis",
				fieldtype: "Select",
				label: __("Select"),
				reqd: 1,
				default: "All Active Employees",
				options: [
					"All Active Employees",
					"Department",
					"Training Role",
					"Designation",
					"Trained on the Courses",
				],
			},
			{
				fieldname: "department",
				fieldtype: "Link",
				options: "Department",
				label: __("Department"),
				depends_on: "eval:doc.basis=='Department'",
				mandatory_depends_on: "eval:doc.basis=='Department'",
			},
			{
				fieldname: "training_role",
				fieldtype: "Link",
				options: "Training Role",
				label: __("Training Role"),
				depends_on: "eval:doc.basis=='Training Role'",
				mandatory_depends_on: "eval:doc.basis=='Training Role'",
			},
			{
				fieldname: "designation",
				fieldtype: "Link",
				options: "Designation",
				label: __("Designation"),
				depends_on: "eval:doc.basis=='Designation'",
				mandatory_depends_on: "eval:doc.basis=='Designation'",
			},
			{
				fieldname: "note",
				fieldtype: "HTML",
				options: `<p class="text-muted small">${__(
					"Adds active employees not already listed. Managers get only their own team."
				)}</p>`,
			},
		],
		primary_action_label: __("Add"),
		primary_action(values) {
			const value = {
				Department: values.department,
				"Training Role": values.training_role,
				Designation: values.designation,
			}[values.basis];
			frappe.call({
				method: "hse.training_matrix.retraining.get_employees",
				args: {
					basis: values.basis,
					value: value || null,
					courses: (frm.doc.courses || [])
						.map((r) => r.training_requirement)
						.filter(Boolean),
				},
				freeze: true,
				callback: (r) => {
					const listed = new Set((frm.doc.employees || []).map((e) => e.employee));
					let added = 0;
					(r.message || []).forEach((e) => {
						if (listed.has(e.employee)) return;
						const row = frm.add_child("employees");
						row.employee = e.employee;
						row.employee_name = e.employee_name;
						added += 1;
					});
					frm.refresh_field("employees");
					dialog.hide();
					frappe.show_alert({
						message: __("{0} employee(s) added", [added]),
						indicator: added ? "green" : "orange",
					});
				},
			});
		},
	});
	dialog.show();
}
