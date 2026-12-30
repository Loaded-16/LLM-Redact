"""Redact a Word file in place, keeping its formatting.

A .docx is a zip of XML parts. The steps:

  1. Open it and keep only the kinds of parts we understand. Embedded files,
     macros, form data and anything unknown are removed and reported.
  2. Clear the hiding places that need no detection: author names, document
     properties, link addresses, file paths, editing fingerprints.
  3. Collect all remaining text (body, tables, headers, notes, text boxes,
     comments, tracked changes, charts, image descriptions) for detection.
  4. Replace each value where it stands, even when Word split it into pieces.
  5. verify(): open the result again and search every part for every value.

Phase 1 of the Word support: nothing here ever puts a real value back.
"""

import io
import posixpath
import re
import struct
import zipfile
import zlib
from urllib.parse import unquote

from lxml import etree

from errors import SafeError
from finance import ascii_digits, normalize_text
from extract import FILE_DETAILS, FILE_FIELDS
from pdf_redact import value_pattern

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
V = "{urn:schemas-microsoft-com:vml}"
O = "{urn:schemas-microsoft-com:office:office}"
W = "{%s}" % W_NS
R = "{%s}" % R_NS
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

MAX_UNPACKED = 300 * 1024 * 1024
MAX_XML_PART = 60 * 1024 * 1024
MAX_PARTS = 5000

# Kinds of parts that are kept. Everything else is removed and reported.
KEEP_KINDS = {
    "officeDocument", "styles", "stylesWithEffects", "settings", "webSettings", "fontTable", "numbering", "theme",
    "header", "footer", "footnotes", "endnotes", "comments", "commentsExtended", "commentsIds", "commentsExtensible",
    "chart", "chartEx", "chartStyle", "chartColorStyle", "chartUserShapes", "themeOverride",
    "diagramData", "diagramLayout", "diagramQuickStyle", "diagramColors", "diagramDrawing", "image",
}
STORY_KINDS = ("officeDocument", "header", "footer", "footnotes", "endnotes", "comments")
# Removed quietly: always there, never a file the user put in.
ROUTINE_KINDS = {"core-properties", "extended-properties", "custom-properties", "thumbnail", "people", "customXmlProps"}
REMOVED_LABELS = {
    "package": "Embedded file", "oleObject": "Embedded file", "aFChunk": "Inserted document", "subDocument": "Linked document",
    "vbaProject": "Macro", "wordVbaData": "Macro", "control": "ActiveX control", "activeXControlBinary": "ActiveX control",
    "customXml": "Hidden form data", "glossaryDocument": "Building blocks", "font": "Embedded font",
    "attachedTemplate": "Template path", "video": "Video", "audio": "Audio", "media": "Media file",
    "origin": "Digital signature", "signature": "Digital signature", "printerSettings": "Printer settings",
    "image": "Linked picture", "keyMapCustomizations": "Keyboard settings", "attachedToolbars": "Toolbar settings", "mailMergeSource": "Mail merge source",
}
TEXT_ONLY_HINT = "Send it as text instead."

# Attributes a person typed (or that repeat typed text). Read for detection.
HUMAN_ATTRS = {"descr", "title", "alt", "string", "tooltip", "displayText"}
HUMAN_VAL_ELEMENTS = {W + n for n in ("alias", "tag", "tblCaption", "tblDescription", "listEntry", "helpText", "statusText")}

FONT_ELEMENTS = {W + "rFonts", W + "font", W + "altName", A + "latin", A + "ea", A + "cs", A + "sym", A + "font", A + "buFont"}
# Fonts that share a name with people or places.
KNOWN_FONTS = {f.lower() for f in (
    "Aharoni", "Aldhabi", "Andalus", "Angsana New", "Aparajita", "Aptos", "Aptos Display", "Arial", "Arial Black", "Arial Narrow",
    "Bahnschrift", "Baskerville", "Baskerville Old Face", "Bell MT", "Bernard MT Condensed", "Bodoni MT", "Calibri", "Calibri Light", "Cambria",
    "Cambria Math", "Candara", "Century", "Century Gothic", "Charlie", "Cochin", "Consolas", "Constantia", "Corbel", "Cordia New",
    "Courier", "Courier New", "David", "Didot", "Ebrima", "Franklin Gothic Book", "Franklin Gothic Medium", "Futura", "Gabriola",
    "Garamond", "Geneva", "Georgia", "Gill Sans", "Gill Sans MT", "Goudy Old Style", "Helvetica", "Helvetica Neue", "Impact",
    "Lato", "Leelawadee", "Lucida Grande", "Lucida Sans", "Mangal", "Miriam", "Monaco", "Montserrat", "Myriad Pro", "Optima", "Open Sans",
    "Palatino", "Palatino Linotype", "Perpetua", "Raavi", "Roboto", "Rockwell", "Sakkal Majalla", "Segoe UI", "Simplified Arabic",
    "Sylfaen", "Symbol", "Tahoma", "Times", "Times New Roman", "Traditional Arabic", "Trebuchet MS", "Verdana", "Vrinda", "Wingdings",
)}
SAFE_URI = re.compile(r"(?:https?://(?:schemas\.(?:openxmlformats|microsoft)\.(?:org|com)|purl\.(?:org|oclc\.org)|www\.w3\.org)/|urn:schemas-microsoft-com:)[\w./:#-]*")

FIELD_KEEP = {
    "PAGE", "NUMPAGES", "SECTIONPAGES", "SECTION", "TOC", "REF", "PAGEREF", "NOTEREF", "SEQ", "DATE", "TIME", "STYLEREF",
    "MERGEFIELD", "FORMTEXT", "FORMCHECKBOX", "FORMDROPDOWN", "=", "LISTNUM", "NEXT", "HYPERLINK", "CREATEDATE", "SAVEDATE", "PRINTDATE",
}


def _parser():
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, remove_comments=True, remove_pis=True)


def parse_xml(data):
    root = etree.fromstring(data, _parser())
    if root.getroottree().docinfo.doctype:
        raise SafeError("This Word file has an unusual structure that can't be checked. " + TEXT_ONLY_HINT)
    return root


def clean(text):
    return normalize_text(text)


# ---------- the package: parts and the links between them ----------

class Part:
    def __init__(self, name, data, ctype):
        self.name, self.data, self.ctype = name, data, ctype
        self.kind = None
        self.rels = {}  # id -> [kind, relationship type, target part or address, is external]
        self.root = None

    @property
    def is_xml(self):
        return self.ctype.endswith("xml")


def _rels_name(name):
    folder, base = posixpath.split(name)
    return posixpath.join(folder, "_rels", base + ".rels")


