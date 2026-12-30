// Drives the real panel in headless Chromium, inside a test host built on the
// SDK's AppBridge, wired to the real MCP server. Clicks through the whole flow
// and checks that only redacted text ever reaches the "chat".
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { build } from "esbuild";
import { chromium } from "playwright-core";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readdirSync } from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const SHOTS = process.env.SHOT_DIR || path.join(os.tmpdir(), "redactor-shots");
mkdirSync(SHOTS, { recursive: true });
for (const v of ["REDACTOR_STORE", "REDACTOR_STATE", "REDACTOR_SAVE_DIR"]) process.env[v] = mkdtempSync(path.join(os.tmpdir(), "redactor-ui-"));

let pass = 0;
let fail = 0;
const check = (name, cond, detail = "") => {
  cond ? pass++ : fail++;
  console.log(`${cond ? "PASS" : "FAIL"} ${name}${cond ? "" : `  -> ${typeof detail === "string" ? detail : JSON.stringify(detail).slice(0, 500)}`}`);
};

function findChrome() {
  if (process.env.CHROME_PATH) return process.env.CHROME_PATH;
  const base = process.env.PLAYWRIGHT_BROWSERS_PATH || "/opt/pw-browsers";
  for (const d of readdirSync(base).filter((d) => /^chromium-\d+$/.test(d))) {
    for (const sub of ["chrome-linux64/chrome", "chrome-linux/chrome"]) {
      const p = path.join(base, d, sub);
      if (existsSync(p)) return p;
    }
  }
  return "/usr/bin/google-chrome";
}

function makeDocx(file) {
  execFileSync(path.join(ROOT, ".venv", "bin", "python"), ["-c", `
import docx, io, os, zipfile, sys
d = docx.Document()
d.add_paragraph("Casting call notes. Lead: Maya Fares, reach her agent at maya@talents.me or +961 3 456 789.")
d.add_paragraph("Backup: Omar Nassar. Fee 15 000 000 LBP.")
d.save(sys.argv[1])
z = zipfile.ZipFile(sys.argv[1], "a", zipfile.ZIP_STORED); z.writestr("word/media/pad.bin", os.urandom(6 * 1024 * 1024)); z.close()
`, file]);
}

const SECRETS = [
  "Rami Haddad", "rami.haddad@acme.com", "03 123 456", "Sara Khoury", "Najjar",
  "Maya Fares", "maya@talents.me", "456 789", "Omar Nassar",
  "Maya Joseph", "Karim Aoun", "96171234567", "Lea Antoine", "0012345678901", "Elie Saab", "Nadine Abou Saab", "Beirut",
];

