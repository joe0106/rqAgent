"use strict";

const STATUS_TEXT = {
  idle: "啟動中…",
  running: "LLM 處理中…",
  waiting_input: "等待你的回覆",
  waiting_review: "等待 Review 回覆",
  done: "已完成",
  error: "執行錯誤",
};

const els = {};
let sessions = [];
let activeId = localStorage.getItem("rqagent.ui.activeId") || null;
let detail = null;
let pollTimer = null;
let atBottom = true;
// transcript 增量渲染狀態：依 event.id 重用 DOM 節點，避免 polling 重建使 <details> 收起
let renderedSessionId = null;
let renderedMode = null; // "empty-no-session" | "empty-no-events" | "events"
const renderedRows = new Map(); // event.id -> { row, streamPre }
let runningRow = null;
let lastSidebarSignature = null;

function $(id) { return document.getElementById(id); }

async function api(path, options) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function fmtTime(ts) {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleTimeString("zh-TW", {
    hour: "2-digit", minute: "2-digit",
  });
}

function progressText(current) {
  const snap = current.snapshot || {};
  // values snapshot 可能比 waiting 中的 prompt 落後一格，用 pending prompt 的 "n/m" 補正
  const prompt = current.pending_prompt || "";
  const m = prompt.match(/(\d+)\s*\/\s*(\d+)/);
  const attempts = m ? Number(m[1]) : snap.req_total_attempts || 0;
  const minAttempts = m ? Number(m[2]) : snap.req_min_attempt || 0;
  const parts = [];
  if (minAttempts) parts.push(`需求敘述 ${attempts}/${minAttempts} 則`);
  if (snap.req_complete_score) {
    parts.push(`完整度 ${snap.req_complete_score}/${snap.req_score_threshold || 8}`);
  }
  if (snap.has_draft) parts.push("草稿已產生");
  if (snap.review_action) parts.push(`上次動作：${snap.review_action}`);
  return parts.join(" · ");
}

/* ---------------- sidebar ---------------- */
function renderSidebar() {
  const signature = JSON.stringify({
    activeId,
    sessions: sessions.map((s) => [s.id, s.title, s.status, s.message_count, s.updated_at]),
  });
  if (signature === lastSidebarSignature) return;
  lastSidebarSignature = signature;
  const list = $("sessionList");
  list.textContent = "";
  if (!sessions.length) {
    const li = document.createElement("li");
    li.className = "sessions-empty";
    li.textContent = "尚無任何 session。點上方「新增 session」開始第一份需求整理。";
    list.appendChild(li);
    return;
  }
  for (const s of sessions) {
    const li = document.createElement("li");
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "session-item" + (s.id === activeId ? " active" : "");
    btn.addEventListener("click", () => selectSession(s.id, true));

    const dot = document.createElement("span");
    dot.className = `session-dot dot-${s.status}`;

    const text = document.createElement("span");
    text.className = "session-text";
    const name = document.createElement("span");
    name.className = "session-name";
    name.textContent = s.title;
    const sub = document.createElement("span");
    sub.className = "session-sub";
    sub.textContent = `${STATUS_TEXT[s.status] || s.status} · ${s.message_count} 則 · ${fmtTime(s.updated_at)}`;
    text.append(name, sub);
    btn.append(dot, text);
    li.appendChild(btn);
    list.appendChild(li);
  }
}

/* ---------------- transcript ---------------- */
function bubbleFor(event) {
  const row = document.createElement("div");
  row.className = `row ${event.role === "user" ? "user" : event.type === "review" || event.role === "assistant" ? "assistant" : "system"}`;
  const bubble = document.createElement("div");

  if (event.type === "review") {
    bubble.className = "bubble assistant review-card";
    const label = document.createElement("span");
    label.className = "bubble-label";
    label.textContent = "需求草稿 REVIEW";
    bubble.appendChild(label);
    if (event.outline) {
      const outline = document.createElement("div");
      outline.className = "outline";
      outline.textContent = event.outline;
      bubble.appendChild(outline);
    }
    if (event.draft) {
      const details = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = "展開完整草稿";
      const pre = document.createElement("pre");
      pre.textContent = event.draft;
      details.append(summary, pre);
      bubble.appendChild(details);
    }
    if (event.text) {
      const q = document.createElement("div");
      q.textContent = event.text;
      bubble.appendChild(q);
    }
  } else if (event.type === "draft" || event.type === "answer") {
    bubble.className = "bubble assistant";
    const label = document.createElement("span");
    label.className = "bubble-label";
    label.textContent = event.type === "draft" ? "草稿串流中" : "草稿問題解答";
    const pre = document.createElement("pre");
    pre.className = "draft-stream";
    pre.textContent = event.text;
    bubble.append(label, pre);
  } else {
    bubble.className = `bubble ${event.type === "error" ? "error" : event.role}`;
    if (event.role !== "user") {
      const label = document.createElement("span");
      label.className = "bubble-label";
      label.textContent =
        event.type === "score" ? "系統" :
        event.type === "usage" ? "Token 用量" :
        event.type === "tool" ? "存檔結果" :
        "rqAgent";
      bubble.appendChild(label);
    }
    bubble.appendChild(document.createTextNode(event.text));
  }
  row.appendChild(bubble);
  return row;
}

