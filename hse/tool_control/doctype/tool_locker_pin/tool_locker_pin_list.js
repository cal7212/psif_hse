// Copyright (c) 2026, Calvin Johnston and contributors
// For license information, please see license.txt

frappe.listview_settings["Tool Locker PIN"] = {
	onload(list) {
		if (!frappe.model.can_write("Controlled Tool")) return;
		list.page.set_primary_action(__("Set PIN"), () => {
			const d = new frappe.ui.Dialog({
				title: __("Set Tool Locker PIN"),
				fields: [
					{
						fieldname: "employee",
						fieldtype: "Link",
						options: "Employee",
						label: __("Employee"),
						reqd: 1,
						get_query: () => ({ filters: { status: "Active" } }),
					},
					{
						fieldname: "pin",
						fieldtype: "Password",
						label: __("New PIN"),
						reqd: 1,
						no_strength_check: 1,
						description: __("4 to 8 digits. Let the employee type it."),
					},
				],
				primary_action_label: __("Set PIN"),
				primary_action({ employee, pin }) {
					frappe.call("hse.tool_control.pin.set_pin", { employee, pin }).then(() => {
						d.hide();
						list.refresh();
						frappe.show_alert({ message: __("PIN set"), indicator: "green" });
					});
				},
			});
			d.show();
		});
	},
};
