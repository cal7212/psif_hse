// QM-145 Approved Supplier list: status colours.
frappe.listview_settings["Approved Supplier"] = {
	add_fields: ["status", "risk_category"],
	get_indicator(doc) {
		const color = {
			Approved: "green",
			"Pending Setup": "orange",
			Restricted: "red",
			Removed: "gray",
		}[doc.status];
		return color
			? [__(doc.status), color, `status,=,${doc.status}`]
			: [__("No Status"), "gray"];
	},
};