class Package:
    def __init__(self, data):
        if data[:4] == b"\xd0\xcf\x11\xe0":
            raise SafeError("This Word file is password protected or in the old .doc format. "
                            "Open it in Word, save it as a normal .docx without a password, and try again.")
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
            infos = [i for i in z.infolist() if not i.is_dir()]
        except zipfile.BadZipFile:
            raise SafeError("This file can't be opened as a Word document. It may be damaged.") from None
        if len(infos) > MAX_PARTS or sum(i.file_size for i in infos) > MAX_UNPACKED:
            raise SafeError("This Word file is too large once unpacked.")
        self.files = {unquote(i.filename.lstrip("/")): z.read(i) for i in infos}
        self._read_types()
        self.parts = {}
        self.root_rels = self._read_rels("")
        self.main = next((r[2] for r in self.root_rels.values() if r[0] == "officeDocument" and not r[3]), None)
        if not self.main or self.main not in self.files:
            raise SafeError("This file can't be opened as a Word document. It may be damaged.")

    def _read_types(self):
        if "[Content_Types].xml" not in self.files:
            raise SafeError("This file can't be opened as a Word document. It may be damaged.")
        self.defaults, self.overrides = {}, {}
        for el in parse_xml(self.files["[Content_Types].xml"]):
            if el.tag.endswith("}Default"):
                self.defaults[el.get("Extension", "").lower()] = el.get("ContentType", "")
            elif el.tag.endswith("}Override"):
                self.overrides[unquote(el.get("PartName", "")).lstrip("/").lower()] = el.get("ContentType", "")

    def ctype(self, name):
        return self.overrides.get(name.lower()) or self.defaults.get(name.rsplit(".", 1)[-1].lower(), "")

    def _read_rels(self, source):
        raw = self.files.get(_rels_name(source) if source else "_rels/.rels")
        out = {}
        if raw is None:
            return out
        lower = {n.lower(): n for n in self.files}
        for el in parse_xml(raw):
            rtype, target = el.get("Type", ""), el.get("Target", "")
            kind = rtype.rsplit("/", 1)[-1]
            external = el.get("TargetMode") == "External"
            if not external:
                target = unquote(target.split("#")[0])
                target = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(posixpath.dirname(source), target))
                target = lower.get(target.lower(), target)
            out[el.get("Id")] = [kind, rtype, target, external]
        return out


# ---------- pictures ----------

def _grey_png():
    def chunk(tag, body):
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))
    rows = b"".join(b"\x00" + b"\xd9" * 8 for _ in range(8))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


GREY_PNG = _grey_png()


