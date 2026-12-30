import {
  App,
  applyDocumentTheme,
  applyHostFonts,
  applyHostStyleVariables,
} from "@modelcontextprotocol/ext-apps";

const LABELS = {
  PERSON: "People's names",
  EMAIL_ADDRESS: "Emails",
  PHONE_NUMBER: "Phone numbers",
  LB_PHONE: "Lebanese numbers",
  CREDIT_CARD: "Card numbers",
  IBAN_CODE: "IBANs",
  IP_ADDRESS: "IP addresses",
  BANK_ACCOUNT: "Bank accounts",
  LONG_NUMBER: "Long numbers (IDs)",
  LOCATION: "Places",
  DATE_TIME: "Dates and times",
  NRP: "Nationalities, religions",
  URL: "Links",
  CUSTOM: "Your words",
};
const DEFAULTS = ["PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "LB_PHONE", "CREDIT_CARD", "IBAN_CODE", "BANK_ACCOUNT", "LONG_NUMBER", "IP_ADDRESS"];
const OPTIONAL = ["LOCATION", "DATE_TIME", "NRP", "URL"];
const MAX_BYTES = 10 * 1024 * 1024;
const CHUNK = 1_500_000; // base64 characters per upload_chunk call
const pdfMessage = (d) =>
  `I've redacted a PDF on my computer: "${d.name}", ${d.pages} page${d.pages === 1 ? "" : "s"}, document id ${d.doc_id}. ` +
  "Please read it with the read_redacted_document tool. Placeholders like <PERSON_1> stand for hidden details: " +
  "keep them exactly as written and don't guess what they are.";
const docxMessage = (d) =>
  `I've redacted a Word file on my computer: "${d.name}", document id ${d.doc_id}. ` +
  "Please read it with the read_redacted_document tool. Placeholders like <PERSON_1> stand for hidden details: " +
  "keep them exactly as written and don't guess what they are.";
const SEND_HEADER =
  "Here is the content, redacted on my computer. Placeholders like <PERSON_1> stand for hidden " +
  "details: keep them exactly as written and don't guess what they are.\n\n";

const $ = (id) => document.getElementById(id);
let file = null; // { name, b64 }
let lastInput = null; // what was redacted last, so the review can re-run it
// keep: unticked, visible in the current item only. add: extra words to hide, for every item.
const review = { keep: new Set(), add: new Set() };
let dirty = false; // review or settings changed since the result on screen was made
let shown = ""; // the result as it came back, to notice edits made by hand
let discardOk = false; // the user confirmed losing those edits
let panelId = null; // names this panel in the server's memory, see saveState
let gotPanelId;
const panelIdReady = new Promise((r) => (gotPanelId = r));
let result = null; // the last answer from redact_content, as shown in step 2
let busy = false; // a redaction or a send is running
let sendOk = false; // the result on screen passed its checks
let pdf = null; // { doc_id, name, pages, verified, page }
let docx = null; // { doc_id, name, verified, preview, removed... }
let ready = false;

// ---------- host connection ----------

const app = new App({ name: "Presidio Redactor", version: "1.0.0" }, {}, { autoResize: true });

function applyContext(ctx) {
  if (!ctx) return;
  if (ctx.theme) applyDocumentTheme(ctx.theme);
  if (ctx.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
  if (ctx.styles?.css?.fonts) applyHostFonts(ctx.styles.css.fonts);
}
app.onhostcontextchanged = (ctx) => applyContext({ ...app.getHostContext(), ...ctx });
app.ontoolresult = (res) => {
  panelId = res?.structuredContent?.panel_id ?? res?._meta?.panel_id ?? null;
  gotPanelId();
};
app.onteardown = async () => {
  saveState();
  return {};
};

async function call(name, args = {}) {
  const res = await app.callServerTool({ name, arguments: args });
  const data = res.structuredContent ?? {};
  if (res.isError) {
    const text = data.error || res.content?.find((c) => c.type === "text")?.text || "Something went wrong.";
    throw new Error(text.replace(/^Error:\s*/, ""));
  }
  return data;
}

// ---------- pick up where it left off ----------
// Claude drops this page when the user leaves the chat and loads an empty one
// when they come back. What is on screen is kept by the local server, in memory.

const SETTINGS = ["removeImages", "flatten"];
let saving = false; // off until the earlier contents are back, so an empty page can't replace them
let saveTimer = null;
let lastSaved = "";
let epoch; // the server's value since the last "Forget all"

function snapshot() {
  return JSON.stringify({
    input: $("input").value,
    terms: $("terms").value,
    entities: selectedEntities(),
    settings: SETTINGS.map((id) => $(id).checked),
    add: [...review.add],
    keep: [...review.keep],
    addTerm: $("addTerm").value,
    last: lastInput && (lastInput.file ? { name: lastInput.file.name, label: lastInput.file.label } : { text: lastInput.text }),
    fileShown: !!file && file === lastInput?.file,
    result: lastInput ? result : null,
    masked: $("masked").value,
    shown,
    dirty,
    page: pdf?.page ?? 1,
    reply: $("reply").value,
    note: lastInput && $("sendMsg").classList.contains("ok") ? $("sendMsg").textContent : "",
  });
}

async function saveState() {
  clearTimeout(saveTimer);
  saveTimer = null;
  if (!saving || !panelId) return;
  const state = snapshot();
  if (state === lastSaved) return;
  lastSaved = state;
  try {
    const r = await call("save_panel_state", { panel_id: panelId, state, epoch });
    if (r.forgotten && saving) await forgetHere();
  } catch {
    lastSaved = "";
  }
}

// "Forget all" was pressed in another panel: clear this one too. Returns true if so.
async function forgetHere() {
  const s = await call("redactor_status").catch(() => null);
  if (!s?.epoch || s.epoch === epoch) return false;
  epoch = s.epoch;
  emptyPanel();
  setHeld(s.values_held ?? 0);
  setMsg("redactMsg", "Forget all was pressed in another panel, so this one was cleared too.", "err");
  return true;
}

function emptyPanel() {
  clearTimeout(saveTimer);
  saveTimer = null;
  review.keep.clear();
  review.add.clear();
  $("addTerm").value = "";
  if (file?.stored) clearFile(); // only the server had it, and it is gone
  clearResult(); // its placeholders can't be restored any more
  refreshActions();
  clearTimeout(saveTimer);
  saveTimer = null;
  lastSaved = snapshot(); // nothing goes back into memory until the user changes something
}

function saveSoon() {
  if (saving && !saveTimer) saveTimer = setTimeout(saveState, 250);
}

async function bringBack() {
  // The host hands over the id right after the panel loads. Hosts that don't: start empty.
  await Promise.race([panelIdReady, new Promise((r) => setTimeout(r, 3000))]);
  if (!panelId) return;
  let back = null;
  try {
    back = await call("load_panel_state", { panel_id: panelId });
  } catch {
    /* start empty */
  }
  if (back && !back.known) {
    setMsg("redactMsg", "This panel starts empty: what it held is no longer in memory. That happens after Claude is restarted, or after 8 newer panels.");
  }
  const untouched = !file && !lastInput && !$("input").value;
  if (back?.state && untouched) {
    try {
      restoreState(JSON.parse(back.state));
    } catch {
      clearResult();
      review.keep.clear();
    }
  }
  saving = true;
  if (!untouched) saveSoon();
}

function restoreState(s) {
  $("input").value = s.input;
  $("terms").value = s.terms;
  for (const cb of $("opts").querySelectorAll("input")) cb.checked = s.entities.includes(cb.value);
  SETTINGS.forEach((id, i) => { $(id).checked = !!s.settings[i]; });
  s.add.forEach((v) => review.add.add(v));
  $("reply").value = s.reply;
  if (s.last && s.result) {
    s.keep.forEach((v) => review.keep.add(v));
    // The file itself stays with the server, which runs it again on Apply.
    lastInput = "text" in s.last ? { text: s.last.text } : { file: { name: s.last.name, label: s.last.label, stored: true } };
    dirty = s.dirty;
    showResult(s.result, s.page);
    $("masked").value = s.masked;
    shown = s.shown;
    if (s.fileShown) showFile(lastInput.file);
    $("addTerm").value = s.addTerm;
    setMsg("sendMsg", s.note, s.note ? "ok" : "");
    setMsg("redactMsg", "This is where you left off.", "ok");
  }
  updateRedactButton();
  refreshActions();
  lastSaved = snapshot();
}

// ---------- UI helpers ----------

function setMsg(id, text, kind = "") {
  const el = $(id);
  el.textContent = text;
  el.className = "msg" + (kind ? " " + kind : "");
}

function setStatus(text, kind = "") {
  const el = $("status");
  el.textContent = text;
  el.className = "pill" + (kind ? " " + kind : "");
}

function setHeld(n) {
  $("held").textContent = `Codebook: ${n} hidden value${n === 1 ? "" : "s"} in memory`;
  // Restore and the codebook only matter once something has been hidden.
  if (n > 0) {
    $("restoreStep").classList.remove("hidden");
    $("foot").classList.remove("hidden");
  }
}

function updateRedactButton() {
  $("redact").disabled = busy || !ready || (!file && !$("input").value.trim());
}

async function copy(text, msgId) {
  try {
    await navigator.clipboard.writeText(text);
    setMsg(msgId, "Copied.", "ok");
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    setMsg(msgId, ok ? "Copied." : "Copy is blocked here. Select the text and copy it manually.", ok ? "ok" : "err");
  }
}

function buildOptions() {
  const box = $("opts");
  for (const key of [...DEFAULTS, ...OPTIONAL]) {
    const label = document.createElement("label");
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.value = key;
    cb.checked = DEFAULTS.includes(key);
    label.append(cb, " " + LABELS[key]);
    box.appendChild(label);
  }
}

function selectedEntities() {
  return [...$("opts").querySelectorAll("input:checked")].map((c) => c.value);
}

function customTerms() {
  return $("terms").value.split(",").map((t) => t.trim()).filter(Boolean);
}

function toBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + step));
  }
  return btoa(binary);
}

