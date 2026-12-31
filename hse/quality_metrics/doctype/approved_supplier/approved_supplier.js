// Copyright (c) 2026, Calvin Johnston and contributors
// For license information, please see license.txt
// QM-145 Approved Supplier: the SCARs and SPARs raised against it, and buttons to raise one.

frappe.ui.form.on("Approved Supplier", {
	refresh(frm) {
		frm.get_field("actions_html").$wrapper.empty();
		if (frm.is_new()) return;
		["Corrective (SCAR)", "Preventive (SPAR)"].forEach((type) => {
			const short = type.includes("SPAR") ? __("SPAR") : __("SCAR");
			frm.add_custom_button(short, () => new_supplier_action(frm, type), __("Create"));
			frm.add_custom_button(
				__("{0}s", [short]),
				() =>
					frappe.set_route("List", "Nonconformance Report", {
						scar_required: 1,
						scar_approved_supplier: frm.doc.name,
						scar_type: type,
					}),
				__("View")
			);
		});
		render_supplier_actions(frm);
	},

	vendor_otd_pct(frm) {
		const pct = flt(frm.doc.vendor_otd_pct);
		const score = [
			[80, 5],
			[70, 4],
			[60, 3],
			[50, 2],
			[40, 1],
		].find(([mark]) => pct > mark);
		frm.set_value("otd_score", score ? score[1] : 0);
		set_total(frm);
	},
	quality_score: set_total,
	responsiveness_score: set_total,
});

// Mirrors set_scores() in approved_supplier.py; the server result on save is final.
function set_total(frm) {
	const total =
		cint(frm.doc.quality_score) + cint(frm.doc.responsiveness_score) + cint(frm.doc.otd_score);
	frm.set_value("total_score", total);
	frm.set_value("risk_category", total >= 10 ? "LOW" : total >= 7 ? "MEDIUM" : "HIGH");
}

function new_supplier_action(frm, type) {
	frappe.new_doc("Nonconformance Report", {
		subject: __("{0}: {1}", [
			type.includes("SPAR") ? __("SPAR") : __("SCAR"),
			frm.doc.supplier_name,
		]),
		source: "Supplier",
		crit_supplier: type.includes("SCAR") ? 1 : 0,
		scar_required: 1,
		scar_type: type,
		scar_approved_supplier: frm.doc.name,
		scar_supplier_name: frm.doc.supplier_name,
	});
}

function render_supplier_actions(frm) {
	const $w = frm.get_field("actions_html").$wrapper;
	frappe
		.call("hse.quality_metrics.supplier_links.get_supplier_actions", {
			approved_supplier: frm.doc.name,
		})
		.then(({ message }) => {
			const rows = (message && message.actions) || [];
			if (!rows.length) {
				$w.html(
					`<p class="text-muted">${__(
						"No SCARs or SPARs have been raised against this supplier."
					)}</p>`
				);
				return;
			}
			const esc = frappe.utils.escape_html;
			const color = {
				Issued: "blue",
				"Response Received": "orange",
				Rejected: "red",
				Approved: "green",
				Cancelled: "gray",
			};
			const today = frappe.datetime.get_today();
			const body = rows
				.map((r) => {
					const late =
						["Issued", "Rejected"].includes(r.status) &&
						r.response_due &&
						r.response_due < today;
					return `<tr>
						<td>${esc(r.type)}</td>
						<td><a href="/app/nonconformance-report/${encodeURIComponent(r.name)}">${esc(
						r.number || r.name
					)}</a></td>
						<td>${esc(r.record || "")}</td>
						<td>${esc(r.subject || "")}</td>
						<td><span class="indicator-pill ${color[r.status] || "gray"}">${esc(
						__(r.status || "")
					)}</span></td>
						<td>${r.issued ? frappe.datetime.str_to_user(r.issued) : ""}</td>
						<td class="${late ? "text-danger" : ""}">${
						r.response_due ? frappe.datetime.str_to_user(r.response_due) : ""
					}</td>
					</tr>`;
				})
				.join("");
			$w.html(`<table class="table table-bordered table-sm" style="font-size:12px">
				<thead><tr>
					<th>${__("Type")}</th><th>${__("Number")}</th><th>${__("NCR / Rework #")}</th>
					<th>${__("Subject")}</th><th>${__("Status")}</th><th>${__("Issued")}</th>
					<th>${__("Response Due")}</th>
				</tr></thead><tbody>${body}</tbody></table>`);
		});
}