def strip_image_metadata(data):
    """Drop camera data, captions, locations and comments from JPEG and PNG files."""
    if data[:2] == b"\xff\xd8":
        turn = 1
        try:
            from PIL import Image
            turn = Image.open(io.BytesIO(data)).getexif().get(0x0112, 1)
        except Exception:
            pass
        out, i = [b"\xff\xd8"], 2
        if turn in range(2, 9):  # keep photos the right way up
            tiff = b"MM\x00*\x00\x00\x00\x08\x00\x01" + struct.pack(">HHIHH", 0x0112, 3, 1, turn, 0) + b"\x00" * 4
            out.append(b"\xff\xe1" + struct.pack(">H", len(tiff) + 8) + b"Exif\x00\x00" + tiff)
        while i + 4 <= len(data) and data[i] == 0xFF:
            marker = data[i + 1]
            if marker == 0xFF:
                i += 1
                continue
            if marker == 0xDA:
                break
            size = struct.unpack(">H", data[i + 2:i + 4])[0]
            # Keep APP0 (JFIF), APP2 colour profiles and APP14 (Adobe colour); drop other app data and comments.
            keep = marker in (0xE0, 0xEE) or (marker == 0xE2 and data[i + 4:i + 15] == b"ICC_PROFILE")
            if keep or not (0xE0 <= marker <= 0xEF or marker == 0xFE):
                out.append(data[i:i + 2 + size])
            i += 2 + size
        end = data.rfind(b"\xff\xd9")
        return b"".join(out) + data[i:end + 2 if end > i else len(data)]
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        out, i = [data[:8]], 8
        while i + 12 <= len(data):
            size = struct.unpack(">I", data[i:i + 4])[0]
            tag = data[i + 4:i + 8]
            if tag not in (b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME"):
                out.append(data[i:i + 12 + size])
            i += 12 + size
            if tag == b"IEND":
                break
        return b"".join(out)
    return data


# ---------- small XML helpers ----------

def local(el):
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


def drop(el):
    parent = el.getparent()
    if parent is None:
        return
    if el.tail:
        prev = el.getprevious()
        if prev is not None:
            prev.tail = (prev.tail or "") + el.tail
        else:
            parent.text = (parent.text or "") + el.tail
    parent.remove(el)


def unwrap(el):
    parent = el.getparent()
    at = parent.index(el)
    for child in list(el):
        parent.insert(at, child)
        at += 1
    parent.remove(el)


def has_ancestor(el, tags):
    return any(a.tag in tags for a in el.iterancestors())


# ---------- text, with a way back to where each letter stands ----------

class Slot:
    """One piece of stored text: an element's text or an attribute."""

    __slots__ = ("el", "attr")

    def __init__(self, el, attr=None):
        self.el, self.attr = el, attr

    def get(self):
        return (self.el.text if self.attr is None else self.el.get(self.attr)) or ""

    def set(self, value):
        if self.attr is None:
            self.el.text = value
            if self.el.tag in (W + "t", W + "delText"):
                self.el.set(XML_SPACE, "preserve")
        else:
            self.el.set(self.attr, value)

    def key(self):
        return id(self.el), self.attr


class Stream:
    """A stretch of readable text and, per character, the slot it came from."""

    def __init__(self):
        self.chars, self.refs, self.group = [], [], []
        self.para = 0

    def add_slot(self, slot):
        for i, ch in enumerate(slot.get()):
            for piece in clean(ch):
                self.chars.append(piece)
                self.refs.append((slot, i))
                self.group.append(self.para)

    def add(self, text, el=None):
        for ch in text:
            self.chars.append(ch)
            self.refs.append((el, None) if el is not None else None)
            self.group.append(self.para)

    @property
    def text(self):
        return "".join(self.chars)


# Ways to read a paragraph with tracked changes: as if all were accepted, as if
# all were rejected, and (when someone deleted another person's insertion) the
# state in between.
FINAL, ORIGINAL, BETWEEN = "final", "original", "between"
_DEL, _INS = {W + "del", W + "moveFrom"}, {W + "ins", W + "moveTo"}


def _skip(el, view):
    if view == FINAL:
        return el.tag in _DEL
    if view == ORIGINAL:
        return el.tag in _INS
    return el.tag in _DEL and not has_ancestor(el, _INS)


def fill_paragraph(p, view, stream):
    """Add one paragraph's text. Returns the text boxes anchored in it."""
    boxes = []

    def walk(node):
        for el in node:
            tag = el.tag
            if tag == MC + "Fallback" or _skip(el, view):
                continue
            if tag == W + "txbxContent":
                boxes.append(el)
            elif tag in (W + "t", W + "delText") or tag.endswith("/math}t"):
                stream.add_slot(Slot(el))
            elif tag in (W + "tab", W + "ptab"):
                if el.getparent().tag == W + "r":
                    stream.add("\t")
            elif tag in (W + "br", W + "cr"):
                stream.add("\n")
            elif tag == W + "noBreakHyphen":
                stream.add("-", el)
            elif tag in (W + "instrText", W + "delInstrText", W + "pPr", W + "rPr"):
                continue
            else:
                walk(el)

    walk(p)
    return boxes


def fill_blocks(parent, view, stream, in_cell=False):
    """Paragraphs and tables in reading order; table cells are joined with ' | '."""
    first = True
    for el in parent:
        tag = el.tag
        if tag == W + "p":
            if not first:
                stream.add(" " if in_cell else "\n")
            stream.para += 1
            for box in fill_paragraph(el, view, stream):
                stream.add(" " if in_cell else "\n")
                fill_blocks(box, view, stream, in_cell)
            first = False
        elif tag == W + "tbl":
            for row in el.iter(W + "tr"):
                if next(row.iterancestors(W + "tbl")) is not el:
                    continue
                if not first:
                    stream.add(" " if in_cell else "\n")
                first = False
                for n, tc in enumerate(tc for tc in row.iter(W + "tc") if next(tc.iterancestors(W + "tr")) is row):
                    if n:
                        stream.add(" | ")
                    fill_blocks(tc, view, stream, True)
        elif tag in (W + "sectPr", W + "tcPr", W + "tblPr", MC + "Fallback") or _skip(el, view):
            continue
        elif len(el):
            if not first:
                stream.add(" " if in_cell else "\n")
            fill_blocks(el, view, stream, in_cell)
            first = False


def has_changes(p):
    return next(p.iter(W + "del", W + "ins", W + "moveFrom", W + "moveTo"), None) is not None


def fallback_boxes(root):
    """Text boxes stored a second time for old Word versions."""
    for fb in root.iter(MC + "Fallback"):
        yield from fb.iter(W + "txbxContent")


# ---------- finding values ----------

_SMALL_WORDS = None


def _everyday(word):
    global _SMALL_WORDS
    if _SMALL_WORDS is None:
        from spacy.lang.en.stop_words import STOP_WORDS
        _SMALL_WORDS = STOP_WORDS
    return word.lower() in _SMALL_WORDS


_TAG = re.compile(r"<[A-Z_]+_\d+>")


class Values:
    """The detected values, longest first, and how to find each one."""

    def __init__(self, values):
        pairs = {(re.sub(r"\s+", " ", clean(v)).strip(), tag) for v, tag in values}
        self.pairs = sorted((p for p in pairs if p[0]), key=lambda x: (-len(x[0]), x))
        self.patterns = []
        for value, tag in self.pairs:
            folded = ascii_digits(value)
            tight = value_pattern(folded)
            loose = value_pattern(folded, bounded=False)
            if value.isalpha() and _everyday(value) and not value.islower():
                # A person called "May" or "Will": leave the everyday word alone.
                forms = "|".join(re.escape(f) for f in {value, value.upper(), value.title()})
                tight = re.compile(rf"(?<![^\W_])(?:{forms})(?![^\W_])")
                loose = tight
            self.patterns.append((value, tag, tight, loose, len(re.sub(r"[\W_]", "", value)) >= 8))

    def spans(self, text, loose_values=()):
        """[(start, end, tag, value)] without overlaps, longest values first.
        A match a longer value already covers comes back empty (start == end)."""
        text = ascii_digits(text)
        taken = bytearray(len(text))
        out = []
        for value, tag, tight, loose, long in self.patterns:
            for pat in ((tight, loose) if long or value in loose_values else (tight,)):
                for m in pat.finditer(text):
                    s, e = m.span()
                    if all(taken[s:e]):
                        out.append((s, s, "", value))
                        continue
                    # The part a longer value already covers stays with that value.
                    while s < e and taken[s]:
                        s += 1
                    while e > s and taken[e - 1]:
                        e -= 1
                    taken[s:e] = b"\x01" * (e - s)
                    out.append((s, e, tag, value))
        return sorted(out)

    def mask(self, text, loose_values=()):
        text = clean(text)
        for s, e, tag, _ in reversed(self.spans(text, loose_values)):
            if s == e:
                continue
            text = text[:s] + tag + text[e:]
        return text

    def found_in(self, text):
        """Values still readable in text (placeholders themselves don't count)."""
        text = ascii_digits(_TAG.sub(" \x00 ", clean(text)))
        return {value for value, _t, tight, loose, long in self.patterns
                if tight.search(text) or (long and loose.search(text))}

    def missing_from(self, texts):
        """Values not found as a whole word anywhere: match those without word edges."""
        texts = [ascii_digits(t) for t in texts]
        return {value for value, _t, tight, _l, _g in self.patterns if not any(tight.search(t) for t in texts)}


# ---------- the document ----------

class WordFile:
    def __init__(self, data, remove_images=False):
        self.package = Package(data)
        self.remove_images = remove_images
        self.removed = []       # [{"what", "name"}] for the panel only
        self.links = 0
        self.images = 0
        self.hidden_runs = 0
        self.authors = {}
        self.parts = {}
        self._removed_seen = set()
        self._collect()
        self._clean()

    # ----- 1. keep only known parts -----

    def _report(self, kind, name):
        if kind == "customXml" and re.search(rb"<(?:\w+:)?Sources\b[^>]*/>", self.package.files.get(name, b"")):
            return  # Word's empty bibliography list, present in most files
        if kind in ROUTINE_KINDS or (kind, name) in self._removed_seen:
            return
        self._removed_seen.add((kind, name))
        self.removed.append({"what": REMOVED_LABELS.get(kind, "Unknown content"), "name": unquote(posixpath.basename(name)) or name})

    def _collect(self):
        pk = self.package
        for rel in pk.root_rels.values():
            if rel[0] != "officeDocument":
                self._report(rel[0], rel[2])
        queue = [(pk.main, "officeDocument")]
        while queue:
            name, kind = queue.pop(0)
            if name in self.parts:
                continue
            part = Part(name, pk.files[name], pk.ctype(name))
            part.kind = kind
            self.parts[name] = part
            if kind == "image":
                if part.ctype.endswith("svg+xml") or name.lower().endswith(".svg"):
                    part.ctype = "image/svg+xml"
                elif not part.ctype.startswith("image/"):
                    raise SafeError("This Word file has a picture of an unknown type. " + TEXT_ONLY_HINT)
                continue
            if len(part.data) > MAX_XML_PART:
                raise SafeError("This Word file is too large once unpacked.")
            part.root = parse_xml(part.data)
            part.rels = pk._read_rels(name)
            gone = {}
            for rid, rel in list(part.rels.items()):
                rkind, _type, target, external = rel
                if rkind == "hyperlink":
                    self.links += 1
                    rel[1], rel[2], rel[3] = f"{R_NS}/hyperlink", f"https://link.invalid/{self.links}", True
                elif rkind == "image" and external:
                    self._report("image", "linked picture")
                    rel[2], rel[3] = "word/media/linked.png", False
                    self.parts.setdefault(rel[2], self._grey_part(rel[2]))
                elif rkind in KEEP_KINDS and rkind != "officeDocument" and not external and target in pk.files:
                    queue.append((target, rkind))
                else:
                    gone[rid] = rkind
                    self._report(rkind, target)
                    del part.rels[rid]
            if gone:
                self._drop_references(part.root, gone)
        main = self.parts[pk.main].root
        if main.tag != W + "document":
            raise SafeError("This Word file uses the \"Strict\" format, which can't be redacted in place. "
                            "In Word, use Save As and choose \"Word Document (.docx)\", or send it as text.")

    @staticmethod
    def _grey_part(name):
        part = Part(name, GREY_PNG, "image/png")
        part.kind = "image"
        return part

    def _drop_references(self, root, gone):
        """Remove whatever pointed at a part that is no longer there."""
        for el in list(root.iter()):
            if not isinstance(el.tag, str) or el.getroottree().getroot() is not root:
                continue
            if not any(a.startswith(R) and v in gone for a, v in el.attrib.items()):
                continue
            obj = next(el.iterancestors(W + "object"), el if el.tag == W + "object" else None)
            if obj is not None:
                note = etree.Element(W + "t")
                note.text = "[embedded file removed]"
                obj.getparent().replace(obj, note)
                continue
            holder = next((a for a in el.iterancestors(MC + "AlternateContent", W + "drawing", W + "pict")), None)
            drop(holder if holder is not None and el.tag != C + "externalData" else el)

    # ----- 2. clear hiding places -----

    def stories(self):
        """Parts with paragraphs, in reading order: body, headers, footers, notes, comments."""
        def order(part):
            m = re.search(r"(\d+)\.xml$", part.name)
            return STORY_KINDS.index(part.kind), int(m.group(1)) if m else 0, part.name
        return sorted((p for p in self.parts.values() if p.kind in STORY_KINDS), key=order)

    def _author(self, name):
        return self.authors.setdefault(clean(name).strip().lower(), len(self.authors) + 1)

    def _clean(self):
        self.author_names = []
        # Authors first, so the numbers follow the order they appear in.
        for part in self.stories():
            for el in part.root.iter():
                name = el.get(W + "author")
                if name and name not in self.author_names:
                    self.author_names.append(name)
        bookmarks = {}
        for part in self.parts.values():
            if part.root is None:
                continue
            self._clean_part(part, bookmarks)
        for part in self.stories():
            self._clean_fields(part.root, bookmarks)
            for el in part.root.iter(W + "hyperlink"):
                anchor = el.get(W + "anchor")
                if anchor and anchor.lower() in bookmarks:
                    el.set(W + "anchor", bookmarks[anchor.lower()])
        for part in self.parts.values():
            if part.kind != "image" or part.data == GREY_PNG:
                continue
            self.images += 1
            if self.remove_images:
                part.data, part.ctype = GREY_PNG, "image/png"
            else:
                part.data = strip_image_metadata(part.data)

    def _clean_part(self, part, bookmarks):
        root = part.root
        remove = {W + n for n in (
            "fldData", "binData", "permStart", "permEnd", "dataBinding", "docVars", "mailMerge", "attachedTemplate", "rsids",
            "saveThroughXslt", "smartTagPr", "customXmlPr", "proofErr", "smartTagType", "saveXmlDataOnly")}
        counter = 0
        for el in list(root.iter()):
            if not isinstance(el.tag, str):  # entity references
                raise SafeError("This Word file has an unusual structure that can't be checked. " + TEXT_ONLY_HINT)
            name = local(el)
            if el.tag in remove or name in ("dataBinding", "docId", "persistentDocumentId") or \
                    (el.tag == W + "placeholder" and el.getparent() is not None and el.getparent().tag == W + "sdtPr"):
                drop(el)
                continue
            owner = self._author(el.get(W + "author")) if el.get(W + "author") else ""
            for attr in list(el.attrib):
                bare = attr.rsplit("}", 1)[-1]
                value = el.get(attr)
                if attr.startswith(W + "rsid") or attr == O + "gfxdata" or attr == O + "title" and el.tag == V + "imagedata" \
                        or bare == "tgtFrame" or (attr.startswith(O) and bare in ("href", "relid")) or (attr == "href" and el.tag.startswith(V)):
                    del el.attrib[attr]
                elif bare == "author" and value:
                    el.set(attr, f"Author {self._author(value)}")
                elif bare == "initials":
                    el.set(attr, f"A{owner}")
            if name in ("docPr", "cNvPr") and el.get("name"):
                counter += 1
                el.set("name", f"Object {counter}")
            elif el.tag == W + "bookmarkStart":
                old = el.get(W + "name") or ""
                if not re.fullmatch(r"_(?:Toc|Ref|Hlk|Hlt|heading=h\.|GoBack)\w*", old):
                    new = bookmarks.setdefault(old.lower(), f"bookmark{len(bookmarks) + 1}")
                    el.set(W + "name", new)
            elif part.kind in ("theme", "themeOverride") and name in ("theme", "clrScheme", "fontScheme", "fmtScheme") and el.get("name"):
                el.set("name", "Office")
            elif el.tag == C + "f" or name == "f" and part.kind == "chartEx":
                el.text = "Sheet1!$A$1"
            elif el.tag == W + "vanish" and el.get(W + "val") not in ("0", "false", "off") and has_ancestor(el, {W + "r"}):
                self.hidden_runs += 1
        for el in list(root.iter(W + "smartTag", W + "customXml")):
            unwrap(el)

    def _clean_fields(self, root, bookmarks):
        """Links get a neutral address; fields that can hold paths, names or
        hidden text (file name, author, linked files, index entries) become plain text."""
        def about_file(instr):
            return (instr.split() or [""])[0].upper() in FILE_FIELDS

        def blank(texts):
            """The result of a file name, path or author field."""
            for i, t in enumerate(texts):
                t.text = "" if i else FILE_DETAILS

        def fix(instr):
            """New instruction, or None to turn the field into plain text."""
            words = instr.split()
            word = words[0].upper() if words else ""
            if word.startswith("="):
                word = "="
            if word not in FIELD_KEEP:
                return None
            if word == "HYPERLINK":
                m = re.search(r'\\l\s+"?([^"\s]+)"?', instr)
                rest = re.sub(r'\\[lomt]\s+"?[^"]*"?|\\[nmh]\b', "", instr[instr.upper().index("HYPERLINK") + 9:]).strip()
                if m and not rest:
                    return f' HYPERLINK \\l "{bookmarks.get(m.group(1).lower(), m.group(1))}" '
                self.links += 1
                return f' HYPERLINK "https://link.invalid/{self.links}" '
            return re.sub(r"[^\s\"]+", lambda t: bookmarks.get(t.group(0).lower(), t.group(0)), instr)

        for el in list(root.iter(W + "fldSimple")):
            new = fix(el.get(W + "instr") or "")
            if new is None:
                if about_file(el.get(W + "instr") or ""):
                    blank(list(el.iter(W + "t", W + "delText")))
                unwrap(el)
            else:
                el.set(W + "instr", new)

        stack = []
        for el in list(root.iter(W + "fldChar", W + "instrText", W + "delInstrText", W + "t", W + "delText")):
            if el.tag in (W + "t", W + "delText"):
                # Text between a field's start and its result isn't shown on the page.
                hidden_in = next((f for f in stack if f["open"]), None)
                if hidden_in:
                    hidden_in["inner"].append(el)
                else:
                    for f in stack:
                        f["result"].append(el)
            elif el.tag == W + "fldChar":
                step = el.get(W + "fldCharType")
                if step == "begin":
                    stack.append({"chars": [el], "instr": [], "inner": [], "result": [], "open": True})
                elif stack:
                    stack[-1]["chars"].append(el)
                    if step == "separate":
                        stack[-1]["open"] = False
                    elif step == "end":
                        field = stack.pop()
                        new = fix("".join(t.text or "" for t in field["instr"]))
                        if new is None or not field["instr"]:
                            if about_file("".join(t.text or "" for t in field["instr"])):
                                blank(field["result"])
                            for x in field["chars"] + field["instr"] + (field["inner"] if not field["open"] else []):
                                drop(x)
                        else:
                            for t in field["instr"][1:]:
                                t.text = ""
                            field["instr"][0].text = new
                            field["instr"][0].set(XML_SPACE, "preserve")
                else:
                    drop(el)
            elif stack and stack[-1]["open"]:
                stack[-1]["instr"].append(el)
            else:
                drop(el)
        for field in stack:  # never closed: drop the machinery, keep the text
            for x in field["chars"] + field["instr"]:
                drop(x)

    # ----- 3. text for detection -----

    def _strings(self):
        """Typed text outside paragraphs: image descriptions, field labels, custom style names, numbering text."""
        for part in self.parts.values():
            if part.root is None:
                continue
            for el in part.root.iter():
                for attr in el.attrib:
                    bare = attr.rsplit("}", 1)[-1]
                    if bare in HUMAN_ATTRS and el.get(attr).strip():
                        yield Slot(el, attr)
                    elif bare == "val" and el.tag in HUMAN_VAL_ELEMENTS and el.get(attr).strip():
                        yield Slot(el, attr)
                    elif bare in ("val", "name", "default", "value") and el.get(attr).strip() and (
                            el.tag == W + "listItem"
                            or (el.tag == W + "lvlText" and re.search(r"[^\W\d_]{2}", el.get(attr)))
                            or (el.tag in (W + "default", W + "name") and el.getparent().tag in (W + "ffData", W + "textInput"))
                            or (el.tag in (W + "name", W + "aliases") and el.getparent().tag == W + "style"
                                and el.getparent().get(W + "customStyle") in ("1", "true", "on"))):
                        yield Slot(el, attr)

    def _graphics_paragraphs(self):
        """Text in charts and diagrams, one list of slots per paragraph or label."""
        for part in self.parts.values():
            if part.root is None or part.kind in STORY_KINDS:
                continue
            if part.kind not in ("chart", "chartEx", "chartUserShapes", "diagramData", "diagramDrawing"):
                continue
            for el in part.root.iter():
                if el.tag == A + "p":
                    slots = [Slot(t) for t in el.iter(A + "t")]
                    if slots:
                        yield part, slots
                elif not len(el) and (el.text or "").strip() and el.tag != A + "t" and local(el) in ("v", "pt", "name", "separator"):
                    if has_ancestor(el, {C + "numCache", C + "numLit"}):
                        continue  # chart figures: checked at the end, not read as text
                    yield part, [Slot(el)]

    def streams(self):
        out = []
        for part in self.stories():
            final = Stream()
            for root in self._story_roots(part):
                if final.chars:
                    final.add("\n")
                fill_blocks(root, FINAL, final)
            out.append(final)
            other = Stream()
            for p in part.root.iter(W + "p"):
                if not has_changes(p):
                    continue
                views = [ORIGINAL] + ([BETWEEN] if any(has_ancestor(d, _INS) for d in p.iter(W + "del", W + "moveFrom")) else [])
                for view in views:
                    other.para += 1
                    fill_paragraph(p, view, other)
                    other.add("\n")
            out.append(other)
            second = Stream()
            for box in fallback_boxes(part.root):
                for view in (FINAL, ORIGINAL):
                    fill_blocks(box, view, second)
                    second.add("\n")
            out.append(second)
        rest = Stream()
        for _part, slots in self._graphics_paragraphs():
            rest.para += 1
            for s in slots:
                rest.add_slot(s)
            rest.add("\n")
        for slot in self._strings():
            rest.para += 1
            rest.add_slot(slot)
            rest.add("\n")
        out.append(rest)
        return [s for s in out if s.text.strip()]

    @staticmethod
    def _story_roots(part):
        if part.kind == "officeDocument":
            return [b for b in part.root if b.tag == W + "body"]
        if part.kind in ("footnotes", "endnotes", "comments"):
            return list(part.root)
        return [part.root]

    def detection_text(self):
        """Everything typed in the file, each repeated line once, for the detector."""
        self._streams = self.streams()
        first = self._streams[0].text if self._streams else ""
        seen = set(first.split("\n"))
        blocks = [first]
        for s in self._streams[1:]:
            lines = []
            for line in s.text.split("\n"):
                lines.append("" if line in seen else line)  # keep the gap: neighbours must not merge
                seen.add(line)
            if any(ln.strip() for ln in lines):
                blocks.append("\n".join(lines))
        blocks.extend(clean(n) for n in self.author_names if clean(n) not in seen)
        return "\n\n".join(blocks)

    def split_broken(self, found):
        """A detection can run over lines that aren't neighbours in the file
        (repeated lines are only shown to the detector once): use its lines."""
        out = []
        texts = [ascii_digits(s.text) for s in self._streams]
        for value, tag in found:
            pat = value_pattern(ascii_digits(re.sub(r"\s+", " ", clean(value)).strip()), bounded=False) if "\n" in value else None
            if pat and not any(pat.search(t) for t in texts):
                out.extend((ln.strip(), tag) for ln in value.split("\n") if len(ln.strip()) > 1)
            else:
                out.append((value, tag))
        return out

    # ----- 4. replace -----

    def apply(self, values):
        """Put the placeholders in. Returns the values that couldn't be placed."""
        streams = self._streams
        texts = [s.text for s in streams]
        loose = values.missing_from(texts)
        author_text = "\n".join(clean(n) for n in self.author_names)
        placed = values.found_in(author_text)  # author names are gone already
        edits = {}    # slot key -> (slot, [[start, end, tag]])
        doomed = {}
        self.hits = 0
        for s, text in zip(streams, texts):
            for a, b, tag, value in values.spans(text, loose):
                placed.add(value)
                self.hits += a < b
                tagged = set()
                for i in range(a, b):
                    ref = s.refs[i]
                    if ref is None:
                        continue
                    if ref[1] is None:
                        doomed[id(ref[0])] = ref[0]
                        continue
                    slot, at = ref
                    _, spans = edits.setdefault(slot.key(), (slot, []))
                    # One placeholder per paragraph the value runs through.
                    mark = "" if s.group[i] in tagged else tag
                    tagged.add(s.group[i])
                    if spans and not mark and spans[-1][1] == at and spans[-1][3] == (id(s), a):
                        spans[-1][1] = at + 1
                    elif spans and spans[-1][3] == (id(s), a) and at < spans[-1][1]:
                        pass  # one letter that reads as two ("fi")
                    else:
                        spans.append([at, at + 1, mark, (id(s), a)])
        for slot, spans in edits.values():
            text = slot.get()
            merged = []
            for start, end, tag, _ in sorted(spans, key=lambda x: (x[0], x[1])):
                if merged and start < merged[-1][1]:  # seen in more than one view
                    merged[-1][1] = max(merged[-1][1], end)
                    merged[-1][2] = merged[-1][2] or tag
                else:
                    merged.append([start, end, tag])
            for start, end, tag in reversed(merged):
                # Invisible characters glued to the value go with it.
                while end < len(text) and not clean(text[end]):
                    end += 1
                text = text[:start] + tag + text[end:]
            slot.set(text)
        for el in doomed.values():
            drop(el)
        self._rename_styles(values)
        return sorted({v for v, _ in values.pairs} - placed)

    def _rename_styles(self, values):
        """A custom style called after a client gets a neutral name, wherever it is used."""
        ids, n = {}, 0
        for part in self.parts.values():
            if part.kind not in ("styles", "stylesWithEffects"):
                continue
            for st in part.root.iter(W + "style"):
                if st.get(W + "customStyle") not in ("1", "true", "on"):
                    continue
                sid = st.get(W + "styleId") or ""
                name = st.find(W + "name")
                label = name.get(W + "val") if name is not None else ""
                spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", sid)
                if _TAG.search(label or "") or values.found_in(sid) or values.found_in(spaced):
                    if sid not in ids:
                        n += 1
                        ids[sid] = f"CustomStyle{n}"
                    st.set(W + "styleId", ids[sid])
                    if name is not None:
                        name.set(W + "val", f"Custom Style {ids[sid][11:]}")
                    for extra in st.findall(W + "aliases"):
                        drop(extra)
        if not ids:
            return
        refs = [W + x for x in ("pStyle", "rStyle", "tblStyle", "basedOn", "next", "link", "numStyleLink", "styleLink", "clickAndTypeStyle", "defaultTableStyle")]
        for part in self.parts.values():
            if part.root is not None:
                for el in part.root.iter(*refs):
                    if el.get(W + "val") in ids:
                        el.set(W + "val", ids[el.get(W + "val")])

    # ----- 5. write -----

    def save(self):
        names, used = {}, {}
        stems = {"officeDocument": "word/document", "image": "word/media/image"}
        for part in self.parts.values():
            stem = stems.get(part.kind) or f"word/{part.kind}"
            used[stem] = used.get(stem, 0) + 1
            single = part.kind in ("officeDocument", "styles", "settings", "webSettings", "fontTable", "numbering",
                                   "footnotes", "endnotes", "comments")
            ext = "xml"
            if part.kind == "image":
                ext = {"image/jpeg": "jpeg", "image/jpg": "jpeg", "image/png": "png", "image/gif": "gif", "image/bmp": "bmp",
                       "image/tiff": "tiff", "image/svg+xml": "svg", "image/x-emf": "emf", "image/x-wmf": "wmf",
                       "image/emf": "emf", "image/wmf": "wmf"}.get(part.ctype.lower())
                if not ext:
                    raise SafeError("This Word file has a picture of an unknown type. " + TEXT_ONLY_HINT)
            names[part.name] = f"{stem}{'' if single and used[stem] == 1 else used[stem]}.{ext}"

        types = etree.Element(f"{{{CT_NS}}}Types", nsmap={None: CT_NS})
        exts = {"rels": "application/vnd.openxmlformats-package.relationships+xml", "xml": "application/xml"}
        for part in self.parts.values():
            if part.kind == "image":
                exts[names[part.name].rsplit(".", 1)[1]] = part.ctype
        for ext, ctype in exts.items():
            etree.SubElement(types, f"{{{CT_NS}}}Default", Extension=ext, ContentType=ctype)

        files = []
        for part in self.parts.values():
            new = names[part.name]
            if part.kind != "image":
                ctype = part.ctype
                if part.kind == "officeDocument":  # templates and macro files become plain documents
                    ctype = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
                etree.SubElement(types, f"{{{CT_NS}}}Override", PartName="/" + new, ContentType=ctype)
                files.append((new, etree.tostring(part.root, xml_declaration=True, encoding="UTF-8", standalone=True)))
            else:
                files.append((new, part.data))
            if part.rels:
                files.append((_rels_name(new), self._rels_xml(
                    [(rid, r[1], r[2] if r[3] else posixpath.relpath(names[r[2]], posixpath.dirname(new)), r[3])
                     for rid, r in part.rels.items()])))
        office = f"{R_NS}/officeDocument"
        files.insert(0, ("_rels/.rels", self._rels_xml([("rId1", office, names[self.package.main], False)])))
        files.insert(0, ("[Content_Types].xml", etree.tostring(types, xml_declaration=True, encoding="UTF-8", standalone=True)))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in files:
                z.writestr(zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0)), data, zipfile.ZIP_DEFLATED)
        return buf.getvalue()

    @staticmethod
    def _rels_xml(rels):
        root = etree.Element(f"{{{REL_NS}}}Relationships", nsmap={None: REL_NS})
        for rid, rtype, target, external in rels:
            el = etree.SubElement(root, f"{{{REL_NS}}}Relationship", Id=rid, Type=rtype, Target=target)
            if external:
                el.set("TargetMode", "External")
        return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


