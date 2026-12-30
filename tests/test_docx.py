"""Word files redacted in place. All values are made up."""

import base64
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ["REDACTOR_STORE"] = tempfile.mkdtemp(prefix="redactor-store-")
os.environ["REDACTOR_STATE"] = tempfile.mkdtemp(prefix="redactor-state-")
os.environ["REDACTOR_SAVE_DIR"] = os.path.join(tempfile.mkdtemp(prefix="redactor-save-"), "LLM-Redact")
sys.path[:0] = [os.path.join(ROOT, "worker"), os.path.join(ROOT, "tests")]
with contextlib.redirect_stdout(io.StringIO()):
    import worker as wk
sys.stdout = sys.__stdout__
import docx  # noqa: E402
import docx_redact as dx  # noqa: E402
import make_test_docx as mk  # noqa: E402
from errors import SafeError  # noqa: E402
from lxml import etree  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {str(detail)[:900]}"))


def plain_leaks(text):
    text = text.lower().replace("ceramic", "")
    return [s for s in mk.SECRETS if s.lower() in text]


def redact(data, name="a.docx", fresh=True, **kw):
    if fresh:
        wk.op_reset({})
    return wk.op_redact({"file_name": name, "file_b64": base64.b64encode(data).decode(), **kw})


def stored(r):
    return wk.DOCS.get(r["docx"]["doc_id"])


def raw_leaks(data, secrets):
    """Dumb search, independent of the tool's own check: every part, raw and with the markup taken out."""
    z = zipfile.ZipFile(io.BytesIO(data))
    hits = []
    for n in z.namelist():
        b = z.read(n)
        views = [b.lower()]
        if n.endswith((".xml", ".rels")):
            flat = re.sub(rb"<[^>]+>", b"", b).lower()
            views += [flat, re.sub(rb"\s", b"", flat)]
        # "Rami" sits inside "ceramic", and "may agree" without its space holds "Maya".
        views = [v.replace(b"ceramic", b"").replace(b"mayagree", b"") for v in views]
        for s in secrets:
            for enc in ("utf-8", "utf-16-le"):
                for form in {s, s.replace(" ", "")}:
                    if any(form.lower().encode(enc) in v for v in views):
                        hits.append((n, s))
    return sorted(set(hits)) + [(n, "name") for n in z.namelist() for s in secrets if s.lower() in n.lower()]


def tags(data, part, name):
    root = etree.fromstring(zipfile.ZipFile(io.BytesIO(data)).read(part))
    return list(root.iter(dx.W + name))


def simple(*paragraphs, **extra):
    """A small .docx whose body is the given XML."""
    d = docx.Document()
    buf = io.BytesIO(); d.save(buf)
    z = zipfile.ZipFile(buf)
    parts = {n: z.read(n) for n in z.namelist()}
    doc = parts["word/document.xml"].decode()
    head, tail = doc.split("<w:body>")
    parts["word/document.xml"] = (head + "<w:body>" + "".join(paragraphs) + tail[tail.index("<w:sectPr"):]).encode()
    for n, v in extra.get("parts", {}).items():
        parts[n] = v(parts.get(n)) if callable(v) else v
    return mk.pack(parts)


SRC = mk.contract()
r = redact(SRC, name="Rami Haddad - Project Cedar.docx")
info = r["docx"]
check("contract: redacted in place and verified", info["verified"] and info["leak_count"] == 0, {k: v for k, v in info.items() if k != "preview"})
doc = stored(r)
out = doc["docx"]
check("contract: no made-up value left in any part of the file (independent raw search)", not raw_leaks(out, mk.SECRETS), raw_leaks(out, mk.SECRETS))
check("...and the same search does find them in the original", len(raw_leaks(SRC, mk.SECRETS)) > 40)
seen = info["preview"]
check("contract: nothing in the text for Claude", not plain_leaks(seen), plain_leaks(seen))
check("contract: amounts and ordinary words kept", all(k in seen for k in mk.KEPT), seen)
check("contract: the everyday word 'may' is not touched", "may start in May, if the client may agree" in seen, seen)
check("contract: text-only version passes its own check", r["text_ok"] and not plain_leaks(r["masked"]), plain_leaks(r["masked"]))
check("contract: stored copy holds nothing else", not plain_leaks(json.dumps({k: v for k, v in doc.items() if k != "docx"}, ensure_ascii=False)))

# Formatting
word = docx.Document(io.BytesIO(out))
check("format: python-docx opens it, tables and rows kept", len(word.tables) == 1 and len(word.tables[0].rows) == 3 and word.tables[0].style.name == "Table Grid")
check("format: heading, numbering and Arabic direction kept",
      word.paragraphs[0].style.name == "Heading 1" and any(p.style.name == "List Number" for p in word.paragraphs) and len(tags(out, "word/document.xml", "bidi")) == 1)