async function main() {
  // Real MCP server
  const transport = new StdioClientTransport({ command: process.execPath, args: [path.join(ROOT, "dist", "server.js")], env: { ...process.env }, stderr: "ignore" });
  const client = new Client({ name: "ui-test-host", version: "1.0.0" });
  await client.connect(transport);
  const { tools } = await client.listTools();
  const appCallable = new Set(tools.filter((t) => (t._meta?.ui?.visibility ?? ["model", "app"]).includes("app")).map((t) => t.name));
  const panelHtml = (await client.readResource({ uri: "ui://presidio-redactor/panel.html" })).contents[0].text;
  const modelReadable = []; // tool `content` blocks + chat messages

  // Host page served from localhost (a secure context, like the desktop app)
  const hostJs = (await build({
    entryPoints: [path.join(ROOT, "tests", "ui", "host.js")], bundle: true, format: "esm", write: false, platform: "browser",
  })).outputFiles[0].text;
  const srv = http.createServer((_q, r) => {
    r.setHeader("content-type", "text/html");
    r.end(`<!doctype html><html><body style="margin:0"><script type="module">${hostJs}</script></body></html>`);
  });
  await new Promise((r) => srv.listen(0, "127.0.0.1", r));
  const url = `http://127.0.0.1:${srv.address().port}/`;

  const browser = await chromium.launch({ executablePath: findChrome() });
  const errors = [];

  async function openPanel(theme, openResult) {
    const page = await browser.newPage({ viewport: { width: 660, height: 1300 } });
    page.on("pageerror", (e) => errors.push(`${theme}: ${e.message}`));
    page.on("console", (m) => m.type() === "error" && errors.push(`${theme}: ${m.text()}`));
    await page.exposeFunction("hostCallTool", async (json) => {
      const params = JSON.parse(json);
      if (!appCallable.has(params.name)) return JSON.stringify({ isError: true, content: [{ type: "text", text: "not app-callable" }] });
      const res = await client.callTool(params, undefined, { timeout: 180000 });
      modelReadable.push(...(res.content || []));
      return JSON.stringify(res);
    });
    await page.goto(url);
    await page.waitForFunction(() => typeof window.startHost === "function");
    const load = () => page.evaluate(([html, t, r]) => window.startHost(html, t, r), [panelHtml, theme, openResult]);
    await load();
    const f = page.frameLocator("#panel");
    await f.locator("#status.ok").waitFor({ timeout: 90000 });
    return { page, f, load };
  }

  // ---------- light theme: full flow with pasted text ----------
  const { page, f } = await openPanel("light");
  check("panel connects and shows Presidio ready", (await f.locator("#status").textContent()).includes("ready"));
  check("redact disabled while empty", await f.locator("#redact").isDisabled());

  await f.locator("#input").fill(
    "Rami Haddad (rami.haddad@acme.com, 03 123 456) wants Sara Khoury on the Najjar shoot in Beirut. Budget 70 000 000 LBP.",
  );
  await f.locator("summary", { hasText: "What to hide" }).click();
  await f.locator("#terms").fill("Najjar");
  await f.locator("#redact").click();
  await f.locator("#reviewStep:not(.hidden)").waitFor();
  const masked = await f.locator("#masked").inputValue();
  check("redacts pasted text", masked.startsWith("<PERSON_1> (<EMAIL_ADDRESS_1>, <LB_PHONE_1>) wants <PERSON_2> on the <CUSTOM_1> shoot in Beirut."), masked);
  check("keeps the LBP amount", masked.includes("70 000 000 LBP"), masked);
  const chips = await f.locator(".chip").allTextContents();
  check("shows what was hidden", chips.some((c) => c.startsWith("People's names: 2")) && chips.some((c) => c.startsWith("Your words: 1")), chips);
  await page.screenshot({ path: path.join(SHOTS, "panel-light.png"), fullPage: true });

  // Review: untick a false hit, add a miss, apply
  const rowTexts = await f.locator("#reviewList .val").allTextContents();
  check("review list shows each hidden value", rowTexts.includes("Rami Haddad") && rowTexts.includes("Najjar"), rowTexts);
  await f.locator("#reviewSummary").click(); // the review list starts collapsed
  await f.locator("#reviewList label", { hasText: "Najjar" }).locator("input").uncheck();
  await f.locator("#addTerm").fill("Beirut");
  await f.locator("#addBtn").click();
  check("Apply is enabled after changes", !(await f.locator("#apply").isDisabled()));
  await page.screenshot({ path: path.join(SHOTS, "panel-review.png"), fullPage: true });
  await f.locator("#apply").click();
  await f.locator("#redactMsg.ok").waitFor();
  const reviewed = await f.locator("#masked").inputValue();
  check("review applied: unticked word visible, added word hidden",
    reviewed.includes("Najjar") && !reviewed.includes("Beirut") && !reviewed.includes("Rami"), reviewed);
  // put it back the way the rest of the test expects
  await f.locator("#reviewList label", { hasText: "Najjar" }).locator("input").check();
  await f.locator("#apply").click();
  await f.locator("#redactMsg.ok").waitFor();
  const masked2 = await f.locator("#masked").inputValue();
  check("re-ticking hides it again", !masked2.includes("Najjar"), masked2);

  // Send to chat
  await f.locator("#send").click();
  await f.locator("#sendMsg.ok").waitFor();
  const sent = await page.evaluate(() => window.hostLog.messages);
  check("Send posts one user message to the chat", sent.length === 1 && sent[0].role === "user", sent);
  const sentText = sent[0]?.content?.[0]?.text ?? "";
  modelReadable.push(...(sent[0]?.content ?? []));
  const maskedNow = await f.locator("#masked").inputValue();
  check("message has the placeholder instruction + masked text", sentText.includes("keep them exactly as written") && sentText.endsWith(maskedNow.trim()), sentText);

  // Restore Claude's reply locally
  const najjarTag = (await f.locator("#reviewList label", { hasText: "Najjar" }).locator(".meta").textContent()).match(/<CUSTOM_\d+>/)[0];
  await f.locator("#restoreSummary").click(); // the restore step starts collapsed
  await f.locator("#reply").fill(`Great, I'll draft a note from <PERSON_1> to <PERSON_2> about ${najjarTag}. <PERSON_7>?`);
  await f.locator("#restore").click();
  await f.locator("#restoreWrap:not(.hidden)").waitFor();
  const restored = await f.locator("#restored").inputValue();
  check("restores real names in the panel", restored.startsWith("Great, I'll draft a note from Rami Haddad to Sara Khoury about Najjar."), restored);
  check("flags placeholders it doesn't know", (await f.locator("#restoreMsg").textContent()).includes("<PERSON_7>"));
  const afterRestore = await page.evaluate(() => window.hostLog.messages.length);
  check("restoring sends nothing to the chat", afterRestore === 1, afterRestore);

  // ---------- file upload (chunked) ----------
  const docxPath = path.join(SHOTS, "casting.docx");
  makeDocx(docxPath);
  await f.locator("#picker").setInputFiles(docxPath);
  await f.locator("#fileRow.show").waitFor();
  await f.locator("#redact").click();
  await f.locator("#redactMsg.ok").waitFor({ timeout: 120000 });
  const maskedFile = await f.locator("#masked").inputValue();
  check("redacts a 6 MB Word file via chunks",
    maskedFile.includes("Lead: <PERSON_3>") && !maskedFile.includes("Maya") && !maskedFile.includes("maya@talents.me") && !maskedFile.includes("456 789"),
    maskedFile);
  check("file amount kept", maskedFile.includes("15 000 000 LBP"), maskedFile);
  const calls = await page.evaluate(() => window.hostLog.toolCalls);
  check("file went through several upload_chunk calls", calls.filter((c) => c === "upload_chunk").length >= 5, calls);

  // ---------- PDF: redacted in place, previewed, sent by reference ----------
  const pdfPath = path.join(SHOTS, "brief.pdf");
  execFileSync(path.join(ROOT, ".venv", "bin", "python"), [path.join(ROOT, "tests", "make_test_pdf.py"), pdfPath]);
  await f.locator("#clearFile").click();
  await f.locator("#picker").setInputFiles(pdfPath);
  await f.locator("#redact").click();
  await f.locator("#pdfBox:not(.hidden)").waitFor({ timeout: 120000 });
  await f.locator("#pageImg").evaluate((img) => img.complete && img.naturalWidth > 0 ? true : new Promise((r) => (img.onload = () => r(true))));
  const imgW = await f.locator("#pageImg").evaluate((img) => img.naturalWidth);
  check("PDF: redacted page preview shown", imgW > 300, imgW);
  check("PDF: text box swapped for preview", await f.locator("#textBox").isHidden());
  check("PDF: send button sends the PDF", (await f.locator("#send").textContent()) === "Send redacted PDF to chat" && !(await f.locator("#send").isDisabled()));
  check("PDF: text fallback offered", await f.locator("#sendText").isVisible());
  await page.screenshot({ path: path.join(SHOTS, "panel-pdf.png"), fullPage: true });
  const before = await page.evaluate(() => window.hostLog.messages.length);
  await f.locator("#send").click();
  await page.waitForFunction((n) => window.hostLog.messages.length > n, before);
  const pdfMsg = (await page.evaluate(() => window.hostLog.messages.at(-1)))?.content?.[0]?.text ?? "";
  modelReadable.push({ type: "text", text: pdfMsg });
  const docId = (pdfMsg.match(/doc_[0-9a-f]{12}/) || [])[0];
  check("PDF: chat message names the document and the tool", !!docId && pdfMsg.includes("read_redacted_document") && /"Document \d+ \(redacted\)\.pdf"/.test(pdfMsg) && !pdfMsg.includes("brief"), pdfMsg);
  // What Claude gets when it follows the message:
  const read = await client.callTool({ name: "read_redacted_document", arguments: { doc_id: docId } });
  modelReadable.push(...read.content.filter((c) => c.type === "text"));
  check("PDF: Claude can read it", read.content.some((c) => c.type === "image") && !read.isError);

  // ---------- Word: redacted in place, exact text shown, sent by reference ----------
  const contract = path.join(SHOTS, "Rami Haddad contract.docx");
  execFileSync(path.join(ROOT, ".venv", "bin", "python"), [path.join(ROOT, "tests", "make_test_docx.py"), contract]);
  await f.locator("#clearFile").click();
  await f.locator("#picker").setInputFiles(contract);
  await f.locator("#redact").click();
  await f.locator("#docBox:not(.hidden)").waitFor({ timeout: 120000 });
  const preview = await f.locator("#docText").inputValue();
  check("Word: shows the numbered text Claude will see", preview.startsWith("[1] (heading 1) Services Agreement") && !preview.includes("Haddad"), preview.slice(0, 200));
  const notes = await f.locator("#docNotes li").allTextContents();
  check("Word: says what was removed, by name", notes.some((n) => n.includes("Payroll_Rami.xlsx")) && notes.some((n) => /picture/.test(n)), notes);
  await page.screenshot({ path: path.join(SHOTS, "panel-word.png"), fullPage: true });
  await f.locator("#saveCopy").click();
  await f.locator("#sendMsg.ok", { hasText: "Saved on your Mac" }).waitFor();
  const n0 = await page.evaluate(() => window.hostLog.messages.length);
  check("Word: nothing sent before Send is pressed", n0 === before + 1, n0);
  await f.locator("#send").click();
  await page.waitForFunction((n) => window.hostLog.messages.length > n, n0);
  const wMsg = (await page.evaluate(() => window.hostLog.messages.at(-1)))?.content?.[0]?.text ?? "";
  modelReadable.push({ type: "text", text: wMsg });
  const wId = (wMsg.match(/doc_[0-9a-f]{12}/) || [])[0];
  const wRead = await client.callTool({ name: "read_redacted_document", arguments: { doc_id: wId } });
  modelReadable.push(...wRead.content);
  check("Word: Claude reads exactly what the panel showed", wRead.content[1]?.text === preview, wRead.content);
  await f.locator("#clearFile").click();
  await f.locator("#input").fill("Ping Lina Azar");
  await f.locator("#redact").click();
  await f.locator("#docBox").waitFor({ state: "hidden" });
  check("Word: panel goes back to text for the next item", await f.locator("#textBox").isVisible() && (await f.locator("#send").textContent()) === "Send to chat");

  // ---------- unapplied changes and earlier choices never leak (panel test 2026-12-30) ----------
  const redactText = async (t) => {
    await f.locator("#input").fill(t);
    await f.locator("#redact").click();
    await f.locator("#redactMsg.ok, #redactMsg.err").waitFor();
  };
  const isOff = async (...ids) => (await Promise.all(ids.map((i) => f.locator(i).isDisabled()))).every(Boolean);
  const maskedText = () => f.locator("#masked").inputValue();
  const apply = async () => { await f.locator("#apply").click(); await f.locator("#pendingMsg").waitFor({ state: "hidden" }); };
  await redactText("Karim Aoun approved the first memo.");
  await f.locator("#reviewList label", { hasText: "Karim Aoun" }).locator("input").uncheck();
  check("review: sending waits for Apply after an untick", await isOff("#send", "#copyMasked") && await f.locator("#pendingMsg").isVisible());
  await apply();
  check("review: the unticked name shows in this item", (await maskedText()).includes("Karim Aoun") && !(await f.locator("#send").isDisabled()));
  await f.locator("#input").fill("Another text by Karim Aoun");
  await f.locator("#addTerm").fill("memo");
  check("review: a word only typed blocks sending too", await isOff("#send", "#copyMasked"));
  await apply();
  check("review: Apply hides a typed word and stays on the item shown", /^Karim Aoun approved the first <CUSTOM_\d+>\.$/.test(await maskedText()), await maskedText());
  await redactText("Second memo: Karim Aoun owes money to Lina Azar.");
  check("review: the next item hides an earlier unticked name", !/Karim|Aoun|memo/.test(await maskedText()), await maskedText());
  await f.locator("#addTerm").fill("money");
  await f.locator("#addBtn").click();
  const n1 = await page.evaluate(() => window.hostLog.messages.length);
  check("review: a word added but not applied blocks sending", await isOff("#send", "#copyMasked"));
  await f.locator("#send").evaluate((b) => { b.disabled = false; b.click(); });
  await page.waitForTimeout(300);
  check("review: even a forced click sends nothing", (await page.evaluate(() => window.hostLog.messages.length)) === n1);
  await apply();
  check("review: the added word is hidden after Apply", !(await maskedText()).includes("money"), await maskedText());
  await f.locator("#terms").fill("Najjar, owes");
  check("review: changing the always-hide words blocks sending until applied", await isOff("#send"));
  await apply();
  check("review: the new always-hide word is hidden", !(await maskedText()).includes("owes"), await maskedText());
  await redactText("Red Kite and Blue Lantern with Sara Khoury.");
  await f.locator("#masked").fill((await maskedText()).replace("Red Kite", "[gone]"));
  await f.locator("#addTerm").fill("Blue Lantern");
  await f.locator("#apply").click();
  check("hand edits: Apply warns first and keeps them", (await maskedText()).includes("[gone]") && /deleted comes back/.test(await f.locator("#sendMsg").textContent()) && await isOff("#send"));
  await f.locator("#addTerm").fill("Red Kite");
  await f.locator("#addBtn").click();
  await f.locator("#addTerm").fill("Blue Lantern");
  await apply();
  check("hand edits: the second click applies, hides the added words and says the edits are gone",
    /^<CUSTOM_\d+> and <CUSTOM_\d+> with <PERSON_\d+>\.$/.test(await maskedText()) && /discarded/.test(await f.locator("#sendMsg").textContent()), await maskedText());
  await f.locator("#masked").fill("edited again");
  await f.locator("#redact").click();
  check("hand edits: Redact on the same text warns too", (await maskedText()) === "edited again" && /again/.test(await f.locator("#redact").textContent()));
  const tryFile = async (name, data) => {
    await f.locator("#picker").setInputFiles({ name, mimeType: "application/octet-stream", buffer: Buffer.from(data) });
    await f.locator("#fileRow.show").waitFor();
    await f.locator("#redact").click();
    await f.locator("#redactMsg.err").waitFor();
    const gone = await f.locator("#reviewStep").isHidden();
    const msg = await f.locator("#redactMsg").textContent();
    await f.locator("#clearFile").click();
    return { gone, msg };
  };
  const broken = await tryFile("broken.docx", "this is not a Word file");
  check("a failed file takes the previous result off the screen", broken.gone, broken);
  const empty = await tryFile("empty.txt", "");
  check("an empty file says it is empty", empty.gone && /empty/.test(empty.msg), empty);
  await redactText("The call with Lina Azar is today.");
  check("the panel works again after a failed file", /^The call with <PERSON_\d+> is today\.$/.test(await maskedText()) && !(await f.locator("#send").isDisabled()), await maskedText());

  // ---------- forget all (two-step, no popups) ----------
  await f.locator("#reset").click();
  check("first click only arms the reset", (await f.locator("#reset").textContent()).includes("Click again"));
  await f.locator("#reset").click();
  await f.locator("#held", { hasText: "0 hidden values" }).waitFor();
  check("second click clears the codebook", true);
  await page.close();

  // ---------- leaving the chat and coming back ----------
  const opened = await client.callTool({ name: "open_redactor", arguments: {} });
  modelReadable.push(...opened.content, { type: "text", text: JSON.stringify(opened.structuredContent) });
  const p2 = await openPanel("light", opened);
  const g = p2.f;
  const comeBack = async (ms = 0) => {
    if (ms) await p2.page.waitForTimeout(ms);
    await p2.load();
    await g.locator("#status.ok").waitFor();
    await g.locator("#redactMsg.ok", { hasText: "where you left off" }).waitFor({ timeout: 10000 });
  };
  const run = async () => { await g.locator("#redact").click(); await g.locator("#redactMsg.ok", { hasText: "Done." }).waitFor({ timeout: 120000 }); };
  const openReview = () => g.locator("#reviewBox").evaluate((d) => { d.open = true; });
  const val = (id) => g.locator(id).inputValue();
  await g.locator("#input").fill("Karim Aoun met Lina Azar about the Cedar launch.");
  await run();
  const text1 = await val("#masked");
  await comeBack(400);
  check("come back: the text and the result are still there", (await val("#input")).startsWith("Karim Aoun met") && (await val("#masked")) === text1 && !(await g.locator("#send").isDisabled()), await val("#masked"));
  await openReview();
  await g.locator("#reviewList label", { hasText: "Lina Azar" }).locator("input").uncheck();
  await g.locator("#addTerm").fill("Cedar");
  await g.locator("#addBtn").click();
  await comeBack(); // at once, without waiting
  check("come back: changes that wait for Apply still block sending",
    (await g.locator("#send").isDisabled()) && (await g.locator("#pendingMsg").isVisible()) &&
    !(await g.locator("#reviewList label", { hasText: "Lina Azar" }).locator("input").isChecked()) &&
    (await g.locator("#reviewList label", { hasText: "Cedar" }).locator(".meta").textContent()) === "will be added");
  await g.locator("#apply").click();
  await g.locator("#pendingMsg").waitFor({ state: "hidden" });
  check("come back: Apply then does what was asked", /^<PERSON_\d+> met Lina Azar about the <CUSTOM_\d+> launch\.$/.test(await val("#masked")), await val("#masked"));
  await g.locator("#masked").fill("shortened by hand");
  await comeBack(); // at once
  check("come back: edits by hand are kept, and still noticed", (await val("#masked")) === "shortened by hand" && (await g.locator("#apply").isDisabled()));
  await openReview();
  await g.locator("#addTerm").fill("met");
  await g.locator("#apply").click();
  check("come back: Apply still asks before dropping those edits", (await val("#masked")) === "shortened by hand" && /discard/.test(await g.locator("#apply").textContent()));
  await comeBack();
  check("come back: a word only typed still blocks sending", (await val("#addTerm")) === "met" && await g.locator("#send").isDisabled());
  await g.locator("#input").fill("Second item: Lina Azar owes Karim Aoun.");
  await run();
  check("come back: an earlier untick doesn't reach the next item", !/Lina|Azar|Karim|Aoun/.test(await val("#masked")), await val("#masked"));

  await g.locator("#picker").setInputFiles(contract);
  await g.locator("#fileRow.show").waitFor();
  await run();
  const doc1 = await val("#docText");
  await comeBack(400);
  check("come back: a Word file's preview is still there", (await val("#docText")) === doc1 && (await g.locator("#fileName").textContent()).startsWith("Rami Haddad contract.docx") && await g.locator("#saveCopy").isVisible());
  await openReview();
  await g.locator("#addTerm").fill("producer");
  await g.locator("#apply").click();
  await g.locator("#redactMsg.ok", { hasText: "Done." }).waitFor({ timeout: 120000 });
  check("come back: Apply works on the file without adding it again", !(await val("#docText")).includes("producer") && !(await val("#docText")).includes("Haddad"), (await val("#docText")).slice(0, 300));
  await g.locator("#send").click();
  await g.locator("#sendMsg.ok").waitFor();
  const m2 = (await p2.page.evaluate(() => window.hostLog.messages.at(-1))).content[0].text;
  modelReadable.push({ type: "text", text: m2 });
  const r2 = await client.callTool({ name: "read_redacted_document", arguments: { doc_id: m2.match(/doc_[0-9a-f]{12}/)[0] } });
  modelReadable.push(...r2.content);
  check("come back: Claude reads the version on screen", r2.content[1]?.text === (await val("#docText")));
  await comeBack(400);
  check("come back: it still says it was sent", (await g.locator("#sendMsg").textContent()).startsWith("Sent"));
  await g.locator("#picker").setInputFiles(pdfPath);
  await run();
  await comeBack(400);
  await g.locator("#pageImg").evaluate((img) => img.complete && img.naturalWidth > 0 ? true : new Promise((r) => (img.onload = () => r(true))));
  check("come back: a PDF's page preview loads again", await g.locator("#pdfBox").isVisible() && !(await g.locator("#send").isDisabled()));
  check("come back: nothing is kept in the browser's own storage", await g.locator("body").evaluate(() => { try { return localStorage.length === 0; } catch { return true; } }));

  const other = await client.callTool({ name: "open_redactor", arguments: {} });
  const p3 = await openPanel("light", other);
  await p3.page.waitForTimeout(500);
  check("come back: a second panel starts empty", (await p3.f.locator("#input").inputValue()) === "" && await p3.f.locator("#reviewStep").isHidden());
  // "Forget all" in one panel while another still shows a result
  const forgetIn2 = async () => {
    await g.locator("#reset").click();
    await g.locator("#reset").click();
    await g.locator("#held", { hasText: "0 hidden values" }).waitFor();
  };
  const fill3 = async () => {
    await p3.f.locator("#input").fill("The call with Lina Azar is today.");
    await p3.f.locator("#redact").click();
    await p3.f.locator("#redactMsg.ok", { hasText: "Done." }).waitFor();
    await p3.page.waitForTimeout(400);
  };
  const id3 = other.structuredContent.panel_id;
  const kept3 = async () => (await client.callTool({ name: "load_panel_state", arguments: { panel_id: id3 } })).structuredContent.state;
  await fill3();
  check("Forget all: the second panel was kept before", (await kept3())?.includes("Lina Azar"));
  await forgetIn2();
  await p3.f.locator("#masked").fill("changed afterwards");
  await p3.f.locator("#redactMsg.err", { hasText: "another panel" }).waitFor({ timeout: 5000 });
  check("Forget all: another open panel clears itself and brings nothing back", (await kept3()) === null && await p3.f.locator("#reviewStep").isHidden());
  await fill3();
  await forgetIn2();
  await p3.f.locator("#send").click();
  await p3.f.locator("#redactMsg.err", { hasText: "another panel" }).waitFor({ timeout: 5000 });
  check("Forget all: Send in the other panel sends nothing", (await p3.page.evaluate(() => window.hostLog.messages.length)) === 0 && (await kept3()) === null);
  await fill3();
  check("Forget all: the other panel works again afterwards", (await kept3())?.includes("Lina Azar") && !(await p3.f.locator("#send").isDisabled()));
  await p3.page.close();
  await forgetIn2();
  await p2.page.waitForTimeout(500);
  const forgotten = await client.callTool({ name: "load_panel_state", arguments: { panel_id: opened.structuredContent.panel_id } });
  check("come back: Forget all leaves nothing to bring back", forgotten.structuredContent.known && forgotten.structuredContent.state === null, forgotten.structuredContent);
  await p2.page.close();
  const stale = await openPanel("light", { content: [], structuredContent: { panel_id: "panel_from_before" } });
  await stale.f.locator("#redactMsg", { hasText: "starts empty" }).waitFor({ timeout: 5000 });
  check("come back: after a restart the panel says why it is empty", true);
  await stale.page.close();

  // ---------- dark theme renders ----------
  const dark = await openPanel("dark");
  const theme = await dark.f.locator("html").getAttribute("data-theme");
  const bg = await dark.f.locator("body").evaluate((el) => getComputedStyle(el).backgroundColor);
  check("dark theme applied from host", theme === "dark" && bg !== "rgb(255, 255, 255)", { theme, bg });
  await dark.f.locator("#input").fill("Ping Lina Azar at lina@x.com");
  await dark.f.locator("#redact").click();
  await dark.f.locator("#reviewStep:not(.hidden)").waitFor();
  await dark.page.screenshot({ path: path.join(SHOTS, "panel-dark.png"), fullPage: true });
  await dark.page.close();

  // ---------- privacy + errors ----------
  const visible = JSON.stringify(modelReadable);
  const leaked = SECRETS.filter((s) => visible.includes(s));
  check("privacy: nothing Claude can read contains a real value", leaked.length === 0, leaked);
  check("no JavaScript errors in the panel", errors.length === 0, errors);

  await browser.close();
  srv.close();
  await client.close();
  console.log(`\nscreenshots: ${SHOTS}`);
  console.log(`${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
