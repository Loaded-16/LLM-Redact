"""Regression tests for the December 2026 audit. All values are made up."""

import base64
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ["REDACTOR_STORE"] = tempfile.mkdtemp(prefix="redactor-store-")
os.environ["REDACTOR_STATE"] = tempfile.mkdtemp(prefix="redactor-state-")
sys.path.insert(0, os.path.join(ROOT, "worker"))
with contextlib.redirect_stdout(io.StringIO()):
    import worker as wk
sys.stdout = sys.__stdout__
import pymupdf  # noqa: E402
from pdf_redact import _ocr_page, ocr_available  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail}"))


def fresh():
    """Forget everything and count from 1 again (real use never restarts the numbers, see test_docx.py)."""
    wk.op_reset({})
    with contextlib.suppress(FileNotFoundError):
        os.remove(os.path.join(os.environ["REDACTOR_STATE"], "counters.json"))


def text(t, **kw):
    fresh()
    return wk.op_redact({"text": t, **kw})["masked"]


def file(name, data, **kw):
    fresh()
    return wk.op_redact({"file_name": name, "file_b64": base64.b64encode(data).decode(), **kw})


def pdf(draw, name="a.pdf", **kw):
    """Build a one-page PDF, redact it. -> (result, stored doc, opened output)"""
    d = pymupdf.open()
    draw(d, d.new_page())
    r = file(name, d.tobytes(), **kw)
    stored = wk.DOCS.get(r["pdf"]["doc_id"])
    return r, stored, pymupdf.open(stream=stored["pdf"], filetype="pdf")


# ---- numbers ----
for t, kind in [("Call 03/123456", "LB_PHONE"), ("Tel: 01/234567", "LB_PHONE"), ("هاتف ٠٣١٢٣٤٥٦", "LB_PHONE"),
                ("Phone: 71 234 567 LBP 5000", "PHONE_NUMBER"), ("Passport No: LR 1234567", "LONG_NUMBER"),
                ("National ID: 12345678", "LONG_NUMBER"), ("acc. no. 1234567", "BANK_ACCOUNT"),
                ("Card\n4111 1111\n1111 1111 end", "CREDIT_CARD")]:
    m = text(t)
    check(f"hidden: {t!r}", f"<{kind}_1>" in m and not re.search(r"\d{4}|[٠-٩]", m.replace("5000", "")), m)
for t in ["Hotel 70 000 000 LBP", "Mobile: 70 000 000 LBP", "Wire transfer\n70 123 456\n81 126 541\nfee",
          "Dated 01/12/2026, period 03/2026", "Passport photos 12500 USD", "Account balance 1250000", "Budget 71 234 567", "The balance is 151249997 today"]:
    check(f"left alone: {t!r}", text(t) == t, text(t))

for t in ["Balance account no 1234567890", "Fee: call 03 123 456", "total 0012345678901", "Total due. Account No: 1234567890", "My budget contact is 71 234 567"]:
    check(f"still hidden near an amount word: {t!r}", not re.search(r"\d{3}", text(t)), text(t))

# ---- labelled table columns ----
m = text("Name\tAccount No\tBalance\nXx\t12345678\t9000000\nYy\t2233445566\t81126541")
check("column: account numbers hidden, balances kept",
      "12345678" not in m and "2233445566" not in m and "9000000" in m and "81126541" in m, m)

# ---- words the user asked to hide ----
check("custom term over a line break", text("Project\nFalcon and Project  Falcon", custom_terms=["Project Falcon"]) == "<CUSTOM_1> and <CUSTOM_1>")
m = text("اتصل بحداد في محددات", custom_terms=["حداد"])
check("custom Arabic term with a glued prefix", m == "اتصل ب<CUSTOM_1> في محددات", m)
m = wk.mask_with_values("Rami the person 1", [("person", "<CUSTOM_1>"), ("Rami", "<PERSON_1>"), ("1", "<CUSTOM_2>")])
check("hiding 'person' or '1' never breaks a placeholder", m == "<PERSON_1> the <CUSTOM_1> <CUSTOM_2>", m)

# ---- file formats that hid names from detection ----
line = "Client Nadine Saab, phone +961 71 234 567, email nadine@x.com"
for enc in ("utf-8-sig", "utf-16", "utf-16-le", "cp1252"):
    m = file("a.txt", line.encode(enc))["masked"]
    check(f"text file in {enc}", m == "Client <PERSON_1>, phone <LB_PHONE_1>, email <EMAIL_ADDRESS_1>", m)