# ---------- the check ----------

_VOCABULARY = None


def _vocabulary():
    """Every setting value in python-docx's blank document ("Normal", "center"...):
    Word's own words, which say nothing about the user's document."""
    global _VOCABULARY
    if _VOCABULARY is None:
        import docx
        import os
        words = set()
        with zipfile.ZipFile(os.path.join(os.path.dirname(docx.__file__), "templates", "default.docx")) as z:
            for name in z.namelist():
                if name.startswith("word/") and name.endswith(".xml"):
                    for el in etree.fromstring(z.read(name), _parser()).iter():
                        words.update(el.attrib.values())
        _VOCABULARY = words
    return _VOCABULARY


def _attribute_is_safe(el, attr, value):
    """Word's own vocabulary in a place people don't type in."""
    bare = attr.rsplit("}", 1)[-1]
    if bare in HUMAN_ATTRS or el.tag in HUMAN_VAL_ELEMENTS:
        return False
    if SAFE_URI.fullmatch(value) or value in _vocabulary() or re.fullmatch(r"https://link\.invalid/\d+", value):
        return True
    if el.tag in FONT_ELEMENTS and all(f.strip().lower() in KNOWN_FONTS for f in value.split(",")):
        return True
    if bare == "Target":  # part names given by save()
        return bool(re.fullmatch(r"(?:word/|media/)?[A-Za-z]+\d*\.[a-z]+", value))
    if bare == "author":
        return bool(re.fullmatch(r"Author \d+", value))
    return False


