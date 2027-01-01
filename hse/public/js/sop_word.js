// Copyright (c) 2026, Calvin Johnston and contributors
// For license information, please see license.txt

/* global hse */

// Load an approved SOP from its Word file (hse/document_control/sop_import.py): choose the file,
// check the preview against the approval email, accept.
frappe.provide("hse.sop_word");

Object.assign(hse.sop_word, {
	path: "hse.document_control.sop_import",

	can_load() {
		return ["Quality Manager", "System Manager"].some((role) => frappe.user.has_role(role));
	},

	// frm: the form it was started from, if any
	start(frm) {
		if (!this.can_load()) {
			frappe.msgprint(
				__("SOPs are written in Word. The Quality Manager loads the approved Word file.")
			);
			return;
		}
		new frappe.ui.FileUploader({
			dialog_title: __("Choose the Approved Word File"),
			method: `${this.path}.upload`,
			allow_multiple: false,
			disable_file_browser: true,
			allow_web_link: false,
			allow_take_photo: false,
			allow_google_drive: false,
			allow_toggle_private: false,
			restrictions: { allowed_file_types: [".docx"] },
			// the first argument is only for a saved File
			on_success: (_file, response) => this.preview(response.message, frm),
		});
	},

	preview(data, frm) {
		const stopped = data.problems.length > 0;
		const release = data.action === "release";
		const dialog = new frappe.ui.Dialog({
			title: stopped ? __("This File Can't Be Loaded") : __("Check Before Loading"),
			size: "extra-large",
			fields: [
				{ fieldname: "summary", fieldtype: "HTML" },
				{ fieldtype: "Section Break", hidden: stopped },
				{
					fieldname: "approver",
					fieldtype: "Link",
					options: "User",
					label: __("Approver in IMS"),
					reqd: release && !stopped,
					hidden: stopped,
					default: data.approver,
					get_query: () => ({ filters: { user_type: "System User" } }),
					description: __("In the Word file: {0}", [
						frappe.utils.escape_html(data.revisions[0]?.approver || ""),
					]),
				},
				{ fieldtype: "Column Break" },
				{
					fieldname: "effective_date",
					fieldtype: "Date",
					label: __("Effective Date"),
					reqd: !stopped,
					hidden: stopped,
					read_only: !release,
					default: data.effective_date,
				},
				{ fieldtype: "Column Break" },
				{
					fieldname: "official_copy",
					fieldtype: "Data",
					label: __("Location of the Official Copy"),
					hidden: stopped,
					default: data.official_copy,
					description: __("The approved PDF or Word file on the M: drive."),
				},
				{ fieldtype: "Section Break", hidden: stopped },
				{ fieldname: "text", fieldtype: "HTML", hidden: stopped },
			],
			primary_action_label: stopped ? __("Choose Another File") : __("Load"),
			primary_action: (values) => {
				if (stopped) {
					dialog.hide();
					this.start(frm);
					return;
				}
				frappe
					.call({
						method: `${this.path}.load`,
						type: "POST",
						args: {
							token: data.token,
							approver: values.approver,
							effective_date: values.effective_date,
							official_copy: values.official_copy || "",
						},
						freeze: true,
						freeze_message: __("Loading the SOP"),
					})
					.then(({ message }) => {
						if (!message) return;
						dialog.hide();
						this.done(message, frm);
					});
			},
		});
		dialog.fields_dict.summary.$wrapper.html(this.summary(data));
		if (!stopped) {
			const $text = dialog.fields_dict.text.$wrapper;
			$text.html(`<div class="sop-word-page">${data.html}</div>`);
			this.style($text);
		}
		dialog.show();
	},

	done(result, frm) {
		const release = result.action === "release";
		frappe.show_alert(
			{
				message: release
					? __("{0} is loaded. Set the retraining and submit to issue it.", [result.sop])
					: __("{0} is loaded.", [result.sop]),
				indicator: "green",
			},
			10
		);
		if (frm?.doc.name === result.name) {
			frm.reload_doc();
			return;
		}
		// fetch them fresh: they may have been opened before this load
		frappe.model.clear_doc("SOP", result.sop);
		frappe.model.clear_doc(result.doctype, result.name);
		frappe.set_route("Form", result.doctype, result.name);
	},

	summary(data) {
		const esc = (text) => frappe.utils.escape_html(text || "");
		const list = (items, color, title) =>
			items.length
				? `<div class="alert alert-${color}"><b>${title}</b><ul class="mb-0">${items
						.map((item) => `<li>${item}</li>`)
						.join("")}</ul></div>`
				: "";
		const revision = esc(data.revisions[0]?.revision);
		const next = {
			release: __(
				"Loading records revision {0} as approved and drafts its Document Revision. Submit that to issue it.",
				[revision]
			),
			text: __("Revision {0} is already on the register. Loading adds its text.", [
				revision,
			]),
		}[data.action];
		const again = data.sop
			? ` ${__("{0} was loaded before. Its text will be replaced.", [esc(data.sop)])}`
			: "";
		const rows = data.revisions
			.map(
				(r) =>
					`<tr><td>${esc(r.revision)}</td><td>${esc(r.description)}</td><td>${esc(
						r.author
					)}</td><td>${esc(r.approver)}</td><td>${
						r.date ? frappe.datetime.str_to_user(r.date) : esc(r.date_text)
					}</td></tr>`
			)
			.join("");
		return `
			${list(data.problems, "danger", __("Fix these first"))}
			${list(data.warnings, "warning", __("Check these"))}
			<h4>${esc(data.number)} ${esc(data.title)}</h4>
			<p>${esc(data.purpose).replace(/\n/g, "<br>")}</p>
			<div class="table-responsive"><table class="table table-bordered table-sm">
				<tr><th>${__("Revision #")}</th><th>${__("Revision Description")}</th><th>${__(
			"Author"
		)}</th><th>${__("Approver")}</th><th>${__("Date")}</th></tr>
				${rows}
			</table></div>
			${data.problems.length ? "" : `<p>${next}${again}</p>`}`;
	},

	// The loaded text uses the print format's class names; this lays it out on screen
	style($wrapper) {
		$wrapper.addClass("sop-word");
		if (document.getElementById("sop-word-style")) return;
		$(`<style id="sop-word-style">
			.sop-word .sop-word-page { max-height: 60vh; overflow: auto; border: 1px solid var(--border-color); border-radius: var(--border-radius); padding: 16px; }
			.sop-word .like-disabled-input, .sop-word .ql-editor { max-height: none !important; height: auto !important; white-space: normal; }
			.sop-word .sec, .sop-word .ln { position: relative; margin: 0 0 8px 0; }
			.sop-word .sec { font-weight: 600; margin-top: 18px; padding-left: 36px; }
			.sop-word .no { position: absolute; left: 0; top: 0; }
			.sop-word .ln.item, .sop-word .ln.paragraph { padding-left: 36px; }
			.sop-word .ln.step { margin-left: 36px; padding-left: 28px; }
			.sop-word .ln.step.wide { padding-left: 48px; }
			.sop-word .ln.sub-step { margin-left: 64px; padding-left: 28px; }
			.sop-word .ln.sub-step.wide { padding-left: 56px; }
			.sop-word .ln.bullet { margin-left: 64px; padding-left: 18px; }
			.sop-word .ln.bullet.deep { margin-left: 88px; }
			.sop-word .ln.under-step { padding-left: 64px; }
			.sop-word .ln.figure, .sop-word .ln.caption { text-align: center; }
			.sop-word .ln.caption { font-style: italic; }
			.sop-word .center { text-align: center; }
			.sop-word .right { text-align: right; }
			.sop-word img { max-width: 100%; height: auto; }
			.sop-word table.grid { width: 100%; margin: 4px 0 12px; }
			.sop-word table.grid td { border: 1px solid var(--border-color); padding: 4px 6px; vertical-align: top; }
			@media (max-width: 767px) {
				.sop-word .ln.step { margin-left: 8px; }
				.sop-word .ln.sub-step, .sop-word .ln.bullet { margin-left: 24px; }
				.sop-word .ln.bullet.deep { margin-left: 36px; }
				.sop-word .ln.under-step { padding-left: 36px; }
			}
		</style>`).appendTo(document.head);
	},
});
