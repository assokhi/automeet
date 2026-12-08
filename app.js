// actionmic app UI. Vanilla JS, no build. Meeting text is untrusted (it's whatever people said): it only ever
// reaches the page through textContent / createElement, never innerHTML.
"use strict";

const $ = id => document.getElementById(id);
const POLL_MS = 1500;
const BUSY = ["starting", "waiting_moderator", "lobby", "in_call", "leaving"];
const STATUS = {
  idle: "No notetaker running", starting: "Starting the notetaker", waiting_moderator: "Waiting for the host",
  lobby: "In the lobby: admit it", in_call: "Recording", leaving: "Leaving and saving", done: "Finished",
  failed: "Stopped with a problem",
};
const PROVIDERS = { gemini: "Gemini", groq: "Groq", openrouter: "OpenRouter" };
const NOTE_CARDS = ["Decisions", "Action items", "Key points", "Details worth remembering", "Open questions", "Highlights"];

let S = null;                       // last /api/state
let view = "home";
const open = { file: null, data: null, notesKey: "", jobKey: "" };   // meeting view
const pad = { file: null, count: 0 };                                // its transcript
const live = { file: null, count: 0 };                               // live view
const drawn = {};                   // last rendered key per widget, so polling never rebuilds what didn't change

// --- helpers

function el(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = v;
    else e.setAttribute(k, v);
  }
  e.append(...kids.filter(k => k != null));   // strings become text nodes
  return e;
}

// "**Asha:** book the park" -> text with <strong>, built from text nodes only.
function rich(text) {
  const f = document.createDocumentFragment();
  String(text).split(/\*\*(.+?)\*\*/).forEach((part, i) => f.append(i % 2 ? el("strong", { text: part }) : part));
  return f;
}

// Colors in order of first appearance: distinct for the first 8 people, and stable across views this session.
const colors = new Map();
function speakerClass(name) {
  if (!colors.has(name)) colors.set(name, colors.size % 8);
  return "s" + colors.get(name);
}

function once(key, value, draw) {
  const k = JSON.stringify(value);
  if (drawn[key] === k) return;
  drawn[key] = k;
  draw(value);
}

const roomName = url => (url || "").split("/").pop();
const jobName = b => roomName(b.url) || b.name || "";   // a Jitsi room, "This computer", or an uploaded file
const statusText = b => b.kind === "upload" && b.status === "in_call" ? "Transcribing" : STATUS[b.status];
const when = secs => new Date(secs * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
const anyKey = () => S && Object.values(S.keys).some(Boolean);

async function api(path, body) {
  const raw = body instanceof Blob;   // an uploaded recording goes as its bytes
  const opts = body === undefined ? {} : {
    method: "POST", body: raw ? body : JSON.stringify(body),
    headers: { "X-Actionmic": "1", "Content-Type": raw ? "application/octet-stream" : "application/json" },
  };
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `The app answered HTTP ${r.status}.`);
  return data;
}

// --- routing: #/  #/live  #/ask  #/m/<file>?t=mm:ss

