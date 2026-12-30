"""Presidio redaction worker.

Runs locally as a child process of the MCP server. Talks over stdin/stdout
using one JSON object per line. No original and no real value is written to disk, and no network
port is opened: the codebook (real value <-> placeholder) lives in memory
only and disappears when the process stops. What does reach the disk: redacted
copies (see DocStore) and how many placeholders were handed out (see state.py).

Requests:
  {"id": 1, "op": "ping"}
  {"id": 2, "op": "redact", "text": "...", "entities": [...], "custom_terms": [...]}
  {"id": 3, "op": "redact", "file_name": "brief.docx", "file_b64": "...", ...}
  {"id": 4, "op": "restore", "text": "..."}
  {"id": 5, "op": "stats"}
  {"id": 6, "op": "reset"}
"""

import base64
import hashlib
import json
import os
import re
import sys
import warnings

# Keep stdout clean for the protocol: anything a library prints goes to stderr.
_PROTOCOL_OUT = sys.stdout
sys.stdout = sys.stderr

# A library warning normally prints the path of the file it comes from, which
# holds the Mac user name. Log only what kind of warning it was.
warnings.showwarning = lambda message, category, *_args, **_kw: sys.stderr.write(
    f"[redactor] library warning: {category.__name__}\n")

# Stay fully offline: the email recognizer uses tldextract, which by default
# downloads the public suffix list from the internet. Use the bundled copy.
import tldextract  # noqa: E402

tldextract.extract = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None)

from presidio_analyzer import AnalyzerEngine, Pattern, PatternRecognizer  # noqa: E402
from presidio_analyzer.predefined_recognizers import PhoneRecognizer  # noqa: E402
from presidio_anonymizer import AnonymizerEngine, OperatorConfig  # noqa: E402
from presidio_anonymizer.operators import Operator, OperatorType  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from names import NameListRecognizer, clean_person_spans, person_tag_for, propagate_names, split_shared_names  # noqa: E402
from finance import (  # noqa: E402
    LabelledAccountRecognizer, FlexIbanRecognizer, LabelledIdRecognizer, LongDigitsRecognizer, TableColumnRecognizer,
    WrappedCardRecognizer, ascii_digits, follows_amount_word, follows_phone_label, is_amount_cells, is_plain_amount, normalize_text,
    phone_is_amount_cell,
)
import secrets  # noqa: E402

from errors import SafeError, describe  # noqa: E402
from state import next_number  # noqa: E402

SCORE_THRESHOLD = float(os.environ.get("REDACTOR_SCORE_THRESHOLD", "0.4"))
MAX_TEXT_CHARS = 250_000  # about 100 pages; keeps a redaction well under a minute

DEFAULT_ENTITIES = [
    "PERSON",
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "LB_PHONE",
    "CREDIT_CARD",
    "IBAN_CODE",
    "IP_ADDRESS",
    "BANK_ACCOUNT",
    "LONG_NUMBER",
]
OPTIONAL_ENTITIES = ["LOCATION", "DATE_TIME", "NRP", "URL"]
ALL_ENTITIES = DEFAULT_ENTITIES + OPTIONAL_ENTITIES + ["CUSTOM"]

ACCOUNT_CONTEXT = [
    "account", "acct", "acc", "bank", "iban", "swift", "bic", "rib", "beneficiary",
    "transfer", "wire", "deposit", "branch", "حساب", "بنك", "مصرف", "تحويل",
]

PHONE_CONTEXT = [
    "phone", "mobile", "mob", "tel", "call", "whatsapp", "number", "cell",
    "contact", "reach", "text", "رقم", "هاتف", "موبايل", "واتساب", "تلفون",
]


class InstanceCounterAnonymizer(Operator):
    """Replace each value with <TYPE_n>, reusing the tag for repeated values.

    Based on Microsoft's pseudonymization sample.
    """

    def operate(self, text, params=None):
        entity_type = params["entity_type"]
        mapping = params["entity_mapping"].setdefault(entity_type, {})
        if text not in mapping:
            mapping[text] = f"<{entity_type}_{len(mapping) + 1}>"
        return mapping[text]

    def validate(self, params=None):
        if "entity_mapping" not in params:
            raise ValueError("entity_mapping is required")

    def operator_name(self):
        return "entity_counter"

    def operator_type(self):
        return OperatorType.Anonymize


