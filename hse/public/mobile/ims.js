// PSIF IMS for phones and tablets (/ims): home icons, search, barcode scan, unit page, change orders
// and the incident report. Plain JavaScript on its own page, outside the Frappe desk, so it stays small
// and can be made to work offline later. Server side: hse/mobile (api.py, incident.py,
// change_order.py).
(() => {
	const BOOT = window.IMS_BOOT;
	const API = "hse.mobile.api.";
	const INCIDENT = "hse.mobile.incident.";
	const CHANGE = "hse.mobile.change_order.";
	const SCANNER = "/assets/frappe/node_modules/html5-qrcode/html5-qrcode.min.js";
	const root = document.getElementById("ims");

	const ICONS = {
		back: "m15 5-7 7 7 7",
		go: "m9 5 7 7-7 7",
		search: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM21 21l-4.9-4.9",
		scan: "M3 7V5a2 2 0 0 1 2-2h2M17 3h2a2 2 0 0 1 2 2v2M21 17v2a2 2 0 0 1-2 2h-2M7 21H5a2 2 0 0 1-2-2v-2M7 12h10",
		qc: "M9 3h6v4H9zM15 5h3a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h3M9 14l2 2 4-4",
		asset: "M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.8-3.8a6 6 0 0 1-7.9 7.9l-6.9 6.9a2.1 2.1 0 0 1-3-3l6.9-6.9a6 6 0 0 1 7.9-7.9z",
		housekeeping:
			"M13 11l8-8M14.6 12.6c.8.8.9 2.1.2 3L10 22l-8-8 6.4-4.8c.9-.7 2.2-.6 3 .2zM6.8 10.4l6.8 6.8",
		rework: "M3 12a9 9 0 0 1 15-6.7L21 8M21 3v5h-5M21 12a9 9 0 0 1-15 6.7L3 16M8 16H3v5",
		ncr: "M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0zM12 9v4M12 17h.01",
		incident: "M9 3h6v6h6v6h-6v6H9v-6H3V9h6z",
		find: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM21 21l-4.9-4.9",
		drafts: "M4 20h4L19 9l-4-4L4 16zM13 7l4 4",
		supplies: "M2 3h3l2.7 12h11l2.3-9H6M9 20h.01M17 20h.01",
		instruments: "M12 14l4-4M3.3 19a10 10 0 1 1 17.4 0z",
		sds: "M9 3v7L4.2 18a2 2 0 0 0 1.8 3h12a2 2 0 0 0 1.8-3L15 10V3M8 3h8M7 16h10",
		training: "M22 10 12 5 2 10l10 5zM6 12v5c3 3 9 3 12 0v-5",
		team: "M22 10 12 5 2 10l10 5zM6 12v5c3 3 9 3 12 0v-5",
		status: "M3 3v18h18M18 17V9M13 17V5M8 17v-3",
		change: "M14 3v5h5M13 21H6a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h8l5 5v3M8 12h5M8 16h3M15 21l.7-2.8 4.6-4.6 2.1 2.1-4.6 4.6z",
		pin: "M6 11h12a1 1 0 0 1 1 1v8a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1v-8a1 1 0 0 1 1-1zM8 11V7a4 4 0 0 1 8 0v4",
	};
	const icon = (name, size = 24) =>
		`<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${
			ICONS[name] || ""
		}"/></svg>`;

	const esc = (v) =>
		String(v == null ? "" : v).replace(
			/[&<>"']/g,
			(c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
		);
	const $ = (selector, within = root) => within.querySelector(selector);
	const $$ = (selector, within = root) => [...within.querySelectorAll(selector)];
	const id = () =>
		window.crypto && crypto.randomUUID
			? crypto.randomUUID()
			: [...crypto.getRandomValues(new Uint8Array(16))]
					.map((b) => b.toString(16).padStart(2, "0"))
					.join("");

	// ------------------------------------------------------------------ server
	function server_message(body) {
		try {
			const first = JSON.parse(JSON.parse(body._server_messages)[0]).message;
			return new DOMParser().parseFromString(first, "text/html").body.textContent;
		} catch (e) {
			return "";
		}
	}

	async function call(method, args = {}, file) {
		const options = {
			method: "POST",
			headers: { Accept: "application/json", "X-Frappe-CSRF-Token": BOOT.csrf_token },
		};
		if (file) {
			options.body = new FormData();
			Object.entries(args).forEach(([k, v]) => options.body.append(k, v));
			options.body.append("file", file, "photo.jpg");
		} else {
			options.headers["Content-Type"] = "application/json";
			options.body = JSON.stringify(args);
		}
		let response;
		try {
			response = await fetch("/api/method/" + method, options);
		} catch (e) {
			throw new Error("No connection. Check your signal and try again.");
		}
		const body = await response.json().catch(() => ({}));
		if (response.ok) return body.message;
		if (response.status === 401 || body.session_expired) {
			throw new Error("You have been signed out. Sign in again, then come back here.");
		}
		if (response.status === 429) throw new Error("Too many tries. Wait a few minutes.");
		throw new Error(server_message(body) || "Something went wrong. Try again.");
	}

	// ------------------------------------------------------------------ page pieces
	const top_bar = (title, extra = "") => `
		<header class="top"><div class="wrap">
			<div class="top-row">
				<a class="icon-btn" href="#/" aria-label="Back to home">${icon("back")}</a>
				<h1>${esc(title)}</h1>
			</div>${extra}
		</div></header>`;
	const scan_button = `<button type="button" class="btn gold" data-scan>${icon(
		"scan"
	)} Scan</button>`;
	const page = (head, main) => {
		root.innerHTML = `${head}<main class="wrap main">${main}</main>`;
		$$("[data-scan]").forEach((b) => b.addEventListener("click", open_scanner));
		window.scrollTo(0, 0);
	};
	const failed = (e) => `<div class="notice bad" role="alert">${esc(e.message)}</div>`;
	const result_row = (r) => `
		<a class="row" href="${esc(r.url)}">
			<span><strong>${esc(r.title)}</strong><small>${esc(r.sub)}</small></span>
			<span class="tag">${esc(r.kind)}</span>
		</a>`;

	// A slow answer for a page the person has already left is dropped.
	let visit = 0;

	// ------------------------------------------------------------------ home
	async function home() {
		const me = ++visit;
		const head = `
			<header class="top"><div class="wrap">
				<div class="top-row">
					<h1>PSIF IMS</h1>
					<button type="button" class="who" data-user>${esc(BOOT.full_name)}</button>
				</div>
				<div class="find">
					<a class="fake" href="#/search">${icon("search", 20)} Unit, asset, gauge</a>
					${scan_button}
				</div>
			</div></header>`;
		page(head, `<p class="loading">Loading</p>`);
		$("[data-user]").addEventListener("click", user_menu);
		let data;
		try {
			data = await call(API + "get_home");
		} catch (e) {
			if (me === visit) $("main").innerHTML = failed(e);
			return;
		}
		if (me !== visit) return;
		const attention = data.attention.length
			? `<section class="card att"><h2>Needs attention</h2>${data.attention
					.map(
						(a) => `<a class="${esc(a.level)}" href="${esc(a.url)}"><b>${esc(
							a.count
						)}</b>
							<span>${esc(a.label)}</span>${icon("go", 20)}</a>`
					)
					.join("")}</section>`
			: "";
		const drafts = data.drafts
			.map(
				(d) => `<a class="row" href="${esc(d.url)}"><span><strong>Continue ${esc(
					d.unit
				)}</strong>
					<small>${esc(d.stage)}</small></span>${icon("go", 20)}</a>`
			)
			.join("");
		const changes = data.changes
			? `<a class="row" href="#/changes"><span><strong>${
					data.changes === 1
						? "1 change order is"
						: `${esc(data.changes)} change orders are`
			  } waiting for you</strong></span>${icon("go", 20)}</a>`
			: "";
		const tiles = data.tiles
			.map(
				(t) =>
					`<a class="tile ${esc(t.tone)}" href="${esc(t.url)}"><i>${icon(
						t.key,
						27
					)}</i>${esc(t.label)}</a>`
			)
			.join("");
		$(
			"main"
		).innerHTML = `${attention}${changes}${drafts}<nav class="tiles" aria-label="Main">${tiles}</nav>${install_hint()}`;
		const close = $("[data-hint]");
		if (close)
			close.addEventListener("click", () => {
				remember("ims_install_hint", "closed");
				close.closest(".card").remove();
			});
		const install = $("[data-install]");
		if (install)
			install.addEventListener("click", async () => {
				install_prompt.prompt();
				await install_prompt.userChoice;
				install_prompt = null;
				install.closest(".card").remove();
			});
	}

	// Shared tablets: inspections are signed off by login, so changing user has to be easy.
	function user_menu() {
		page(
			top_bar("Signed in"),
			`<section class="card">
				<h2>${esc(BOOT.full_name)}</h2>
				<span class="muted">${esc(BOOT.user)}</span>
				<p style="margin:0">Your login is your sign-off on inspections. On a shared phone or tablet, sign out when you finish.</p>
			</section>
			<button type="button" class="btn dark" data-out>Sign out or change user</button>`
		);
		visit++;
		$(".icon-btn").addEventListener("click", (e) => {
			e.preventDefault();
			home();
		});
		$("[data-out]").addEventListener("click", async (e) => {
			e.target.disabled = true;
			try {
				await call("logout");
				window.location.href = "/login?redirect-to=/ims";
			} catch (error) {
				e.target.disabled = false;
				$("main").insertAdjacentHTML("afterbegin", failed(error));
			}
		});
	}

	// ------------------------------------------------------------------ add to home screen
	const recall = (key) => {
		try {
			return localStorage.getItem(key);
		} catch (e) {
			return null;
		}
	};
	const remember = (key, value) => {
		try {
			localStorage.setItem(key, value);
		} catch (e) {
			// private browsing: the hint just shows again
		}
	};
	let install_prompt = null;
	window.addEventListener("beforeinstallprompt", (e) => {
		e.preventDefault();
		install_prompt = e;
		if (current_route()[0] === "" && $(".tiles") && !$("[data-install]")) home();
	});
	function install_hint() {
		const installed =
			window.navigator.standalone || window.matchMedia("(display-mode: standalone)").matches;
		if (installed || recall("ims_install_hint")) return "";
		const apple =
			/iphone|ipad|ipod/i.test(navigator.userAgent) ||
			(navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
		if (!apple && !install_prompt) return "";
		return `<section class="card">
			<h2>Add PSIF IMS to your home screen</h2>
			${
				install_prompt
					? `<button type="button" class="btn gold" data-install>Add to home screen</button>`
					: `<span>Tap the Share button, then Add to Home Screen.</span>`
			}
			<button type="button" class="btn soft" data-hint>Not now</button>
		</section>`;
	}

	// ------------------------------------------------------------------ search
	function search(text = "") {
		visit++;
		page(
			top_bar(
				"Search",
				`<div class="find">
					<input type="search" aria-label="Search units, assets, gauges, areas and change orders" placeholder="Unit, asset, gauge, area"
						autocomplete="off" autocapitalize="characters" value="${esc(text)}">
					${scan_button}
				</div>`
			),
			`<div data-results aria-live="polite" style="display:contents"></div>`
		);
		const input = $("input[type=search]");
		const out = $("[data-results]");
		let timer;
		let latest = 0;
		const run = async () => {
			const q = input.value.trim();
			const mine = ++latest;
			if (q.length < 2) {
				out.innerHTML = `<p class="empty muted">Type a work order, model, serial number, asset, gauge, area or change order.</p>`;
				return;
			}
			try {
				const rows = await call(API + "search", { text: q });
				if (mine !== latest) return;
				out.innerHTML = rows.length
					? rows.map(result_row).join("")
					: `<p class="empty">Nothing matches. Check the number, or try the serial number or model.</p>`;
			} catch (e) {
				if (mine === latest) out.innerHTML = failed(e);
			}
		};
		input.addEventListener("input", () => {
			clearTimeout(timer);
			timer = setTimeout(run, 300);
		});
		input.addEventListener("keydown", (e) => {
			// A handheld scanner types the code and presses Enter.
			if (e.key === "Enter" && input.value.trim()) {
				clearTimeout(timer);
				latest++;
				open_code(input.value);
			}
		});
		input.focus();
		run();
	}

	async function open_code(code) {
		const me = ++visit;
		try {
			const found = await call(API + "lookup", { code });
			if (me !== visit) return;
			if (found.match) {
				go(found.match.url);
				return;
			}
			search(found.code);
		} catch (e) {
			if (me !== visit) return;
			search(code);
			$("main").insertAdjacentHTML("afterbegin", failed(e));
		}
	}

	function go(url) {
		if (!url.startsWith("#")) window.location.href = url;
		else if (window.location.hash === url) route();
		else window.location.hash = url;
	}

	// ------------------------------------------------------------------ camera
	let library;
	function load_library() {
		library =
			library ||
			new Promise((resolve, reject) => {
				const s = document.createElement("script");
				s.src = SCANNER;
				s.onload = resolve;
				s.onerror = () => {
					library = null;
					reject(new Error("The scanner did not load. Check your signal."));
				};
				document.head.appendChild(s);
			});
		return library;
	}

	// The part of the picture that is read, drawn as a frame to aim with. Without it the library
	// reads the whole picture shrunk to the screen and misses most labels.
	const aim = (width, height) => {
		const side = Math.max(50, Math.floor(Math.min(width, height) * 0.8));
		return { width: side, height: side };
	};

	let close_scanner = null;
	async function open_scanner() {
		if (close_scanner) return;
		const opener = document.activeElement;
		const box = document.createElement("div");
		box.className = "scan";
		box.setAttribute("role", "dialog");
		box.setAttribute("aria-modal", "true");
		box.setAttribute("aria-label", "Scan a label");
		box.innerHTML = `<h2>Point the camera at the label</h2>
			<div id="ims-camera"><p>Starting camera</p></div>
			<button type="button" class="btn soft" data-type>Type the number instead</button>
			<button type="button" class="btn line" data-cancel>Cancel</button>`;
		document.body.appendChild(box);
		$("[data-cancel]", box).focus();
		let reader = null;
		let done = false;
		const close = async () => {
			if (done) return;
			done = true;
			close_scanner = null;
			box.remove();
			if (opener && opener.isConnected) opener.focus();
			if (reader) await reader.stop().catch(() => {});
		};
		close_scanner = close;
		$("[data-cancel]", box).addEventListener("click", close);
		$("[data-type]", box).addEventListener("click", () => {
			close();
			go("#/search");
		});
		box.addEventListener("keydown", (e) => e.key === "Escape" && close());
		try {
			if (!navigator.mediaDevices) throw new Error("This browser cannot use the camera.");
			await load_library();
			if (done) return;
			const area = $("#ims-camera", box);
			area.innerHTML = "";
			const camera = new window.Html5Qrcode("ims-camera");
			await camera.start({ facingMode: "environment" }, { fps: 10, qrbox: aim }, (text) => {
				if (done) return;
				close();
				open_code(text);
			});
			reader = camera;
			// Cancelled while the camera was starting: turn it off now.
			if (done) camera.stop().catch(() => {});
		} catch (e) {
			if (done) return;
			const denied = /NotAllowed|Permission/i.test(String((e && e.name) || "") + String(e));
			$("#ims-camera", box).innerHTML = `<p>${
				denied
					? "Camera access is off for this site. Allow it in your browser settings, or type the number."
					: esc((e && e.message) || "The camera did not start. Type the number instead.")
			}</p>`;
		}
	}

	// ------------------------------------------------------------------ unit
	async function unit(name) {
		const me = ++visit;
		page(top_bar(name), `<p class="loading">Loading</p>`);
		let u;
		try {
			u = await call(API + "get_unit", { name });
		} catch (e) {
			if (me === visit) $("main").innerHTML = failed(e);
			return;
		}
		if (me !== visit) return;
		const about = [u.model, u.serial_no && `S/N ${u.serial_no}`, u.shop]
			.filter(Boolean)
			.join(", ");
		const next = u.next
			? `<span class="muted">Next stage</span><h2>${esc(u.next.name)}</h2>${
					u.next.hold_point ? `<span class="muted">Hold point</span>` : ""
			  }`
			: `<h2>${
					u.stages.length ? "All stages accepted" : "No stages set for this unit"
			  }</h2>`;
		$("main").innerHTML = `
			<section class="card"><strong>${esc(u.status)}</strong><span class="muted">${esc(
			about
		)}</span></section>
			<section class="card">${next}
				${u.action ? `<a class="btn gold" href="${esc(u.action.url)}">${esc(u.action.label)}</a>` : ""}
			</section>
			${
				u.stages.length
					? `<section class="card"><h2>Stages</h2><ol class="stages">${u.stages
							.map(
								(s) =>
									`<li class="${
										u.next && s.name === u.next.name ? "next" : ""
									}"><span>${esc(s.name)}</span><span class="${
										s.accepted ? "ok" : "muted"
									}">${s.accepted ? "Accepted" : "Open"}</span></li>`
							)
							.join("")}</ol></section>`
					: ""
			}
			${
				u.changes.length
					? `<section class="card"><h2>Change orders</h2>${u.changes
							.map(change_line)
							.join("")}</section>`
					: ""
			}
			<div class="pair">
				<a class="btn soft" href="${esc(u.unit_url)}">Open unit</a>
				${u.change_url ? `<a class="btn soft" href="${esc(u.change_url)}">New change order</a>` : ""}
				${u.rework_url ? `<a class="btn soft" href="${esc(u.rework_url)}">Log Rework</a>` : ""}
			</div>`;
	}

	// ------------------------------------------------------------------ change orders
	const change_url = (name) => `#/change/${encodeURIComponent(name)}`;
	const change_line = (c) => `<a class="entry" href="${change_url(c.name)}">
		<span><strong>${esc(c.number)}</strong><small>${esc(c.text)}</small></span>
		<span class="tag">${esc(c.status)}</span></a>`;

	async function changes() {
		const me = ++visit;
		page(top_bar("Change orders"), `<p class="loading">Loading</p>`);
		let data;
		try {
			data = await call(CHANGE + "get_list");
		} catch (e) {
			if (me === visit) $("main").innerHTML = failed(e);
			return;
		}
		if (me !== visit) return;
		const list = (title, rows) =>
			rows.length
				? `<section class="card"><h2>${title}</h2>${rows
						.map(change_line)
						.join("")}</section>`
				: "";
		$("main").innerHTML = `
			${data.can_create ? `<a class="btn gold" href="#/change-new">New change order</a>` : ""}
			${list("Waiting for you", data.waiting)}
			${list(data.waiting.length ? "Other open change orders" : "Open", data.open)}
			${data.waiting.length || data.open.length ? "" : `<p class="empty">No open change orders.</p>`}
			${data.limited ? `<p class="empty muted">Showing the newest. Use search to find others.</p>` : ""}
			<a class="btn soft" href="/desk/change-order">All change orders</a>`;
	}

	async function change(name, said = "") {
		const me = ++visit;
		page(top_bar(name), `<p class="loading">Loading</p>`);
		try {
			const c = await call(CHANGE + "get", { name });
			if (me === visit) show_change(c, said);
		} catch (e) {
			if (me === visit) $("main").innerHTML = failed(e);
		}
	}

	function show_change(c, said) {
		const facts = (title, rows) =>
			rows.length
				? `<section class="card"><h2>${title}</h2><dl>${rows
						.map((r) => `<dt>${esc(r.label)}</dt><dd>${esc(r.value)}</dd>`)
						.join("")}</dl></section>`
				: "";
		const units = c.units.length
			? `<section class="card"><h2>Units</h2>${c.units
					.map(
						(u) => `<a class="entry" href="#/unit/${encodeURIComponent(u.name)}">
							<span><strong>${esc(u.name)}</strong><small>${esc(u.model)}</small>
							<small>${
								u.stages.length
									? `Inspect again: ${esc(u.stages.join(", "))}`
									: "No stage to inspect again"
							}</small></span>${icon("go", 20)}</a>`
					)
					.join("")}</section>`
			: "";
		$("main").innerHTML = `
			${said ? `<div class="notice good" role="status">${esc(said)}</div>` : ""}
			<section class="card">
				<span class="between"><strong>${esc(c.status)}</strong><span class="tag">${esc(
			c.type
		)}</span></span>
				${c.customer ? `<span class="muted">${esc(c.customer)}</span>` : ""}
				<span class="typed">${esc(c.text)}</span>
				${
					c.photos.length
						? `<div class="photos">${c.photos
								.map(
									(src, i) =>
										`<a href="${esc(
											src
										)}" target="_blank" rel="noopener"><img alt="Photo ${
											i + 1
										}" src="${esc(src)}"></a>`
								)
								.join("")}</div>`
						: ""
				}
			</section>
			${units}
			${
				c.impacts.length
					? `<section class="card"><h2>Affects</h2><ul class="plain">${c.impacts
							.map((i) => `<li>${esc(i)}</li>`)
							.join("")}</ul></section>`
					: ""
			}
			${facts("Review", c.review)}${facts("Price and schedule", c.price)}
			${facts("Approvals", c.signed)}${facts("Details", c.about)}
			${
				c.gaps.length
					? `<div class="notice"><strong>Not ready to approve.</strong> Still needed on the full record: ${esc(
							c.gaps.join(", ")
					  )}</div>`
					: ""
			}
			<div data-problem aria-live="assertive"></div>
			${c.steps
				.map(
					(s) =>
						`<button type="button" class="btn gold" data-step="${esc(s.key)}">${esc(
							s.label
						)}</button>`
				)
				.join("")}
			<a class="btn soft" href="${esc(c.url)}">Open full record</a>
			${c.can_reject ? `<button type="button" class="btn line" data-reject>Reject</button>` : ""}
			<form class="card hide" data-why>
				<label class="field"><span class="label">Why is it rejected?</span><textarea name="reason" rows="3"></textarea></label>
				<button class="btn dark">Reject change order</button>
			</form>`;
		const act = async (button, step, reason) => {
			const buttons = $$("main button");
			const text = button.textContent;
			buttons.forEach((b) => (b.disabled = true));
			button.textContent = "Saving";
			const me = visit;
			try {
				const args = { name: c.name, step, modified: c.modified, reason };
				const after = await call(CHANGE + "act", args);
				if (me !== visit) return;
				show_change(after, `Saved. Status: ${after.status}`);
				window.scrollTo(0, 0);
			} catch (e) {
				if (me !== visit) return;
				buttons.forEach((b) => (b.disabled = false));
				button.textContent = text;
				$("[data-problem]").innerHTML = failed(e);
				$("[data-problem]").scrollIntoView({ block: "center" });
			}
		};
		$$("[data-step]").forEach((b) =>
			b.addEventListener("click", () => {
				const label = b.textContent;
				if (window.confirm(`${label}: ${c.number}? This is recorded under your name.`))
					act(b, b.dataset.step);
			})
		);
		const why = $("[data-why]");
		const reject = $("[data-reject]");
		if (reject)
			reject.addEventListener("click", () => {
				reject.classList.add("hide");
				why.classList.remove("hide");
				why.elements.reason.focus();
			});
		why.addEventListener("submit", (e) => {
			e.preventDefault();
			const reason = why.elements.reason.value.trim();
			if (reason) act($("button", why), "reject", reason);
			else $("[data-problem]").innerHTML = failed({ message: "Say why it is rejected." });
		});
	}

	async function new_change(qc_unit) {
		const me = ++visit;
		page(top_bar("New change order"), `<p class="loading">Loading</p>`);
		let form;
		let unit = null;
		try {
			form = await call(CHANGE + "get_form");
			if (qc_unit) unit = await call(CHANGE + "get_unit", { name: qc_unit });
		} catch (e) {
			if (me === visit) $("main").innerHTML = failed(e);
			return;
		}
		if (me !== visit) return;
		const plain = (options) => options.map((o) => ({ key: o, label: o }));
		$("main").innerHTML = `
			<form novalidate style="display:contents">
				<fieldset class="card"><legend>Who asked for the change?</legend>${choice("order_type", [
					{ key: "Internal", label: "PSIF" },
					{ key: "Customer", label: "Customer" },
				])}</fieldset>
				<fieldset class="card hide" data-for="Internal"><legend>Where it comes from</legend>${choice(
					"source",
					plain(form.sources)
				)}</fieldset>
				<div class="card"><label class="field"><span class="label">What is the change?</span>
					<textarea name="description" rows="5"></textarea></label></div>
				<fieldset class="card"><legend>Unit <span class="opt">(optional)</span></legend>
					<div data-unit></div>
					<div data-find><input class="alone" name="unit_search" autocomplete="off" aria-label="Find a unit" placeholder="Work order, serial number or model">
						<div class="pick" data-units aria-live="polite"></div></div>
				</fieldset>
				<div class="card hide" data-for="Customer">
					<label class="field"><span class="label">Customer</span><input name="customer_name" autocomplete="off"></label>
					<label class="field"><span class="label">Customer PO</span><input name="customer_po" autocomplete="off" autocapitalize="characters"></label>
				</div>
				<fieldset class="card hide" data-for="Customer"><legend>How did they ask?</legend>${choice(
					"request_method",
					plain(form.methods)
				)}
					<div class="notice hide" data-verbal>Confirm it back to the customer by email. It cannot be approved until that is done.</div>
				</fieldset>
				<div class="card"><label class="field"><span class="label"><span data-by>Requested by</span> <span class="opt" data-by-opt>(you, if left blank)</span></span>
					<input name="requested_by" autocomplete="off"></label></div>
				${photo_box}
				<div data-problem aria-live="assertive"></div>
				<button type="submit" class="btn gold">Send for review</button>
			</form>`;
		run_new_change(form, unit);
	}

	function run_new_change(form, unit) {
		const el = $("form");
		const f = el.elements;
		const request_id = id();
		let name = null;
		const value = (n) => (f[n] ? f[n].value : "");
		const show = (node, on) => node.classList.toggle("hide", !on);
		const problem = (text) => {
			$("[data-problem]").innerHTML = text ? failed({ message: text }) : "";
		};
		const photos = photo_picker(form.max_photos, problem);
		unsent = false;

		const refresh = () => {
			const customer = value("order_type") === "Customer";
			$$("[data-for]").forEach((n) => show(n, n.dataset.for === value("order_type")));
			$("[data-by]").textContent = customer ? "Who at the customer asked?" : "Requested by";
			show($("[data-by-opt]"), !customer);
			show($("[data-verbal]"), customer && value("request_method") === "Verbal");
		};
		el.addEventListener("input", () => (unsent = true));
		el.addEventListener("change", refresh);
		refresh();

		// ---- unit and the stages to inspect again
		const draw_unit = () => {
			show($("[data-find]"), !unit);
			$("[data-unit]").innerHTML = unit
				? `<div class="entry"><span><strong>${esc(unit.name)}</strong><small>${esc(
						unit.model
				  )}</small></span><button type="button" class="link" data-drop>Remove</button></div>
					${
						unit.stages.length
							? `<span class="label" style="margin-top:12px">Stages to inspect again <span class="opt">(if known)</span></span>
								<div class="choices">${unit.stages
									.map(
										(s) =>
											`<label><input type="checkbox" name="stage" value="${esc(
												s
											)}"><span>${esc(s)}</span></label>`
									)
									.join("")}</div>`
							: ""
					}`
				: "";
			if (!unit) return;
			if (!f.customer_name.value) f.customer_name.value = unit.customer_name || "";
			if (!f.customer_po.value) f.customer_po.value = unit.customer_po || "";
			$("[data-drop]").addEventListener("click", () => {
				unit = null;
				f.unit_search.value = "";
				f.customer_name.value = f.customer_po.value = "";
				draw_unit();
			});
		};
		draw_unit();
		const units = $("[data-units]");
		let timer;
		let latest = 0;
		f.unit_search.addEventListener("input", () => {
			clearTimeout(timer);
			const mine = ++latest;
			const text = f.unit_search.value.trim();
			units.innerHTML = "";
			if (text.length < 2) return;
			timer = setTimeout(async () => {
				try {
					const rows = await call(CHANGE + "find_units", { text });
					if (mine !== latest) return;
					units.innerHTML = rows.length
						? ""
						: `<span class="muted">No unit matches.</span>`;
					rows.forEach((r) => {
						const b = document.createElement("button");
						b.type = "button";
						b.textContent = [r.title, r.sub].filter(Boolean).join(", ");
						b.addEventListener("click", async () => {
							try {
								unit = await call(CHANGE + "get_unit", { name: r.id });
								units.innerHTML = "";
								unsent = true;
								draw_unit();
							} catch (e) {
								units.innerHTML = failed(e);
							}
						});
						units.appendChild(b);
					});
				} catch (e) {
					if (mine === latest) units.innerHTML = failed(e);
				}
			}, 300);
		});
		f.unit_search.addEventListener("keydown", (e) => e.key === "Enter" && e.preventDefault());

		// ---- send
		const missing = () => {
			const type = value("order_type");
			if (!type) return "Choose who asked for the change.";
			if (type === "Internal" && !value("source")) return "Choose where it comes from.";
			if (!value("description").trim()) return "Describe the change.";
			if (type === "Customer") {
				if (!value("customer_name").trim()) return "Enter the customer.";
				if (!value("customer_po").trim()) return "Enter the customer PO.";
				if (!value("request_method")) return "Choose how they asked.";
				if (!value("requested_by").trim()) return "Enter who at the customer asked.";
			}
			return "";
		};
		el.addEventListener("submit", async (e) => {
			e.preventDefault();
			const gap = missing();
			problem(gap);
			if (gap) return;
			const button = $("button[type=submit]");
			button.disabled = true;
			button.textContent = "Sending";
			try {
				if (!name) {
					const data = {
						request_id,
						qc_unit: unit && unit.name,
						stages: $$("[name=stage]:checked").map((n) => n.value),
					};
					for (const n of [
						"order_type",
						"source",
						"description",
						"customer_name",
						"customer_po",
						"request_method",
						"requested_by",
					])
						data[n] = value(n);
					name = (await call(CHANGE + "create", { data })).name;
					// It is in: only the photos can still be resent.
					$$("input, select, textarea, [data-drop]", el).forEach(
						(n) => (n.disabled = true)
					);
					photos.lock();
				}
				await photos.send(CHANGE + "add_photo", request_id);
			} catch (error) {
				button.disabled = false;
				button.textContent = name ? "Send the photos again" : "Send for review";
				problem(
					name
						? `${name} was sent, but not every photo. ${error.message}`
						: error.message
				);
				return;
			}
			unsent = false;
			photos.clear();
			history.replaceState(null, "", change_url(name));
			last_hash = window.location.hash;
			change(name, `${name} sent for review.`);
		});
	}

	// ------------------------------------------------------------------ incident report
	// Kept in memory only: injury details are not stored on a phone that may be shared.
	const choice = (name, options) =>
		`<div class="choices">${options
			.map(
				(o) =>
					`<label><input type="radio" name="${name}" value="${esc(o.key)}"><span>${esc(
						o.label
					)}</span></label>`
			)
			.join("")}</div>`;
	const select = (name, label, options) => `
		<label class="field"><span class="label">${label} <span class="opt">(optional)</span></span>
			<select name="${name}"><option value="">Choose</option>${options
		.map((o) => `<option>${esc(o)}</option>`)
		.join("")}</select></label>`;

	let unsent = false;
	window.addEventListener("beforeunload", (e) => {
		if (unsent) e.preventDefault();
	});

	async function report() {
		const me = ++visit;
		page(top_bar("Report injury or incident"), `<p class="loading">Loading</p>`);
		let form;
		try {
			form = await call(INCIDENT + "get_form");
		} catch (e) {
			if (me === visit) $("main").innerHTML = failed(e);
			return;
		}
		if (me !== visit) return;
		const now = new Date();
		const two = (n) => String(n).padStart(2, "0");
		const today = `${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())}`;
		const who = [
			...(form.has_employee ? [{ key: "me", label: "Me" }] : []),
			{ key: "employee", label: "Another employee" },
			{ key: "other", label: "Visitor or contractor" },
		];
		$("main").innerHTML = `
			<div class="notice bad"><strong>Get medical help first.</strong> In an emergency call 911, then tell your supervisor.</div>
			<form novalidate style="display:contents">
				<fieldset class="card"><legend>What are you reporting?</legend>${choice(
					"kind",
					form.kinds
				)}</fieldset>
				<fieldset class="card"><legend><span data-who-label>Who was involved?</span> <span class="opt" data-who-opt>(optional)</span></legend>
					${choice("who", who)}
					<div class="field hide" data-for="employee">
						<label><span class="label">Employee name</span>
							<input name="employee_search" autocomplete="off" placeholder="Type part of the name"></label>
						<div class="pick" data-people aria-live="polite"></div>
					</div>
					<label class="field hide" data-for="other"><span class="label">Their name</span><input name="person_name" autocomplete="off"></label>
				</fieldset>
				<div class="card">
					<div class="pair">
						<label class="field"><span class="label">Date</span><input type="date" name="date" value="${today}" max="${today}"></label>
						<label class="field"><span class="label">Time</span><input type="time" name="time" value="${two(
							now.getHours()
						)}:${two(now.getMinutes())}"></label>
					</div>
					${select("location", "Where", form.locations)}
				</div>
				<div class="card"><label class="field"><span class="label">What happened?</span>
					<textarea name="what_happened" rows="5"></textarea></label></div>
				<div class="hide" data-injury style="display:flex;flex-direction:column;gap:14px">
					<fieldset class="card"><legend>Treatment so far</legend>${choice("care", form.care)}
						<div class="notice hide" data-urgent><strong>Call the Safety Manager now.</strong> A hospital admission may have to be reported to OSHA within 24 hours.</div>
					</fieldset>
					<div class="card">${select("body_part", "Part of the body", form.body_parts)}
						${select("injury_type", "Type of injury", form.injury_types)}</div>
				</div>
				<div class="card"><label class="field"><span class="label">Witnesses <span class="opt">(optional)</span></span><input name="witnesses" autocomplete="off"></label></div>
				${photo_box}
				<div data-problem aria-live="assertive"></div>
				<button type="submit" class="btn gold">Send report</button>
				<span class="muted" style="text-align:center">Goes to the Safety Manager. You will get a report number.</span>
			</form>`;
		run_report(form);
	}

	function run_report(form) {
		const el = $("form");
		const f = el.elements;
		const request_id = id();
		let person = null;
		let name = null;
		const value = (n) => (f[n] ? f[n].value : "");
		const show = (node, on) => node.classList.toggle("hide", !on);
		unsent = false;

		const refresh = () => {
			const injury = value("kind") === "injury";
			show($("[data-injury]"), injury);
			show($("[data-who-opt]"), !injury);
			$("[data-who-label]").textContent = injury ? "Who was hurt?" : "Who was involved?";
			$$("[data-for]").forEach((n) => show(n, n.dataset.for === value("who")));
			const care = form.care.find((c) => c.key === value("care"));
			show($("[data-urgent]"), injury && care && care.urgent);
		};
		el.addEventListener("input", () => (unsent = true));
		el.addEventListener("change", refresh);
		refresh();

		// ---- another employee
		const people = $("[data-people]");
		let timer;
		let latest = 0;
		f.employee_search.addEventListener("input", () => {
			person = null;
			clearTimeout(timer);
			const mine = ++latest;
			const text = f.employee_search.value.trim();
			people.innerHTML = "";
			if (text.length < 2) return;
			timer = setTimeout(async () => {
				try {
					const rows = await call(INCIDENT + "find_people", { text });
					if (mine !== latest) return;
					people.innerHTML = rows.length
						? ""
						: `<span class="muted">No employee with that name.</span>`;
					rows.forEach((r) => {
						const b = document.createElement("button");
						b.type = "button";
						b.textContent = [r.employee_name, r.department].filter(Boolean).join(", ");
						b.addEventListener("click", () => {
							person = r.name;
							f.employee_search.value = r.employee_name;
							people.innerHTML = "";
						});
						people.appendChild(b);
					});
				} catch (e) {
					if (mine === latest) people.innerHTML = failed(e);
				}
			}, 300);
		});

		const problem = (text) => {
			$("[data-problem]").innerHTML = text ? failed({ message: text }) : "";
		};
		const photos = photo_picker(form.max_photos, problem);

		// ---- send
		const missing = () => {
			if (!value("kind")) return "Choose what you are reporting.";
			if (value("kind") === "injury") {
				if (!value("who")) return "Say who was hurt.";
				if (value("who") === "other" && !value("person_name").trim())
					return "Enter their name.";
				if (!value("care")) return "Choose the treatment given so far.";
			}
			if (value("who") === "employee" && !person) return "Pick the employee from the list.";
			if (!value("date")) return "Enter the date it happened.";
			if (!value("what_happened").trim()) return "Describe what happened.";
			return "";
		};
		el.addEventListener("submit", async (e) => {
			e.preventDefault();
			const gap = missing();
			problem(gap);
			if (gap) return;
			const button = $("button[type=submit]");
			button.disabled = true;
			button.textContent = "Sending";
			try {
				if (!name) {
					const data = { request_id, employee: person };
					for (const n of [
						"kind",
						"who",
						"person_name",
						"date",
						"time",
						"location",
						"what_happened",
					])
						data[n] = value(n);
					for (const n of ["care", "body_part", "injury_type", "witnesses"])
						data[n] = value(n);
					name = (await call(INCIDENT + "report", { data })).name;
					// The report is in: only the photos can still be resent.
					$$("input, select, textarea", el).forEach((n) => (n.disabled = true));
					photos.lock();
				}
				await photos.send(INCIDENT + "add_photo", request_id);
			} catch (error) {
				button.disabled = false;
				button.textContent = name ? "Send the photos again" : "Send report";
				problem(
					name
						? `Report ${name} was sent, but not every photo. ${error.message}`
						: error.message
				);
				return;
			}
			unsent = false;
			photos.clear();
			page(
				top_bar("Report sent"),
				`<div class="notice good" role="status"><h2>${esc(
					name
				)}</h2>Sent to the Safety Manager.</div>
				<section class="card"><span>Write down the report number. If anything changes, tell the Safety Manager and give them this number.</span></section>
				<a class="btn gold" href="#/">Done</a>`
			);
		});
	}

	// ------------------------------------------------------------------ photos on a form
	const photo_box = `<div class="card"><span class="label" style="margin:0">Photos <span class="opt">(optional)</span></span>
		<div class="photos" data-photos></div>
		<button type="button" class="btn dark" data-add>Add photo</button>
		<input type="file" accept="image/*" multiple class="hide" data-file aria-label="Add photos">
	</div>`;

	function photo_picker(max, problem) {
		const photos = []; // {id, blob, url, sent}
		let locked = false;
		const draw = () => {
			const box = $("[data-photos]");
			box.innerHTML = "";
			photos.forEach((p, i) => {
				const fig = document.createElement("figure");
				fig.innerHTML = `<img alt="Photo ${i + 1}" src="${p.url}">${
					locked ? "" : `<button type="button">Remove</button>`
				}`;
				if (!locked)
					$("button", fig).addEventListener("click", () => {
						URL.revokeObjectURL(p.url);
						photos.splice(photos.indexOf(p), 1);
						draw();
					});
				box.appendChild(fig);
			});
			$("[data-add]").classList.toggle("hide", locked || photos.length >= max);
		};
		$("[data-add]").addEventListener("click", () => $("[data-file]").click());
		$("[data-file]").addEventListener("change", async (e) => {
			const files = [...e.target.files];
			e.target.value = "";
			problem("");
			for (const file of files) {
				if (photos.length >= max) {
					problem(`You can add ${max} photos.`);
					break;
				}
				try {
					const blob = await shrink(file);
					photos.push({ id: id(), blob, url: URL.createObjectURL(blob) });
					unsent = true;
				} catch (error) {
					problem("That photo could not be read. Try taking it again.");
				}
			}
			draw();
		});
		return {
			// The record is saved: photos can only be resent now, not removed.
			lock() {
				locked = true;
				draw();
			},
			async send(method, request_id) {
				for (const p of photos.filter((x) => !x.sent)) {
					await call(method, { request_id, photo_id: p.id }, p.blob);
					p.sent = true;
				}
			},
			clear: () => photos.forEach((p) => URL.revokeObjectURL(p.url)),
		};
	}

	// Phone photos are 3-10 MB. Redrawing at 1600 px also turns iPhone HEIC into JPEG and drops
	// the GPS position stored in the file.
	function shrink(file) {
		return new Promise((resolve, reject) => {
			const url = URL.createObjectURL(file);
			const img = new Image();
			img.onload = () => {
				const scale = Math.min(1, 1600 / Math.max(img.naturalWidth, img.naturalHeight));
				const canvas = document.createElement("canvas");
				canvas.width = Math.max(1, Math.round(img.naturalWidth * scale));
				canvas.height = Math.max(1, Math.round(img.naturalHeight * scale));
				canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
				URL.revokeObjectURL(url);
				canvas.toBlob(
					(b) => (b ? resolve(b) : reject(new Error("photo"))),
					"image/jpeg",
					0.82
				);
			};
			img.onerror = () => {
				URL.revokeObjectURL(url);
				reject(new Error("photo"));
			};
			img.src = url;
		});
	}

	// ------------------------------------------------------------------ tool locker PIN
	function pin_page() {
		visit++;
		const box = (name, label) => `<label class="field"><span class="label">${label}</span>
			<input name="${name}" type="password" inputmode="numeric" autocomplete="new-password"
				pattern="[0-9]{4,8}" minlength="4" maxlength="8" required></label>`;
		page(
			top_bar("Tool Locker PIN"),
			`<form class="card">
				<p>You enter this at the tool locker for tools that need a PIN. A new PIN replaces the old one.</p>
				${box("pin", "New PIN, 4 to 8 digits")}${box("again", "Same PIN again")}
				<div data-said aria-live="polite"></div>
				<button class="btn gold">Save PIN</button>
			</form>`
		);
		const form = $("form");
		form.addEventListener("submit", async (e) => {
			e.preventDefault();
			const said = $("[data-said]", form);
			const { pin, again } = form.elements;
			if (pin.value !== again.value) {
				said.innerHTML = failed(new Error("The two PINs are not the same."));
				return;
			}
			const button = $("button", form);
			button.disabled = true;
			try {
				await call("hse.tool_control.pin.set_pin", { pin: pin.value });
				form.reset();
				said.innerHTML = `<div class="notice good">PIN saved.</div>`;
			} catch (error) {
				said.innerHTML = failed(error);
			} finally {
				button.disabled = false;
			}
		});
	}

	// ------------------------------------------------------------------ routes
	function current_route() {
		const [first = "", ...rest] = window.location.hash.replace(/^#\/?/, "").split("/");
		let name = rest.join("/");
		try {
			name = decodeURIComponent(name);
		} catch (e) {
			// a stray % in the address: use it as typed
		}
		return [first, name];
	}
	let last_hash = window.location.hash;
	function route() {
		if (
			unsent &&
			!window.confirm("Leave without sending? What you entered will not be saved.")
		) {
			history.replaceState(null, "", last_hash || "#/");
			return;
		}
		unsent = false;
		last_hash = window.location.hash;
		if (close_scanner) close_scanner();
		const [first, name] = current_route();
		if (first === "search") search(name);
		else if (first === "unit" && name) unit(name);
		else if (first === "report") report();
		else if (first === "changes") changes();
		else if (first === "change" && name) change(name);
		else if (first === "change-new") new_change(name);
		else if (first === "pin") pin_page();
		else home();
	}
	window.addEventListener("hashchange", route);
	route();
})();