function route(focus) {
  const h = location.hash || "#/";
  const m = h.match(/^#\/m\/([\w.-]+?)(?:\?t=(\d+:\d{2}))?$/);
  view = m ? "meeting" : h === "#/live" ? "live" : h === "#/ask" ? "ask" : "home";
  for (const v of ["home", "live", "meeting", "ask"]) $("view-" + v).hidden = v !== view;
  document.querySelectorAll("[data-nav]").forEach(a =>
    a.dataset.nav === view ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  if (m) { if (open.file !== m[1]) $("talk-hint").textContent = ""; openMeeting(m[1], m[2]); }
  else open.file = null;
  if (view === "home") for (const id of ["record-error", "upload-error"]) $(id).textContent = "";  // not stale "busy"
  if (S) renderLibrary();
  if (view === "live") refreshLive();
  if (focus) $(`${view}-heading`).focus();
}

// --- state polling

async function poll() {
  try {
    S = await api("/api/state");
    renderState();
    if (view === "meeting") await refreshMeeting();
    if (view === "live") await refreshLive();
  } catch (e) {
    setPill("failed", "The app server stopped. Restart Actionmic.");
  }
  setTimeout(poll, POLL_MS);
}

function setPill(status, text) {
  const p = $("status");
  p.dataset.status = status;
  if ($("status-text").textContent !== text) $("status-text").textContent = text;
}

function renderState() {
  const b = S.bot;
  const room = jobName(b);
  setPill(b.status, statusText(b) + (room && b.status !== "idle" ? ` · ${room}` : ""));
  renderLibrary();
  once("schedule", S.schedule, renderSchedule);
  once("keys", S.keys, renderKeys);
  once("bot", b, renderBot);
}

function renderLibrary() {
  const q = $("search").value.trim().toLowerCase();
  once("library", [S.meetings, q, open.file], () => {
    const list = $("meeting-list");
    const hits = S.meetings.filter(m =>
      !q || [m.title, m.summary, m.date, ...m.participants].join(" ").toLowerCase().includes(q));
    list.replaceChildren(...hits.map(m => {
      const a = el("a", { href: `#/m/${m.file}` },
        el("span", { class: "m-date" }, m.date,
          m.live ? el("span", { class: "badge", text: "Live" }) : null,
          !m.live && !m.has_notes ? el("span", { class: "badge quiet", text: "No notes" }) : null),
        el("span", { class: "m-title", text: m.title }),
        el("span", { class: "m-who", text: m.participants.join(", ") || "No one has spoken yet" }));
      if (m.file === open.file) a.setAttribute("aria-current", "page");
      return el("li", {}, a);
    }));
    const empty = $("library-empty");
    empty.hidden = hits.length > 0;
    empty.textContent = S.meetings.length
      ? `No meetings match "${q}".`
      : "No meetings yet. Send the notetaker into a call and its transcript appears here.";
  });
}

function renderSchedule(jobs) {
  $("schedule-list").replaceChildren(...jobs.map(j => {
    const info = el("div", {}, el("time", { datetime: new Date(j.at * 1000).toISOString(), text: when(j.at) }),
      el("span", { class: "room", text: roomName(j.url) + (j.lang ? ` · ${j.lang}` : "") }));
    if (j.status !== "pending") {
      info.append(el("span", { class: "hint", text: j.status === "started" ? "Started" : `Skipped: ${j.reason}` }));
      return el("li", {}, info);
    }
    const cancel = el("button", { type: "button", class: "link-button", text: "Cancel",
      "aria-label": `Cancel the join at ${when(j.at)} into ${roomName(j.url)}` });
    cancel.addEventListener("click", async () => {
      cancel.disabled = true;
      try { await api("/api/schedule/cancel", { id: j.id }); } catch (e) { alert(e.message); }
      drawn.schedule = null;
    });
    return el("li", {}, info, cancel);
  }));
  $("schedule-empty").hidden = jobs.length > 0;
}

function renderKeys(keys) {
  $("key-list").replaceChildren(...Object.entries(PROVIDERS).map(([p, label]) =>
    el("li", {}, el("span", { text: label }),
      keys[p] ? el("span", { class: "set", text: "Key set" }) : el("span", { class: "unset", text: "Not set" }))));
}

// --- home: send / schedule

function updateJoinButton() {
  $("join-button").textContent = $("join-at").value ? "Schedule notetaker" : "Send notetaker now";
}

async function submitJoin(ev) {
  ev.preventDefault();
  const msg = $("join-error");
  const body = { url: $("room").value.trim(), name: $("bot-name").value.trim(), lang: $("lang").value,
                 at: $("join-at").value || null };
  msg.classList.remove("ok");
  if (!body.url) { msg.textContent = "Paste the room link first, e.g. https://meet.jit.si/OurFridayCall."; $("room").focus(); return; }
  if (!body.name) { msg.textContent = "Give the bot a name people will recognise."; $("bot-name").focus(); return; }
  $("join-button").disabled = true;
  try {
    const r = await api("/api/join", body);
    if (r.scheduled) {
      msg.textContent = `Scheduled for ${when(r.scheduled.at)}.`;
      msg.classList.add("ok");
      $("join-at").value = "";
      updateJoinButton();
      drawn.schedule = null;
    } else {
      msg.textContent = "";
      location.hash = "#/live";
    }
  } catch (e) {
    msg.textContent = e.message;
  } finally {
    $("join-button").disabled = false;
  }
}

// --- transcripts (live and saved)

function lineEl(ln) {
  const cls = speakerClass(ln.speaker);
  return el("li", { "data-t": ln.t, "data-search": `${ln.speaker} ${ln.text}`.toLowerCase() },
    el("span", { class: "t", text: ln.t }),
    el("span", { class: "said" }, el("span", { class: `who ${cls}`, text: ln.speaker }), ln.text));
}

// Appends only new lines; rebuilds if the file changed or shrank. Keeps the view pinned to the bottom unless the
// person scrolled up to read.
function drawLines(ol, holder, file, lines, follow) {
  if (holder.file !== file || lines.length < holder.count) {
    ol.replaceChildren();
    holder.file = file;
    holder.count = 0;
  }
  if (lines.length === holder.count) return false;
  const pinned = ol.scrollHeight - ol.scrollTop - ol.clientHeight < 60;
  ol.append(...lines.slice(holder.count).map(lineEl));
  holder.count = lines.length;
  if (follow && pinned) ol.scrollTop = ol.scrollHeight;
  return !pinned;
}

function renderTalk(ul, talk, rename) {
  if (!talk.length) {
    ul.replaceChildren(el("li", { class: "empty small", text: "Shows who spoke how much once people talk." }));
    return;
  }
  ul.replaceChildren(...talk.map(t => {
    const cls = speakerClass(t.speaker);
    const bar = el("span", { class: `bar ${cls}` });
    bar.style.width = `${Math.max(2, t.share * 100)}%`;
    const li = el("li", {},
      el("div", { class: "row" }, el("span", { class: `who ${cls}`, text: t.speaker }),
        el("span", { class: "pct", text: `${Math.round(t.share * 100)}% · ${t.words} words` })),
      el("div", { class: "track", "aria-hidden": "true" }, bar));
    if (rename) {
      const btn = el("button", { class: "link-button rename-button", type: "button", text: "Rename",
                                 "aria-label": `Rename ${t.speaker}` });
      btn.addEventListener("click", () => renameForm(li, t.speaker));
      li.firstChild.insertBefore(btn, li.firstChild.lastChild);
    }
    return li;
  }));
}

// "Speaker 2" -> "Asha" in this meeting's transcript. Renaming to a name already there merges the two.
function renameForm(li, speaker) {
  const input = el("input", { type: "text", maxlength: "50", "aria-label": `New name for ${speaker}` });
  input.value = speaker;
  const err = el("p", { class: "error", role: "alert" });
  const cancel = el("button", { class: "link-button", type: "button", text: "Cancel" });
  const form = el("form", { class: "rename" }, input,
    el("div", { class: "rename-actions" }, el("button", { class: "secondary", type: "submit", text: "Save" }), cancel), err);
  const redraw = () => { drawn.meetingTalk = null; renderMeeting(open.data); };
  cancel.addEventListener("click", redraw);
  form.addEventListener("submit", async ev => {
    ev.preventDefault();
    const to = input.value.trim();
    if (!to || to === speaker) return redraw();
    form.querySelectorAll("button").forEach(b => b.disabled = true);
    try {
      await api("/api/rename", { file: open.file, from: speaker, to });
      pad.file = null;                       // same number of lines, new names: draw the transcript again
      drawn.meetingTalk = null;
      await loadMeeting();
      $("talk-hint").textContent = open.data && open.data.notes
        ? `Renamed to ${to}. Regenerate notes to use the new name there too.` : `Renamed to ${to}.`;
    } catch (e) {
      err.textContent = e.message;
      form.querySelectorAll("button").forEach(b => b.disabled = false);
    }
  });
  li.replaceChildren(form);
  input.select();
}

// --- live view

function renderBot(b) {
  const busy = BUSY.includes(b.status);
  $("live-empty").hidden = b.status !== "idle";
  $("live-body").hidden = b.status === "idle";
  $("stop-button").hidden = !busy || b.status === "leaving";
  $("live-eyebrow").textContent = statusText(b);
  $("live-heading").textContent = b.status === "idle" ? "No notetaker in a meeting" : jobName(b) || "Meeting";
  const msg = $("live-message");
  const text = b.status !== "in_call" ? b.message || (b.started ? `Started ${when(b.started)}.` : "")
    // the job's own line says "Ctrl+C", which means nothing here
    : b.kind === "record" ? "Recording your mic (You) and speakers (Others). Press Stop and save when the call ends."
    : b.kind === "upload" ? `${b.message} Lines appear as they're transcribed; Stop keeps what's done.`
    : "Recording. It leaves by itself when everyone has gone, or press Stop and save.";
  msg.replaceChildren(text);
  if (!busy && b.transcript) msg.append(" ", el("a", { href: `#/m/${b.transcript}`, text: "Open the meeting and its notes" }));
  $("live-warnings").hidden = !b.warnings.length;
  $("live-warn-list").replaceChildren(...b.warnings.map(w => el("li", { text: w })));
  const log = $("live-log");
  const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 30;
  log.textContent = b.log.join("\n");
  if (atEnd) log.scrollTop = log.scrollHeight;
}

async function refreshLive() {
  if (!S) return;
  const ol = $("live-transcript");
  const file = S.bot.transcript;
  if (!file) {
    live.file = null;
    live.count = 0;
    const waiting = S.bot.status === "failed" ? (S.bot.kind === "bot" ? "The notetaker never got into the call. "
      : "It stopped before writing a transcript. ") + "See the log for why."
      : "The transcript starts here once the notetaker is in the call.";
    ol.replaceChildren(el("li", {}, el("span"), el("span", { class: "said empty", text: waiting })));
    renderTalk($("live-talk"), []);
    return;
  }
  try {
    const m = await api(`/api/meeting/${file}`);
    if (drawLines(ol, live, file, m.transcript, true)) $("jump-latest").hidden = false;
    if (!m.transcript.length) {
      const empty = !m.live ? "No one spoke, so there's nothing to transcribe."
        : S.bot.kind === "upload" ? "Transcribing. Lines appear as each part is done." : "Listening. Lines appear as people speak.";
      ol.replaceChildren(el("li", { class: "placeholder" }, el("span"), el("span", { class: "said empty", text: empty })));
      live.count = 0;
    } else ol.querySelector(".placeholder")?.remove();
    once("liveTalk", m.talk, t => renderTalk($("live-talk"), t));
  } catch { /* file not created yet; next poll */ }
}

async function stopBot() {
  const what = { record: "It stops recording", upload: "It stops transcribing" }[S.bot.kind] || "It leaves the call";
  if (!confirm(`Stop the notetaker? ${what}, saves the transcript and writes the notes.`)) return;
  $("stop-button").disabled = true;
  try { await api("/api/stop", {}); } catch (e) { alert(e.message); }
  $("stop-button").disabled = false;
}

// --- meeting view

async function openMeeting(file, t) {
  if (open.file !== file) Object.assign(open, { file, data: null, notesKey: "" });
  $("filter").value = "";
  await loadMeeting();
  if (t) {
    t = t.padStart(5, "0");                 // an answer may cite 5:03 for line [05:03]
    const li = $("meeting-transcript").querySelector(`li[data-t="${t}"]`);
    if (li) {
      li.classList.add("hit");
      li.scrollIntoView({ block: "center" });
      setTimeout(() => li.classList.remove("hit"), 2500);
    }
  }
}

async function loadMeeting() {
  const file = open.file;
  try {
    const m = await api(`/api/meeting/${file}`);
    if (open.file !== file) return;
    open.data = m;
    renderMeeting(m);
  } catch (e) {
    $("meeting-heading").textContent = "Meeting not found";
    $("meeting-people").textContent = "It may have been moved or deleted. Pick another one from Meetings.";
    $("meeting-notes").replaceChildren();
    $("meeting-transcript").replaceChildren();
    open.data = null;
  }
}

async function refreshMeeting() {
  if (!open.file || !open.data) return;
  const job = S.notes_job.file === open.file ? S.notes_job.status : "";
  const listed = S.meetings.find(x => x.file === open.file);
  const changed = job !== open.jobKey;
  open.jobKey = job;
  if (open.data.live || (listed && listed.live) || changed) await loadMeeting();
  else renderNotesButton(open.data);
}

function renderMeeting(m) {
  $("meeting-date").textContent = m.date + (m.live ? " · recording now" : "");
  $("meeting-heading").textContent = m.title;
  $("meeting-people").textContent = m.participants.length ? `With ${m.participants.join(", ")}` : "No one has spoken yet.";
  renderNotesButton(m);
  const nk = JSON.stringify([m.file, m.notes, m.summary, m.live]);
  if (nk !== open.notesKey) { open.notesKey = nk; renderNotes(m); }
  const ol = $("meeting-transcript");
  drawLines(ol, pad, m.file, m.transcript, m.live);
  applyFilter();
  $("transcript-empty").hidden = m.transcript.length > 0;
  $("transcript-empty").textContent = m.live ? "Listening. Lines appear as people speak." : "This meeting has no transcript lines.";
  once("meetingTalk", [m.file, m.talk, m.live], () => renderTalk($("meeting-talk"), m.talk, !m.live));
}

function renderNotesButton(m) {
  const btn = $("notes-button");
  const job = S && S.notes_job.file === m.file ? S.notes_job : {};
  const running = S && S.notes_job.status === "running";
  btn.textContent = m.notes ? "Regenerate notes" : "Generate notes";
  btn.disabled = m.live || running || !anyKey() || !m.transcript.length;
  let why = "";
  if (m.live) why = "Notes are written when the notetaker leaves. They can't be generated while it's still recording.";
  else if (job.status === "running") why = "Writing notes. This can take a minute.";
  else if (running) why = "Notes are being written for another meeting.";
  else if (job.status === "failed") why = `Notes failed: ${job.error}`;
  else if (!anyKey()) why = "Add an API key to .env and restart the app to write notes.";
  else if (!m.transcript.length) why = "Nothing to take notes of yet.";
  if ($("notes-status").textContent !== why) $("notes-status").textContent = why;
}

function renderNotes(m) {
  const box = $("meeting-notes");
  if (!m.notes) {
    box.replaceChildren(el("div", { class: "card summary" }, el("h3", { class: "card-title", text: "No notes yet" }),
      el("p", { class: "empty", text: m.live ? "They're written automatically when the notetaker leaves."
        : "Generate them with the button above. The transcript stays as it is." })));
    return;
  }
  const cards = [el("section", { class: "card summary note-summary" },el("h3", { class: "card-title", text: "Summary" }),
    el("p", {}, rich(m.summary || "No summary was written.")))];
  const byName = Object.fromEntries(m.notes.sections.map(s => [s.name, s.items]));
  for (const name of NOTE_CARDS) {
    const items = byName[name] || [];
    if (!items.length) continue;
    let list;
    if (name === "Action items") {
      list = el("ul", { class: "tasks" }, ...items.map((it, i) => {
        const key = `actionmic:done:${m.file}:${i}`;
        const box = el("input", { type: "checkbox" });
        box.checked = localStorage.getItem(key) === "1";
        box.addEventListener("change", () => box.checked ? localStorage.setItem(key, "1") : localStorage.removeItem(key));
        return el("li", {}, el("label", {}, box, el("span", {}, rich(it))));
      }));
    } else {
      list = el("ul", {}, ...items.map(it => el("li", { class: name === "Highlights" ? "quote" : "" }, rich(it))));
    }
    const wide = ["Action items", "Details worth remembering"].includes(name) && items.length > 3;
    const icon = " note-" + name.split(" ")[0].toLowerCase();   // picks the card's title icon in app.css
    cards.push(el("section", { class: "card" + icon + (wide ? " wide" : "") }, el("h3", { class: "card-title", text: name }), list));
  }
  if (m.notes.by) cards.push(el("p", { class: "hint by", text: m.notes.by }));
  box.replaceChildren(...cards);
}

function applyFilter() {
  const q = $("filter").value.trim().toLowerCase();
  let shown = 0;
  for (const li of $("meeting-transcript").children) {
    li.hidden = !!q && !li.dataset.search.includes(q);
    if (!li.hidden) shown++;
  }
  if (q && open.data && open.data.transcript.length) {
    $("transcript-empty").hidden = shown > 0;
    $("transcript-empty").textContent = `No lines mention "${q}".`;
  }
}

async function generateNotes() {
  $("notes-button").disabled = true;
  try {
    await api("/api/notes", { file: open.file });
    $("notes-status").textContent = "Writing notes. This can take a minute.";
  } catch (e) {
    $("notes-status").textContent = e.message;
  }
}

// --- ask

async function submitAsk(ev) {
  ev.preventDefault();
  const q = $("question").value.trim();
  const err = $("ask-error");
  err.textContent = "";
  if (!q) { err.textContent = "Type a question first."; $("question").focus(); return; }
  const btn = $("ask-button");
  btn.disabled = true;
  btn.textContent = "Reading your meetings…";
  try {
    const r = await api("/api/ask", { question: q });
    $("answer").hidden = false;
    $("answer-text").textContent = r.answer || "No answer came back.";
    $("citations").replaceChildren(...r.citations.map(c => {
      const m = S && S.meetings.find(x => x.file === c.meeting);
      const label = (m ? `${m.date} · ${m.title}` : c.meeting) + (c.time ? ` · ${c.time}` : "");
      const where = m ? el("a", { href: `#/m/${m.file}` + (c.time ? `?t=${c.time}` : ""), text: label })
        : el("span", { class: "hint", text: label });
      return el("li", {}, where, c.quote ? el("q", { text: c.quote }) : null);
    }));
    $("answer-model").textContent = `Answered by ${r.model}. Check the quotes: AI answers can be wrong.`;
  } catch (e) {
    err.textContent = e.message;
  } finally {
    btn.disabled = false;
    btn.textContent = "Ask";
  }
}

// --- Google Meet / Zoom / Teams: record this computer; or transcribe an uploaded recording

async function startJob(ev, button, error, send) {
  ev.preventDefault();
  const b = $(button), label = b.textContent;
  $(error).textContent = "";
  b.disabled = true;
  try {
    if (S && BUSY.includes(S.bot.status)) throw new Error("Already busy with a notetaker, recording or upload; stop it first.");
    await send(b);
    location.hash = "#/live";
  } catch (e) {
    $(error).textContent = e instanceof TypeError ? "The upload didn't reach the app. Is it still running?" : e.message;
  } finally {
    b.disabled = false;
    b.textContent = label;
  }
}

for (const id of ["rec-lang", "up-lang"]) $(id).append(...[...$("lang").options].map(o => o.cloneNode(true)));
$("record-form").addEventListener("submit", ev => startJob(ev, "record-button", "record-error",
  () => api("/api/record", { lang: $("rec-lang").value })));
$("upload-form").addEventListener("submit", ev => startJob(ev, "upload-button", "upload-error", b => {
  const f = $("upload-file").files[0];
  if (!f) { $("upload-file").focus(); throw new Error("Pick a recording first."); }
  if (f.size > 4 * 1024 ** 3) throw new Error("That file is over 4 GB. Save just the audio and upload that.");
  b.textContent = "Uploading…";
  return api(`/api/upload?${new URLSearchParams({ name: f.name, lang: $("up-lang").value })}`, f);
}));

// --- wire up

$("join-form").addEventListener("submit", submitJoin);
$("join-at").addEventListener("input", updateJoinButton);
$("ask-form").addEventListener("submit", submitAsk);
$("stop-button").addEventListener("click", stopBot);
$("notes-button").addEventListener("click", generateNotes);
$("filter").addEventListener("input", applyFilter);
$("search").addEventListener("input", () => S && renderLibrary());
$("jump-latest").addEventListener("click", () => {
  const ol = $("live-transcript");
  ol.scrollTop = ol.scrollHeight;
  $("jump-latest").hidden = true;
});
$("live-transcript").addEventListener("scroll", e => {
  const ol = e.target;
  if (ol.scrollHeight - ol.scrollTop - ol.clientHeight < 60) $("jump-latest").hidden = true;
});
window.addEventListener("hashchange", () => route(true));
route(false);
poll();
