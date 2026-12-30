# LLM-Redact: private redaction for Claude Desktop

A redaction panel inside your Claude Desktop chat. Paste text or drop a file, and it's redacted on your Mac with [Microsoft Presidio](https://microsoft.github.io/presidio/) before anything reaches Claude. PDFs and Word files are redacted in place, keeping their layout. Claude's replies can be turned back into real names inside the panel, without that ever going back to Claude.

Tuned for Lebanese and Gulf work: Lebanese and Arab names, Lebanese and Gulf phone formats, IBANs in any spelling, and LBP/USD amounts left readable.

## How it works

![How LLM-Redact works: your document is redacted on your Mac, Claude sees only placeholders, and its reply is restored locally](docs/how-it-works.svg)

- Claude sees only placeholders like `<PERSON_1>` and `<IBAN_CODE_1>`. The codebook stays in memory on your Mac. The real file name is never sent either: Claude sees "Document 1".
- Claude can call only two tools: one opens the panel, one reads a PDF or Word file that passed the check and that you sent. Until you press **Send**, it refuses. Redacting and restoring are panel-only.
- Everything runs locally as a child process of Claude Desktop. No network port is opened and no internet connection is made while redacting.

## Install

**Prerequisites:** Python 3.10 to 3.13 (not 3.14 yet) and Node.js 20+. With Homebrew: `brew install python@3.12 node`.

```
cd ~/Applications
git clone https://github.com/Loaded-16/LLM-Redact.git
cd LLM-Redact
bash setup.sh
```