m = file("a.csv", "اتصل جاد غدا 03 123 456".encode("cp1256"))["masked"]
check("text file in Windows Arabic", "جاد" not in m and "اتصل" in m and "<LB_PHONE_1>" in m, m)
m = file("a.json", json.dumps({"n": "جاد", "c": "Ren\u00e9e Haddad"}).encode())["masked"]
check("json escapes decoded", "\\u" not in m and "جاد" not in m and "Haddad" not in m, m)
m = file("a.html", b"<p>Nad<b>ine</b>&nbsp;Saab +961&nbsp;71&nbsp;234&nbsp;567 nadine&#64;x.com</p><script>x</script>")["masked"]
check("html read as text", m == "<PERSON_1> <LB_PHONE_1> <EMAIL_ADDRESS_1>", m)
m = file("a.rtf", rb"{\rtf1\ansi {\b Nadine}{\i  Saab} +961\~71\~234\~567}")["masked"]
check("rtf read as text", m.strip() == "<PERSON_1> <LB_PHONE_1>", m)

# ---- nothing silently dropped from Office files ----
import docx  # noqa: E402
from docx.oxml import parse_xml  # noqa: E402
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
d = docx.Document()
d.add_paragraph("BEFORE")
c = d.add_table(rows=1, cols=1).rows[0].cells[0]
c.text = "CELL"
c.add_table(1, 1).rows[0].cells[0].text = "NESTED"
p = d.add_paragraph("AFTER ")
p._p.append(parse_xml(f'<w:ins {W} w:id="1" w:author="a"><w:r><w:t>ADDED</w:t></w:r></w:ins>'))
p._p.append(parse_xml(f'<w:del {W} w:id="2" w:author="a"><w:r><w:delText>REMOVED</w:delText></w:r></w:del>'))
d.sections[0].header.paragraphs[0].text = "Header Nadine Saab"
buf = io.BytesIO(); d.save(buf)
m = file("a.docx", buf.getvalue())["masked"]
check("docx: order, nested tables, tracked changes and header",
      re.sub(r"\s+", " ", m) == "BEFORE CELL NESTED AFTER ADDED [Header] Header <PERSON_1>", m)

from pptx import Presentation  # noqa: E402
from pptx.util import Inches  # noqa: E402
pr = Presentation(); s = pr.slides.add_slide(pr.slide_layouts[6])
s.shapes.add_group_shape().shapes.add_textbox(0, 0, Inches(2), Inches(1)).text_frame.text = "The producer in the group is Rami"
buf = io.BytesIO(); pr.save(buf)
m = file("a.pptx", buf.getvalue())["masked"]
check("pptx: grouped shapes", "in the group is <PERSON_1>" in m, m)

from openpyxl import Workbook  # noqa: E402
wb = Workbook(); wb.active.append(["Name", "Account No", "Fee"]); wb.active.append(["Rami Haddad", 12345678.0, 9000000])
buf = io.BytesIO(); wb.save(buf)
m = file("a.xlsx", buf.getvalue())["masked"]
check("xlsx: account column hidden, fee kept", "<PERSON_1> | <BANK_ACCOUNT_1> | 9000000" in m, m)

# ---- PDF ----
BODY = "Meet Rami Haddad today for the project meeting"
r, doc, out = pdf(lambda d, p: p.insert_text((72, 72), BODY), name="Rami_Haddad contract.pdf")
check("pdf: a neutral name instead of the file name", r["pdf"]["name"] == doc["name"] == "Document 1 (redacted).pdf", r["pdf"]["name"])
r, doc, out = pdf(lambda d, p: p.insert_text((72, 72), BODY), name="Project Cedar acquisition.pdf")
check("pdf: a deal name in the file name isn't passed on", "Cedar" not in json.dumps({k: v for k, v in doc.items() if k != "pdf"}), doc["name"])
try:
    wk.op_doc_info({"doc_id": r["pdf"]["doc_id"], "require_verified": True})
    early = "readable"
except ValueError as e:
    early = str(e)
check("pdf: Claude can't read it before Send", "not sent" in early, early)
wk.op_doc_sent({"doc_id": r["pdf"]["doc_id"]})
check("pdf: Claude can read it after Send", wk.op_doc_info({"doc_id": r["pdf"]["doc_id"], "require_verified": True})["pages"] == 1)
r, doc, out = pdf(lambda d, p: p.insert_text((100, 500), BODY, rotate=90))
t = out[0].get_text()
check("pdf: sideways text leaves no letters behind", re.sub(r"\s+", " ", t.replace("<PERSON_1>", "")).strip() == "Meet today for the project meeting", t)
r, doc, out = pdf(lambda d, p: p.insert_htmlbox(pymupdf.Rect(50, 50, 500, 200), "<p>Office call with جاد about the campaign</p>"))
check("pdf: Arabic drawn as letter shapes is detected", "<PERSON_1>" in doc["masked_pages"][0]
      and "ﺟ" not in out[0].get_text() and "Office" in doc["masked_pages"][0], doc["masked_pages"])


def tagged(d, p):
    p.insert_text((72, 72), BODY)
    d.xref_set_key(d.pdf_catalog(), "StructTreeRoot", "<</Type/StructTreeRoot/K<</S/Figure/Alt(Rami Haddad portrait)>>>>")


r, doc, out = pdf(tagged)
check("pdf: screen-reader descriptions removed", not any("Haddad" in (out.xref_object(i) or "") for i in range(1, out.xref_length())))


