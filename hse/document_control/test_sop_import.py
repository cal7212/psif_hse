# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt

import base64
import io
import re
import zipfile

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, today
from PIL import Image

from hse.document_control import register
from hse.document_control.doctype.controlled_document.test_controlled_document import make_document
from hse.document_control.doctype.sop.test_sop import (
	APPROVER,
	AUTHOR,
	CONTROLLER,
	READER,
	make_reader,
	make_user,
	set_workflow,
)
from hse.document_control.install import make_role
from hse.document_control.sop_format import get_sop_print_data
from hse.document_control.sop_import import load, load_sop, preview

NS = (
	'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
	'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
	'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
	'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
	'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'
)
LEVELS = (("decimal", "%1."), ("decimal", "%1.%2"), ("decimal", "%3."), ("upperLetter", "%4."))


def run(text, props=""):
	return f'<w:r><w:rPr>{props}</w:rPr><w:t xml:space="preserve">{text}</w:t></w:r>'


def para(text="", style=None, num=None, inner=""):
	"""num: (list, level)"""
	props = f'<w:pStyle w:val="{style}"/>' if style else ""
	if num:
		props += f'<w:numPr><w:ilvl w:val="{num[1]}"/><w:numId w:val="{num[0]}"/></w:numPr>'
	return f"<w:p><w:pPr>{props}</w:pPr>{run(text) if text else ''}{inner}</w:p>"


def cell(*texts, props=""):
	return f"<w:tc><w:tcPr>{props}</w:tcPr>{''.join(para(t) for t in texts) or para()}</w:tc>"


def table(*rows):
	return f"<w:tbl>{''.join(f'<w:tr>{"".join(r)}</w:tr>' for r in rows)}</w:tbl>"


def cover(number, title="Torque Checks", purpose=("To test.",), rows=None):
	rows = rows or [("0", "Initial Creation", "Sam Writer", "Approver Test", "10/27/2025")]
	return table(
		[cell("Document ", "Number"), cell(number)],
		[cell("", "Title", "", "Purpose"), cell("", title, "", *purpose)],
		[cell("Revision Table")],
		[cell(t) for t in ("Revision #", "Revision Description", "Author", "Approver", "Date")],
		*[[cell(t) for t in row] for row in rows],
		[cell(), cell()],
	)


BODY = (
	para("Scope", "H1")
	+ para("All shops.")
	+ para("Driver responsibilities", "H1")
	+ para("Before use", "H2")
	+ para("Check the label:", "H3")
	+ para("Serial number", "H4")
	+ para("Due date", "H4")
	+ para("Record it.", "H3")
	+ para("Gauge", num=(2, 0))
	+ para("After use", "H2")
	+ para("Clean &amp; store it.", "H3")
)


def png() -> bytes:
	out = io.BytesIO()
	Image.new("RGB", (40, 20), "red").save(out, "PNG")
	return out.getvalue()


PICTURE = (
	'<w:r><w:drawing><wp:inline><wp:extent cx="381000" cy="190500"/><a:graphic><a:graphicData>'
	'<a:blip r:embed="rId9"/></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>'
)


def heading_style(i) -> str:
	caps = "<w:caps/>" if i == 1 else ""
	number = '<w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr>'
	name = f'<w:name w:val="heading {i}"/>'
	return f'<w:style w:type="paragraph" w:styleId="H{i}">{name}{number}<w:rPr>{caps}</w:rPr></w:style>'


def level(i, fmt, text) -> str:
	style = f'<w:start w:val="1"/><w:numFmt w:val="{fmt}"/><w:pStyle w:val="H{i + 1}"/>'
	return f'<w:lvl w:ilvl="{i}">{style}<w:lvlText w:val="{text}"/></w:lvl>'


def word_file(body, comments="", comments_extended="") -> bytes:
	headings = "".join(heading_style(i) for i in range(1, 5))
	levels = "".join(level(i, fmt, text) for i, (fmt, text) in enumerate(LEVELS))
	files = {
		"word/document.xml": f"<w:document {NS}><w:body>{body}<w:sectPr/></w:body></w:document>",
		"word/styles.xml": f'<w:styles {NS}><w:style w:type="paragraph" w:default="1" w:styleId="N">'
		f'<w:name w:val="Normal"/></w:style>{headings}</w:styles>',
		"word/numbering.xml": f'<w:numbering {NS}><w:abstractNum w:abstractNumId="0">{levels}</w:abstractNum>'
		'<w:abstractNum w:abstractNumId="1"><w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/>'
		'<w:lvlText w:val="x"/></w:lvl></w:abstractNum>'
		'<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>'
		'<w:num w:numId="2"><w:abstractNumId w:val="1"/></w:num></w:numbering>',
		"word/_rels/document.xml.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
		'<Relationship Id="rId9" Type="image" Target="media/image1.png"/></Relationships>',
		"word/media/image1.png": png(),
	}
	if comments:
		files["word/comments.xml"] = comments
		files["word/commentsExtended.xml"] = comments_extended
	out = io.BytesIO()
	with zipfile.ZipFile(out, "w") as z:
		for name, content in files.items():
			z.writestr(name, content)
	return out.getvalue()


