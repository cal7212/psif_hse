// Repair records on the Quality and Repair Record (loaded alongside non_conformance.js).
// The Repair tab is the intake for a customer return; the repair work is done on the QC Unit
// repair form, which Open QC Unit Repair Form creates the first time and opens after that.
frappe.ui.form.on("Nonconformance Report", {
	record_type(frm) {
		if (frm.doc.record_type === "Repair" && !frm.doc.repair_received_date) {
			frm.set_value("repair_received_date", frappe.datetime.get_today());
		}
	},

	refresh(frm) {
		if (frm.doc.raised_from_repair && !frm.is_new()) {
			frm.add_custom_button(
				__("Repair {0}", [frm.doc.raised_from_repair]),
				() =>
					frappe.set_route("Form", "Nonconformance Report", frm.doc.raised_from_repair),
				__("View")
			);
		}
		if (frm.doc.record_type !== "Repair" || frm.is_new()) return;

		hse_repair_ncr_buttons(frm);
		if (frm.doc.status === "Open" && frm.perm[0] && frm.perm[0].write) {
			frm.add_custom_button(__("Raise NCR"), () => hse_raise_ncr_dialog(frm), __("Create"));
		}

		if (frm.doc.repair_qc_unit) {
			frm.add_custom_button(
				__("QC Unit Repair Form"),
				() => hse_open_repair_unit(frm.doc.repair_qc_unit),
				__("View")
			);
		} else if (frm.doc.status === "Open") {
			frm.dashboard.set_headline_alert(
				__(
					"Complete the intake on the Repair tab, then use Open QC Unit Repair Form to start the evaluation."
				),
				"blue"
			);
		}
	},

	repair_raise_ncr(frm) {
		if (frm.is_dirty()) frm.save().then(() => hse_raise_ncr_dialog(frm));
		else hse_raise_ncr_dialog(frm);
	},

	repair_open_qc_unit(frm) {
		if (frm.doc.repair_qc_unit) {
			hse_open_repair_unit(frm.doc.repair_qc_unit);
			return;
		}
		const go = () =>
			frappe.call({
				method: "hse.quality_metrics.repair.make_qc_unit_repair",
				args: { name: frm.doc.name },
				freeze: true,
				freeze_message: __("Opening the QC Unit repair form..."),
				callback: (r) => {
					if (r.message) hse_open_repair_unit(r.message);
				},
			});
		if (frm.is_new() || frm.is_dirty()) frm.save().then(go);
		else go();
	},
});

// Open the QC Unit on its Repair Evaluation tab.
function hse_open_repair_unit(name) {
	frappe.route_hooks.after_load = (unit_frm) => {
		if (unit_frm.fields_dict.tab_repair_eval) {
			unit_frm.scroll_to_field("repair_record");
		}
	};
	frappe.set_route("Form", "QC Unit", name);
}

// View > NCR for each NCR raised from this repair.
function hse_repair_ncr_buttons(frm) {
	frappe.db
		.get_list("Nonconformance Report", {
			filters: { raised_from_repair: frm.doc.name },
			fields: ["name", "status"],
			order_by: "creation asc",
		})
		.then((rows) => {
			for (const r of rows) {
				frm.add_custom_button(
					__("NCR {0} ({1})", [r.name, __(r.status)]),
					() => frappe.set_route("Form", "Nonconformance Report", r.name),
					__("View")
				);
			}
		});
}

function hse_raise_ncr_dialog(frm) {
	const d = new frappe.ui.Dialog({
		title: __("Raise an NCR from {0}", [frm.doc.name]),
		fields: [
			{
				fieldtype: "HTML",
				options: `<p class="text-muted">${__(
					"A formal NCR is raised with this repair's subject, RA Number and reported problem, linked back to this repair. If the repair has a QC Unit, the unit is on QC Hold until the NCR is resolved. This repair stays open."
				)}</p>`,
			},
			{
				fieldname: "source",
				label: __("Source"),
				fieldtype: "Select",
				options: [
					"Customer",
					"In-Process Inspection",
					"Final Inspection",
					"Supplier",
					"Other",
				].join("\n"),
				default: "Customer",
				reqd: 1,
			},
			{
				fieldname: "description",
				label: __("Nonconformance found"),
				fieldtype: "Small Text",
				reqd: 1,
			},
		],
		primary_action_label: __("Raise NCR"),
		primary_action(values) {
			frappe.call({
				method: "hse.quality_metrics.repair.raise_ncr",
				args: {
					name: frm.doc.name,
					source: values.source,
					description: values.description,
				},
				freeze: true,
				callback: (r) => {
					d.hide();
					if (r.message) frappe.set_route("Form", "Nonconformance Report", r.message);
				},
			});
		},
	});
	d.show();
}