Setup installs Presidio, the English model (about 600 MB) and the [GLiNER](https://github.com/urchade/GLiNER) PII model for names ([knowledgator/gliner-pii-base-v1.0](https://huggingface.co/knowledgator/gliner-pii-base-v1.0), about 1.5 GB with PyTorch), runs a self-check, and asks before adding the server to Claude Desktop's config (backed up first). Then quit Claude Desktop with **Cmd+Q** and reopen it.

Keep the folder somewhere permanent. If you move it, run `bash setup.sh` again.

### AI models and add-ons

GLiNER is installed and used for names by default. It's better than spaCy with unusual and non-English names and gives fewer false hits. Add flags to the setup command to change this or add more. They're remembered on later runs.

| Flag | What it does | Download |
|---|---|---|
| `--no-gliner` | Skips GLiNER and uses spaCy only for names (`--gliner` turns it back on) | saves ~1.5 GB |
| `--arabic` | [OpenMed Arabic PII](https://huggingface.co/OpenMed/OpenMed-PII-Arabic-BigMed-Large-560M-v1) model for Arabic-script names, addresses and IDs | ~3 GB |
| `--ocr` | Redacts scanned PDFs with RapidOCR | ~80 MB |
| `--basic` | Switches OCR and Arabic off | |

Example: `bash setup.sh --ocr`. Models download once during setup and then load offline only. The Lebanese name list, IBAN, account and amount rules stay active on top of either model. If a model fails to load, the redactor keeps working without it (GLiNER falls back to spaCy), and the panel's status pill shows which engines are active (for example "Presidio ready · local · GLiNER · OCR").

**Status:** GLiNER passes the self-check on macOS, and its accuracy against spaCy is still being compared. The Arabic model is only tested with a stand-in so far, so the self-check after `--arabic` confirms whether it loads.

## Use

1. In a new chat, ask Claude to **"open the redaction panel"**.
2. Paste text or drop a file (PDF, Word, PowerPoint, Excel or text, up to 10 MB). Never drag files into the chat box itself.
3. Optionally, under **What to hide**, add words to always hide, switch on places/dates/links, remove pictures from PDFs and Word files, or **flatten PDF pages** into pictures for the safest output.
4. Press **Redact**, then **Review what's hidden**: untick false hits, add misses, and press **Apply changes**. Sending is blocked until you do. If you edited the result by hand, applying starts again from the original, so the panel asks first. What you untick stays visible in that item only: the next one hides it again. Words you add stay hidden in every item until **Forget all**.
5. Check the result and press **Send to chat** (or **Send redacted PDF / Word file to chat**). **Save redacted copy** keeps the redacted file in `Documents/LLM-Redact`.
6. Paste Claude's reply into **Restore Claude's reply** to see the real names.

If you leave the chat and come back, the panel picks up where it left off, including changes you hadn't applied. This is kept in memory only, for the last 8 panels, and is gone after **Forget all** or when Claude Desktop quits. A file you added but didn't redact yet has to be added again.

The same value keeps the same placeholder until Claude Desktop quits. **Forget all** clears the codebook and cached files. Placeholder numbers are never used twice, not even after a restart, so an old chat can't be restored to the wrong person. Only the counts are saved, in `~/Library/Application Support/LLM-Redact`.

### Word files

- Styles, tables, numbering, headers, footers, notes, comments and tracked changes stay. A name Word has cut into pieces is still found.
- Claude reads the text as numbered paragraphs, with tracked changes, comments and hidden text spelled out. It doesn't receive the file or its pictures.
- Always removed: embedded files (the panel lists them), macros, hidden form data, link addresses, document properties, template paths and the file's own name. Author names become "Author 1", "Author 2".
- After redacting, the file is reopened and every part is searched for every detected value. Any match blocks the file, and only the text version is offered.

## What it detects

Names (English model or GLiNER, plus ~450 Lebanese/Arab first names in Latin and 140 in Arabic script), Lebanese and Gulf phone numbers, IBANs (checksum-verified), account, passport and ID numbers that follow a label or sit in a labelled table column, long ID-like numbers, emails, card numbers, IP addresses, and your own words. Places, dates, nationalities and links are optional.

Left alone on purpose: currency amounts, short numbers in table cells, dates, years and short references.

## Limits

- Detection isn't perfect. Always check the preview before sending.
- Without `--arabic`, Arabic-script surnames aren't caught. Add them under "Always hide these words".
- Unlabelled account numbers of 10 digits or fewer in a table cell aren't hidden.
- Text inside images (logos, signatures, screenshots) isn't hidden. Use "Remove photos and images".
- Text on a PDF layer that is switched off isn't shown to Claude, but stays inside the cached file unless you flatten it.
- PowerPoint and Excel files come out as text only, without their layout. Comments, charts and SmartArt aren't included.
- The check finds what was *detected*. A name nobody detected stays, so read the preview.
- Text inside Word pictures isn't checked. Claude never receives them, but they stay in the saved copy unless you remove them.
- Automatic clause numbers (1.1, (a)) are drawn by Word and aren't in the text Claude reads.
- Word's "Strict" format, password-protected files and old `.doc` files can't be redacted in place.
- Every redacted PDF is re-read before it can be sent. If a detected value is still readable, only the text version is offered.
- Redacted PDFs and Word files (never originals) are cached in `~/Library/Caches/presidio-redactor` for up to 24 hours.
- About 100 pages per redaction.

## Update and remove

```
git pull && bash setup.sh     # update (installs GLiNER unless you chose --no-gliner), then restart Claude Desktop
bash uninstall.sh             # remove, then restart Claude Desktop and delete the folder
```

## Troubleshooting

- **No panel:** quit Claude Desktop with Cmd+Q and reopen. Check **Settings ▸ Developer** shows `presidio-redactor` running.
- **"Presidio not running" or an add-on missing from the status pill:** run `bash setup.sh` again (with the add-on's flag). The self-check says what failed.
- **"This PDF is scanned":** run `bash setup.sh --ocr`.
- **Logs:** `~/Library/Logs/Claude/mcp-server-presidio-redactor.log`

## Development

```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt reportlab
.venv/bin/python -m spacy download en_core_web_lg
npm install
npm run build          # rebuilds dist/ from src/ (commit dist/ too)
npm run test:worker
npm run test:server
npm run test:ui        # needs Chromium; set CHROME_PATH
```

The Word tests are in `tests/test_docx.py`. The GLiNER and Arabic tests use stand-in models, so no download is needed. Model code lives in `worker/models.py`.

## Credits and licence

Built on [Presidio](https://github.com/microsoft/presidio), [spaCy](https://spacy.io), the [MCP Apps SDK](https://github.com/modelcontextprotocol/ext-apps) (all MIT) and [PyMuPDF](https://pymupdf.readthedocs.io) (AGPL-3.0). Add-ons: RapidOCR, GLiNER and OpenMed Arabic PII (Apache-2.0). Check each model's licence before using it at work.

Because of PyMuPDF's AGPL licence, keep this repository private or release it under the AGPL if you share it.

Author: Jad Chidiac. Personal project, not affiliated with Microsoft or Anthropic.