split = next(p for p in word.paragraphs if p.text.startswith("This agreement"))
bold = [x.text for x in split.runs if x.bold]
check("format: a name split over three runs becomes one placeholder, in its own style", bold[0] == "<PERSON_1>" and split.text.count("<PERSON_1>") == 1, [x.text for x in split.runs])
check("format: header and footer kept, redacted", word.sections[0].header.paragraphs[0].text.startswith("Confidential: <PERSON_") and word.sections[0].footer.paragraphs[0].text.startswith("Prepared by <PERSON_"))
check("format: custom style survives under a neutral name", word.paragraphs[-1].style.name.startswith("Custom Style") and word.paragraphs[-1].style.font.color.rgb is not None)
dels, ins = tags(out, "word/document.xml", "del"), tags(out, "word/document.xml", "ins")
check("tracked changes: still real tracked changes", len(dels) == 3 and len(ins) == 2, (len(dels), len(ins)))
check("tracked changes: authors are neutral", {e.get(dx.W + "author") for e in dels + ins} == {"Author 1", "Author 2"})
check("tracked changes: deleted name hidden, spelled out for Claude", re.search(r"\[deleted by Author 1: <PERSON_\d+>\]\[inserted by Author 1: <PERSON_\d+>\]", seen), seen)
com = tags(out, "word/comments.xml", "comment")[0]
check("comments: kept, author and initials neutral", com.get(dx.W + "author") == "Author 3" and com.get(dx.W + "initials") == "A3" and "comment by Author 3 on paragraph" in seen, dict(com.attrib))
names = zipfile.ZipFile(io.BytesIO(out)).namelist()
check("parts: properties, people, form data, embedded files and thumbnail are gone",
      not [n for n in names if re.search(r"docProps|people|customXml|embed|thumb", n)], names)
check("embedded file: the user is told which", any(x["name"] == "Payroll_Rami.xlsx" for x in info["removed"]), info["removed"])
check("links: address replaced, words kept", "link.invalid" in zipfile.ZipFile(io.BytesIO(out)).read("word/_rels/document.xml.rels").decode() and "write to us or by email" in seen, seen)
check("fields: the file's own path isn't kept, page references are", "[file details removed]" in seen and any("REF bookmark1" in (t.text or "") for t in tags(out, "word/document.xml", "instrText")))
check("hidden text: marked for the reader", "[hidden text: Hidden note about <PERSON_" in seen and info["hidden_text"] == 1)
img = next(n for n in names if "media" in n)
check("picture: kept, camera data stripped", zipfile.ZipFile(io.BytesIO(out)).read(img)[:2] == b"\xff\xd8" and info["images"] == 1)
from PIL import Image  # noqa: E402
Image.open(io.BytesIO(zipfile.ZipFile(io.BytesIO(out)).read(img))).load()
check("chart: two people on neighbouring lines keep separate placeholders", len(set(re.findall(r"<PERSON_\d+>", seen[seen.index("Chart:"):]))) == 2, seen[-200:])
check("place: table cells and notes are labelled", "(table 1, row 2, column 1) <PERSON_" in seen and "(footnote 1) " in seen and "(endnote 1) " in seen and "(text box) " in seen, seen)

g = redact(SRC, remove_images=True)
z = zipfile.ZipFile(io.BytesIO(stored(g)["docx"]))
check("pictures: 'remove' turns them into grey boxes", all(z.read(n) == dx.GREY_PNG for n in z.namelist() if "media" in n) and g["docx"]["images_removed"])

# Claude's side
wk.op_reset({})
r = redact(SRC, name="Rami Haddad - Project Cedar.docx")
did = r["docx"]["doc_id"]


def refused(op, **kw):
    try:
        op({"doc_id": did, "require_verified": True, **kw})
        return ""
    except SafeError as e:
        return str(e)


check("rule 2: Claude can't read it before Send", "not sent" in refused(wk.op_doc_text) and "not sent" in refused(wk.op_doc_info))
wk.op_doc_sent({"doc_id": did})
t = wk.op_doc_text({"doc_id": did, "require_verified": True})
check("rule 2: readable after Send, neutral name", t["text"].startswith("[1] (heading 1) Services Agreement") and re.fullmatch(r"Document \d+ \(redacted\)\.docx", t["name"]), t["name"])
check("reading matches the preview exactly", t["text"] == r["docx"]["preview"])
wk.op_doc_sent({"doc_id": did, "sent": False})
check("rule 2: a failed send closes it again", "not sent" in refused(wk.op_doc_text))
again = redact(SRC, fresh=False)
check("same file, same document number", again["docx"]["name"] == r["docx"]["name"])