async function takeFile(f) {
  if (!f) return;
  if (f.size > MAX_BYTES) {
    setMsg("redactMsg", "That file is larger than 10 MB.", "err");
    return;
  }
  showFile({ name: f.name, label: `${f.name} · ${(f.size / 1024).toFixed(0)} KB`, b64: toBase64(await f.arrayBuffer()) });
  setMsg("redactMsg", "");
}

function showFile(f) {
  file = f;
  $("fileName").textContent = f.label;
  $("fileRow").classList.add("show");
  updateRedactButton();
}

function clearFile() {
  file = null;
  $("picker").value = "";
  $("fileRow").classList.remove("show");
  updateRedactButton();
}

// ---------- actions ----------

// Nothing may leave the panel, by any button, while a change is waiting to be applied.
function blocked() {
  return busy || dirty || !!$("addTerm").value.trim();
}

function refreshActions() {
  const pending = dirty || !!$("addTerm").value.trim();
  $("send").disabled = blocked() || !sendOk;
  for (const id of ["sendText", "copyMasked", "saveCopy"]) $(id).disabled = blocked();
  $("apply").disabled = busy || !pending;
  $("reviewBox").inert = busy;
  $("pendingMsg").classList.toggle("hidden", !pending);
  if (pending) $("reviewBox").open = true; // the Apply button lives there
  saveSoon();
}

