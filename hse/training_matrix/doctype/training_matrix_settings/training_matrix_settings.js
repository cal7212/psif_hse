// Copyright (c) 2026, Calvin Johnston and contributors
// For license information, please see license.txt

frappe.ui.form.on("Training Matrix Settings", {
	refresh(frm) {
		if (!frappe.user.has_role(["System Manager", "HR Manager", "Training Coordinator"])) {
			return;
		}
		frm.add_custom_button(
			__("Send Due Reminders Now"),
			() =>
				frappe.confirm(
					__(
						"Email everyone whose training has reached a Remind At point and reopen their LMS courses? Points already sent are not repeated."
					),
					() =>
						frappe.call({
							method: "hse.training_matrix.expiry_reminders.run_reminders_now",
							freeze: true,
							callback: (r) =>
								frappe.msgprint(
									__(
										"{0} reminder email(s) sent, {1} course(s) reopened, {2} matrix row(s) updated.",
										[r.message.emails, r.message.reopened, r.message.rows]
									)
								),
						})
				),
			__("Expiry Reminders")
		);
		frm.add_custom_button(
			__("Send Leadership Summary Now"),
			() =>
				frappe.call({
					method: "hse.training_matrix.expiry_reminders.send_summary_now",
					freeze: true,
					callback: (r) =>
						frappe.msgprint(
							r.message
								? __("Summary sent.")
								: __(
										"Nothing sent: no expiring training, no recipients, or the email is switched off in PSIF IMS Email Settings."
								  )
						),
				}),
			__("Expiry Reminders")
		);
	},
});