def lines(html) -> list[str]:
	"""One "number text" per line of the loaded text."""
	return [
		re.sub(r"<[^>]+>", "", re.sub(r"(</span>)", r"\1 ", block)).replace("&amp;", "&")
		for block in re.findall(r'<div class="(?:sec|ln)[^"]*">.*?</div>', html)
	]


class IntegrationTestSOPImport(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_role()
		set_workflow(0)
		make_user(AUTHOR, "Production Manager")
		make_user(APPROVER, "Document Approver")
		make_user(CONTROLLER, "Quality Manager")
		make_reader()

	def setUp(self):
		frappe.set_user("Administrator")

	def tearDown(self):
		frappe.set_user("Administrator")

	def register(self, number, **values):
		frappe.set_user("Administrator")
		document = make_document(number, status="Not Started", title="Torque Checks")
		if values:
			frappe.db.set_value("Controlled Document", number, values)
		frappe.set_user(CONTROLLER)
		return document

	def problems(self, number, body=BODY, **cover_values):
		return " ".join(preview(word_file(cover(number, **cover_values) + body))["problems"])

	def test_text_and_numbers(self):
		self.register("QM-9851")
		data = preview(word_file(cover("QM-9851") + BODY))
		self.assertEqual((data["problems"], data["warnings"]), ([], []))
		self.assertEqual(
			(data["number"], data["title"], data["purpose"]), ("QM-9851", "Torque Checks", "To test.")
		)
		self.assertEqual(
			lines(data["html"]),
			[
				"1. SCOPE",
				"All shops.",
				"2. DRIVER RESPONSIBILITIES",
				"2.1 Before use",
				"1. Check the label:",
				"A. Serial number",
				"B. Due date",
				"2. Record it.",
				"• Gauge",
				"2.2 After use",
				"1. Clean & store it.",
			],
		)
		self.assertEqual(data["approver"], APPROVER)
		self.assertEqual(data["effective_date"], "2025-10-27")

	def test_formatting_tables_and_pictures(self):
		self.register("QM-9852")
		span, top, below = (
			'<w:gridSpan w:val="2"/>',
			'<w:vMerge w:val="restart"/>',
			"<w:vMerge/>",
		)
		grid = table(
			[cell("Wide", props=span)], [cell("Tall", props=top), cell("B")], [cell(props=below), cell("C")]
		)
		body = (
			BODY
			+ para(inner=run("Stop", "<w:b/>") + run(" &lt;now&gt;"))
			+ grid
			+ para(inner=PICTURE)
			+ para("The end.")
		)
		html = preview(word_file(cover("QM-9852") + body))["html"]
		self.assertIn("<b>Stop</b> &lt;now&gt;", html)
		self.assertIn('colspan="2"', html)
		self.assertIn('rowspan="2"', html)
		self.assertIn('<img src="data:image/png;base64,', html)

		turned = PICTURE.replace("<a:blip", '<a:xfrm rot="5400000"/><a:blip')
		html = preview(word_file(cover("QM-9852") + BODY + para(inner=turned)))["html"]
		source = re.search(r'base64,([^"]+)" width="(\d+)"', html)
		self.assertEqual(Image.open(io.BytesIO(base64.b64decode(source.group(1)))).size, (20, 40))
		self.assertEqual(source.group(2), "20")

		result = load_sop(word_file(cover("QM-9852") + body), "QM-9852.docx")
		sop = frappe.get_doc("SOP", result["sop"])
		url = re.search(r'src="([^"]+)"', sop.content).group(1)
		picture = frappe.get_doc("File", {"file_url": url, "attached_to_name": sop.name})
		self.assertEqual(picture.is_private, 1)
		self.assertEqual(frappe.db.count("File", {"attached_to_name": sop.name}), 1)  # not the Word file

	def test_load_and_issue(self):
		self.register("QM-9853")
		rows = [
			("1", "Template updated", "Kay Writer", "Approver Test", "10/27/2025"),
			("0", "Initial Creation", "Sam Writer", "Former Boss", "08/05/25"),
		]
		result = load_sop(
			word_file(cover("QM-9853", rows=rows) + BODY),
			"QM-9853.docx",
			official_copy="M:\\QMS\\QM-9853.pdf",
		)
		sop = frappe.get_doc("SOP", "QM-9853-R1")
		self.assertEqual((sop.docstatus, sop.workflow_state), (1, "Approved"))
		self.assertEqual(
			(sop.author_name, sop.approver_name, sop.approver), ("Kay Writer", "Approver Test", APPROVER)
		)

		revision = frappe.get_doc(result["doctype"], result["name"])
		self.assertEqual((revision.doctype, revision.docstatus), ("Document Revision", 0))
		self.assertEqual(
			(revision.approved_by, getdate(revision.approval_date)), (APPROVER, getdate("2025-10-27"))
		)
		self.assertEqual(revision.file_location, "M:\\QMS\\QM-9853.pdf")
		revision.submit()
		sop.reload()
		self.assertEqual(sop.workflow_state, "Issued")
		current = frappe.get_doc("Controlled Document", "QM-9853")
		self.assertEqual((current.status, current.current_revision), ("Issued", "1"))
		self.assertEqual(getdate(current.effective_date), getdate("2025-10-27"))

		data = get_sop_print_data(sop)
		self.assertEqual(data["footer_rev"], "Rev: 1 10/2025")
		self.assertEqual(
			[(r["revision"], r["approver"], r["date"]) for r in data["revisions"]],
			[("1", "Approver Test", "10/27/2025"), ("0", "Former Boss", "08/05/2025")],
		)
		html = frappe.get_print("SOP", sop.name, "PSIF SOP")
		for text in ("DRIVER RESPONSIBILITIES", "Copy printed from IMS", "M:\\QMS\\QM-9853.pdf"):
			self.assertIn(text, html)
		frappe.set_user(READER)
		self.assertTrue(frappe.has_permission("SOP", "read", "QM-9853-R1"))

		# the next revision supersedes it
		frappe.set_user(CONTROLLER)
		rows.insert(0, ("2", "Changed", "Kay Writer", "Approver Test", "11/03/2025"))
		result = load_sop(word_file(cover("QM-9853", rows=rows) + BODY))
		frappe.get_doc("Document Revision", result["name"]).submit()
		self.assertEqual(frappe.db.get_value("SOP", "QM-9853-R1", "workflow_state"), "Superseded")
		self.assertIn("no longer current", self.problems("QM-9853", rows=rows[1:]))
		older = [("0", "Initial Creation", "Sam Writer", "Approver Test", "08/05/25")]
		self.assertIn("already shows revision 2", self.problems("QM-9853", rows=older))

	def test_revision_already_on_the_register(self):
		self.register("QM-9854", status="Issued", current_revision="0", effective_date="2025-10-28")
		result = load_sop(word_file(cover("QM-9854") + BODY))
		self.assertEqual(result["doctype"], "SOP")
		sop = frappe.get_doc("SOP", result["name"])
		self.assertEqual((sop.workflow_state, getdate(sop.effective_date)), ("Issued", getdate("2025-10-28")))
		self.assertFalse(frappe.db.exists("Document Revision", {"document_number": "QM-9854"}))

	def test_revision_not_yet_effective(self):
		self.register("QM-9855")
		revision = frappe.get_doc(
			{
				"doctype": "Document Revision",
				"document_number": "QM-9855",
				"revision": "0",
				"effective_date": add_days(today(), 5),
				"change_summary": "Initial Creation",
				"approved_by": APPROVER,
			}
		).insert()
		revision.submit()
		load_sop(word_file(cover("QM-9855") + BODY))
		self.assertEqual(frappe.db.get_value("SOP", "QM-9855-R0", "workflow_state"), "Approved")
		self.assertEqual(frappe.db.get_value("Document Revision", revision.name, "sop"), "QM-9855-R0")
		frappe.set_user("Administrator")
		frappe.db.set_value("Controlled Document", "QM-9855", "pending_effective_date", today())
		register.apply_due_revisions()
		self.assertEqual(frappe.db.get_value("SOP", "QM-9855-R0", "workflow_state"), "Issued")

	def test_uses_the_revision_already_started(self):
		self.register("QM-9856")
		started = frappe.get_doc(
			{
				"doctype": "Document Revision",
				"document_number": "QM-9856",
				"revision": "0",
				"effective_date": today(),
				"change_summary": "Typed by hand",
			}
		).insert()
		result = load_sop(word_file(cover("QM-9856") + BODY))
		self.assertEqual(result["name"], started.name)
		started.reload()
		self.assertEqual((started.sop, started.change_summary), ("QM-9856-R0", "Initial Creation"))

	def test_load_again_replaces_the_text(self):
		self.register("QM-9857")
		first = load_sop(word_file(cover("QM-9857") + BODY + para(inner=PICTURE)))
		second = load_sop(word_file(cover("QM-9857") + BODY + para("Added.")))
		self.assertEqual(first, second)
		sop = frappe.get_doc("SOP", "QM-9857-R0")
		self.assertIn("Added.", sop.content)
		self.assertFalse(frappe.db.exists("File", {"attached_to_name": sop.name}))
		sop.content = "<p>Edited.</p>"
		self.assertRaises(frappe.ValidationError, sop.save)  # only its Word file changes it

		sop.reload()
		sop.cancel()
		self.assertEqual(frappe.db.get_value("SOP", sop.name, "workflow_state"), "Withdrawn")
		self.assertFalse(frappe.db.exists("Document Revision", first["name"]))
		self.assertIn("Delete it", self.problems("QM-9857"))

	def test_refused_files(self):
		self.register("QM-9858")
		box = f"<w:r><w:pict><w:txbxContent>{para('In a box')}</w:txbxContent></w:pict></w:r>"
		for body, text in (
			(BODY + para(inner=f'<w:ins w:id="1" w:author="x">{run("new")}</w:ins>'), "tracked changes"),
			(
				BODY + para(inner='<w:del w:id="1" w:author="x"><w:r><w:delText>x</w:delText></w:r></w:del>'),
				"tracked",
			),
			(BODY + para(inner=box), "text box"),
			(BODY + para(inner="<m:oMath/>"), "equation"),
			(BODY + para(inner='<w:r><w:footnoteReference w:id="2"/></w:r>'), "footnotes"),
			(BODY + para(inner="<w:somethingNew/>"), "can't be read"),
			(para("Just text."), "No section headings"),
		):
			with self.subTest(text):
				self.assertIn(text, self.problems("QM-9858", body))
				self.assertRaises(frappe.ValidationError, load_sop, word_file(cover("QM-9858") + body))
		unapproved = [("0", "Initial Creation", "Sam Writer", "", "")]
		self.assertIn("does not show as approved", self.problems("QM-9858", rows=unapproved))
		self.assertIn("not on the Controlled Document register", self.problems("QM-9899"))
		self.assertRaises(frappe.ValidationError, preview, b"not a word file")
		self.assertFalse(frappe.db.exists("SOP", {"document_number": "QM-9858"}))

	def test_warnings(self):
		self.register("QM-9859")
		comment = '<w:r><w:commentReference w:id="{0}"/></w:r>'
		w14 = 'xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml"'
		w15 = 'xmlns:w15="http://schemas.microsoft.com/office/word/2012/wordml"'
		comments = f"<w:comments {NS} {w14}>" + "".join(
			f'<w:comment w:id="{i}"><w:p w14:paraId="A{i}"/></w:comment>' for i in range(3)
		)
		extended = (
			f'<w15:commentsEx {w15}><w15:commentEx w15:paraId="A0" w15:done="1"/><w15:commentEx w15:paraId="A1"'
			' w15:done="0"/><w15:commentEx w15:paraId="A2" w15:paraIdParent="A1" w15:done="0"/></w15:commentsEx>'
		)
		body = BODY + para("Password: abc123", inner="".join(comment.format(i) for i in range(3)))
		rows = [("0", "Initial", "Sam Writer", "Approver Test and Controller Test", "10/27/2025")]
		data = preview(
			word_file(
				cover("QM-9859", title="Torque Audits", rows=rows) + body,
				comments + "</w:comments>",
				extended,
			)
		)
		self.assertEqual(data["problems"], [])
		found = " ".join(data["warnings"])
		for text in ("Word file: 1.", "password", "title on the register", "More than one approver"):
			self.assertIn(text, found)

	def test_approver_without_an_ims_user_is_chosen(self):
		self.register("QM-9860")
		rows = [("0", "Initial Creation", "Sam Writer", "Someone Unknown", "10/27/2025")]
		content = word_file(cover("QM-9860", rows=rows) + BODY)
		self.assertIsNone(preview(content)["approver"])
		self.assertRaises(frappe.ValidationError, load_sop, content)
		load_sop(content, approver=APPROVER)
		sop = frappe.get_doc("SOP", "QM-9860-R0")
		self.assertEqual((sop.approver, sop.approver_name), (APPROVER, "Someone Unknown"))

	def test_who_can_load(self):
		self.register("QM-9861")
		frappe.set_user(AUTHOR)
		self.assertRaises(frappe.PermissionError, load, token="x")
		frappe.set_user(CONTROLLER)
		self.assertRaises(frappe.ValidationError, load, token="x")
		# nothing is written in IMS while the workflow is off
		sop = frappe.get_doc(
			{"doctype": "SOP", "document_number": "QM-9861", "revision": "0", "change_summary": "x"}
		)
		self.assertRaises(frappe.ValidationError, sop.insert)