def _bytes_hold(data, value):
    """Search a picture's bytes for a value in the usual encodings."""
    if len(value) < 6:
        return False  # short values turn up in compressed data by chance
    low = data.lower()
    for enc in ("utf-8", "utf-16-le", "utf-16-be", "cp1256"):
        for form in {value, re.sub(r"\s", "", value)}:
            try:
                if form.lower().encode(enc) in low:
                    return True
            except UnicodeEncodeError:
                pass
    return False


_SAFE_PART = re.compile(r"(?:\[Content_Types\]\.xml|_rels/\.rels|word/(?:_rels/)?[A-Za-z]+\d*\.xml(?:\.rels)?|word/media/image\d+\.[a-z]+)")


def verify(data, values):
    """Reopen a redacted file and search all of it. Returns the values still found."""
    leaks = set()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if z.testzip() is not None:
            raise SafeError("The redacted Word file could not be reopened.")
        for name in z.namelist():
            if not _SAFE_PART.fullmatch(name):
                leaks |= values.found_in(name)
            body = z.read(name)
            if not name.endswith((".xml", ".rels", ".svg")):
                leaks |= {v for v, _ in values.pairs if _bytes_hold(body, v)}
                continue
            root = etree.fromstring(body, etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))
            if name == "[Content_Types].xml":
                for el in root:
                    ctype = el.get("ContentType", "")
                    if not re.fullmatch(r"(?:application/(?:xml|vnd\.(?:openxmlformats|ms-)[\w.+-]*)|image/[\w.+-]+)", ctype):
                        leaks |= values.found_in(ctype)
                continue
            leaks |= _search_xml(root, values)
    return sorted(leaks)