def build_analyzer():
    analyzer = AnalyzerEngine()

    # Wider phone coverage for the region (adds the Gulf). Lebanon is left to
    # LebanesePhoneRecognizer below: as a generic region it turns LBP amounts
    # like "70 000 000" into phone numbers.
    analyzer.registry.remove_recognizer("PhoneRecognizer")
    analyzer.registry.add_recognizer(
        PhoneRecognizer(
            context=PHONE_CONTEXT,
            supported_regions=(
                "SA", "AE", "QA", "KW", "BH", "OM", "JO", "EG",
                "US", "GB", "FR", "DE", "CA",
            ),
        )
    )

    # Lebanese numbers written the local way.
    # Strong: has +961 / 00961 or a leading 0 (03 123 456, 01 234 567).
    # Weak: bare 8-digit mobile (70 123 456) only counts with context words,
    # so amounts like "70 000 000 LBP" are not masked.
    # The first separator may also be a slash: 03/123456, 01/234567.
    sep = r"[\s.-]?"
    sep1 = r"[\s./-]?"
    analyzer.registry.add_recognizer(
        PatternRecognizer(
            supported_entity="LB_PHONE",
            name="LebanesePhoneRecognizer",
            context=PHONE_CONTEXT,
            patterns=[
                Pattern(
                    "lb_intl",
                    rf"(?<![\d+])(?:\+|00)961{sep}(?:3|7[016-9]|81|[1-9]){sep}\d{{3}}{sep}\d{{3}}(?!\d)",
                    0.85,
                ),
                Pattern(
                    "lb_local_zero",
                    rf"(?<![\d+])(?<!\d[/.-])0(?:3|[1-9]){sep1}\d{{3}}{sep}\d{{3}}(?!\d)",
                    0.6,
                ),
                Pattern(
                    "lb_intl_no_plus",
                    rf"(?<![\d+])961{sep}(?:3|7[016-9]|81|[1-9]){sep}\d{{3}}{sep}\d{{3}}(?!\d)",
                    0.7,
                ),
                Pattern(
                    "lb_mobile_bare",
                    rf"(?<![\d+])(?:7[016-9]|81){sep}\d{{3}}{sep}\d{{3}}(?!\d)",
                    0.2,
                ),
            ],
        )
    )
    # Gulf and Jordan numbers written with the country code but no + or 00.
    analyzer.registry.add_recognizer(
        PatternRecognizer(
            supported_entity="PHONE_NUMBER",
            name="GulfPhoneNoPlusRecognizer",
            context=PHONE_CONTEXT,
            patterns=[
                Pattern(
                    "gulf_no_plus",
                    rf"(?<![\d+])(?:966|971|974|965|973|968|962){sep}\d{{1,2}}{sep}\d{{3}}{sep}\d{{3,4}}(?!\d)",
                    0.6,
                )
            ],
        )
    )

    # IBANs, labelled account numbers and long numbers (see finance.py).
    analyzer.registry.add_recognizer(FlexIbanRecognizer())
    analyzer.registry.add_recognizer(LabelledAccountRecognizer())
    analyzer.registry.add_recognizer(LongDigitsRecognizer())
    analyzer.registry.add_recognizer(LabelledIdRecognizer())
    analyzer.registry.add_recognizer(TableColumnRecognizer())
    analyzer.registry.add_recognizer(WrappedCardRecognizer())

    analyzer.registry.add_recognizer(NameListRecognizer())

    # Optional models (off unless switched on by setup.sh flags).
    from models import add_arabic, add_gliner
    add_gliner(analyzer)
    add_arabic(analyzer)
    return analyzer


ANALYZER = build_analyzer()
ANONYMIZER = AnonymizerEngine()
ANONYMIZER.add_anonymizer(InstanceCounterAnonymizer)

# The codebook: {entity_type: {real_value: placeholder}}. Memory only.
CODEBOOK = {}

# Redacted documents, by random id. Kept in a private cache folder so they
# survive an engine restart and are visible to every copy of the server.
# Only REDACTED output is ever written: never the original file, never the
# codebook. Copies are deleted after 24 hours, beyond the newest 8, and on
# "Forget all".
MAX_DOCS = 8
DOC_TTL_SECONDS = 24 * 3600
_DOC_ID = re.compile(r"doc_[0-9a-f]{12}")