function emptyState(html) {
  const empty = document.createElement("div");
  empty.className = "empty-state";
  empty.innerHTML = html;
  return empty;
}

function renderTranscript() {
  const box = $("transcript");
  const sessionId = detail ? detail.id : null;

  // server 的 events 為 append-only，只有 draft/answer 的 text 會就地變長（同 id），故可依 id 對帳增量渲染
  if (sessionId !== renderedSessionId) {
    renderedSessionId = sessionId;
    renderedRows.clear();
    runningRow = null;
    renderedMode = null;
    box.textContent = "";
  }

  const events = detail ? detail.events || [] : [];
  if (!detail || !events.length) {
    const mode = detail ? "empty-no-events" : "empty-no-session";
    if (renderedMode !== mode) {
      renderedRows.clear();
      runningRow = null;
      renderedMode = mode;
      box.textContent = "";
      box.appendChild(emptyState(detail
        ? '<div class="big">&#9997;&#65039;</div><h3>描述你的需求</h3>' +
          "<p>rqAgent 會先打招呼並提出第一個問題，請在下方輸入框回答第一個功能性需求。你可以隨時切換到其他 session，進度不會互相干擾。</p>"
        : '<div class="big">&#128172;</div><h3>開始一新的需求整理</h3>' +
          "<p>點左欄「新增 session」，rqAgent 會先打招呼並提出第一個問題；在下方輸入框回答你想要的系統功能，流程會逐則向你追問（預設至少 5 則），完成度達標後自動產生需求草稿並進入 Review。</p>"));
    }
    return;
  }
  if (renderedMode !== "events") {
    renderedRows.clear();
    runningRow = null;
    renderedMode = "events";
    box.textContent = "";
  }

  const nearBottom =
    box.scrollHeight - box.scrollTop - box.clientHeight < 90 || atBottom;
  let changed = false;
  const seen = new Set();
  for (const event of events) {
    seen.add(event.id);
    const existing = renderedRows.get(event.id);
    if (existing) {
      if (existing.streamPre && existing.streamPre.textContent !== event.text) {
        existing.streamPre.textContent = event.text;
        changed = true;
      }
      continue;
    }
    const row = bubbleFor(event);
    renderedRows.set(event.id, {
      row,
      streamPre: row.querySelector("pre.draft-stream"),
    });
    if (runningRow) box.insertBefore(row, runningRow);
    else box.appendChild(row);
    changed = true;
  }
  for (const [id, entry] of renderedRows) {
    if (!seen.has(id)) {
      entry.row.remove();
      renderedRows.delete(id);
      changed = true;
    }
  }

  if (detail.status === "running") {
    if (!runningRow) {
      runningRow = document.createElement("div");
      runningRow.className = "row system";
      const bubble = document.createElement("div");
      bubble.className = "bubble system";
      bubble.textContent = "處理中…";
      runningRow.appendChild(bubble);
      box.appendChild(runningRow);
      changed = true;
    }
  } else if (runningRow) {
    runningRow.remove();
    runningRow = null;
    changed = true;
  }

  if (changed && nearBottom) {
    box.scrollTop = box.scrollHeight;
    atBottom = true;
  }
}

/* ---------------- header / composer state ---------------- */
function renderDetail() {
  const title = $("activeTitle");
  const meta = $("headerMeta");
  const pill = $("statusPill");
  const input = $("composerInput");
  const send = $("sendBtn");

  if (!detail) {
    title.textContent = "尚未選擇 session";
    meta.textContent = "";
    pill.textContent = "idle";
    pill.className = "status-pill status-idle";
    $("reviewChips").hidden = true;
    input.disabled = true;
    send.disabled = true;
    input.placeholder = "先點「新增 session」，再開始描述你的需求…";
    $("renameBtn").disabled = true;
    $("deleteBtn").disabled = true;
    renderTranscript();
    return;
  }

  title.textContent = detail.title;
  meta.textContent = progressText(detail);
  pill.textContent = STATUS_TEXT[detail.status] || detail.status;
  pill.className = `status-pill status-${detail.status}`;
  $("renameBtn").disabled = false;
  $("deleteBtn").disabled = false;

  const finished = detail.status === "done" || detail.status === "error";
  input.disabled = finished;
  send.disabled = finished;
  $("reviewChips").hidden = detail.status !== "waiting_review";

  if (detail.status === "waiting_input") {
    input.placeholder = "回答上方 rqAgent 的問題…";
  } else if (detail.status === "waiting_review") {
    input.placeholder = "回覆「存檔」，或描述想改善／想問的問題（也可輸入 /status、/history）…";
  } else if (detail.status === "running") {
    input.placeholder = "訊息會先排入佇列，於下一個提問時送出…";
  } else if (finished) {
    input.placeholder = "這個 session 已結束，請點左欄「新增 session」開始新的需求整理。";
  } else {
    input.placeholder = "描述你想要的功能性需求…";
  }
  renderTranscript();
}