long = redact(simple(*[mk.p(mk.r(f"Clause {i}. " + "The supplier shall deliver the goods on time. " * 20)) for i in range(1, 121)]))
wk.op_doc_sent({"doc_id": long["docx"]["doc_id"]})
got, nxt, calls = "", 1, 0
while nxt and calls < 20:
    part = wk.op_doc_text({"doc_id": long["docx"]["doc_id"], "start": nxt, "require_verified": True})
    got += part["text"] + "\n"; nxt = part["next"]; calls += 1
check("long file: read in several calls, nothing skipped or repeated", calls > 1 and [int(x) for x in re.findall(r"^\[(\d+)\]", got, re.M)] == list(range(1, 121)), calls)

# Saving
did = redact(SRC)["docx"]["doc_id"]
s1, s2 = wk.op_doc_save({"doc_id": did})["path"], wk.op_doc_save({"doc_id": did})["path"]
check("save: redacted copy written, never overwritten", s1 != s2 and not raw_leaks(open(s1, "rb").read(), mk.SECRETS) and "Rami" not in s1 and docx.Document(s1).tables)

# A failed check blocks the file
real = dx.verify
dx.verify = lambda data, values: ["Rami Haddad"]
bad = redact(SRC)
dx.verify = real
check("rule 5: a failed check blocks the file and offers checked text", not bad["docx"]["verified"] and "doc_id" not in bad["docx"] and bad["text_ok"] and "<PERSON_" in bad["masked"], bad["docx"])


def planted(change):
    """Put a real value back into a clean result and see if verify() notices."""
    z = zipfile.ZipFile(io.BytesIO(out))
    parts = {n: z.read(n) for n in z.namelist()}
    change(parts)
    return dx.verify(mk.pack(parts), dx.Values([("Rami Haddad", "<PERSON_1>"), ("0012345678901", "<BANK_ACCOUNT_1>"), ("كريم", "<PERSON_2>")]))


def edit(part, a, b):
    def go(parts):
        assert a in parts[part], a
        parts[part] = parts[part].replace(a, b, 1)
    return go


check("check: clean file passes", planted(lambda p: None) == [])
for label, change in [
    ("text split over runs", edit("word/document.xml", b"<w:sectPr", b"<w:p><w:r><w:t>Ra</w:t></w:r><w:r><w:t>mi Had</w:t></w:r><w:r><w:t>dad</w:t></w:r></w:p><w:sectPr")),
    ("deleted text", edit("word/document.xml", b"<w:sectPr", b'<w:p><w:del w:id="1" w:author="Author 1"><w:r><w:delText>Rami Haddad</w:delText></w:r></w:del></w:p><w:sectPr')),
    ("an attribute", edit("word/document.xml", b"<w:sectPr", b'<w:p><w:hyperlink w:tooltip="Rami Haddad"/></w:p><w:sectPr')),
    ("a comment author", edit("word/comments.xml", b'w:author="Author 3"', b'w:author="Rami Haddad"')),
    ("a link address", edit("word/_rels/document.xml.rels", b"https://link.invalid/1", b"mailto:rami%20haddad@x.com?x=Rami Haddad")),
    ("an XML comment", edit("word/styles.xml", b"</w:styles>", b"<!-- Rami Haddad --></w:styles>")),
    ("a field instruction", edit("word/document.xml", b"<w:sectPr", b"<w:p><w:r><w:instrText>INCLUDETEXT Rami</w:instrText></w:r><w:r><w:instrText> Haddad</w:instrText></w:r></w:p><w:sectPr")),
    ("picture data", lambda p: p.update({img: p[img] + b"Rami Haddad"})),
    ("picture data in UTF-16", lambda p: p.update({img: p[img] + "0012345678901".encode("utf-16-le")})),
    ("a part's name", lambda p: p.update({"word/Rami Haddad.xml": b"<a/>"})),
    ("Arabic text", edit("word/header1.xml", b"Confidential", "كريم".encode())),
    ("Arabic digits", edit("word/header1.xml", b"Confidential", "٠٠١٢٣٤٥٦٧٨٩٠١".encode())),
    ("a chart label", edit("word/chart1.xml", b"Studio", b"Rami Haddad")),
]:
    check(f"check: notices a value in {label}", planted(change) != [])