class DocStore:
    def __init__(self):
        base = os.environ.get("REDACTOR_STORE")
        if not base:
            home = os.path.expanduser("~")
            base = (os.path.join(home, "Library", "Caches", "presidio-redactor") if sys.platform == "darwin"
                    else os.path.join(home, ".cache", "presidio-redactor"))
        self.dir = base
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        try:
            os.chmod(self.dir, 0o700)
        except OSError:
            pass
        self.sweep()

    def _paths(self, doc_id):
        if not _DOC_ID.fullmatch(doc_id or ""):
            return None
        return tuple(os.path.join(self.dir, doc_id + ext) for ext in (".pdf", ".json", ".docx"))

    def _write(self, path, data):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)

    def put(self, doc_id, doc):
        paths = self._paths(doc_id)
        kind = doc.get("kind", "pdf")
        self._write(paths[2 if kind == "docx" else 0], doc[kind])
        self._write_meta(doc_id, doc)
        self.sweep()

    def _write_meta(self, doc_id, doc):
        meta = {k: v for k, v in doc.items() if k != doc.get("kind", "pdf")}
        path = self._paths(doc_id)[1]
        self._write(path + ".tmp", json.dumps(meta, ensure_ascii=False).encode("utf-8"))
        os.replace(path + ".tmp", path)

    def set_sent(self, doc_id, sent):
        doc = self.get(doc_id)
        if doc:
            path = self._paths(doc_id)[1]
            made = os.path.getmtime(path)
            self._write_meta(doc_id, dict(doc, sent=sent))
            os.utime(path, (made, made))  # sending doesn't restart the 24 hours
        return doc

    def get(self, doc_id):
        self.sweep()  # the 24 hours hold even when the server stays up for days
        paths = self._paths(doc_id)
        if not paths or not os.path.exists(paths[1]):
            return None
        try:
            with open(paths[1], encoding="utf-8") as f:
                doc = json.load(f)
            kind = doc.get("kind", "pdf")
            with open(paths[2 if kind == "docx" else 0], "rb") as f:
                doc[kind] = f.read()
        except (OSError, ValueError):
            return None
        return doc

    def ids(self):
        out = []
        for name in os.listdir(self.dir):
            if name.endswith(".json") and _DOC_ID.fullmatch(name[:-5]):
                out.append((os.path.getmtime(os.path.join(self.dir, name)), name[:-5]))
        return [i for _, i in sorted(out)]

    def delete(self, doc_id):
        for p in self._paths(doc_id) or ():
            try:
                os.remove(p)
            except OSError:
                pass

    def sweep(self):
        import time
        ids = self.ids()
        now = time.time()
        for n, doc_id in enumerate(ids):
            too_old = now - os.path.getmtime(self._paths(doc_id)[1]) > DOC_TTL_SECONDS
            if too_old or n < len(ids) - MAX_DOCS:
                self.delete(doc_id)

    def clear(self):
        for doc_id in self.ids():
            self.delete(doc_id)


DOCS = DocStore()

# Values taken off the codebook because the user unticked them. Nothing new gets
# their placeholder, but a reply that already uses it can still be restored.
RETIRED = []


def log(msg):
    sys.stderr.write(f"[redactor] {msg}\n")


def _key(value):
    return re.sub(r"\s+", " ", value).strip().lower()


CURRENCY_RE = re.compile(
    r"(?i)(?:\b(?:lbp|ll|l\.l\.?|usd|sar|aed|qar|kwd|bhd|omr|jod|egp|eur|gbp|dollars?|"
    r"million|mn|bn|k)\b|[$€£]|ل\.ل|ليرة|دولار|ريال|درهم|دينار)"
)


NUMBER_TYPES = ("PHONE_NUMBER", "LB_PHONE", "LONG_NUMBER", "BANK_ACCOUNT", "CREDIT_CARD", "IBAN_CODE")


def looks_like_amount(text, result):
    """True when a number match is really a money amount ("70 000 000 LBP")."""
    # "balance 151 249 997", whatever kind of number a model took it for.
    if result.entity_type in NUMBER_TYPES and follows_amount_word(text, result.start, result.end):
        return True
    # Labelled accounts and IBANs are never amounts ("Account 1234567890 USD").
    if result.entity_type not in ("PHONE_NUMBER", "LB_PHONE", "LONG_NUMBER"):
        return False
    if re.match(r"\s*(?:\+|00)", text[result.start:result.end]):
        return False  # international prefix: definitely a phone number
    after = text[result.end:result.end + 8]
    if follows_phone_label(text, result.start) and re.match(rf"\W*{CURRENCY_RE.pattern[4:]}\W*\d", text[result.end:result.end + 20], re.I):
        return False  # "Phone: 71 234 567 USD 500": the currency belongs to the next number
    before = text[max(0, result.start - 8):result.start]
    return bool(CURRENCY_RE.search(after) or CURRENCY_RE.search(before))


