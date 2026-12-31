// QM-134 SCAR / SPAR on Nonconformance Report (loaded alongside non_conformance.js)
// Mirrors hse/quality_metrics/scar.py: the Type decides containment and the analysis methods.
const SCAR_CORRECTIVE = "Corrective (SCAR)";
const SCAR_PREVENTIVE = "Preventive (SPAR)";
const SCAR_ANALYSIS_METHODS = {
	[SCAR_CORRECTIVE]: ["5 Whys", "Fishbone (Ishikawa)", "8D", "Fault Tree", "Other"],
	[SCAR_PREVENTIVE]: ["FMEA", "Process Capability Review", "Trend Analysis", "Other"],
};
const SCAR_CONTAINMENT_CHECKS = ["scar_quarantine", "scar_sort", "scar_return", "scar_rework"];

function scar_is_preventive(frm) {
	return frm.doc.scar_type === SCAR_PREVENTIVE;
}

function scar_label(frm) {
	return scar_is_preventive(frm) ? __("SPAR") : __("SCAR");
}

// Labels and analysis methods that fit the Type.
function scar_apply_type(frm) {
	const preventive = scar_is_preventive(frm);
	const action = preventive ? __("Preventive Action") : __("Corrective Action");
	const labels = {
		scar_no: preventive ? __("SPAR Number") : __("SCAR Number"),
		scar_discrepancy: preventive
			? __("Potential Problem Description")
			: __("Discrepancy Description"),
		scar_root_cause: preventive ? __("Risk / Trend Analysis") : __("Root Cause Analysis"),
		scar_actions: preventive ? __("Preventive Actions") : __("Corrective Actions"),
		scar_rejection_reason: __("Reason {0} Rejected", [action]),
		scar_rejected_by: __("{0} Rejected By", [action]),
		scar_approved_by: __("{0} Approved By", [action]),
	};
	Object.entries(labels).forEach(([f, label]) => frm.set_df_property(f, "label", label));
	frm.set_df_property(
		"scar_actions_section",
		"label",
		preventive ? __("Preventive Actions") : __("Corrective Actions")
	);
	frm.set_df_property(
		"scar_supplier_section",
		"label",
		preventive
			? __("Completed by Supplier: Risk / Trend Analysis")
			: __("Completed by Supplier: Root Cause Analysis")
	);
	const methods = SCAR_ANALYSIS_METHODS[frm.doc.scar_type || SCAR_CORRECTIVE];
	frm.set_df_property("scar_analysis_method", "options", ["", ...methods].join("\n"));
	frm.refresh_fields();
}

frappe.ui.form.on("Nonconformance Report", {
	setup(frm) {
		frm.set_query("scar_approved_supplier", () => ({
			filters: { status: ["!=", "Removed"] },
		}));
	},

	refresh(frm) {
		scar_apply_type(frm);
		if (frm.is_new()) return;
		const supplier_flagged =
			frm.doc.record_type === "Rework"
				? frm.doc.rw_crit_supplier === "Yes"
				: frm.doc.crit_supplier;
		if (!frm.doc.scar_required) {
			if (supplier_flagged) {
				frm.dashboard.set_headline_alert(
					__(
						"The supplier criterion is marked. Tick SCAR / SPAR Required on the SCAR / SPAR tab if a SCAR is issued."
					),
					"blue"
				);
			}
			return;
		}

		frm.add_custom_button(
			__("{0} Report", [scar_label(frm)]),
			() => {
				const url =
					"/printview?doctype=" +
					encodeURIComponent(frm.doctype) +
					"&name=" +
					encodeURIComponent(frm.doc.name) +
					"&format=" +
					encodeURIComponent("QM-134 SCAR Report") +
					"&no_letterhead=1&trigger_print=0";
				window.open(url, "_blank");
			},
			__("View")
		);
		if (frm.doc.scar_approved_supplier) {
			frm.add_custom_button(
				__("Approved Supplier"),
				() =>
					frappe.set_route("Form", "Approved Supplier", frm.doc.scar_approved_supplier),
				__("View")
			);
		}

		const status = frm.doc.scar_status;
		const due = frm.doc.scar_response_due;
		if (["Issued", "Rejected"].includes(status) && due && due < frappe.datetime.get_today()) {
			frm.dashboard.set_headline_alert(
				__("{0} {1}: the supplier response was due {2}.", [
					scar_label(frm),
					frm.doc.scar_no,
					frappe.datetime.str_to_user(due),
				]),
				"orange"
			);
		}
	},

	scar_required(frm) {
		if (!frm.doc.scar_required) return;
		if (!frm.doc.scar_type) frm.set_value("scar_type", SCAR_CORRECTIVE);
		if (!frm.doc.scar_issued_date)
			frm.set_value("scar_issued_date", frappe.datetime.get_today());
		if (!frm.doc.scar_status) frm.set_value("scar_status", "Issued");
	},

	scar_type(frm) {
		if (scar_is_preventive(frm)) {
			// No nonconforming product exists yet: nothing to contain.
			frm.set_value("scar_containment", "N/A");
			SCAR_CONTAINMENT_CHECKS.forEach((f) => frm.set_value(f, 0));
			frm.set_value("scar_containment_actions", "");
		} else if (frm.doc.scar_containment === "N/A") {
			frm.set_value("scar_containment", "");
		}
		const methods = SCAR_ANALYSIS_METHODS[frm.doc.scar_type || SCAR_CORRECTIVE];
		if (frm.doc.scar_analysis_method && !methods.includes(frm.doc.scar_analysis_method)) {
			frm.set_value("scar_analysis_method", "");
		}
		scar_apply_type(frm);
	},

	scar_approved_supplier(frm) {
		if (!frm.doc.scar_approved_supplier) return;
		frappe.db
			.get_value("Approved Supplier", frm.doc.scar_approved_supplier, [
				"supplier_name",
				"status",
			])
			.then(({ message: r }) => {
				if (!r) return;
				if (!frm.doc.scar_supplier_name)
					frm.set_value("scar_supplier_name", r.supplier_name);
				if (["Restricted", "Removed"].includes(r.status)) {
					frappe.show_alert(
						{
							message: __("{0} is {1} on the Approved Supplier List.", [
								r.supplier_name,
								__(r.status),
							]),
							indicator: "orange",
						},
						7
					);
				}
			});
	},

	// A new action row takes the type of the report; the supplier names its Person Responsible.
	scar_actions_add(frm, cdt, cdn) {
		frappe.model.set_value(
			cdt,
			cdn,
			"action_type",
			scar_is_preventive(frm) ? "Preventive Action" : "Corrective Action"
		);
	},

	scar_status(frm) {
		const today = frappe.datetime.get_today();
		const stamp = {
			"Response Received": "scar_response_received",
			Rejected: "scar_rejected_date",
			Approved: "scar_approved_date",
		}[frm.doc.scar_status];
		if (stamp && !frm.doc[stamp]) frm.set_value(stamp, today);
	},
});
