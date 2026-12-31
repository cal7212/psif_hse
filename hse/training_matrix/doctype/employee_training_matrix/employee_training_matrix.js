// Copyright (c) 2026, Calvin Johnston and contributors
// For license information, please see license.txt

const TM_STATUS_COLORS = {
	Completed: "green",
	"In Progress": "blue",
	Due: "orange",
	Overdue: "red",
	"Not Started": "gray",
	"Confirm Applicability": "purple",
	"Not Applicable": "light-gray",
};

frappe.ui.form.on("Employee Training Matrix", {
	setup(frm) {
		frm.set_indicator_formatter(
			"training_requirement",
			(doc) => TM_STATUS_COLORS[doc.status] || "gray"
		);
	},

	refresh(frm) {
		if (frm.is_new()) return;
		if (!frm.doc.active) {
			frm.dashboard.set_headline_alert(
				__("Employee is not active. The matrix is kept for the record."),
				"gray"
			);
		} else if (frm.doc.overdue_count) {
			frm.dashboard.set_headline_alert(
				__(
					"{0} required course(s) overdue. Escalate to the Manager and HR Manager (TRN-700 §4.9).",
					[frm.doc.overdue_count]
				),
				"red"
			);
		} else if (frm.doc.confirm_count) {
			frm.dashboard.set_headline_alert(
				__("{0} conditional course(s) need the Manager to confirm whether they apply.", [
					frm.doc.confirm_count,
				]),
				"purple"
			);
		}
		if (frm.doc.no_lms_login) {
			frm.dashboard.add_comment(
				__("This employee has no user login, so training cannot be completed in the LMS."),
				"orange",
				true
			);
		}
		if (frappe.user.has_role(["System Manager", "HR Manager", "Training Coordinator"])) {
			frm.add_custom_button(__("Sync from HR"), () =>
				frappe
					.call({
						method: "hse.training_matrix.matrix.sync_employee_matrix",
						args: { employee: frm.doc.employee },
						freeze: true,
					})
					.then(() => frm.reload_doc())
			);
		}
		frm.add_custom_button(__("Training Matrix Report"), () =>
			frappe.set_route("query-report", "Training Matrix", { employee: frm.doc.employee })
		);
		tm_manager_buttons(frm);
	},
});

const TM_SKILLS = "hse.training_matrix.skills";

function tm_manager_buttons(frm) {
	// managers act on their team, never on their own matrix (the server checks this too)
	if (!frm.doc.active || frm.doc.user_id === frappe.session.user) return;
	const group = __("Manager");
	const ready = (frm.doc.skills || []).filter((s) => s.status === "Ready for Authorization");
	ready.forEach((s) =>
		frm.add_custom_button(
			__("Authorize {0}", [s.skill]),
			() =>
				frappe.new_doc("Skill Authorization", {
					employee: frm.doc.employee,
					skill: s.skill,
				}),
			group
		)
	);
	frm.add_custom_button(
		__("Set Target Skill"),
		() =>
			frappe.prompt(
				[
					{
						fieldname: "skill",
						label: __("Skill"),
						fieldtype: "Link",
						options: "Skill Definition",
						reqd: 1,
					},
					{
						fieldname: "due_date",
						label: __("Target Date"),
						fieldtype: "Date",
						reqd: 1,
					},
					{ fieldname: "notes", label: __("Notes"), fieldtype: "Small Text" },
				],
				(values) =>
					frappe
						.call(`${TM_SKILLS}.set_target_skill`, {
							employee: frm.doc.employee,
							...values,
						})
						.then(() => frm.reload_doc()),
				__("Development target")
			),
		group
	);
	if ((frm.doc.target_skills || []).length) {
		frm.add_custom_button(
			__("Remove Target Skill"),
			() =>
				frappe.prompt(
					{
						fieldname: "skill",
						label: __("Skill"),
						fieldtype: "Select",
						options: frm.doc.target_skills.map((t) => t.skill),
						reqd: 1,
					},
					(values) =>
						frappe
							.call(`${TM_SKILLS}.remove_target_skill`, {
								employee: frm.doc.employee,
								skill: values.skill,
							})
							.then(() => frm.reload_doc())
				),
			group
		);
	}
	frm.add_custom_button(
		__("Return from Absence"),
		() =>
			frappe.prompt(
				[
					{
						fieldname: "absence_from",
						label: __("Away From"),
						fieldtype: "Date",
						reqd: 1,
					},
					{
						fieldname: "return_date",
						label: __("Returned On"),
						fieldtype: "Date",
						reqd: 1,
					},
					{
						fieldname: "extra_courses",
						label: __("Also Retrain On"),
						fieldtype: "MultiSelectList",
						get_data: () =>
							(frm.doc.items || [])
								.filter((r) => r.is_required)
								.map((r) => ({
									value: r.training_requirement,
									description: r.course_title,
								})),
						description: __(
							"High-hazard and practically evaluated courses are included automatically."
						),
					},
				],
				(values) =>
					frappe
						.call("hse.training_matrix.retraining.record_return_from_absence", {
							employee: frm.doc.employee,
							absence_from: values.absence_from,
							return_date: values.return_date,
							extra_courses: values.extra_courses || [],
						})
						.then(() => frm.reload_doc()),
				__("Return from absence (TRN-700 §4.10)")
			),
		group
	);
	const conditional = (frm.doc.items || []).filter((r) => r.status === "Confirm Applicability");
	if (conditional.length) {
		frm.add_custom_button(
			__("Confirm Conditional Courses"),
			async () => {
				// TRN-700 4.9.3: the employee's Manager decides; the Training Coordinator records it.
				const { message } = await frappe.db.get_value(
					"Employee",
					frm.doc.employee,
					"reports_to"
				);
				const manager = (message && message.reports_to) || null;
				frappe.prompt(
					[
						{
							fieldname: "training_requirement",
							label: __("Course"),
							fieldtype: "Select",
							options: conditional.map((r) => r.training_requirement),
							reqd: 1,
						},
						{
							fieldname: "applicability",
							label: __("Does the task or hazard apply?"),
							fieldtype: "Select",
							options: "Applies\nNot Applicable",
							reqd: 1,
						},
						{
							fieldname: "decided_by",
							label: __("Decided By (Manager)"),
							fieldtype: "Link",
							options: "Employee",
							default: manager,
							description: __(
								"The employee's Manager decides (for a Manager, the person they report to). When that Manager enters it, they are recorded automatically."
							),
						},
					],
					(values) =>
						frappe
							.call(`${TM_SKILLS}.set_applicability`, {
								employee: frm.doc.employee,
								...values,
							})
							.then(() => frm.reload_doc()),
					__("Conditional course")
				);
			},
			group
		);
	}
}