ACCOUNT_LABEL_RE = re.compile(
    r"(?i)(?:account|acct|acc|a/c|iban|swift|beneficiary|حساب)\W{0,3}(?:no|nb|num|number|#|رقم)?\W{0,3}$"
)


def relabel_account(text, result):
    """A number right after "account no:" is an account, not a phone number."""
    from presidio_analyzer import RecognizerResult as RR

    if result.entity_type in ("PHONE_NUMBER", "LB_PHONE", "LONG_NUMBER"):
        before = text[max(0, result.start - 25):result.start]
        if ACCOUNT_LABEL_RE.search(before):
            return RR("BANK_ACCOUNT", result.start, result.end, max(result.score, 0.8))
    return result


# ---------- file extraction ----------

def extract_text(file_name, data):
    ext = os.path.splitext(file_name.lower())[1]
    if ext == ".pdf":
        from pdf_redact import page_texts
        text = "\n\n".join(t.strip() for t in page_texts(data) if t.strip())
        if not text.strip():
            raise SafeError(
                "This PDF has no selectable text (it is probably a scan). "
                "Scanned PDFs need OCR, which this version does not do."
            )
        return text
    from extract import file_text
    text = file_text(ext, data)
    if text is not None:
        return text
    raise SafeError(
        f"Unsupported file type{' ' + repr(ext) if re.fullmatch(r'[.][a-z0-9]{1,5}', ext) else ''}. "
        "Supported: PDF, Word (.docx), PowerPoint (.pptx), Excel (.xlsx), text files."
    )


# ---------- operations ----------

def op_redact(req):
    data = None
    if req.get("file_b64"):
        name = req.get("file_name") or "file.txt"
        data = base64.b64decode(req["file_b64"])
        if not name.lower().endswith(".docx"):
            text = extract_text(name, data)
        source = name
    else:
        text = req.get("text") or ""
        name = None
        source = "pasted text"
    extra = {}
    if data is not None and name.lower().endswith(".docx"):
        extra, counts, values, new_values, types, chars = redact_word(name, data, req)
        masked = extra["masked"]
    else:
        text = normalize_text(text)
        chars = len(text)
        masked, counts, values, new_values, types = detect_and_mask(text, req)
    result = {
        "masked": masked,
        "detections": summarize_detections(values, types),
        "counts": counts,
        "total": sum(counts.values()),
        "new_values": new_values,
        "source": source,
        "chars": chars,
        **extra,
    }
    if data is not None and name.lower().endswith(".pdf"):
        result["pdf"] = redact_pdf_document(name, data, values, bool(req.get("remove_images")), masked,
                                            flatten=bool(req.get("flatten")))
    return result


# File content -> its number in this session, so pressing Apply again keeps the name.
DOC_NUMBERS = {}


def neutral_name(data, ext):
    """The real file name never reaches Claude, not even with its names masked:
    "Project Cedar acquisition.docx" gives a deal away without naming anyone."""
    digest = hashlib.sha256(data).hexdigest()
    if digest not in DOC_NUMBERS:
        DOC_NUMBERS[digest] = next_number("DOCUMENT")
    return f"Document {DOC_NUMBERS[digest]} (redacted){ext}"


def redact_word(name, data, req):
    """Redact a Word file in place. Any problem blocks the file and leaves the text-only version."""
    from docx_redact import Values, redact_docx

    found = {}

    def detect(text):
        found["r"] = detect_and_mask(normalize_text(text), dict(req, hard_lines=True))
        return found["r"][2]

    info, values = None, None
    try:
        out, report = redact_docx(data, detect, bool(req.get("remove_images")))
        values = report["values"]
        problems = set(report["leaks"]) | set(report["unlocated"])
        paragraphs = [list(p) for p in report["paragraphs"]]
        info = {"verified": not problems, "leak_count": len(problems), "reason": "",
                "paragraphs": len(paragraphs), "removed": report["removed"], "links": report["links"],
                "images": report["images"], "images_removed": report["images_removed"],
                "authors": report["authors"], "hidden_text": report["hidden_text"]}
        info["name"] = neutral_name(data, ".docx")
        if info["verified"]:
            info["doc_id"] = "doc_" + secrets.token_hex(6)
            doc = {"kind": "docx", "name": info["name"], "docx": out, "paragraphs": paragraphs,
                   "graphics": report["graphics"], "verified": True, "sent": False}
            DOCS.put(info["doc_id"], doc)
            info["preview"] = "\n".join(word_lines(doc))
    except Exception as e:
        if "r" not in found and isinstance(e, SafeError) and str(e).startswith(("Nothing to redact", "Text is too long")):
            raise
        log(f"Word file blocked: {describe(e)}")
        reason = str(e) if isinstance(e, SafeError) else "This Word file couldn't be redacted in place."
        info = {"verified": False, "leak_count": 0, "reason": reason, "name": "", "removed": []}

    # The text-only version, with its own check.
    try:
        text = normalize_text(extract_text(name, data))
    except Exception:
        if info["verified"]:
            text = ""
        elif info["reason"]:
            raise SafeError(info["reason"]) from None
        else:
            raise SafeError("This Word file couldn't be read. It may be damaged.") from None
    if "r" not in found:
        found["r"] = detect_and_mask(text, dict(req, hard_lines=True))
    _, counts, pairs, new_values, types = found["r"]
    if values is None:
        values = Values(pairs)
    masked = values.mask(text, values.missing_from([text]))
    text_ok = not values.found_in(masked)
    return {"masked": masked if text_ok else "", "text_ok": text_ok, "docx": info}, counts, pairs, new_values, types, len(text)