function markChanged() {
  dirty = true;
  refreshActions();
  saveState(); // right away: a change that waits for Apply must not get lost
}

// A new run rebuilds the result from the original, so what was deleted by hand
// comes back. Ask for a second click before that happens.
function handEdited() {
  return !!lastInput && !$("textBox").classList.contains("hidden") && $("masked").value !== shown;
}

function confirmDiscard(button, msgId) {
  if (!handEdited() || discardOk) return true;
  discardOk = true;
  $(button).textContent = "Click again to discard my edits";
  setMsg(msgId, "You edited the result by hand. Running again starts from the original, so anything you deleted comes back. " +
    'To keep it hidden, add it under "Hide something it missed" first.', "err");
  return false;
}

function resetDiscard() {
  discardOk = false;
  $("apply").textContent = "Apply changes";
  $("redact").textContent = "Redact";
}

const sameWord = (a, b) => a.toLowerCase() === b.toLowerCase();

// Take the previous item off the screen, so it can't be sent by mistake for the new one.
function clearResult() {
  lastInput = pdf = docx = result = null;
  sendOk = dirty = false;
  shown = "";
  $("masked").value = $("docText").value = "";
  $("pageImg").removeAttribute("src");
  $("reviewStep").classList.add("hidden");
}

// The Redact button: a new item, so nothing the user unticked earlier carries over.
async function redactNew() {
  if (busy) return;
  const input = file ? { file } : { text: $("input").value };
  const same = lastInput && (file ? lastInput.file === file : lastInput.text === input.text);
  if (same && !confirmDiscard("redact", "redactMsg")) return;
  if ($("addTerm").value.trim()) addMissed();
  clearResult();
  review.keep.clear();
  await redact(input);
}