def _search_xml(root, values):
    pieces = []
    for el in root.iter():
        if not isinstance(el.tag, str):  # comments, instructions, entities
            pieces.append(str(el.text or ""))
            continue
        for uri in el.nsmap.values():
            if uri and not SAFE_URI.fullmatch(uri):
                pieces.append(uri)
        for attr, value in el.attrib.items():
            if not _attribute_is_safe(el, attr, value):
                pieces.append(value)
        for text in (el.text, el.tail):
            if text and text.strip():
                pieces.append(text)
        if el.tag in (W + "p", A + "p"):
            # The paragraph as each reader sees it, and all its letters in a row.
            pieces.append("".join(t.text or "" for t in el.iter() if local(t) in ("t", "delText")))
            if el.tag == W + "p":
                for view in (FINAL, ORIGINAL, BETWEEN) if has_changes(el) else (FINAL,):
                    s = Stream()
                    fill_paragraph(el, view, s)
                    pieces.append(s.text)
            pieces.append("".join(t.text or "" for t in el.iter() if local(t) in ("instrText", "delInstrText")))
    if root.tag.startswith(W):
        for view in (FINAL, ORIGINAL):
            s = Stream()
            fill_blocks(root, view, s) if root.tag != W + "document" else [fill_blocks(b, view, s) for b in root]
            pieces.append(s.text)
    return values.found_in("\n\x00\n".join(dict.fromkeys(pieces)))