def word_lines(doc, start=1, limit=None):
    """The lines Claude reads: "[12] (table 1, row 2, column 3) text"."""
    lines = [f"[{n}] " + (f"({place}) " if place else "") + text for n, place, text in doc["paragraphs"] if n >= start]
    if limit is None:
        lines += doc["graphics"]
    return lines


def redact_pdf_document(name, data, values, remove_images, masked, flatten=False):
    """Redact the PDF itself and keep only the redacted copy."""
    from pdf_redact import page_texts, redact_pdf, still_present

    replacements = sorted({(re.sub(r"\s+", " ", v).strip(), tag) for v, tag in values if v.strip()},
                          key=lambda x: len(x[0]), reverse=True)
    out, report = redact_pdf(data, replacements, remove_images, flatten=flatten)

    # The page text Claude receives alongside each page image.
    masked_pages = [mask_with_values(t, replacements) for t in page_texts(data)]
    text_leaks = sorted({v for v, _ in replacements if any(still_present(v, t) for t in masked_pages)})

    problems = sorted(set(report["leaks"]) | set(report["unlocated"]) | set(text_leaks))
    verified = not problems and not report["metadata_left"]
    doc_id = "doc_" + secrets.token_hex(6)
    safe_name = neutral_name(data, ".pdf")
    DOCS.put(doc_id, {"kind": "pdf", "name": safe_name, "sent": False, "pdf": out, "pages": report["pages"],
                      "masked_pages": masked_pages, "verified": verified})
    return {
        "doc_id": doc_id,
        "name": safe_name,
        "pages": report["pages"],
        "boxes": report["boxes"],
        "images_removed": report["images_removed"],
        "flattened": report.get("flattened", False),
        "ocr_pages": report.get("ocr_pages", 0),
        "verified": verified,
        "leak_count": len(problems),
    }


def mask_with_values(text, replacements, whole_words=False):
    """Replace known values (longest first) in one page's text, any spacing."""
    from pdf_redact import value_pattern

    for value, tag in replacements:
        pat = value_pattern(value)
        if not pat:
            continue
        # Only touch the text between placeholders, so hiding the word
        # "person" can't break a <PERSON_1> that is already there.
        parts = _TAG_SPLIT.split(text)
        if not whole_words and not any(pat.search(p) for p in parts[0::2]):
            pat = value_pattern(value, bounded=False)
        parts[0::2] = [pat.sub(tag, p) for p in parts[0::2]]
        text = "".join(parts)
    return text


_TAG_SPLIT = re.compile(r"(<[A-Z_]+_\d+>)")


def term_pattern(term):
    """Regex for a word the user asked to hide, across any spacing or line break.

    Arabic glues "and", "to", "by" to the next word, so those single letters
    may stand in front of an Arabic term.
    """
    body = r"\s+".join(re.escape(w) for w in term.split())
    before = r"(?<!\w)"
    if re.match(r"[\u0600-\u06ff]", term):
        before = r"(?:(?<!\w)|(?<=\b[وفبلك])|(?<=\b[وف][بلك])|(?<=\bال)|(?<=\bلل))"
    return before + body + r"(?!\w)"


