// Copyright (c) 2026, Calvin Johnston and contributors
// For license information, please see license.txt

const CO_API = "hse.change_orders.doctype.change_order.change_order";
const CO_ROLES = {
	quality: [
		"Quality Manager",
		"Production Manager",
		"Operations Manager",
		"Manufacturing Manager",
	],
	"Project Manager": ["Projects Manager", "Sales Manager", "Senior Management"],
	"Territory Manager": ["Sales Manager", "Senior Management"],
	"Senior Management": ["Senior Management"],
	sales: ["Sales User", "Sales Manager"],
	finance: ["Accounts Manager", "Accounts User"],
};

function co_can(...keys) {
	return frappe.user.has_role([...keys.flatMap((k) => CO_ROLES[k] || [k]), "System Manager"]);
}

function co_call(frm, method, args) {
	return frappe.xcall(`${CO_API}.${method}`, { name: frm.doc.name, ...args }).then((status) => {
		frappe.show_alert({ message: __("Change order: {0}", [__(status)]), indicator: "green" });
		return frm.reload_doc();
	});
}

// Buttons act on the saved record.
function co_button(frm, label, action, group) {
	frm.add_custom_button(
		label,
		() => {
			if (frm.is_dirty()) {
				frappe.msgprint(__("Save the change order first."));
				return;
			}
			action();
		},
		group
	);
}

function co_reason(frm, label, method, args) {
	frappe.prompt(
		{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 },
		(v) => co_call(frm, method, { ...args, reason: v.reason }),
		label
	);
}

function co_customer_response(frm) {
	const accepted = "eval:doc.response=='Accepted'";
	const d = new frappe.ui.Dialog({
		title: __("Customer Response (MAN-103 4.6)"),
		fields: [
			{
				fieldname: "response",
				fieldtype: "Select",
				label: __("Response"),
				options: ["Accepted", "Declined"],
				default: "Accepted",
				reqd: 1,
			},
			{ fieldname: "contact", fieldtype: "Data", label: __("Customer Contact"), reqd: 1 },
			{
				fieldname: "date",
				fieldtype: "Date",
				label: __("Date"),
				default: frappe.datetime.get_today(),
				reqd: 1,
			},
			{
				fieldname: "method",
				fieldtype: "Select",
				label: __("Accepted By Means Of"),
				options: ["", "Revised PO", "Signed Change Order Form", "Confirming Email"],
				depends_on: accepted,
				mandatory_depends_on: accepted,
			},
			{
				fieldname: "reference",
				fieldtype: "Data",
				label: __("Approval Reference"),
				description: __("e.g. the PO revision, or the date and subject of the email"),
				depends_on: accepted,
				mandatory_depends_on: accepted,
			},
			{
				fieldname: "attachment",
				fieldtype: "Attach",
				label: __("Customer Acceptance Document"),
				depends_on: accepted,
			},
			{ fieldname: "notes", fieldtype: "Small Text", label: __("Notes") },
		],
		primary_action_label: __("Record"),
		primary_action(v) {
			d.hide();
			co_call(frm, "record_customer_response", v);
		},
	});
	d.show();
}

// MAN-103 4.7: change notice to the Project Manager, Procurement, Production Manager and Finance.
function co_change_notice(frm) {
	const doc = frm.doc;
	const esc = (v) => frappe.utils.escape_html(v || "");
	const ship = doc.revised_ship_date
		? frappe.datetime.str_to_user(doc.revised_ship_date)
		: __("No change");
	new frappe.views.CommunicationComposer({
		doc,
		frm,
		subject: __("Change notice: PO {0} {1} ({2})", [
			doc.customer_po,
			doc.customer_co_no,
			doc.name,
		]),
		message: `<p>${__("Customer")}: ${esc(doc.customer_name)}<br>${__("PO")}: ${esc(
			doc.customer_po
		)}<br>${__("Change order")}: ${esc(doc.customer_co_no)} (${esc(doc.name)})</p>
			<p><b>${__("What changed")}</b><br>${esc(doc.description).replace(/\n/g, "<br>")}</p>
			<p><b>${__("Revised ship / completion date")}</b>: ${esc(ship)}</p>`,
	});
}

function co_customer_buttons(frm) {
	const doc = frm.doc;
	if (doc.status === "Pending") {
		if (doc.finance_required && !doc.finance_reviewed_by && co_can("finance")) {
			co_button(frm, __("Finance Reviewed"), () => co_call(frm, "finance_review"));
		}
		if (!doc.commercial_approved_by && co_can(doc.approval_level)) {
			co_button(
				frm,
				__("Commercial Approval"),
				() => co_call(frm, "approve", { approval: "Commercial" }),
				__("Approve")
			);
		}
		const design = doc.change_type === "Design" && doc.impact_safety;
		if (
			(doc.units || []).length &&
			!doc.administrative &&
			!doc.technical_approved_by &&
			(co_can("quality") || (design && co_can("Design Team")))
		) {
			co_button(
				frm,
				design ? __("Design Change Sign-off") : __("Quality / Production Approval"),
				() => co_call(frm, "approve", { approval: "Technical" }),
				__("Approve")
			);
		}
	}
	if (doc.status === "Awaiting Customer" && co_can("sales")) {
		co_button(frm, __("Customer Response"), () => co_customer_response(frm));
	}
	if (doc.status === "Approved" && co_can("sales")) {
		co_button(frm, __("Email Change Notice"), () => co_change_notice(frm));
		co_button(frm, __("Close"), () => co_call(frm, "close"));
	}
}

