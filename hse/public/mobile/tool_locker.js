// Tool locker screen (/tool-locker) for the tablet at a locker. A USB or Bluetooth scanner types the
// code and presses Enter, so the whole page listens and there is no box to type a badge into. The
// camera is a backup. Server side: hse/tool_control/locker.py, which decides everything.
(() => {
	const BOOT = window.LOCKER_BOOT;
	const API = "hse.tool_control.locker.";
	const SCANNER = "/assets/frappe/node_modules/html5-qrcode/html5-qrcode.min.js";
	const IDLE_SECONDS = 45;
	// A scanner sends a key every few milliseconds; hands take longer.
	const TYPED_MS = 60;
	const NEW_SCAN_MS = 2000;
	const root = document.getElementById("locker");

	const esc = (v) =>
		String(v == null ? "" : v).replace(
			/[&<>"']/g,
			(c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
		);
	const $ = (selector) => root.querySelector(selector);

	let locker = "";
	let board = { out: [], available: 0 };
	let turn = null; // {badge, name, out, method, pin_pass, qc_unit, returned}
	let notice = null; // {tone, text, detail}
	let pad = null; // {code, tool_name, digits}
	let camera = null;
	let busy = false;
	let idle_timer;

	// ------------------------------------------------------------------ server
	function server_message(body) {
		try {
			const first = JSON.parse(JSON.parse(body._server_messages)[0]).message;
			return new DOMParser().parseFromString(first, "text/html").body.textContent;
		} catch (e) {
			return "";
		}
	}
	async function call(method, args = {}) {
		let response;
		try {
			response = await fetch("/api/method/" + API + method, {
				method: "POST",
				headers: {
					Accept: "application/json",
					"Content-Type": "application/json",
					"X-Frappe-CSRF-Token": BOOT.csrf_token,
				},
				body: JSON.stringify(args),
			});
		} catch (e) {
			throw new Error("No connection. Nothing was recorded. Try again.");
		}
		const body = await response.json().catch(() => ({}));
		if (response.ok) return body.message;
		if (response.status === 401 || body.session_expired) {
			throw new Error("This tablet has been signed out. See a supervisor.");
		}
		throw new Error(server_message(body) || "Something went wrong. Nothing was recorded.");
	}
	// One request at a time; a scan during a request is ignored, not queued.
	async function run(work) {
		if (busy) return;
		busy = true;
		root.setAttribute("aria-busy", "true");
		try {
			await work();
		} catch (e) {
			notice = { tone: "bad", text: e.message };
		} finally {
			busy = false;
			root.removeAttribute("aria-busy");
			wake();
			draw();
		}
	}

	// ------------------------------------------------------------------ turn
	function wake() {
		clearTimeout(idle_timer);
		if (turn || notice || pad || camera) idle_timer = setTimeout(finish, IDLE_SECONDS * 1000);
	}
	async function finish() {
		if (busy) return wake();
		turn = pad = notice = null;
		stop_camera();
		draw();
		await refresh_board();
	}
	async function refresh_board() {
		try {
			board = await call("get_board", { locker });
			if (!turn && !busy) draw();
		} catch (e) {
			notice = { tone: "bad", text: e.message };
			draw();
		}
	}

	const args = () => ({
		locker,
		badge: turn && turn.badge,
		entry_method: turn && turn.method,
		pin_pass: turn && turn.pin_pass,
		qc_unit: turn && turn.qc_unit,
	});

	function scanned(code, method) {
		code = code.trim();
		if (!code || !locker) return;
		pad = null;
		return run(() => send(code, method));
	}

	async function send(code, method) {
		const r = await call("scan", { code, ...args() });
		if (!r.ok) {
			if (r.pin_needed) {
				turn.pin_pass = null;
				pad = { code, tool_name: r.tool_name, digits: "" };
				notice = null;
			} else if (!r.repeat) {
				notice = {
					tone: "bad",
					text: r.tool_name ? `${r.tool_name}: do not take` : r.message,
					detail: r.tool_name ? r.message : "",
				};
			}
			return;
		}
		if (r.kind === "badge") {
			turn = { badge: code, name: r.employee_name, out: r.out, method };
			notice =
				method === "Typed"
					? {
							tone: "",
							text: "This badge was typed, not scanned.",
							detail: "The log will show that.",
					  }
					: null;
		} else if (r.kind === "unit") {
			if (!turn) notice = { tone: "bad", text: "Scan your badge first." };
			else {
				turn.qc_unit = r.qc_unit;
				notice = {
					tone: "",
					text: `Job ${r.qc_unit}`,
					detail: "Added to the tools you take next.",
				};
			}
		} else {
			await tool_moved(r);
		}
	}

	async function tool_moved(r) {
		const out = r.action === "Check Out";
		turn.returned = out ? null : { tool: r.tool, tool_name: r.tool_name };
		const detail = [];
		if (r.due_back) detail.push(`Due back ${when(r.due_back)}`);
		if (r.returned_for)
			detail.push(`It was out to ${r.returned_for}. Scan it again to take it.`);
		if (r.belongs_in) detail.push(`It belongs in ${r.belongs_in}.`);
		notice = {
			tone: "good",
			text: `${r.tool_name} ${out ? "is out to you" : "is back in"}`,
			detail: detail.join(" "),
		};
		// Keeps "You have" right without a second look-up on the server's rules.
		const mine = turn.out.filter((t) => t.tool !== r.tool);
		turn.out = out
			? [...mine, { tool: r.tool, tool_name: r.tool_name, since: "", overdue: false }]
			: mine;
	}

	const when = (value) => {
		const d = new Date(String(value).replace(" ", "T").slice(0, 19));
		return isNaN(d)
			? ""
			: d.toLocaleString([], {
					weekday: "short",
					month: "short",
					day: "numeric",
					hour: "numeric",
					minute: "2-digit",
			  });
	};

	// ------------------------------------------------------------------ PIN
	function key(k) {
		if (!pad || busy) return;
		if (k === "clear") pad.digits = "";
		else if (k === "enter") {
			if (pad.digits.length < 4) return;
			const { code, digits } = pad;
			pad.digits = "";
			run(async () => {
				const r = await call("check_pin", { badge: turn.badge, pin: digits });
				if (!r.ok) {
					notice = { tone: "bad", text: r.message };
					return;
				}
				turn.pin_pass = r.pin_pass;
				pad = notice = null;
				await send(code, turn.method);
			});
			return;
		} else if (pad.digits.length < 8) pad.digits += k;
		wake();
		$(".dots").textContent = "•".repeat(pad.digits.length);
	}

	// ------------------------------------------------------------------ scanner
	let buffer = "";
	let gaps = [];
	let last_key = 0;
	document.addEventListener("keydown", (e) => {
		if (e.ctrlKey || e.metaKey || e.altKey) return;
		if (/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) return;
		const now = performance.now();
		if (now - last_key > NEW_SCAN_MS) {
			buffer = "";
			gaps = [];
		}
		if (e.key === "Enter") {
			if (!buffer) return; // Enter on a focused button works as usual
			e.preventDefault();
			gaps.sort((a, b) => a - b);
			const typed = (gaps[Math.floor(gaps.length / 2)] || 0) > TYPED_MS;
			const code = buffer;
			buffer = "";
			gaps = [];
			// Digits typed on a keyboard while the PIN pad is open are the PIN, not a scan.
			if (pad && typed && /^[0-9]{4,8}$/.test(code)) {
				pad.digits = code;
				key("enter");
			} else scanned(code, typed ? "Typed" : "Scanner");
		} else if (e.key.length === 1) {
			e.preventDefault();
			if (buffer) gaps.push(now - last_key);
			buffer += e.key;
			last_key = now;
		}
	});

	// ------------------------------------------------------------------ camera (backup)
	const load_library = () =>
		window.Html5Qrcode
			? Promise.resolve()
			: new Promise((resolve, reject) => {
					const s = document.createElement("script");
					s.src = SCANNER;
					s.onload = resolve;
					s.onerror = () => reject(new Error("The camera scanner did not load."));
					document.head.append(s);
			  });
	function stop_camera() {
		const c = camera;
		camera = null;
		if (c && c.reader) c.reader.stop().catch(() => {});
	}
	async function start_camera() {
		const mine = (camera = {});
		notice = null;
		draw();
		wake();
		try {
			if (!navigator.mediaDevices) throw new Error("This browser cannot use the camera.");
			await load_library();
			if (camera !== mine) return;
			const reader = new window.Html5Qrcode("locker-camera");
			// Wide enough for a Code 128 badge as well as a square tool label.
			const qrbox = (w, h) => ({
				width: Math.max(50, Math.floor(w * 0.85)),
				height: Math.max(50, Math.floor(h * 0.6)),
			});
			await reader.start({ facingMode: "environment" }, { fps: 10, qrbox }, (text) => {
				if (camera !== mine) return;
				stop_camera();
				scanned(text, "Camera");
			});
			if (camera === mine) mine.reader = reader;
			else reader.stop().catch(() => {});
		} catch (e) {
			if (camera !== mine) return;
			camera = null;
			const denied = /NotAllowed|Permission/i.test(String((e && e.name) || "") + String(e));
			notice = {
				tone: "bad",
				text: denied
					? "Camera access is off for this site. Use the scanner."
					: (e && e.message) || "The camera did not start. Use the scanner.",
			};
			draw();
		}
	}

	// ------------------------------------------------------------------ drawing
	const tool_line = (t, tail) => `
		<div class="row">
			<span><strong>${esc(t.tool_name)}</strong><small>${esc(t.tool)}${
		t.since ? ", since " + esc(when(t.since)) : ""
	}</small></span>
			${tail}
		</div>`;
	const late = (t) => (t.overdue ? `<span class="tag late">Overdue</span>` : "");

	function draw() {
		// Leave the camera picture alone while it runs.
		if (camera && $("#locker-camera")) return;
		const head = `<header class="top"><div class="wrap"><div class="top-row">
			<h1>${esc(locker || "Tool Locker")}</h1>
			${turn ? `<span>${esc(turn.name)}</span>` : ""}
		</div></div></header>`;
		const alert = notice
			? `<div class="notice ${notice.tone}" role="${
					notice.tone === "bad" ? "alert" : "status"
			  }">${esc(notice.text)}${
					notice.detail ? `<small>${esc(notice.detail)}</small>` : ""
			  }</div>`
			: "";
		root.innerHTML = `${head}<main class="wrap main">${alert}${
			camera ? camera_view() : pad ? pad_view() : turn ? turn_view() : board_view()
		}</main>`;
	}
	const camera_view = () => `
		<div class="card"><h2>Hold the badge or label in front of the camera</h2>
			<div id="locker-camera"><p>Starting camera</p></div>
			<button type="button" class="btn line" data-do="no-camera">Cancel</button></div>`;
	const pad_view = () => `
		<div class="card pad"><h2>Enter your PIN for ${esc(pad.tool_name)}</h2>
			<div class="dots" aria-live="polite">${"•".repeat(pad.digits.length)}</div>
			<div class="keys">${["1", "2", "3", "4", "5", "6", "7", "8", "9"]
				.map((k) => `<button type="button" data-key="${k}">${k}</button>`)
				.join("")}
				<button type="button" class="small" data-key="clear">Clear</button>
				<button type="button" data-key="0">0</button>
				<button type="button" class="gold" data-key="enter">Enter</button></div>
			<button type="button" class="btn line" data-do="no-pin">Cancel</button></div>`;
	const turn_view = () => `
		<div class="prompt"><strong>Scan a tool</strong><span>${
			turn.qc_unit ? "Job " + esc(turn.qc_unit) + ". " : ""
		}Scan to take it or to bring it back</span></div>
		<div class="actions">
			${
				turn.returned
					? `<button type="button" class="btn line" data-do="damage">Report ${esc(
							turn.returned.tool_name
					  )} damaged</button>`
					: ""
			}
			<button type="button" class="btn soft" data-do="camera">Use camera</button>
			<button type="button" class="btn dark" data-do="done">Done</button>
		</div>
		<h2>You have ${turn.out.length || "no tools out"}</h2>
		${turn.out.map((t) => tool_line(t, late(t))).join("")}`;
	const board_view = () => `
		<div class="prompt"><strong>Scan your badge</strong><span>Then scan each tool</span></div>
		<div class="actions"><button type="button" class="btn soft" data-do="camera">Use camera</button></div>
		<h2>Tools out: ${board.out.length}. Available: ${board.available}.</h2>
		${board.out
			.map((t) =>
				tool_line(
					t,
					`<span class="tag${t.overdue ? " late" : ""}">${esc(t.holder_name)}</span>`
				)
			)
			.join("")}`;

	root.addEventListener("click", (e) => {
		const b = e.target.closest("button");
		if (!b) return;
		b.blur(); // so the scanner's Enter cannot press it again
		if (b.dataset.key) return key(b.dataset.key);
		if (b.dataset.locker) return open_locker(b.dataset.locker);
		const act = b.dataset.do;
		if (act === "done") finish();
		else if (act === "camera") start_camera();
		else if (act === "no-camera") {
			stop_camera();
			draw();
		} else if (act === "no-pin") {
			pad = notice = null;
			draw();
		} else if (act === "damage" && turn && turn.returned) {
			const { tool } = turn.returned;
			run(async () => {
				const r = await call("report_damage", { tool, badge: turn.badge, locker });
				if (r.ok) turn.returned = null;
				notice = r.ok
					? {
							tone: "good",
							text: `${r.tool_name} is marked damaged`,
							detail: "Tell a supervisor what is wrong with it.",
					  }
					: { tone: "bad", text: r.message };
			});
		}
	});

	// ------------------------------------------------------------------ start
	function open_locker(name) {
		locker = name;
		history.replaceState(null, "", "?locker=" + encodeURIComponent(name));
		finish();
	}
	async function start() {
		try {
			const names = await call("get_lockers");
			const asked = new URLSearchParams(window.location.search).get("locker");
			if (names.includes(asked)) return open_locker(asked);
			if (names.length === 1) return open_locker(names[0]);
			root.innerHTML = `<header class="top"><div class="wrap"><h1>Tool Locker</h1></div></header>
				<main class="wrap main">${
					names.length
						? "<h2>Which locker is this?</h2>" +
						  names
								.map(
									(n) =>
										`<button type="button" class="btn line" data-locker="${esc(
											n
										)}">${esc(n)}</button>`
								)
								.join("")
						: `<div class="notice">No lockers are set up. Add a Tool Locker in PSIF IMS.</div>`
				}</main>`;
		} catch (e) {
			root.innerHTML = `<main class="wrap main"><div class="notice bad" role="alert">${esc(
				e.message
			)}</div></main>`;
		}
	}
	async function stay_awake() {
		try {
			if (navigator.wakeLock) await navigator.wakeLock.request("screen");
		} catch (e) {
			// the tablet's own screen timeout applies
		}
	}
	document.addEventListener("visibilitychange", () => {
		if (document.visibilityState === "visible") stay_awake();
	});
	stay_awake();
	setInterval(() => {
		if (locker && !turn && !busy && !camera && !notice) refresh_board();
	}, 60000);
	start();
})();
