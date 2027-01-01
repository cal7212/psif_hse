# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Reads an approved SOP from its Word file (.docx).

The cover gives the document number, title, purpose and Revision Table. The rest becomes HTML with
the section, step and bullet numbers Word prints, whatever the sections are called, so the text
reads as it does in Word. Nothing is left out quietly: anything that can't be carried over (a text
box, a chart, an equation) is a problem that stops the file, and the finished text is compared with
the file's own text. Uses lxml and Pillow, which Frappe already needs.
"""

import io
import re
import zipfile
from datetime import datetime

from frappe import _
from frappe.utils import cstr, escape_html
from lxml import etree

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
W15 = "{http://schemas.microsoft.com/office/word/2012/wordml}"
W14 = "{http://schemas.microsoft.com/office/word/2010/wordml}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
VML = "{urn:schemas-microsoft-com:vml}"

MAX_UNPACKED = 150 * 1024 * 1024
MAX_PIXELS = 40_000_000
EMU_PER_PX = 9525
IMAGE_TYPES = {"PNG": "png", "JPEG": "jpg", "GIF": "gif"}
TRACKED = ("ins", "del", "moveFrom", "moveTo")
KEEP_WITH_NEXT = 160  # a section, or an item this short, is a heading: keep it with the line under it
LONG = 900  # longer blocks may break across pages

# Symbols typed from the Wingdings and Symbol fonts
SYMBOLS = {
	("wingdings", 0xA8): "☐",
	("wingdings", 0x6F): "☐",
	("wingdings", 0x71): "☐",
	("wingdings", 0xFE): "☑",
	("wingdings", 0xFD): "☒",
	("wingdings", 0xFC): "✓",
	("wingdings", 0xA7): "▪",
	("wingdings", 0xE0): "→",
	("symbol", 0xB7): "•",
	("symbol", 0xB0): "°",
	("symbol", 0xB1): "±",
	("symbol", 0xA3): "≤",
	("symbol", 0xB3): "≥",
	("symbol", 0xAE): "→",
}
# Parts of a run or paragraph with nothing to show
SILENT = {
	"rPr",
	"pPr",
	"proofErr",
	"bookmarkStart",
	"bookmarkEnd",
	"lastRenderedPageBreak",
	"commentRangeStart",
	"commentRangeEnd",
	"commentReference",
	"annotationRef",
	"fldChar",
	"instrText",
	"softHyphen",
	"permStart",
	"permEnd",
	"del",
	"moveFrom",
	"moveFromRangeStart",
	"moveFromRangeEnd",
	"moveToRangeStart",
	"moveToRangeEnd",
}
PASSWORD = re.compile(r"\b(password|passcode|pwd)\b\s*(is|[:=])\s*\S", re.IGNORECASE)
TYPED_LABEL = re.compile(r"^\s*(\d+(?:\.\d+)*\.?|[A-Za-z][.)]|[ivx]+[.)])\t+")


class NotAWordFile(Exception):
	pass


def read_sop(content: bytes) -> dict:
	"""number, title, purpose, department, revisions (newest first), html, images, problems, warnings."""
	return WordSOP(content).read()


def local(el) -> str:
	return etree.QName(el).localname if isinstance(el.tag, str) else ""


def val(el, path: str):
	found = el.find(path) if el is not None else None
	return None if found is None else found.get(f"{W}val")


def on(el) -> bool:
	return el.get(f"{W}val") not in ("0", "false", "off", "none")


def squash(text: str) -> str:
	return re.sub(r"\s+", " ", cstr(text)).strip()


def letters(text: str) -> str:
	return re.sub(r"\s+", "", text).lower()


class WordSOP:
	def __init__(self, content: bytes):
		try:
			self.zip = zipfile.ZipFile(io.BytesIO(content))
			if sum(i.file_size for i in self.zip.infolist()) > MAX_UNPACKED:
				raise NotAWordFile
			self.body = self.part("word/document.xml").find(f"{W}body")
		except (zipfile.BadZipFile, KeyError, AttributeError, etree.XMLSyntaxError) as e:
			raise NotAWordFile from e
		self.rels = self.relationships("word/_rels/document.xml.rels")
		self.problems, self.warnings = [], []
		self.images, self.emitted = [], []
		self.read_styles()
		self.numbers = Numbering(self.part("word/numbering.xml", required=False), self)

	def part(self, name: str, required=True):
		if name not in self.zip.namelist():
			if required:
				raise KeyError(name)
			return None
		parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
		return etree.fromstring(self.zip.read(name), parser)

	def relationships(self, name: str) -> dict:
		root = self.part(name, required=False)
		return {} if root is None else {r.get("Id"): r.attrib for r in root}

	def read_styles(self):
		self.styles, self.default_style = {}, None
		root = self.part("word/styles.xml", required=False)
		for style in [] if root is None else root.iterfind(f"{W}style"):
			self.styles[style.get(f"{W}styleId")] = style
			if style.get(f"{W}type") == "paragraph" and style.get(f"{W}default") == "1":
				self.default_style = style.get(f"{W}styleId")

	def chain(self, style_id):
		"""The style and the ones it is based on."""
		seen = set()
		while style_id in self.styles and style_id not in seen:
			seen.add(style_id)
			yield self.styles[style_id]
			style_id = val(self.styles[style_id], f"{W}basedOn")

	def problem(self, text: str):
		if text not in self.problems:
			self.problems.append(text)

	def warn(self, text: str):
		if text not in self.warnings:
			self.warnings.append(text)

	# --- the whole file ------------------------------------------------------

	def read(self) -> dict:
		blocks = list(self.flatten(self.body))
		out, start = self.read_cover(blocks)
		self.check_review()
		out["html"] = self.read_body(blocks[start:])
		out["department"] = self.read_department(out["number"])
		out.update(images=self.images, problems=self.problems, warnings=self.warnings)
		return out

	def flatten(self, parent):
		"""Paragraphs and tables, looking inside content controls."""
		for el in parent:
			name = local(el)
			if name in ("p", "tbl"):
				yield el
			elif name == "sdt":
				yield from self.flatten(el.find(f"{W}sdtContent"))
			elif name in ("customXml", "ins", "moveTo"):
				yield from self.flatten(el)
			elif name not in SILENT and name not in ("sectPr", "sdtPr", "tcPr", ""):
				self.problem(_("It contains something that can't be read ({0}).").format(name))

	def check_review(self):
		tracked = sum(1 for el in self.body.iter(*[f"{W}{t}" for t in TRACKED]))
		if tracked:
			self.problem(
				_("It has tracked changes ({0}). Accept or reject them in Word and save the file.").format(
					tracked
				)
			)
		used = {c.get(f"{W}id") for c in self.body.iter(f"{W}commentReference")}
		comments = self.part("word/comments.xml", required=False)
		if not used or comments is None:
			return
		extended = self.part("word/commentsExtended.xml", required=False)
		closed = {
			c.get(f"{W15}paraId")
			for c in ([] if extended is None else extended)
			if c.get(f"{W15}done") == "1" or c.get(f"{W15}paraIdParent")
		}
		count = 0
		for comment in comments:
			paragraphs = comment.findall(f"{W}p")
			if comment.get(f"{W}id") in used and not (
				paragraphs and paragraphs[-1].get(f"{W14}paraId") in closed
			):
				count += 1
		if count:
			self.warn(
				_("Comments not resolved in the Word file: {0}. Comments are not loaded.").format(count)
			)

	def read_department(self, number: str) -> str:
		"""The line above the document number in the page header."""
		for name in self.zip.namelist():
			if not re.fullmatch(r"word/header\d*\.xml", name):
				continue
			lines = [
				squash("".join(t.text or "" for t in p.iter(f"{W}t"))) for p in self.part(name).iter(f"{W}p")
			]
			lines = [line for line in lines if line]
			if number in lines and lines.index(number) > 0:
				return lines[lines.index(number) - 1]
		return ""

	# --- cover ---------------------------------------------------------------

	def read_cover(self, blocks) -> tuple[dict, int]:
		"""The cover's details, and where the text after it starts."""
		out = {"number": "", "title": "", "purpose": "", "revisions": []}
		start, loose = 0, []
		for i, el in enumerate(blocks):
			if local(el) == "tbl":
				text = letters(self.plain(el))
				has_revisions = "revision#" in text
				if not (has_revisions or "documentnumber" in text):
					if start:
						break
					continue
				self.read_cover_table(el, out)
				start = i + 1
				if has_revisions:
					break
			elif not out["revisions"]:
				text = self.plain(el).strip()
				field, _sep, value = text.partition("\t")
				if not self.set_field(out, field, value) and text:
					loose.append(squash(text))
		if not out["revisions"]:
			self.problem(_("No Revision Table was found on its cover page."))
		for field, label in (("number", _("Document Number")), ("title", _("Title"))):
			if not out[field]:
				self.problem(_("No {0} was found on its cover page.").format(label))
		if start and loose:
			self.warn(_("Text on the cover page that was not loaded: {0}").format("; ".join(loose)[:200]))
		out["number"] = out["number"].upper()
		out["revisions"].sort(key=lambda r: int(r["revision"]) if r["revision"].isdigit() else -1)
		out["revisions"].reverse()
		return out, start

	def set_field(self, out: dict, label: str, value: str) -> bool:
		field = {"documentnumber": "number", "title": "title", "purpose": "purpose"}.get(letters(label))
		if not field or not value.strip():
			return False
		out[field] = out[field] or (value.strip() if field == "purpose" else squash(value))
		return True

	def read_cover_table(self, table, out: dict):
		columns = None
		for row in table.iter(f"{W}tr"):
			cells = [
				[t for t in (self.plain(p).strip() for p in tc.iter(f"{W}p")) if t]
				for tc in row.iterfind(f"{W}tc")
			]
			names = [letters(" ".join(c)) for c in cells]
			if "revision#" in names:
				columns = names
				continue
			if columns:
				values = {k: " ".join(c) for k, c in zip(columns, cells, strict=False) if k}
				if values.get("revision#"):
					out["revisions"].append(self.revision_row(values))
				continue
			filled = [c for c in cells if c]
			if len(filled) < 2:
				continue
			if names[0] == "titlepurpose":  # one merged cell: the title, then the purpose
				self.set_field(out, "title", filled[1][0])
				self.set_field(out, "purpose", "\n".join(filled[1][1:]))
			else:
				self.set_field(out, " ".join(filled[0]), "\n".join(filled[1]))

	def revision_row(self, values: dict) -> dict:
		text = squash(values.get("date"))
		date = None
		for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%B %d, %Y", "%b %d, %Y"):
			try:
				date = datetime.strptime(text, fmt).date().isoformat()
				break
			except ValueError:
				continue
		row = {
			"revision": squash(values.get("revision#")),
			"description": squash(values.get("revisiondescription")),
			"author": squash(values.get("author")),
			"approver": squash(values.get("approver")),
			"date": date,
			"date_text": text,
		}
		if text and not date:
			self.warn(
				_("Revision {0}: the date {1} can't be read, so it is left blank.").format(
					row["revision"], text
				)
			)
		return row

	def plain(self, el) -> str:
		"""Text without formatting, for the cover."""
		out = []
		for node in el.iter(f"{W}t", f"{W}tab", f"{W}br", f"{W}noBreakHyphen"):
			name = local(node)
			if name == "tab" and local(node.getparent()) == "tabs":
				continue
			if any(local(a) in ("del", "moveFrom") for a in node.iterancestors()):
				continue
			out.append({"t": node.text or "", "tab": "\t", "br": "\n", "noBreakHyphen": "-"}[name])
		return "".join(out)

	# --- text ----------------------------------------------------------------

	def read_body(self, blocks) -> str:
		self.emitted = []
		lines, last, page = [], "sec", False
		for el in blocks:
			if local(el) == "tbl":
				html = self.table(el)
				if html:
					lines.append({"kind": "table", "html": html, "size": LONG + 1, "page": page})
					page = False
				continue
			breaks_before = self.paragraph_flag(el, "pageBreakBefore")
			line = self.line(el, last)
			if line:
				line["page"] = page or breaks_before or line.pop("leading_break")
				page = line.pop("trailing_break")
				lines.append(line)
				if line["kind"] not in ("paragraph", "figure"):
					last = line["kind"]
			elif any(b.get(f"{W}type") == "page" for b in el.iter(f"{W}br")):
				page = True
			section = el.find(f"{W}pPr/{W}sectPr")
			if section is not None and val(section, f"{W}type") != "continuous":
				page = True
		if not any(line["kind"] == "sec" for line in lines):
			self.problem(_("No section headings were found after its Revision Table."))
		if lines:
			lines[0]["page"] = False  # the text starts on a new page anyway
		self.check_complete(blocks)
		self.check_wording(lines)
		return "".join(self.keep_together(lines))

	def check_complete(self, blocks):
		"""Every character of the file's text is in what was read, in the same order."""
		source = []
		for el in blocks:
			for t in el.iter(f"{W}t"):
				up = [local(a) for a in t.iterancestors()]
				if "Fallback" in up or "del" in up or "moveFrom" in up or self.hidden(t.getparent()):
					continue
				source.append(t.text or "")
		if letters("".join(source)) != letters("".join(self.emitted)):
			self.problem(_("Some of its text could not be read. Tell the IMS administrator."))

	def check_wording(self, lines):
		text = [squash(re.sub(r"<[^>]+>", " ", line["html"])) for line in lines]
		notes = sum(1 for t in text if t.lower().startswith("review note"))
		if notes:
			self.warn(_("Review notes still in the text: {0}.").format(notes))
		if any(PASSWORD.search(t) for t in text):
			self.warn(
				_(
					"The text seems to contain a password. Everyone who can read SOPs in IMS will see it. Take it out of the Word file, and change the password."
				)
			)

	def keep_together(self, lines) -> list[str]:
		"""Headings and pictures are wrapped with the line after them, so a page never ends on one."""
		out, held, page = [], [], False

		def flush():
			if held:
				out.append(
					f'<div class="keep{" page" if page else ""}">{"".join(held)}</div>'
					if len(held) > 1 or page
					else held[0]
				)
				held.clear()

		for line, after in zip(lines, [*lines[1:], None], strict=True):
			if line["page"]:
				flush()
				page = True
			if line["size"] > LONG:
				if page and not held:
					out.append(f'<div class="page">{line["html"]}</div>')
				else:
					flush()
					out.append(line["html"])
				page = False
				continue
			held.append(line["html"])
			heading = line["kind"] == "item" and line["size"] <= KEEP_WITH_NEXT
			if line["kind"] in ("sec", "figure") or (
				heading and after and after["kind"] not in ("item", "sec")
			):
				continue
			flush()
			page = False
		flush()
		return out

	def paragraph_flag(self, p, name: str) -> bool:
		el = p.find(f"{W}pPr/{W}{name}")
		return el is not None and on(el)

	def style_of(self, p) -> str | None:
		return val(p, f"{W}pPr/{W}pStyle") or self.default_style

	def heading_level(self, style_id) -> int | None:
		for style in self.chain(style_id):
			name = cstr(val(style, f"{W}name")).lower()
			if match := re.fullmatch(r"heading (\d)", name):
				return int(match.group(1))
			outline = val(style, f"{W}pPr/{W}outlineLvl")
			if outline is not None and int(outline) < 9:
				return int(outline) + 1
		return None

	def line(self, p, last: str) -> dict | None:
		"""One paragraph as a section heading, item, step, sub-step, bullet, figure or paragraph."""
		style = self.style_of(p)
		number = self.numbers.label(p, style)  # counted even when the paragraph is empty, as Word does
		runs = Runs(self, style)
		runs.read(p)
		if not runs.has_content:
			return None
		text = runs.text
		label, bullet = number if number else ("", False)
		html = runs.html
		if not label and (typed := TYPED_LABEL.match(text)):  # a number typed by hand, then a tab
			label = typed.group(1)
			html = html.replace(escape_html(label), "", 1).replace("&emsp;", "", 1)
		level = self.heading_level(style)
		kind = self.kind(label, bullet, level, text, typed=not number)
		classes = [kind] if kind == "sec" else ["ln", kind]
		if kind == "bullet" and self.numbers.level(p, style):
			classes.append("deep")
		if kind in ("step", "sub-step") and len(label) > 4:
			classes.append("wide")
		if kind == "paragraph":
			if runs.only_images:
				kind = "figure"
				classes = ["ln", "figure"]
			elif any("caption" in cstr(val(s, f"{W}name")).lower() for s in self.chain(style)):
				classes = ["ln", "caption"]
			elif last in ("step", "sub-step", "bullet"):
				classes.append("under-step")
		if len(text) > LONG:
			classes.append("long")
		if kind == "paragraph" and "caption" not in classes:
			align = self.alignment(el=p, style=style)
			if re.search(r"\S{25}", text):  # a file path: justifying stretches the gaps in it
				align = None
			if align != "both":
				classes.append({"center": "center", "right": "right", "end": "right"}.get(align, "left"))
		shown = f'<span class="no">{escape_html(label)}</span>' if label else ""
		return {
			"kind": kind,
			"html": f'<div class="{" ".join(classes)}">{shown}{html}</div>',
			"size": len(text),
			"leading_break": runs.leading_break,
			"trailing_break": runs.trailing_break,
		}

	def kind(self, label: str, bullet: bool, level: int | None, text: str, typed: bool) -> str:
		if bullet:
			return "bullet"
		bare = label.rstrip(".)")
		if level == 1 and (label or (len(text) <= 100 and not text.rstrip().endswith("."))):
			return "sec"
		if not label:
			return "paragraph"
		if not bare.replace(".", "").isdigit():
			return "sub-step"
		dots = bare.count(".")
		if typed and not dots and text.partition("\t")[2].strip().isupper():
			return "sec"
		return {0: "step", 1: "item"}.get(dots, "step")

	def alignment(self, el, style) -> str | None:
		for place in (el, *self.chain(style)):
			if align := val(place, f"{W}pPr/{W}jc"):
				return align
		return None

	def table(self, tbl) -> str:
		"""A table with its merged cells."""
		rows = [[c for c in self.cells(tr)] for tr in tbl.iterfind(f"{W}tr")]
		grid = [int(g.get(f"{W}w") or 0) for g in tbl.iterfind(f"{W}tblGrid/{W}gridCol")]
		total = sum(grid) or 1
		out, anything = [], False
		for r, row in enumerate(rows):
			cells = []
			for column, span, merge, tc in row:
				if merge == "continue" and r:
					self.cell_text(tc)  # Word hides it: nothing to show, but it should be empty
					continue
				height = 1
				while merge == "restart" and r + height < len(rows):
					below = next((c for c in rows[r + height] if c[0] == column), None)
					if not below or below[2] != "continue":
						break
					height += 1
				html = self.cell_text(tc)
				anything = anything or bool(html)
				style = f"width: {round(100 * sum(grid[column : column + span]) / total)}%"
				fill = cstr(val_attr(tc, f"{W}tcPr/{W}shd", "fill"))
				if re.fullmatch(r"[0-9A-Fa-f]{6}", fill) and fill.upper() != "FFFFFF":
					red, green, blue = (int(fill[i : i + 2], 16) for i in (0, 2, 4))
					dark = (red * 299 + green * 587 + blue * 114) / 1000 < 110
					style += f"; background-color: #{fill}" + ("; color: #ffffff" if dark else "")
				spans = (f' colspan="{span}"' if span > 1 else "") + (
					f' rowspan="{height}"' if height > 1 else ""
				)
				cells.append(f'<td{spans} style="{style}">{html}</td>')
			out.append(f"<tr>{''.join(cells)}</tr>")
		return f'<table class="grid"><tbody>{"".join(out)}</tbody></table>' if anything else ""

	def cells(self, tr):
		column = int(val(tr, f"{W}trPr/{W}gridBefore") or 0)
		for tc in tr.iter(f"{W}tc"):
			if next(a for a in tc.iterancestors(f"{W}tr")) is not tr:
				continue  # a cell of a table inside this one
			span = int(val(tc, f"{W}tcPr/{W}gridSpan") or 1)
			merge = tc.find(f"{W}tcPr/{W}vMerge")
			state = None if merge is None else (merge.get(f"{W}val") or "continue")
			yield column, span, state, tc
			column += span

	def cell_text(self, tc) -> str:
		parts = []
		for el in self.flatten(tc):
			if local(el) == "tbl":
				parts.append(self.table(el))
				continue
			style = self.style_of(el)
			number = self.numbers.label(el, style)
			runs = Runs(self, style)
			runs.read(el)
			if runs.has_content:
				label = f"{escape_html(number[0])} " if number and number[0] else ""
				parts.append(f"<div>{label}{runs.html}</div>")
		return "".join(parts)

	# --- run formatting ------------------------------------------------------

	def run_property(self, rpr, paragraph_style, name: str) -> bool:
		"""A bold, italic, caps or hidden setting: on the run, its character style, or the paragraph's."""
		places = [rpr] if rpr is not None else []
		places += [s.find(f"{W}rPr") for s in self.chain(val(rpr, f"{W}rStyle"))]
		places += [s.find(f"{W}rPr") for s in self.chain(paragraph_style)]
		for place in places:
			el = place.find(f"{W}{name}") if place is not None else None
			if el is not None:
				return on(el)
		return False

	def hidden(self, run) -> bool:
		p = next(run.iterancestors(f"{W}p"), None)
		return self.run_property(run.find(f"{W}rPr"), self.style_of(p) if p is not None else None, "vanish")

	# --- pictures ------------------------------------------------------------

	def picture(self, rel_id: str | None, size=(0, 0), crop: dict | None = None, turn: int = 0) -> str:
		from PIL import Image

		target = (self.rels.get(rel_id) or {}).get("Target", "")
		if (self.rels.get(rel_id) or {}).get("TargetMode") == "External":
			self.problem(_("It has a picture linked from another file. Embed the picture in Word."))
			return ""
		name = target.lstrip("/") if target.startswith("/") else f"word/{target}"
		try:
			data = self.zip.read(name)
			image = Image.open(io.BytesIO(data))
			if image.width * image.height > MAX_PIXELS:
				raise ValueError
			kind = IMAGE_TYPES.get(image.format)
			if not kind and image.format in ("BMP", "TIFF"):
				image = image.convert("RGB")
				data, kind = as_png(image), "png"
			if kind and crop and any(crop.values()):
				left, top, right, bottom = (crop.get(k, 0) / 100000 for k in "ltrb")
				box = (
					round(image.width * max(left, 0)),
					round(image.height * max(top, 0)),
					round(image.width * (1 - max(right, 0))),
					round(image.height * (1 - max(bottom, 0))),
				)
				image = image.crop(box)
				data, kind = as_png(image), "png"
			if kind and turn:  # clockwise degrees in Word, anticlockwise in Pillow
				data, kind = as_png(image.convert("RGBA").rotate(-turn, expand=True)), "png"
		except Exception:
			kind = None
		if not kind:
			self.problem(
				_(
					"It has a picture of a type that can't be shown ({0}). In Word, replace it with a PNG."
				).format(name.rsplit(".", 1)[-1].upper())
			)
			return ""
		self.images.append({"data": data, "type": kind})
		shown = round((size[1] if turn in (90, 270) else size[0]) / EMU_PER_PX)
		width = f' width="{shown}"' if shown else ""
		return f'<img src="{image_mark(len(self.images) - 1)}"{width}>'