async function redact(input) {
  const discarded = discardOk && handEdited();
  resetDiscard();
  busy = true;
  refreshActions();
  $("redact").disabled = true;
  setMsg("redactMsg", "Redacting on your computer…");
  await saveState(); // before the server swaps the file it keeps for this panel
  try {
    const args = {
      entities: selectedEntities(),
      // Unticking in the review wins over the "always hide" box.
      custom_terms: [...new Set([...customTerms(), ...review.add])]
        .filter((t) => ![...review.keep].some((k) => sameWord(k, t))),
      keep: [...review.keep],
      remove_images: $("removeImages").checked,
      flatten: $("flatten").checked,
    };
    if (panelId) args.panel_id = panelId;
    if (epoch) args.epoch = epoch;
    if (input.file?.stored) {
      args.reuse_file = true;
    } else if (input.file) {
      const file = input.file;
      // Send the file in chunks: one stdio message is capped at 10 MB.
      const uploadId = newId();
      const total = Math.max(1, Math.ceil(file.b64.length / CHUNK));
      for (let i = 0; i < total; i++) {
        if (total > 1) setMsg("redactMsg", `Reading file… ${Math.round((i / total) * 100)}%`);
        await call("upload_chunk", {
          upload_id: uploadId, index: i, total, data: file.b64.slice(i * CHUNK, (i + 1) * CHUNK),
        });
      }
      setMsg("redactMsg", "Redacting on your computer… long documents can take up to a minute.");
      Object.assign(args, { file_name: file.name, upload_id: uploadId });
    } else {
      args.text = input.text;
    }
    const r = await call("redact_content", args);
    lastInput = input;
    dirty = false;
    showResult(r);
    setMsg("redactMsg", `Done. ${r.total} item${r.total === 1 ? "" : "s"} hidden from ${r.source}.`, "ok");
    setMsg("sendMsg", discarded ? "Your edits by hand were discarded. Check the result again before you send it." : "", discarded ? "err" : "");
    refreshHeld();
    $("masked").focus();
  } catch (e) {
    if (!(await forgetHere())) setMsg("redactMsg", e.message, "err");
  } finally {
    busy = false;
    updateRedactButton();
    refreshActions();
    saveState();
  }
}

function showResult(r, page = 1) {
  result = r;
  $("masked").value = r.masked;
  shown = $("masked").value;
  renderReview(r.detections || []);
  const chips = $("chips");
  chips.innerHTML = "";
  const entries = Object.entries(r.counts || {});
  if (!entries.length) {
    const c = document.createElement("span");
    c.className = "chip";
    c.textContent = "Nothing detected. Check carefully before sending.";
    chips.appendChild(c);
  }
  for (const [type, n] of entries) {
    const c = document.createElement("span");
    c.className = "chip";
    c.textContent = `${LABELS[type] || type}: ${n}`;
    chips.appendChild(c);
  }
  showPdf(r.pdf || null, page);
  showDocx(r.docx || null, r.text_ok !== false);
  $("reviewStep").classList.remove("hidden");
}

// ---------- review: untick false hits, add misses, re-run ----------

