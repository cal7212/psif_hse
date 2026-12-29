frappe.listview_settings["Controlled Tool"] = {
	add_fields: ["status", "due_back"],
	get_indicator(doc) {
		if (
			doc.status === "Checked Out" &&
			doc.due_back &&
			doc.due_back < frappe.datetime.now_datetime()
		)
			return [__("Overdue"), "red", "status,=,Checked Out"];
		const colors = {
			Available: "green",
			"Checked Out": "orange",
			Damaged: "red",
			Lost: "red",
			Retired: "gray",
		};
		return [__(doc.status), colors[doc.status] || "gray", "status,=," + doc.status];
	},
};