# ---------- what Claude reads ----------

def _paragraph_text(p, notes):
    """One paragraph with its tracked changes spelled out."""
    out = []

    def text_of(node, tags):
        got = []
        for t in node.iter():
            if has_ancestor(t, {MC + "Fallback"}) or next(t.iterancestors(W + "p"), None) is not p:
                continue
            if t.tag in tags or t.tag.endswith("/math}t"):
                got.append(t.text or "")
            elif t.tag == W + "tab" and t.getparent().tag == W + "r":
                got.append("\t")
            elif t.tag in (W + "br", W + "cr"):
                got.append(" ")
            elif t.tag == W + "noBreakHyphen":
                got.append("-")
        return "".join(got)

    def who(el):
        return el.get(W + "author") or "an author"

    def walk(node):
        for el in node:
            tag = el.tag
            if tag in (MC + "Fallback", W + "txbxContent", W + "pPr", W + "rPr", W + "instrText", W + "delInstrText"):
                continue
            if tag in _DEL:
                t = text_of(el, (W + "t", W + "delText"))
                if t.strip():
                    out.append(f"[deleted by {who(el)}: {t}]")
            elif tag in _INS:
                kept = len(out)
                walk(el)
                inner = "".join(out[kept:])
                del out[kept:]
                if inner.strip():
                    out.append(f"[inserted by {who(el)}: {inner}]")
            elif tag == W + "r":
                kept = len(out)
                walk(el)
                hidden = el.find(f"{W}rPr/{W}vanish")
                if hidden is not None and hidden.get(W + "val") not in ("0", "false", "off") and "".join(out[kept:]).strip():
                    inner = "".join(out[kept:])
                    del out[kept:]
                    out.append(f"[hidden text: {inner}]")
            elif tag == W + "t" or tag.endswith("/math}t"):
                out.append(el.text or "")
            elif tag == W + "tab" and el.getparent().tag == W + "r":
                out.append("\t")
            elif tag in (W + "br", W + "cr"):
                out.append(" ")
            elif tag == W + "noBreakHyphen":
                out.append("-")
            elif tag in (W + "footnoteReference", W + "endnoteReference") and el.get(W + "id") in notes.get(tag, {}):
                out.append(f"[{'footnote' if 'foot' in tag else 'endnote'} {notes[tag][el.get(W + 'id')]}]")
            else:
                walk(el)

    walk(p)
    return "".join(out).strip()