function renderReview(rows) {
  const list = $("reviewList");
  list.innerHTML = "";
  const all = [...rows];
  for (const v of review.add) {
    if (![...review.keep].some((k) => sameWord(k, v)) && !rows.some((r) => sameWord(r.value, v))) all.push({ value: v, type: "CUSTOM", tag: "", count: 0, pending: true });
  }
  for (const v of review.keep) {
    if (!rows.some((r) => r.value.toLowerCase() === v.toLowerCase())) all.push({ value: v, type: "", tag: "", count: 0, kept: true });
  }
  $("reviewSummary").textContent = `Review what's hidden (${rows.length})`;
  for (const row of all) {
    const label = document.createElement("label");
    const cb = document.createElement("input");
    cb.type = "checkbox";
    // A tick taken away but not applied yet is still off after a reload.
    cb.checked = !row.kept && ![...review.keep].some((k) => sameWord(k, row.value));
    const val = document.createElement("span");
    val.className = "val" + (cb.checked ? "" : " off") + (row.pending ? " added" : "");
    val.textContent = row.value;
    val.title = row.value;
    const meta = document.createElement("span");
    meta.className = "meta";
    meta.textContent = row.kept ? "kept visible" : row.pending ? (dirty ? "will be added" : "not found in this item") :
      `${LABELS[row.type] || row.type} · ${row.tag}${row.count > 1 ? ` · ×${row.count}` : ""}`;
    cb.addEventListener("change", () => {
      const key = row.value;
      if (row.pending) {
        if (!cb.checked) review.add.delete(key);
      } else if (cb.checked) {
        review.keep.delete(key);
      } else {
        review.keep.add(key);
      }
      val.classList.toggle("off", !cb.checked);
      markChanged();
    });
    label.append(cb, val, meta);
    list.appendChild(label);
  }
  if (!all.length) {
    const empty = document.createElement("p");
    empty.className = "hint";
    empty.style.padding = "8px";
    empty.textContent = "Nothing detected. Add anything that should be hidden below.";
    list.appendChild(empty);
  }
}

function addMissed() {
  const v = $("addTerm").value.trim();
  if (!v) return;
  review.add.add(v);
  for (const k of [...review.keep]) if (sameWord(k, v)) review.keep.delete(k);
  $("addTerm").value = "";
  markChanged();
  const label = document.createElement("label");
  const cb = document.createElement("input");
  cb.type = "checkbox";
  cb.checked = true;
  cb.addEventListener("change", () => { if (!cb.checked) review.add.delete(v); else review.add.add(v); markChanged(); });
  const val = document.createElement("span");
  val.className = "val added";
  val.textContent = v;
  const meta = document.createElement("span");
  meta.className = "meta";
  meta.textContent = "will be added";
  label.append(cb, val, meta);
  $("reviewList").prepend(label);
}

async function applyReview() {
  if (!lastInput || busy) return;
  if (!confirmDiscard("apply", "sendMsg")) return;
  if ($("addTerm").value.trim()) addMissed(); // typed, but Add wasn't pressed
  await redact(lastInput); // the item on screen, even if another one is already waiting in step 1
}

// ---------- PDF preview ----------

function showPdf(info, page = 1) {
  pdf = info ? { ...info, page: 1 } : null;
  $("pdfBox").classList.toggle("hidden", !pdf);
  $("textBox").classList.toggle("hidden", !!pdf);
  $("sendText").classList.toggle("hidden", !pdf);
  $("copyMasked").classList.remove("hidden");
  if (!pdf) {
    $("send").textContent = "Send to chat";
    sendOk = true;
    return;
  }
  const warn = $("pdfWarn");
  if (!pdf.verified) {
    warn.textContent = `${pdf.leak_count || "Some"} detected value(s) could not be removed from the PDF layout. ` +
      "Sending the PDF is blocked. Send as text instead.";
    warn.classList.remove("hidden");
  } else {
    warn.classList.add("hidden");
  }
  sendOk = !!pdf.verified;
  $("send").textContent = "Send redacted PDF to chat";
  loadPage(page);
}

// ---------- Word: the text Claude will read, and what was taken out ----------