def detect_and_mask(text, req):
    """Find sensitive values, register placeholders, return the masked text.

    Returns (masked_text, counts, [(value, placeholder)], new_values).
    """
    if not text.strip():
        raise SafeError("Nothing to redact: the text is empty.")
    if len(text) > MAX_TEXT_CHARS:
        raise SafeError(
            f"Text is too long ({len(text):,} characters). Limit is {MAX_TEXT_CHARS:,}."
        )

    entities = [e for e in (req.get("entities") or DEFAULT_ENTITIES) if e in ALL_ENTITIES]
    terms = [normalize_text(t).strip() for t in (req.get("custom_terms") or []) if t and normalize_text(t).strip()]

    # Review step: what the user unticked stays visible in this item only (never
    # in the next one), what they added is hidden.
    keep = {_key(v) for v in req.get("keep") or [] if v and v.strip()} - {_key(t) for t in terms}
    for bucket in CODEBOOK.values():
        tags = {tag for known, tag in bucket.items() if _key(known) in keep}
        for known in [k for k, tag in bucket.items() if tag in tags]:
            RETIRED.append({known: bucket.pop(known)})

    ad_hoc = []
    if terms:
        ad_hoc.append(
            PatternRecognizer(
                supported_entity="CUSTOM",
                name="CustomTerms",
                patterns=[
                    Pattern(
                        "custom_terms",
                        r"(?i)(?:" + "|".join(term_pattern(t) for t in sorted(terms, key=len, reverse=True)) + r")",
                        1.0,
                    )
                ],
            )
        )
        if "CUSTOM" not in entities:
            entities.append("CUSTOM")

    # Same length as text, so positions found in one are valid in the other.
    original, text = text, ascii_digits(text)
    results = ANALYZER.analyze(
        text=text,
        language="en",
        entities=entities,
        score_threshold=SCORE_THRESHOLD,
        ad_hoc_recognizers=ad_hoc or None,
    )

    if req.get("hard_lines"):
        # In a Word file a new line is a new paragraph, never a wrapped name:
        # "Rami Haddad" above "Karim Aoun" are two people.
        results = split_at_lines(text, results)

    # GLiNER can take a label ("iban") for the number itself. No digit, no number.
    results = [r for r in results if r.entity_type not in NUMBER_TYPES or re.search(r"\d", text[r.start:r.end])]

    # Label check first: a number right after "Account no" stays hidden even
    # with a currency next to it.
    results = [relabel_account(text, r) for r in results]
    results = [r for r in results if not looks_like_amount(text, r)]
    results = [r for r in results if not is_amount_cells(text, r)]
    results = [r for r in results
               if not (r.entity_type in ("PHONE_NUMBER", "LB_PHONE") and phone_is_amount_cell(text, r))]
    results = [r for r in results
               if not (r.entity_type in ("PHONE_NUMBER", "LB_PHONE", "LONG_NUMBER", "PERSON", "DATE_TIME", "NRP", "LOCATION")
                       and is_plain_amount(text, r))]

    if "PERSON" in entities:
        # Hide every other mention of a found name, including names seen in
        # earlier messages and their first or last name on its own.
        results = clean_person_spans(text, results)
        results = propagate_names(text, results, CODEBOOK.get("PERSON", {}).keys())

    text = original
    if keep:
        results = [r for r in results if _key(text[r.start:r.end]) not in keep]
        # GLiNER also reports "Sara" and "Khoury" on their own: keeping the full
        # name visible covers the pieces inside it, but not a "Khoury" elsewhere.
        kept = [m.span() for v in keep if " " in v
                for m in re.finditer(r"(?<!\w)" + r"\s+".join(map(re.escape, v.split())) + r"(?!\w)", text, re.I)]
        results = [r for r in results if r.entity_type == "CUSTOM"
                   or not any(a <= r.start and r.end <= b for a, b in kept)]

    before = sum(len(v) for v in CODEBOOK.values())

    # Pass 1: let the anonymizer resolve overlaps, then register new values in
    # reading order so the first person in the text becomes <PERSON_1>.
    resolved = ANONYMIZER.anonymize(
        text=text,
        analyzer_results=results,
        operators={"DEFAULT": OperatorConfig("custom", {"lambda": lambda x: x})},
    )
    for item in sorted(resolved.items, key=lambda i: i.start):
        bucket = CODEBOOK.setdefault(item.entity_type, {})
        if item.text in bucket:
            continue
        if item.entity_type == "PERSON":
            shared = person_tag_for(item.text, bucket)
        else:
            # Same number or IBAN in another spelling ("LB62 0999" / "lb620999").
            key = re.sub(r"[\s-]", "", item.text).upper()
            shared = next((t for v, t in bucket.items() if re.sub(r"[\s-]", "", v).upper() == key), None)
        if shared:
            bucket[item.text] = shared  # "Rami" and "Rami Haddad" are one person
        else:
            # Numbers are never reused, not even after "Forget all" or a restart,
            # so an old placeholder can't restore to a different value.
            bucket[item.text] = f"<{item.entity_type}_{next_number(item.entity_type)}>"

    if CODEBOOK.get("PERSON"):
        split_shared_names(CODEBOOK["PERSON"], lambda: f"<PERSON_{next_number('PERSON')}>")

    # Pass 2: replace using the codebook.
    anonymized = ANONYMIZER.anonymize(
        text=text,
        analyzer_results=results,
        operators={"DEFAULT": OperatorConfig("entity_counter", {"entity_mapping": CODEBOOK})},
    )

    counts = {}
    for item in anonymized.items:
        counts[item.entity_type] = counts.get(item.entity_type, 0) + 1
    new_values = sum(len(v) for v in CODEBOOK.values()) - before
    ordered = sorted(resolved.items, key=lambda i: i.start)
    values = [(item.text, CODEBOOK[item.entity_type][item.text]) for item in ordered]
    types = [item.entity_type for item in ordered]
    return anonymized.text, counts, values, new_values, types