def scan(hidden_layer):
    lines = ["Agreement signed by Nadine Saab on behalf", "of the client, phone 71 234 567 for questions",
             "The third line has to remain readable here", "and so does this last one about the budget"]

    def draw(d, p):
        src = pymupdf.open().new_page()
        for i, ln in enumerate(lines):
            src.insert_text((60, 100 + i * 40), ln, fontsize=15)
            if hidden_layer:
                p.insert_text((60, 100 + i * 40), ln, fontsize=15, render_mode=3)
        p.insert_image(p.rect, stream=src.get_pixmap(dpi=150).tobytes("png"), overlay=False)
        if not hidden_layer:
            p.insert_text((400, 800), "Page 1 of 3, scanned", fontsize=9)
    return draw


if ocr_available():
    for hidden, label in [(True, "searchable scan"), (False, "scan with a typed page number")]:
        r, doc, out = pdf(scan(hidden))
        seen = " ".join(t for t, _ in _ocr_page(out[0]))
        img = out.extract_image(out[0].get_images()[0][0])
        under = pymupdf.open(); under.new_page(width=595, height=842).insert_image(pymupdf.Rect(0, 0, 595, 842), stream=img["image"])
        raw = " ".join(t for t, _ in _ocr_page(under[0]))
        check(f"pdf: {label}: gone from the page and from the picture itself",
              r["pdf"]["verified"] and not re.search(r"Nadine|Saab|234", seen + raw) and "third" in seen, (r["pdf"], seen, raw))
else:
    check("ocr: add-on installed for tests", False, "pip install -r requirements-ocr.txt")

# ---- cached copies expire even when the server never restarts ----
r, doc, _ = pdf(lambda d, p: p.insert_text((72, 72), BODY))
old = os.path.getmtime(wk.DOCS.dir) - wk.DOC_TTL_SECONDS - 60
for n in os.listdir(wk.DOCS.dir):
    os.utime(os.path.join(wk.DOCS.dir, n), (old, old))
check("cache: a copy older than 24 hours is gone", wk.DOCS.get(r["pdf"]["doc_id"]) is None and not os.listdir(wk.DOCS.dir))

# ---- GLiNER is only asked for the types it is meant for ----
env = dict(os.environ, REDACTOR_NER="gliner", PYTHONPATH=os.path.join(ROOT, "tests", "stubs"))
fresh()
probe = subprocess.run([sys.executable, "-c", (
    "import sys, io, contextlib; sys.path.insert(0, 'worker')\n"
    "with contextlib.redirect_stdout(io.StringIO()):\n    import worker\n"
    "sys.__stdout__.write(worker.op_redact({'text': 'Meet Xavier Qubain\\nWire\\n70 123 456\\n81 126 541\\nbalance 151 249 997.'})['masked'])")],
    cwd=ROOT, env=env, capture_output=True, text=True)
check("gliner: no unchecked card guesses on neighbouring amounts",
      probe.stdout == "Meet <PERSON_1>\nWire\n70 123 456\n81 126 541\nbalance 151 249 997.", probe.stdout or probe.stderr[-400:])
fresh()
probe = subprocess.run([sys.executable, "-c", (
    "import sys, io, contextlib; sys.path.insert(0, 'worker')\n"
    "with contextlib.redirect_stdout(io.StringIO()):\n    import worker\n"
    "t = 'Ask Sara Khoury about it. Khoury called.'\n"
    "worker.op_redact({'text': t})\n"
    "sys.__stdout__.write(worker.op_redact({'text': t, 'keep': ['Sara Khoury']})['masked'] + '|')\n"
    "sys.__stdout__.write(worker.op_redact({'text': t, 'custom_terms': ['Khoury'], 'keep': ['Sara Khoury']})['masked'])")],
    cwd=ROOT, env=env, capture_output=True, text=True)
got = probe.stdout.split("|")
fresh()
head = subprocess.run([sys.executable, "-c", (
    "import sys, io, contextlib; sys.path.insert(0, 'worker')\n"
    "with contextlib.redirect_stdout(io.StringIO()):\n    import worker\n"
    "sys.__stdout__.write(worker.op_redact({'text': 'name,iban\\nXavier Qubain,LB62 0999 0000 0001 0019 0122 9114'})['masked'])")],
    cwd=ROOT, env=env, capture_output=True, text=True)
check("gliner: the heading 'iban' stays, the IBAN itself is hidden", head.stdout == "name,iban\n<PERSON_1>,<IBAN_CODE_1>", head.stdout or head.stderr[-400:])
check("review: unticking a full name shows it, halves included", got[0].startswith("Ask Sara Khoury about it."), probe.stdout or probe.stderr[-400:])
check("review: a word you asked to hide still wins", got[-1].count("<CUSTOM_") == 2, probe.stdout)
with open(os.path.join(ROOT, "requirements-arabic.txt")) as f:
    check("setup: PyTorch stays below 2.16", re.search(r"^torch>=[\d.]+,<2\.16$", f.read(), re.M))

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