function showDocx(info, textOk) {
  docx = info;
  const good = !!docx?.verified;
  $("docBox").classList.toggle("hidden", !good);
  $("docWarn").classList.add("hidden");
  $("saveCopy").classList.toggle("hidden", !(good || pdf?.verified));
  if (!docx) return;
  $("textBox").classList.toggle("hidden", good);
  $("sendText").classList.toggle("hidden", !good || !textOk);
  $("copyMasked").classList.toggle("hidden", good);
  if (!good) {
    const why = docx.reason || `${docx.leak_count || "Some"} detected value(s) could still be found inside the Word file.`;
    $("docWarn").textContent = `${why} The Word file is blocked. ` +
      (textOk ? "You can send the text-only version below." : "The text-only version didn't pass its check either, so nothing can be sent.");
    $("docWarn").classList.remove("hidden");
    $("send").textContent = "Send as text";
    sendOk = textOk;
    return;
  }
  $("docText").value = docx.preview;
  $("send").textContent = "Send redacted Word file to chat";
  sendOk = true;
  const notes = [];
  for (const r of docx.removed) notes.push(`Removed: ${r.what} (${r.name})`);
  if (docx.images) {
    notes.push(docx.images_removed
      ? `${docx.images} picture(s) replaced with grey boxes.`
      : `${docx.images} picture(s) kept in the file. Text inside them wasn't checked. Claude won't receive them.`);
  }
  if (docx.links) notes.push(`${docx.links} link address(es) removed.`);
  if (docx.authors) notes.push(`${docx.authors} author name(s) replaced with "Author 1" and so on.`);
  if (docx.hidden_text) notes.push("The file has hidden text. It is marked [hidden text] above and Claude will see it.");
  $("docNotes").replaceChildren(...notes.map((n) => {
    const li = document.createElement("li");
    li.textContent = n;
    return li;
  }));
}

async function saveCopy() {
  if (blocked()) return;
  const doc = docx?.verified ? docx : pdf;
  if (!doc) return;
  try {
    const r = await call("save_redacted_copy", { doc_id: doc.doc_id });
    setMsg("sendMsg", `Saved on your Mac: ${r.path}`, "ok");
  } catch (e) {
    setMsg("sendMsg", e.message, "err");
  }
}

async function loadPage(n) {
  if (!pdf) return;
  pdf.page = Math.min(Math.max(1, n), pdf.pages);
  $("pageLabel").textContent = `Page ${pdf.page} of ${pdf.pages}`;
  $("prevPage").disabled = pdf.page <= 1;
  $("nextPage").disabled = pdf.page >= pdf.pages;
  try {
    const r = await call("preview_page", { doc_id: pdf.doc_id, page: pdf.page });
    $("pageImg").src = `data:image/png;base64,${r.png_b64}`;
  } catch (e) {
    $("pdfWarn").textContent = e.message;
    $("pdfWarn").classList.remove("hidden");
  }
}

async function send(asText = false) {
  if (blocked()) return;
  const doc = asText ? null : pdf || (docx?.verified ? docx : null);
  const text = doc ? (doc === pdf ? pdfMessage(doc) : docxMessage(doc)) : $("masked").value.trim();
  if (!text) return;
  const caps = app.getHostCapabilities?.() || {};
  if (!caps.message) {
    setMsg("sendMsg", "This version of Claude can't receive messages from the panel. Use Copy and paste it into the chat.", "err");
    return;
  }
  busy = true;
  refreshActions();
  $("redact").disabled = true;
  try {
    if (await forgetHere()) return;
    // Claude's reading tool refuses the document until this moment.
    if (doc) await call("mark_document_sent", { doc_id: doc.doc_id });
    const body = doc ? text : SEND_HEADER + text;
    try {
      const res = await app.sendMessage({ role: "user", content: [{ type: "text", text: body }] });
      if (res?.isError) throw new Error("Claude declined the message.");
    } catch (e) {
      if (doc) await call("mark_document_sent", { doc_id: doc.doc_id, sent: false }).catch(() => {});
      throw e;
    }
    setMsg("sendMsg", "Sent to the chat.", "ok");
  } catch (e) {
    setMsg("sendMsg", `Couldn't send: ${e.message}. Use Copy instead.`, "err");
  } finally {
    busy = false;
    updateRedactButton();
    refreshActions();
  }
}

async function restore() {
  const text = $("reply").value;
  if (!text.trim()) return;
  try {
    const r = await call("restore_content", { text });
    $("restored").value = r.restored;
    $("restoreWrap").classList.remove("hidden");
    if (r.unresolved?.length) {
      setMsg("restoreMsg", `Not found in memory: ${r.unresolved.join(", ")}. They may come from before a reset or a restart.`, "err");
    } else {
      setMsg("restoreMsg", "Restored on your computer. Nothing was sent.", "ok");
    }
  } catch (e) {
    setMsg("restoreMsg", e.message, "err");
  }
}

async function refreshHeld() {
  try {
    const s = await call("redactor_status");
    setHeld(s.values_held ?? 0);
  } catch {
    /* status is best effort */
  }
}