def split_at_lines(text, results):
    from presidio_analyzer import RecognizerResult as RR

    out = []
    for r in results:
        if r.entity_type not in ("PERSON", "LOCATION", "NRP") or "\n" not in text[r.start:r.end]:
            out.append(r)
            continue
        for m in re.finditer(r"[^\n]+", text[r.start:r.end]):
            piece = m.group(0)
            if len(piece.strip()) > 1:
                s = r.start + m.start() + len(piece) - len(piece.lstrip())
                out.append(RR(r.entity_type, s, s + len(piece.strip()), r.score))
    return out


def summarize_detections(values, types):
    """One row per distinct value for the panel's review list, in reading order.

    Real values are included: this goes only to the panel (an app-only tool
    result), never into anything Claude reads.
    """
    rows = {}
    for (value, tag), etype in zip(values, types):
        k = _key(value)
        if k not in rows:
            rows[k] = {"value": re.sub(r"\s+", " ", value).strip(), "tag": tag, "type": etype, "count": 0}
        rows[k]["count"] += 1
    return list(rows.values())


TAG_RE = re.compile(r"<([A-Z_]+)_(\d+)>")


def op_restore(req):
    text = req.get("text") or ""
    # When several spellings share a tag ("Rami", "Rami Haddad"), restore the longest.
    reverse = {}
    for values in [*CODEBOOK.values(), *RETIRED]:
        for value, tag in values.items():
            if len(value) > len(reverse.get(tag, "")):
                reverse[tag] = value
    unresolved = []

    def swap(m):
        tag = m.group(0)
        if tag in reverse:
            return reverse[tag]
        unresolved.append(tag)
        return tag

    restored = TAG_RE.sub(swap, text)
    return {"restored": restored, "unresolved": sorted(set(unresolved))}


def op_stats(_req):
    return {
        "values_held": sum(len(set(v.values())) for v in CODEBOOK.values()),
        "by_type": {k: len(v) for k, v in CODEBOOK.items()},
    }


def open_doc(req):
    """A redacted document. For Claude (require_verified) it must have passed the
    check, and the user must have pressed Send."""
    doc = DOCS.get(req.get("doc_id"))
    if not doc:
        raise SafeError("That redacted document is no longer available (copies are kept for 24 hours, or until Forget all). Redact the file again.")
    if req.get("require_verified"):
        if not doc["verified"]:
            raise SafeError("This document did not pass the redaction check, so it cannot be read. "
                            "Ask the user to send it as text from the panel instead.")
        if doc.get("sent") is not True:
            raise SafeError("The user has not sent this document yet. Ask them to press Send in the redaction panel.")
    return doc


def op_doc_page(req):
    from pdf_redact import render_page

    doc = open_doc(req)
    if doc.get("kind", "pdf") != "pdf":
        raise SafeError("This document is a Word file and has no page pictures.")
    n = int(req.get("page", 1))
    png, _ = render_page(doc["pdf"], n, int(req.get("dpi", 110)))
    # Page text comes from the masked original, so every placeholder is present
    # even where a box was too small to print it.
    text = doc["masked_pages"][n - 1] if n - 1 < len(doc["masked_pages"]) else ""
    return {"png_b64": base64.b64encode(png).decode(), "text": text, "pages": doc["pages"], "name": doc["name"]}