function co_headline(frm) {
	const doc = frm.doc;
	frm.dashboard.clear_headline();
	if (doc.order_type !== "Customer") return;
	if (doc.status === "Pending") {
		const waiting = [];
		if (doc.finance_required && !doc.finance_reviewed_by) waiting.push(__("Finance review"));
		if (!doc.commercial_approved_by)
			waiting.push(__("{0} approval", [__(doc.approval_level)]));
		if ((doc.units || []).length && !doc.administrative && !doc.technical_approved_by) {
			waiting.push(__("Quality / Production approval"));
		}
		if (waiting.length) {
			frm.dashboard.set_headline_alert(
				__("Waiting on: {0}", [waiting.join(", ")]),
				"orange"
			);
		}
	} else if (doc.status === "Awaiting Customer") {
		frm.dashboard.set_headline_alert(
			__("No work on this change until the customer accepts in writing (MAN-103 4.6)."),
			"blue"
		);
	}
}

frappe.ui.form.on("Change Order", {
	setup(frm) {
		frm.set_query("qc_unit", "units", () => ({
			filters: { status: ["!=", "Cancelled"] },
		}));
	},

	refresh(frm) {
		frm.trigger("set_source_options");
		if (frm.doc.raised_from) frm.set_df_property("order_type", "read_only", 1);
		if (frm.is_new()) return;
		const doc = frm.doc;
		co_headline(frm);
		if (doc.order_type === "Customer") {
			co_customer_buttons(frm);
		} else if (doc.status === "Pending") {
			const design = doc.change_type === "Design" && doc.impact_safety;
			if (co_can("quality") || (design && co_can("Design Team"))) {
				co_button(frm, design ? __("Sign Off") : __("Approve"), () =>
					co_call(frm, "approve")
				);
			}
		}
		const more = __("Status");
		if (["Pending", "Awaiting Customer"].includes(doc.status)) {
			co_button(
				frm,
				__("Reject"),
				() => co_reason(frm, __("Reject"), "stop", { status: "Rejected" }),
				more
			);
			co_button(
				frm,
				__("Cancel Change Order"),
				() => co_reason(frm, __("Cancel Change Order"), "stop", { status: "Cancelled" }),
				more
			);
		}
		if (!["Pending", "Closed"].includes(doc.status)) {
			co_button(
				frm,
				__("Set Back to Pending"),
				() => co_reason(frm, __("Set Back to Pending"), "set_back_to_pending"),
				more
			);
		}
	},

	order_type(frm) {
		frm.set_value("source", frm.doc.order_type === "Customer" ? "Customer" : "");
		frm.trigger("set_source_options");
	},

	set_source_options(frm) {
		const customer = frm.doc.order_type === "Customer";
		frm.set_df_property(
			"source",
			"options",
			customer
				? ["Customer"]
				: [
						"",
						"Engineering & Design",
						"Production",
						// A deviation (QM-144) can be asked for by the customer.
						...(frm.doc.raised_from ? ["Customer"] : []),
				  ]
		);
		frm.set_df_property("source", "reqd", customer ? 0 : 1);
		frm.set_df_property("source", "read_only", customer ? 1 : 0);
		if (customer && frm.doc.source !== "Customer") frm.set_value("source", "Customer");
	},
});

frappe.ui.form.on("QC RFD Cost Line", {
	qty: co_line_total,
	unit_price: co_line_total,
	amount: co_total,
	cost_lines_remove: co_total,
});

function co_line_total(frm, cdt, cdn) {
	const row = locals[cdt][cdn];
	if (flt(row.qty) && flt(row.unit_price)) {
		frappe.model.set_value(cdt, cdn, "amount", flt(row.qty) * flt(row.unit_price));
	}
}

function co_total(frm) {
	const total = (frm.doc.cost_lines || []).reduce((sum, r) => sum + flt(r.amount), 0);
	frm.set_value("change_value", total);
}

frappe.ui.form.on("Change Order Unit", {
	pick_stages(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (!row.qc_unit) {
			frappe.msgprint(__("Pick the QC Unit first."));
			return;
		}
		frappe
			.xcall("hse.shop_qc.utils.get_applicable_stages", { qc_unit: row.qc_unit })
			.then((stages) => {
				if (!(stages || []).length) {
					frappe.msgprint(__("This unit has no QC stages yet."));
					return;
				}
				const chosen = new Set(
					(row.affected_stages || "").split("\n").map((s) => s.trim())
				);
				frappe.prompt(
					{
						fieldname: "stages",
						fieldtype: "MultiCheck",
						columns: 2,
						options: stages.map((s) => ({
							label: s,
							value: s,
							checked: chosen.has(s),
						})),
					},
					(v) =>
						frappe.model.set_value(
							cdt,
							cdn,
							"affected_stages",
							(v.stages || []).join("\n")
						),
					__("Stages This Change Affects"),
					__("Set")
				);
			});
	},
});