# Special cases
f = redact(simple(mk.p(mk.r("Georgia Haddad signed for the client."), ), mk.p(mk.r("Set in a font", '<w:rFonts w:ascii="Georgia" w:hAnsi="Georgia"/>'))), custom_terms=["Georgia"])
check("a surname or first name that is also a font doesn't block the file", f["docx"]["verified"] and "Georgia" not in f["docx"]["preview"], f["docx"])
f = redact(simple(mk.p(mk.r("Office of Project Falcon"))), custom_terms=["Project Falcon"])
check("your own words are hidden", f["docx"]["preview"] == "[1] Office of <CUSTOM_1>" or re.fullmatch(r"\[1\] Office of <CUSTOM_\d+>", f["docx"]["preview"]), f["docx"])
f = redact(simple(mk.p(mk.r("Ask Sara Khoury about it"))), keep=["Sara Khoury"])
check("unticked values stay visible and don't fail the check", f["docx"]["verified"] and "Sara Khoury" in f["docx"]["preview"], f["docx"])
f = redact(simple(mk.p("<w:r><w:t>IBAN AE07 0331 2345</w:t><w:br/><w:t>6789 0123 456 for Fahd Al Qahtani</w:t></w:r>"), mk.p(mk.r("هاتف ٠٥٠١٢٣٤٥٦٧ باسم خالد"))))
check("Gulf IBAN over a line break, Arabic name and digits", f["docx"]["verified"] and "<IBAN_CODE_" in f["docx"]["preview"] and not re.search(r"0331|6789|خالد|[٠-٩]", f["docx"]["preview"]), f["docx"])
f = redact(simple(mk.p(mk.r("See "), '<w:fldSimple w:instr=" AUTHOR ">' + mk.r("J Haddad") + "</w:fldSimple>", mk.r(" and page "), mk.field([" PAGE "], "3"))))
check("author field removed, page field kept", "Haddad" not in f["docx"]["preview"] and "page 3" in f["docx"]["preview"], f["docx"])
f = redact(simple(mk.p(mk.r("Hello Rami")), parts={"word/vbaProject.bin": b"Rami Haddad", "word/_rels/document.xml.rels": lambda b: b.replace(
    b"</Relationships>", b'<Relationship Id="rIdV" Type="http://schemas.microsoft.com/office/2006/relationships/vbaProject" Target="vbaProject.bin"/></Relationships>')}))
check("macros removed and reported", f["docx"]["verified"] and any(x["what"] == "Macro" for x in f["docx"]["removed"]), f["docx"])
f = redact(simple(mk.p(mk.r("Hello Rami")), parts={"word/Extra Rami.xml": b"<x>Rami</x>"}))
check("a stray part nobody links to is dropped", f["docx"]["verified"] and not raw_leaks(stored(f)["docx"], ["Rami"]))
f = redact(simple(mk.p(mk.r("Rami Haddad")), '<w:tbl><w:tr><w:tc>' + mk.p(mk.r("Rami Haddad")) + mk.p(mk.r("Karim Aoun")) + "</w:tc></w:tr></w:tbl>"))
check("table cell with two people", f["docx"]["verified"] and len(set(re.findall(r"<PERSON_\d+>", f["docx"]["preview"]))) == 2, f["docx"])

for label, data, words in [
    ("not a Word file", b"Rami Haddad notzip", "can't be opened"),
    ("password or old .doc", b"\xd0\xcf\x11\xe0" + b"Rami" * 50, "password"),
]:
    try:
        redact(data, name="Rami Haddad.docx")
        msg = "accepted"
    except SafeError as e:
        msg = str(e)
    check(f"error for {label}: clear, without the file name", words in msg and "Rami" not in msg, msg)
f = redact(simple(mk.p(mk.r("Hello Rami")), parts={"word/document.xml": lambda b: b.replace(b"?>", b'?><!DOCTYPE x [<!ENTITY a "Rami">]>', 1)}))
check("a file with a DOCTYPE is blocked, text offered", not f["docx"]["verified"] and "Rami" not in f["masked"] and f["text_ok"], f)

# Numbers never start again
wk.op_reset({})
first = wk.op_redact({"text": "Ask Sara Khoury"})["masked"]
wk.op_reset({})
second = wk.op_redact({"text": "Ask Karim Aoun"})["masked"]
old = wk.op_restore({"text": first})
check("numbers: after Forget all an old placeholder stays unknown", first != second and old["unresolved"] and "Karim" not in old["restored"], (first, second, old))
from state import next_number  # noqa: E402
import subprocess  # noqa: E402
code = "import sys; sys.path.insert(0, 'worker')\nfrom state import next_number\nprint([next_number('RACE') for _ in range(50)])"
procs = [subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, stdout=subprocess.PIPE, text=True) for _ in range(4)]
nums = [n for q in procs for n in json.loads(q.communicate()[0])]
check("numbers: several copies of the server never share one", len(set(nums)) == 200 and next_number("RACE") == 201, len(set(nums)))
blob = open(os.path.join(os.environ["REDACTOR_STATE"], "counters.json"), encoding="utf-8").read()
check("numbers: the saved file holds only counts", all(isinstance(v, int) for v in json.loads(blob).values()) and not [s for s in mk.SECRETS if s in blob], blob)

print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
sys.exit(1 if FAIL else 0)