/* ---------------- data flow ---------------- */
async function loadSessions() {
  const data = await api("/api/sessions");
  sessions = data.sessions;
  if (activeId && !sessions.some((s) => s.id === activeId)) {
    activeId = null;
    detail = null;
    localStorage.removeItem("rqagent.ui.activeId");
  }
  renderSidebar();
}

async function loadDetail() {
  if (!activeId) { renderDetail(); return; }
  try {
    detail = await api(`/api/sessions/${activeId}`);
  } catch {
    activeId = null;
    detail = null;
    localStorage.removeItem("rqagent.ui.activeId");
    await loadSessions();
  }
  renderDetail();
}

async function refresh() {
  await loadSessions();
  await loadDetail();
}

function startPolling() {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = setInterval(() => { refresh().catch(() => {}); }, 1000);
}

async function selectSession(id, focusInput) {
  activeId = id;
  localStorage.setItem("rqagent.ui.activeId", id);
  atBottom = true;
  await refresh();
  if (focusInput) $("composerInput").focus();
}

async function createSession() {
  const created = await api("/api/sessions", { method: "POST", body: "{}" });
  activeId = created.id;
  localStorage.setItem("rqagent.ui.activeId", created.id);
  atBottom = true;
  await refresh();
  $("composerInput").focus();
}

async function sendMessage(text) {
  const value = (text ?? $("composerInput").value).trim();
  if (!value || !activeId) return;
  $("composerInput").value = "";
  await api(`/api/sessions/${activeId}/messages`, {
    method: "POST",
    body: JSON.stringify({ text: value }),
  });
  atBottom = true;
  await refresh();
}

/* ---------------- events ---------------- */
function bindEvents() {
  $("newSessionBtn").addEventListener("click", () =>
    createSession().catch((e) => alert(`建立 session 失敗：${e.message}`)));

  $("composer").addEventListener("submit", (e) => {
    e.preventDefault();
    sendMessage().catch((err) => alert(err.message));
  });

  // 送出由 form 的隱含提交（implicit submission）負責：單行 input 按 Enter
  // 原生觸發 submit，且瀏覽器會抑制 IME 組字期間那次 Enter 的送出，故不另設 keydown。

  $("transcript").addEventListener("scroll", () => {
    const box = $("transcript");
    atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 90;
  });

  $("renameBtn").addEventListener("click", async () => {
    if (!detail) return;
    const title = window.prompt("Session 名稱", detail.title);
    if (!title || !title.trim()) return;
    await api(`/api/sessions/${detail.id}/rename`, {
      method: "POST",
      body: JSON.stringify({ title: title.trim() }),
    }).catch((e) => alert(e.message));
    await refresh();
  });

  $("deleteBtn").addEventListener("click", async () => {
    if (!detail) return;
    if (!window.confirm(`確定刪除 session「${detail.title}」嗎？進行中的對話會停止。`)) return;
    await api(`/api/sessions/${detail.id}`, { method: "DELETE" }).catch(() => {});
    activeId = null;
    detail = null;
    localStorage.removeItem("rqagent.ui.activeId");
    await loadSessions();
    if (sessions.length) await selectSession(sessions[0].id, false);
    else renderDetail();
  });

  $("reviewChips").addEventListener("click", (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const input = $("composerInput");
    if (btn.dataset.send) {
      sendMessage(btn.dataset.send).catch((err) => alert(err.message));
    } else if (btn.dataset.fill) {
      input.value = btn.dataset.fill;
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
    }
  });
}

async function init() {
  bindEvents();
  try {
    await loadSessions();
    if (!activeId && sessions.length) activeId = sessions[0].id;
    if (activeId) {
      localStorage.setItem("rqagent.ui.activeId", activeId);
      detail = await api(`/api/sessions/${activeId}`).catch(() => null);
    }
    renderSidebar();
    renderDetail();
  } catch (e) {
    $("transcript").innerHTML = "";
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.innerHTML =
      '<div class="big">&#9888;&#65039;</div><h3>連不到 UI server</h3>' +
      `<p>請確認已執行 <code>uv run python ui_server.py</code> 後再重新整理。${e.message}</p>`;
    $("transcript").appendChild(empty);
  }
  startPolling();
}

init();