def as_png(image) -> bytes:
	out = io.BytesIO()
	image.save(out, "PNG")
	return out.getvalue()


def image_mark(index: int) -> str:
	return f"/sop-image-{index}-mark"


def val_attr(el, path: str, attribute: str):
	found = el.find(path)
	return None if found is None else found.get(f"{W}{attribute}")


class Runs:
	"""The text of one paragraph as HTML, keeping bold, italic, underline, strike and scripts."""

	TAGS = (("b", "b"), ("i", "i"))

	def __init__(self, word: WordSOP, style: str | None):
		self.word, self.style = word, style
		self.pieces = []  # (tags, html)
		self.parts = []
		self.images = 0
		self.leading_break = self.trailing_break = False

	@property
	def text(self) -> str:
		return "".join(self.parts)

	@property
	def has_content(self) -> bool:
		return bool(self.text.strip()) or bool(self.images)

	@property
	def only_images(self) -> bool:
		return bool(self.images) and not self.text.strip()

	@property
	def html(self) -> str:
		out, open_tags = [], ()
		for tags, html in self.pieces:
			if tags != open_tags:
				out += [f"</{t}>" for t in reversed(open_tags)] + [f"<{t}>" for t in tags]
				open_tags = tags
			out.append(html)
		out += [f"</{t}>" for t in reversed(open_tags)]
		return re.sub(r"(<br>)+$", "", "".join(out).strip())

	def add(self, text: str, tags=(), html: str | None = None, from_file=True):
		self.trailing_break = False
		self.parts.append(text)
		self.pieces.append((tags, escape_html(text) if html is None else html))
		if from_file:
			self.word.emitted.append(text)

	def read(self, parent):
		for el in parent:
			name = local(el)
			if name == "r":
				self.run(el)
			elif name in ("hyperlink", "ins", "moveTo", "smartTag", "customXml", "fldSimple", "dir", "bdo"):
				self.read(el)
			elif name == "sdt":
				content = el.find(f"{W}sdtContent")
				if content is not None:
					self.read(content)
			elif name in ("oMath", "oMathPara"):
				self.word.problem(_("It has an equation. Replace it with a picture of the equation."))
			elif name and name not in SILENT and name not in ("sdtPr", "smartTagPr", "customXmlPr"):
				self.word.problem(_("It contains something that can't be read ({0}).").format(name))

	def run(self, run):
		rpr = run.find(f"{W}rPr")
		has = lambda name: self.word.run_property(rpr, self.style, name)  # noqa: E731
		if has("vanish"):
			return
		tags = tuple(tag for prop, tag in self.TAGS if has(prop))
		if (val(rpr, f"{W}u") or "none") != "none":
			tags += ("u",)
		if has("strike") or has("dstrike"):
			tags += ("s",)
		tags += {"superscript": ("sup",), "subscript": ("sub",)}.get(val(rpr, f"{W}vertAlign"), ())
		caps = has("caps")
		for el in run:
			self.element(el, tags, caps)

	def element(self, el, tags, caps):
		name = local(el)
		if name == "t":
			text = el.text or ""
			self.add(text.upper() if caps else text, tags)
		elif name in ("tab", "ptab"):
			self.add("\t", tags, "&emsp;", from_file=False)
		elif name in ("br", "cr"):
			if el.get(f"{W}type") == "page":
				if self.has_content:
					self.trailing_break = True
				else:
					self.leading_break = True
			elif el.get(f"{W}type") != "column":
				self.add("\n", (), "<br>", from_file=False)
		elif name == "noBreakHyphen":
			self.add("-", tags, from_file=False)
		elif name == "sym":
			self.symbol(el, tags)
		elif name == "drawing":
			self.drawing(el)
		elif name in ("pict", "object"):
			self.vml(el)
		elif name == "AlternateContent":
			choice = el.find(f"{MC}Choice")
			for child in choice if choice is not None else ():
				self.element(child, tags, caps)
		elif name in ("footnoteReference", "endnoteReference"):
			self.word.problem(_("It has footnotes. Move them into the text."))
		elif name and name not in SILENT:
			self.word.problem(_("It contains something that can't be read ({0}).").format(name))

	def symbol(self, el, tags):
		font, code = cstr(el.get(f"{W}font")).lower(), int(el.get(f"{W}char") or "0", 16) & 0xFF
		text = SYMBOLS.get((font, code))
		if text:
			self.add(text, tags, from_file=False)
		else:
			self.word.problem(
				_("It has a symbol that can't be read ({0} {1}). Type it as a normal character.").format(
					el.get(f"{W}font"), el.get(f"{W}char")
				)
			)

	def drawing(self, el):
		blips = [b for b in el.iter(f"{A}blip") if b.get(f"{R}embed") or b.get(f"{R}link")]
		if not blips or any(True for _t in el.iter(f"{W}txbxContent")):
			self.word.problem(
				_(
					"It has a text box, shape, chart or diagram that can't be read. In Word, replace it with a picture, or move its text into the document."
				)
			)
			return
		extent = el.find(f".//{WP}extent")
		size = (0, 0)
		if extent is not None and len(blips) == 1:
			size = (int(extent.get("cx") or 0), int(extent.get("cy") or 0))
		turned = next((int(x.get("rot")) for x in el.iter(f"{A}xfrm") if x.get("rot")), 0)
		for blip in blips:
			rect = blip.getparent().find(f"{A}srcRect")
			crop = {} if rect is None else {k: int(rect.get(k) or 0) for k in "ltrb"}
			self.image(blip.get(f"{R}embed") or blip.get(f"{R}link"), size, crop, round(turned / 60000) % 360)

	def vml(self, el):
		images = [i.get(f"{R}id") for i in el.iter(f"{VML}imagedata")]
		if not images or any(True for _t in el.iter(f"{W}txbxContent")):
			self.word.problem(
				_(
					"It has a text box, shape, chart or diagram that can't be read. In Word, replace it with a picture, or move its text into the document."
				)
			)
			return
		for rel_id in images:
			self.image(rel_id)

	def image(self, rel_id, size=(0, 0), crop=None, turn=0):
		html = self.word.picture(rel_id, size, crop, turn)
		if html:
			self.images += 1
			self.pieces.append(((), html))
			self.trailing_break = False


