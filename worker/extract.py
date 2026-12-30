"""Plain text out of the files people drop in the panel (everything but PDF).

What matters here is that detection sees the text the way a person reads it.
Codes such as "&nbsp;", "\\u062c" or RTF formatting hide a name from every
rule while Claude can still read it, so they are decoded first. Text that a
reader would see (headers, text boxes, nested tables, grouped shapes) must
come out too: a silently missing clause is a wrong document.
"""

import codecs
import io
import json
import re
from html.parser import HTMLParser

_ARABIC_WORD = re.compile(r"[\u0621-\u064a]{2,}")


def decode_text(data):
    """Bytes to text: UTF-8, UTF-16 (Excel "Unicode text"), or a Windows code page."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", errors="replace")
    sample = data[:4000]
    if sample.count(0) > len(sample) // 5:  # UTF-16 without its marker
        even, odd = sample[0::2].count(0), sample[1::2].count(0)
        return data.decode("utf-16-le" if odd >= even else "utf-16-be", errors="replace")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        arabic = data.decode("cp1256", errors="replace")
        text = arabic if _ARABIC_WORD.search(arabic) else data.decode("cp1252", errors="replace")
    return text.replace("\x00", "")


class _HtmlText(HTMLParser):
    BLOCKS = {"p", "div", "br", "li", "ul", "ol", "table", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
              "section", "article", "header", "footer", "blockquote", "pre", "title", "hr", "dt", "dd"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag in self.BLOCKS:
            self.out.append("\n")
        elif tag in ("td", "th"):
            self.out.append(" | ")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCKS:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(re.sub(r"\s+", " ", data))


def html_text(source):
    p = _HtmlText()
    p.feed(source)
    p.close()
    lines = [re.sub(r"^ *\| ", "", ln).strip() for ln in "".join(p.out).split("\n")]
    return "\n".join(ln for ln in lines if ln)


def json_text(source):
    """Turn \\u escapes into real letters. Invalid JSON is left as it is."""
    if "\\u" not in source:
        return source
    try:
        return json.dumps(json.loads(source), ensure_ascii=False, indent=2)
    except ValueError:
        def swap(m):
            try:
                return json.loads(f'"{m.group(0)}"')
            except ValueError:
                return m.group(0)
        return re.sub(r"(?:\\u[0-9a-fA-F]{4})+", swap, source)


def rtf_text(data):
    from striprtf.striprtf import rtf_to_text

    return rtf_to_text(data.decode("latin-1"), errors="replace")


# ---------- Word ----------

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


# Fields that print the file's own name, path, author or properties.
FILE_FIELDS = {"FILENAME", "AUTHOR", "LASTSAVEDBY", "USERNAME", "USERADDRESS", "USERINITIALS", "TEMPLATE", "TITLE",
               "SUBJECT", "KEYWORDS", "COMMENTS", "DOCPROPERTY", "INFO"}
FILE_DETAILS = "[file details removed]"


def _docx_paragraph(p):
    """(text of the paragraph, [text box contents anchored in it])"""
    out, boxes = [], []
    fields = []  # open fields: [instruction so far, where its result starts in out]

    def walk(node):
        for el in node:
            tag = el.tag
            if tag == _W + "fldChar":
                step = el.get(_W + "fldCharType")
                if step == "begin":
                    fields.append(["", None])
                elif fields and step == "separate":
                    fields[-1][1] = len(out)
                elif fields and step == "end":
                    instr, at = fields.pop()
                    if at is not None and (instr.split() or [""])[0].upper() in FILE_FIELDS:
                        out[at:] = [FILE_DETAILS]
                continue
            if tag == _W + "instrText":
                if fields:
                    fields[-1][0] += el.text or ""
                continue
            if tag == _W + "fldSimple" and ((el.get(_W + "instr") or "").split() or [""])[0].upper() in FILE_FIELDS:
                out.append(FILE_DETAILS)
                continue
            if tag == _FALLBACK or tag in (_W + "del", _W + "moveFrom"):
                continue  # second copy of a text box, or text deleted in tracked changes
            if tag == _W + "txbxContent":
                boxes.extend(_docx_blocks(el))
            elif tag == _W + "t":
                out.append(el.text or "")
            elif tag == _W + "tab":
                if el.getparent().tag == _W + "r":  # not a tab-stop setting
                    out.append("\t")
            elif tag in (_W + "br", _W + "cr"):
                out.append("\n")
            elif tag == _W + "noBreakHyphen":
                out.append("-")
            else:
                walk(el)

    walk(p)
    return "".join(out), boxes


def _docx_blocks(parent):
    """Lines of text for the paragraphs and tables in parent, in reading order."""
    lines = []
    for el in parent:
        if el.tag == _W + "p":
            text, boxes = _docx_paragraph(el)
            lines.append(text)
            lines.extend(boxes)
        elif el.tag == _W + "tbl":
            for row in el.iter(_W + "tr"):
                if next(row.iterancestors(_W + "tbl")) is not el:
                    continue  # a nested table's row: its cell prints it
                cells = []
                for tc in row.iter(_W + "tc"):
                    if next(tc.iterancestors(_W + "tr")) is row:
                        cells.append(" ".join(t.strip() for t in _docx_blocks(tc) if t.strip()))
                lines.append(" | ".join(cells))
        elif el.tag in (_W + "del", _W + "moveFrom", _W + "sectPr", _W + "tcPr"):
            continue
        else:  # content controls, tracked insertions, custom XML
            lines.extend(_docx_blocks(el))
    return lines


def docx_text(data):
    import docx

    d = docx.Document(io.BytesIO(data))
    lines = _docx_blocks(d.element.body)
    seen = set()
    for kind in ("header", "footer", "first_page_header", "first_page_footer", "even_page_header", "even_page_footer"):
        for section in d.sections:
            part = getattr(section, kind)
            if part.is_linked_to_previous:
                continue
            text = " ".join(t.strip() for t in _docx_blocks(part._element) if t.strip())
            if text and text not in seen:
                seen.add(text)
                lines.append(f"[{'Header' if 'header' in kind else 'Footer'}] {text}")
    for rel in d.part.rels.values():
        kind = rel.reltype.rsplit("/", 1)[-1]
        if kind not in ("footnotes", "endnotes") or rel.is_external:
            continue
        from docx.oxml import parse_xml
        for note in parse_xml(rel.target_part.blob):
            text = " ".join(t.strip() for t in _docx_blocks(note) if t.strip())
            if text:
                lines.append(f"[{'Footnote' if kind == 'footnotes' else 'Endnote'}] {text}")
    return "\n".join(lines)


# ---------- PowerPoint and Excel ----------

def _pptx_shapes(shapes, out):
    for shape in shapes:
        if hasattr(shape, "shapes"):  # a group
            _pptx_shapes(shape.shapes, out)
            continue
        if shape.has_text_frame:
            out.append(shape.text_frame.text)
        if getattr(shape, "has_table", False) and shape.has_table:
            for row in shape.table.rows:
                out.append(" | ".join(c.text for c in row.cells))


def pptx_text(data):
    from pptx import Presentation

    out = []
    for i, slide in enumerate(Presentation(io.BytesIO(data)).slides, 1):
        out.append(f"--- Slide {i} ---")
        _pptx_shapes(slide.shapes, out)
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                out.append(f"[Notes] {notes}")
    return "\n".join(out)


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e21:
        return str(int(v))  # 96171234567.0 and 1.2e+17 are phone and card numbers
    return str(v)


def xlsx_text(data):
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = []
    for ws in wb.worksheets:
        out.append(f"--- Sheet: {ws.title} ---")
        for row in ws.iter_rows(values_only=True):
            cells = [_cell(v) for v in row]
            if any(cells):
                out.append(" | ".join(cells))
    return "\n".join(out)


def file_text(ext, data):
    """Text of a non-PDF file, or None when the type isn't supported."""
    if ext in (".txt", ".md", ".csv", ".tsv", ".log"):
        return decode_text(data)
    if ext == ".json":
        return json_text(decode_text(data))
    if ext in (".html", ".htm"):
        return html_text(decode_text(data))
    if ext == ".rtf":
        return rtf_text(data)
    if ext == ".docx":
        return docx_text(data)
    if ext == ".pptx":
        return pptx_text(data)
    if ext == ".xlsx":
        return xlsx_text(data)
    return None
