// Copyright (c) 2026, Calvin Johnston and contributors
// For license information, please see license.txt

frappe.listview_settings["Controlled Document"] = {
	add_fields: ["status", "next_review_date", "pending_document_revision"],
	get_indicator(doc) {
		if (doc.status === "Issued") {
			if (doc.next_review_date && doc.next_review_date < frappe.datetime.get_today()) {
				return [__("Review Overdue"), "red", "status,=,Issued"];
			}
			return [__("Issued"), "green", "status,=,Issued"];
		}
		const colors = {
			"Not Started": "gray",
			Draft: "orange",
			"In Review": "blue",
			Obsolete: "darkgrey",
		};
		return [__(doc.status), colors[doc.status] || "gray", `status,=,${doc.status}`];
	},
};