class Numbering:
	"""Works out the number Word prints in front of each paragraph."""

	def __init__(self, root, word: WordSOP):
		self.word = word
		self.abstract, self.nums, self.counts, self.started = {}, {}, {}, set()
		for a in [] if root is None else root.iterfind(f"{W}abstractNum"):
			self.abstract[a.get(f"{W}abstractNumId")] = a
		for n in [] if root is None else root.iterfind(f"{W}num"):
			self.nums[n.get(f"{W}numId")] = n

	def abstract_id(self, num_id: str) -> str | None:
		"""The list definition, following one that only names a list style."""
		for _i in range(5):
			found = val(self.nums.get(num_id), f"{W}abstractNumId")
			link = val(self.abstract.get(found), f"{W}numStyleLink")
			if not link:
				return found
			num_id = val(self.word.styles.get(link), f"{W}pPr/{W}numPr/{W}numId")
		return found

	def place(self, p, style: str | None) -> tuple[str, int] | None:
		"""The list and level of a paragraph, from itself or its style."""
		num_id = val(p, f"{W}pPr/{W}numPr/{W}numId")
		level = val(p, f"{W}pPr/{W}numPr/{W}ilvl")
		if num_id is None:
			for s in self.word.chain(style):
				num_id = val(s, f"{W}pPr/{W}numPr/{W}numId")
				if num_id is not None:
					if level is None:
						level = self.style_level(num_id, s)
					break
		if num_id in (None, "0") or num_id not in self.nums:
			return None
		return num_id, int(level or 0)

	def style_level(self, num_id: str, style) -> str | None:
		abstract = self.abstract.get(self.abstract_id(num_id))
		for lvl in [] if abstract is None else abstract.iterfind(f"{W}lvl"):
			if val(lvl, f"{W}pStyle") == style.get(f"{W}styleId"):
				return lvl.get(f"{W}ilvl")
		return val(style, f"{W}pPr/{W}numPr/{W}ilvl")

	def level(self, p, style) -> int:
		place = self.place(p, style)
		return place[1] if place else 0

	def definition(self, num_id: str, level: int):
		for override in self.nums[num_id].iterfind(f"{W}lvlOverride"):
			if override.get(f"{W}ilvl") == str(level) and override.find(f"{W}lvl") is not None:
				return override.find(f"{W}lvl")
		abstract = self.abstract.get(self.abstract_id(num_id))
		for lvl in [] if abstract is None else abstract.iterfind(f"{W}lvl"):
			if lvl.get(f"{W}ilvl") == str(level):
				return lvl
		return None

	def start(self, num_id: str, level: int) -> int:
		definition = self.definition(num_id, level)
		return int(val(definition, f"{W}start") or 1) if definition is not None else 1

	def label(self, p, style: str | None) -> tuple[str, bool] | None:
		"""(number, is a bullet), or None for a paragraph without one."""
		place = self.place(p, style)
		if not place:
			return None
		num_id, level = place
		definition = self.definition(num_id, level)
		if definition is None:
			return None
		counts = self.counts.setdefault(self.abstract_id(num_id), {})
		restart = None
		if (num_id, level) not in self.started:
			self.started.add((num_id, level))
			for override in self.nums[num_id].iterfind(f"{W}lvlOverride"):
				if override.get(f"{W}ilvl") == str(level):
					restart = val(override, f"{W}startOverride")
		if restart is not None:
			counts[level] = int(restart)
		else:
			counts[level] = counts[level] + 1 if level in counts else self.start(num_id, level)
		for deeper in [n for n in counts if n > level]:
			below = self.definition(num_id, deeper)
			if val(below, f"{W}lvlRestart") != "0":
				del counts[deeper]
		if val(definition, f"{W}numFmt") == "bullet":
			return "•", True
		legal = definition.find(f"{W}isLgl") is not None
		text = val(definition, f"{W}lvlText") or ""

		def one(match):
			n = int(match.group(1)) - 1
			count = counts.setdefault(n, self.start(num_id, n))
			return self.format(count, "decimal" if legal else val(self.definition(num_id, n), f"{W}numFmt"))

		return re.sub(r"%(\d)", one, text).strip(), False

	def format(self, n: int, kind: str | None) -> str:
		if kind == "none":
			return ""
		if kind == "decimalZero":
			return f"{n:02d}"
		if kind in ("upperLetter", "lowerLetter"):
			text = chr(65 + (n - 1) % 26) * ((n - 1) // 26 + 1)  # Word goes Z, AA, BB
			return text if kind == "upperLetter" else text.lower()
		if kind in ("upperRoman", "lowerRoman"):
			text = ""
			for value, sign in zip(
				(1000, 900, 500, 400, 100, 90, 50, 40, 10, 9, 5, 4, 1),
				("M", "CM", "D", "CD", "C", "XC", "L", "XL", "X", "IX", "V", "IV", "I"),
				strict=True,
			):
				text, n = text + sign * (n // value), n % value
			return text if kind == "upperRoman" else text.lower()
		if kind not in (None, "decimal"):
			self.word.problem(_("It uses a numbering style that can't be read ({0}).").format(kind))
		return str(n)