def op_doc_info(req):
    doc = open_doc(req)
    kind = doc.get("kind", "pdf")
    return {"name": doc["name"], "kind": kind, "verified": doc["verified"],
            "pages": doc["pages"] if kind == "pdf" else 0,
            "last_paragraph": doc["paragraphs"][-1][0] if kind == "docx" and doc["paragraphs"] else 0}


DOC_TEXT_CHARS = 40_000


def op_doc_text(req):
    """Numbered paragraphs of a redacted Word file, from start, as many as fit."""
    doc = open_doc(req)
    if doc.get("kind") != "docx":
        raise SafeError("This document is not a Word file.")
    start = max(1, int(req.get("start") or 1))
    out, size, following = [], 0, None
    for n, line in zip([p[0] for p in doc["paragraphs"] if p[0] >= start], word_lines(doc, start, limit=True)):
        if out and size + len(line) > DOC_TEXT_CHARS:
            following = n
            break
        out.append(line)
        size += len(line)
    if following is None:
        out += doc["graphics"]
    return {"name": doc["name"], "text": "\n".join(out), "next": following}


def op_doc_sent(req):
    """The user pressed Send (or sending failed): only then can Claude read it."""
    doc = open_doc({"doc_id": req.get("doc_id")})
    if not doc["verified"]:
        raise SafeError("This document did not pass the redaction check, so it can't be sent.")
    DOCS.set_sent(req["doc_id"], bool(req.get("sent", True)))
    return {"sent": bool(req.get("sent", True))}


def save_folders():
    custom = os.environ.get("REDACTOR_SAVE_DIR")
    if custom:
        return [custom]
    home = os.path.expanduser("~")
    return [os.path.join(home, "Documents", "LLM-Redact"), os.path.join(home, "LLM-Redact")]


def op_doc_save(req):
    """Save the redacted copy for the user. Never overwrites a file. The path goes to the panel only."""
    doc = open_doc({"doc_id": req.get("doc_id")})
    if not doc["verified"]:
        raise SafeError("This document did not pass the redaction check, so it can't be saved.")
    stem, ext = os.path.splitext(doc["name"])
    for folder in save_folders():
        try:
            os.makedirs(folder, exist_ok=True)
            for n in range(1, 1000):
                path = os.path.join(folder, f"{stem}{'' if n == 1 else ' ' + str(n)}{ext}")
                try:
                    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                except FileExistsError:
                    continue
                with os.fdopen(fd, "wb") as f:
                    f.write(doc[doc.get("kind", "pdf")])
                return {"path": path}
        except OSError:
            continue
    raise SafeError("The file couldn't be saved. Check that Claude may use your Documents folder "
                    "(System Settings, Privacy & Security, Files and Folders).")


def features():
    from models import STATUS
    from pdf_redact import ocr_available

    return {"ocr": ocr_available(), "gliner": STATUS["gliner"], "arabic": STATUS["arabic"]}


def op_reset(_req):
    from pdf_redact import clear_ocr_cache

    CODEBOOK.clear()
    RETIRED.clear()
    DOC_NUMBERS.clear()
    clear_ocr_cache()
    DOCS.clear()
    return {"values_held": 0}


OPS = {
    "ping": lambda r: {"ready": True, "default_entities": DEFAULT_ENTITIES, "optional_entities": OPTIONAL_ENTITIES,
                       "features": features()},
    "redact": op_redact,
    "restore": op_restore,
    "stats": op_stats,
    "reset": op_reset,
    "doc_page": op_doc_page,
    "doc_info": op_doc_info,
    "doc_text": op_doc_text,
    "doc_sent": op_doc_sent,
    "doc_save": op_doc_save,
}


def send(obj):
    _PROTOCOL_OUT.write(json.dumps(obj, ensure_ascii=False) + "\n")
    _PROTOCOL_OUT.flush()


def main():
    send({"event": "ready"})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req_id = None
        try:
            req = json.loads(line)
            req_id = req.get("id")
            op = OPS.get(req.get("op"))
            if not op:
                raise SafeError("Unknown request.")
            send({"id": req_id, "ok": True, "result": op(req)})
        except Exception as e:  # report, never crash the worker
            # Only our own wording is passed on. A library's message can quote the document.
            safe = isinstance(e, SafeError)
            log(f"request failed: {describe(e)}")
            send({"id": req_id, "ok": False, "error": str(e) if safe else f"Something went wrong on your computer ({type(e).__name__})."})


if __name__ == "__main__":
    main()