def numbered_paragraphs(data):
    """[(number, place, text)] of a redacted file. Numbers count every paragraph,
    empty ones too, so the same number always means the same paragraph."""
    wf = _Reader(data)
    main, stories = wf.main, wf.stories
    notes, labels = {}, {}
    for part_kind, ref in (("footnotes", W + "footnoteReference"), ("endnotes", W + "endnoteReference")):
        seen = {}
        for el in main.iter(ref):
            seen.setdefault(el.get(W + "id"), len(seen) + 1)
        notes[ref] = seen
        labels[part_kind] = seen
    styles = wf.style_names()
    out, number = [], 0
    comment_at = {}
    for kind, root in stories:
        tables = {t: i for i, t in enumerate((t for t in root.iter(W + "tbl") if not has_ancestor(t, {MC + "Fallback"})), 1)}
        for p in root.iter(W + "p"):
            if has_ancestor(p, {MC + "Fallback"}):
                continue
            number += 1
            for ref in p.iter(W + "commentReference"):
                comment_at.setdefault(ref.get(W + "id"), number)
            place = []
            if kind in ("header", "footer"):
                place.append(kind)
            elif kind in ("footnotes", "endnotes"):
                note = next(p.iterancestors(W + "footnote", W + "endnote"), None)
                n = labels[kind].get(note.get(W + "id")) if note is not None else None
                place.append(kind[:-1] + (f" {n}" if n else ""))
            elif kind == "comments":
                c = next(p.iterancestors(W + "comment"), None)
                at = comment_at.get(c.get(W + "id")) if c is not None else None
                place.append(f"comment by {(c.get(W + 'author') if c is not None else None) or 'an author'}"
                             + (f" on paragraph {at}" if at else ""))
            if has_ancestor(p, {W + "txbxContent"}):
                place.append("text box")
            cell = next(p.iterancestors(W + "tc"), None)
            if cell is not None:
                row = next(cell.iterancestors(W + "tr"))
                table = next(row.iterancestors(W + "tbl"))
                rows = [r for r in table.iter(W + "tr") if next(r.iterancestors(W + "tbl")) is table]
                cells = [c for c in row.iter(W + "tc") if next(c.iterancestors(W + "tr")) is row]
                place.append(f"table {tables.get(table, '?')}, row {rows.index(row) + 1}, column {cells.index(cell) + 1}")
            style = p.find(f"{W}pPr/{W}pStyle")
            label = styles.get(style.get(W + "val"), "") if style is not None else ""
            if re.fullmatch(r"(?i)(?:heading \d|title|subtitle)", label):
                place.append(label.lower())
            elif p.find(f"{W}pPr/{W}numPr") is not None or re.match(r"(?i)list ", label):
                place.append("list item")
            text = _paragraph_text(p, notes)
            if text:
                out.append((number, ", ".join(place), text))
    return out, wf.graphics_text()


class _Reader:
    """Reads back a file written by WordFile.save()."""

    def __init__(self, data):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.roots = {n: etree.fromstring(z.read(n), _parser()) for n in z.namelist()
                          if n.startswith("word/") and n.endswith(".xml") and "/_rels/" not in n}
        self.main = self.roots["word/document.xml"]
        order = ["document", "header", "footer", "footnotes", "endnotes", "comments"]
        found = []
        for name, root in self.roots.items():
            m = re.fullmatch(r"word/([A-Za-z]+?)(\d*)\.xml", name)
            if m and m.group(1) in order:
                found.append((order.index(m.group(1)), int(m.group(2) or 0), m.group(1), root))
        self.stories = [(kind, root) for _, _, kind, root in sorted(found, key=lambda x: x[:2])]

    def style_names(self):
        root = self.roots.get("word/styles.xml")
        if root is None:
            return {}
        return {s.get(W + "styleId"): (s.find(W + "name").get(W + "val") if s.find(W + "name") is not None else "")
                for s in root.iter(W + "style")}

    def graphics_text(self):
        lines = []
        for name, root in self.roots.items():
            if not re.match(r"word/(?:chart(?:Ex)?|diagramData|chartUserShapes)\d*\.xml", name):
                continue
            got = []
            for el in root.iter():
                if el.tag == A + "p":
                    got.append("".join(t.text or "" for t in el.iter(A + "t")))
                elif not len(el) and (el.text or "").strip() and local(el) in ("v", "pt") and el.tag != A + "t":
                    got.append(el.text)
            got = list(dict.fromkeys(g.strip() for g in got if g.strip()))
            if got:
                lines.append(("Diagram: " if "diagram" in name else "Chart: ") + " | ".join(got))
        return lines


def redact_docx(data, detect, remove_images=False):
    """Return (docx_bytes, report).

    detect: function(text) -> [(value, placeholder)], the worker's detector.
    """
    wf = WordFile(data, remove_images)
    values = Values(wf.split_broken(detect(wf.detection_text())))
    unplaced = wf.apply(values)
    out = wf.save()
    leaks = verify(out, values)
    paragraphs, graphics = numbered_paragraphs(out)
    readable = "\n".join(t for _, _, t in paragraphs) + "\n" + "\n".join(graphics)
    leaks = sorted(set(leaks) | values.found_in(readable))
    return out, {
        "values": values,
        "leaks": leaks,
        "unlocated": unplaced,
        "hits": wf.hits,
        "paragraphs": paragraphs,
        "graphics": graphics,
        "removed": wf.removed,
        "links": wf.links,
        "images": wf.images,
        "images_removed": remove_images,
        "authors": len(wf.authors),
        "hidden_text": wf.hidden_runs,
    }