// Two-step confirm: popups like confirm() are usually blocked inside chat panels.
let resetArmed = null;
async function resetCodebook() {
  const btn = $("reset");
  if (!resetArmed) {
    btn.textContent = "Click again to forget everything";
    resetArmed = setTimeout(() => {
      resetArmed = null;
      btn.textContent = "Forget all";
    }, 4000);
    return;
  }
  clearTimeout(resetArmed);
  resetArmed = null;
  btn.textContent = "Forget all";
  const wasSaving = saving;
  saving = false; // a save on its way must not land after the reset
  try {
    ({ epoch } = await call("reset_codebook"));
    emptyPanel();
    setHeld(0);
    $("restoreStep").open = true; // the confirmation lives in the restore step
    setMsg("restoreMsg", "Forgotten. Placeholders already in the chat can no longer be restored.", "ok");
  } catch (e) {
    setMsg("restoreMsg", e.message, "err");
  } finally {
    saving = wasSaving;
  }
}

function newId() {
  if (globalThis.crypto?.randomUUID) return crypto.randomUUID();
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");
}

// ---------- wiring ----------

function wire() {
  buildOptions();
  document.addEventListener("input", saveSoon);
  // These decide what is safe to send, so the last keystroke counts.
  for (const id of ["masked", "addTerm"]) $(id).addEventListener("input", saveState);
  document.addEventListener("click", saveSoon);
  addEventListener("pagehide", saveState);
  document.addEventListener("visibilitychange", () => document.hidden && saveState());
  $("input").addEventListener("input", updateRedactButton);
  $("redact").addEventListener("click", redactNew);
  // Changing what to hide after a result is shown needs a new run too.
  for (const id of ["opts", "terms", "removeImages", "flatten"]) {
    $(id).addEventListener("input", () => { if (lastInput) markChanged(); });
  }
  $("addTerm").addEventListener("input", refreshActions);
  // Another edit after the warning asks again.
  $("masked").addEventListener("input", resetDiscard);
  $("send").addEventListener("click", () => send(false));
  $("saveCopy").addEventListener("click", saveCopy);
  $("sendText").addEventListener("click", () => send(true));
  $("apply").addEventListener("click", applyReview);
  $("addBtn").addEventListener("click", addMissed);
  $("addTerm").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); addMissed(); } });
  $("prevPage").addEventListener("click", () => loadPage(pdf.page - 1));
  $("nextPage").addEventListener("click", () => loadPage(pdf.page + 1));
  $("copyMasked").addEventListener("click", () => { if (!blocked()) copy($("masked").value, "sendMsg"); });
  $("restore").addEventListener("click", restore);
  $("copyRestored").addEventListener("click", () => copy($("restored").value, "restoreMsg"));
  $("reset").addEventListener("click", resetCodebook);
  $("clearFile").addEventListener("click", clearFile);

  const drop = $("drop");
  const picker = $("picker");
  drop.addEventListener("click", () => picker.click());
  drop.addEventListener("keydown", (e) => (e.key === "Enter" || e.key === " ") && picker.click());
  picker.addEventListener("change", () => takeFile(picker.files[0]));
  drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (e) => {
    e.preventDefault();
    drop.classList.remove("over");
    takeFile(e.dataTransfer.files[0]);
  });
}

async function init() {
  wire();
  try {
    await app.connect();
    applyContext(app.getHostContext());
  } catch (e) {
    setStatus("Not connected", "err");
    setMsg("redactMsg", `Couldn't connect to Claude: ${e.message}`, "err");
    return;
  }
  setStatus("Loading language model…");
  try {
    const s = await call("redactor_status");
    ready = true;
    epoch = s.epoch;
    const f = s.features || {};
    const extras = [f.gliner === "on" && "GLiNER", f.arabic === "on" && "Arabic", f.ocr && "OCR"].filter(Boolean);
    setStatus(`Presidio ready · local${extras.length ? " · " + extras.join(" · ") : ""}`, "ok");
    setHeld(s.values_held ?? 0);
    updateRedactButton();
    await bringBack();
  } catch (e) {
    setStatus("Presidio not running", "err");
    setMsg("redactMsg", e.message, "err");
  }
  updateRedactButton();
}

init();
