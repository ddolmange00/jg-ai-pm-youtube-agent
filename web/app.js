/* JG 유튜브 댓글 에이전트 — 대시보드 UI */
const $ = (sel) => document.querySelector(sel);
const el = (tag, cls, html) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (html !== undefined) node.innerHTML = html;
  return node;
};
const esc = (s) =>
  String(s === undefined || s === null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtNum = (n) => (n === null || n === undefined ? "—" : Number(n).toLocaleString("ko-KR"));

const S = {
  videos: [],
  freshMode: false,
  selectedId: null,
  selectedVideo: null,
  context: null,
  draft: "",
  validation: null,
  posting: null,
  settings: null,
  today: 0,
  dailyMax: 10,
  profiles: [],
  selectedProfile: "auto",
  autoRotate: true,
  hasComment: false,
  busy: false,
  jobTimer: null,
};

let selection = 0;
let generation = 0;
const drafts = new Map();
const edits = new Map();
function draftRequest(id, provider, fresh = false, previous = "") {
  const key = JSON.stringify([id, provider]);
  if (!fresh && drafts.has(key)) return drafts.get(key);
  const request = api("/api/draft", {method: "POST", body: JSON.stringify({video_id: id, provider, previous})});
  drafts.set(key, request);
  request.catch(() => { if (drafts.get(key) === request) drafts.delete(key); });
  return request;
}
function usable(p) { return p.ready && p.logged_in !== false; }

/* ── 공통 ─────────────────────────────────────────────── */
async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  let data = null;
  try {
    data = await res.json();
  } catch (e) {
    data = null;
  }
  if (!res.ok) {
    const detail = data && data.detail;
    const message =
      typeof detail === "string"
        ? detail
        : detail && detail.message
        ? detail.message
        : `요청 실패 (${res.status})`;
    const err = new Error(message);
    err.payload = data;
    err.status = res.status;
    throw err;
  }
  return data;
}

function toast(message, kind = "") {
  let wrap = document.querySelector(".toast-wrap");
  if (!wrap) {
    wrap = el("div", "toast-wrap");
    document.body.appendChild(wrap);
  }
  const node = el("div", `toast ${kind}`, esc(message));
  wrap.appendChild(node);
  setTimeout(() => node.remove(), 4200);
}

/* ── 상태 ─────────────────────────────────────────────── */
async function loadStatus() {
  try {
    const data = await api("/api/status");
    S.settings = data.settings;
    S.profiles = data.profiles;
    S.today = data.today_count;
    S.dailyMax = data.daily_max;
    S.autoRotate = data.settings.auto_rotate;
    $("#todayCount").textContent = data.today_count;
    $("#dailyMax").textContent = data.daily_max;
    $("#ruleDaily").textContent = data.daily_max;
    $("#ruleToday").textContent = data.today_count;
    $("#charMax").textContent = data.settings.max_chars;
    $("#autoRotate").checked = S.autoRotate;

    const ai = data.settings.ai_keys;
    const chip = $("#aiChip");
    if (ai.openai || ai.gemini) {
      chip.textContent = ai.openai ? "OpenAI 준비됨" : "Gemini 준비됨";
      chip.className = "chip on";
    } else {
      chip.textContent = "로컬 생성기";
      chip.className = "chip off";
    }
    renderProfiles();
    updatePostState();
  } catch (err) {
    toast("상태를 읽지 못했습니다: " + err.message, "bad");
  }
}

function renderProfiles() {
  const box = $("#profiles");
  const select = $("#accountSelect");
  const ready = S.profiles.filter(usable);
  if (!S.autoRotate && !ready.some(p => p.name === S.selectedProfile)) S.selectedProfile = ready[0]?.name || "";
  select.replaceChildren(new Option("준비된 프로필에서 자동 배정", "auto"));
  for (const p of S.profiles) {
    const option = new Option(p.name + (usable(p) ? "" : " · 로그인 필요"), p.name);
    option.disabled = !usable(p);
    select.add(option);
  }
  select.value = S.autoRotate ? "auto" : S.selectedProfile;
  box.innerHTML = "";
  if (!S.profiles.length) {
    box.appendChild(el("div", "empty", "프로필 정보를 읽는 중입니다."));
    return;
  }
  if (S.autoRotate) {
    const auto = el("div", "profile auto");
    auto.innerHTML = `<span class="dot ok"></span>
      <div><div class="pname">자동 배정</div>
      <div class="pstate">영상마다 유튜브1 → 2 → 3 순서로 돌아가며 배정</div></div>`;
    box.appendChild(auto);
  }
  S.profiles.forEach((p) => {
    const ready = p.ready;
    const loggedOut = p.logged_in === false;
    const selected = !S.autoRotate && S.selectedProfile === p.name;
    const row = el("div", `profile${selected ? " selected" : ""}`);
    const loginText =
      p.logged_in === true ? "로그인됨" : loggedOut ? "로그인 필요" : "로그인 확인 전";
    let state;
    let stateClass;
    if (ready && !loggedOut) {
      state = `사용 가능 · ${loginText}`;
      stateClass = "ok";
    } else {
      state = `${loginText} · ${esc((p.message || "").slice(0, 62))}`;
      stateClass = "bad";
    }
    row.innerHTML = `
      <span class="dot ${ready && !loggedOut ? "ok" : "bad"}"></span>
      <div style="flex:1 1 auto;min-width:0">
        <div class="pname">${esc(p.name)}</div>
        <div class="pstate ${stateClass}">${state}${p.in_use ? ' · 창 열려 있음' : ""}</div>
      </div>`;

    const actions = el("div", "actions");
    const openBtn = el("button", "btn small", "창 열기(로그인)");
    openBtn.title = "이 프로필 전용 크롬 창을 엽니다. 뜬 창에서 유튜브에 로그인하세요.";
    openBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      openProfile(p.name, openBtn);
    });
    actions.appendChild(openBtn);

    const copyBtn = el("button", "btn small ghost", ready ? "다시 복사" : "복사");
    copyBtn.title = "기존 크롬 프로필을 이 앱 전용 폴더로 복사합니다(보조).";
    copyBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (
        ready &&
        p.logged_in === true &&
        !confirm(
          `${p.name} 프로필을 크롬 원본에서 다시 복사할까요?\n지금 로그인된 상태가 복사한 쿠키로 바뀌며, 그 복사본이 복호화되지 않으면 로그인이 풀릴 수 있습니다.`
        )
      ) {
        return;
      }
      syncProfile(p.name, copyBtn, ready);
    });
    actions.appendChild(copyBtn);
    row.appendChild(actions);

    if (ready && !loggedOut && !S.autoRotate) {
      row.addEventListener("click", () => {
        S.selectedProfile = p.name;
        renderProfiles();
        updatePostState();
      });
    }
    box.appendChild(row);
  });
}

async function openProfile(name, btn) {
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = "여는 중…";
  try {
    const data = await api(`/api/profiles/${encodeURIComponent(name)}/open`, { method: "POST" });
    if (data.profiles) S.profiles = data.profiles;
    renderProfiles();
    updatePostState();
    toast(data.message || "크롬 창을 열었습니다.", "ok");
  } catch (err) {
    toast(err.message, "bad");
    btn.disabled = false;
    btn.textContent = label;
  }
}

async function syncProfile(name, btn, force = false) {
  btn.disabled = true;
  btn.textContent = "복사 중…";
  try {
    const data = await api(`/api/profiles/${encodeURIComponent(name)}/sync${force ? "?force=true" : ""}`, {
      method: "POST",
    });
    toast(data.message || "복사했습니다.", "ok");
    S.profiles = data.profiles;
    renderProfiles();
    updatePostState();
  } catch (err) {
    toast(err.message, "bad");
  } finally {
    btn.disabled = false;
  }
}

/* ── ① 영상 불러오기 ──────────────────────────────────── */
function renderVideoList(videos, mode) {
  const box = $("#videoList");
  box.innerHTML = "";
  S.videos = videos;
  S.freshMode = mode === "fresh";
  if (!videos.length) {
    box.appendChild(
      el("div", "empty", mode === "fresh"
        ? "<p>조건에 맞는 영상이 없습니다.</p><p class='muted'>조회수 1,000~5,000 · 시간당 150회 이상 · 72시간 이내 조건입니다. 잠시 뒤 다시 시도해 보세요.</p>"
        : "<p>영상이 없습니다.</p><p class='muted'>검색어를 바꿔 다시 시도해 보세요.</p>")
    );
    return;
  }
  videos.forEach((v) => {
    const card = el("div", `vcard${S.selectedId === v.video_id ? " selected" : ""}`);
    card.tabIndex = 0;
    card.setAttribute("role", "button");
    card.addEventListener("keydown", event => {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); selectVideo(v); }
    });
    card.dataset.id = v.video_id;
    const vph = v.views_per_hour ? Math.round(v.views_per_hour) : null;
    const badges = [];
    if (v.fresh) badges.push(`<span class="badge">▲ 시간당 ${fmtNum(vph)}회</span>`);
    if (v.fresh && v.estimated) badges.push(`<span class="badge teal">추정</span>`);
    card.innerHTML = `
      <img class="thumb" src="${esc(v.thumbnail)}" alt="" loading="lazy" />
      <div class="meta">
        <div class="title">${esc(v.title)}</div>
        <div class="sub">
          <span>${esc(v.channel || "")}</span>
          <span>·</span><span>${esc(v.published_text || "")}</span>
          <span>·</span><b>조회수 ${fmtNum(v.view_count)}</b>
        </div>
        <div class="sub">${badges.join(" ")}</div>
        <div class="fresh-draft hidden"></div>
      </div>`;
    card.addEventListener("click", () => selectVideo(v));
    box.appendChild(card);
  });
}

async function doSearch() {
  const btn = $("#btnSearch");
  btn.disabled = true;
  btn.textContent = "불러오는 중…";
  $("#listTitle").textContent = "영상 목록";
  $("#listMeta").textContent = "";
  try {
    const data = await api("/api/videos/search", {
      method: "POST",
      body: JSON.stringify({ keyword: $("#keyword").value.trim(), limit: Number($("#limit").value) }),
    });
    renderVideoList(data.videos, "search");
    $("#listMeta").textContent = `${data.count}개 · 최신순`;
  } catch (err) {
    toast(err.message, "bad");
  } finally {
    btn.disabled = false;
    btn.textContent = "영상 불러오기";
  }
}

async function doFresh() {
  const btn = $("#btnFresh");
  btn.disabled = true;
  btn.textContent = "찾는 중…";
  $("#listTitle").textContent = "‘연애’ 뜨기 직전";
  $("#listMeta").textContent = "";
  try {
    const data = await api("/api/videos/fresh", {
      method: "POST",
      body: JSON.stringify({ keyword: $("#keyword").value.trim() || "연애" }),
    });
    renderVideoList(data.videos, "fresh");
    const c = data.criteria;
    $("#listMeta").textContent = `${data.count}개 통과 / ${data.scanned}개 확인`;
    $("#freshHint").textContent = `조회수 ${fmtNum(c.min_views)}~${fmtNum(c.max_views)} · 시간당 ${c.min_views_per_hour}회 이상 · ${c.max_age_hours}시간 이내`;
    if (data.videos.length) generateFreshDrafts(data.videos);
    else toast("조건에 맞는 영상이 없습니다. 잠시 뒤 다시 시도해 보세요.");
  } catch (err) {
    toast(err.message, "bad");
  } finally {
    btn.disabled = false;
    btn.innerHTML = '<span class="spark">▲</span> \'연애\' 키워드 뜨기 직전 영상 찾기';
  }
}

async function generateFreshDrafts(videos) {
  const queue = [...videos];
  const worker = async () => {
    while (queue.length) {
      const v = queue.shift();
      const card = document.querySelector(`.vcard[data-id="${v.video_id}"]`);
      if (!card) continue;
      const slot = card.querySelector(".fresh-draft");
      slot.classList.remove("hidden");
      slot.innerHTML = '<span class="muted">초안 생성 중…</span>';
      try {
        const res = await draftRequest(v.video_id, $("#provider").value);
        slot.innerHTML = `<div class="mini-draft">${esc(res.comment || "")}</div>`;
      } catch (err) {
        slot.innerHTML = `<span class="muted">초안 생성 실패: ${esc(err.message)}</span>`;
      }
    }
  };
  await Promise.all([worker(), worker()]);
}

async function loadUrl() {
  const url = $("#videoUrl").value.trim();
  if (!url) return toast("영상 링크를 입력하세요.");
  const btn = $("#btnUrl");
  btn.disabled = true;
  btn.textContent = "확인 중…";
  try {
    const data = await api("/api/videos/from-url", { method: "POST", body: JSON.stringify({ url }) });
    const v = data.video;
    const exists = S.videos.some((x) => x.video_id === v.video_id);
    if (!exists) {
      S.videos = [v, ...S.videos];
      renderVideoList(S.videos, S.freshMode ? "fresh" : "search");
    }
    $("#videoUrl").value = "";
    selectVideo(v);
  } catch (err) {
    toast(err.message, "bad");
  } finally {
    btn.disabled = false;
    btn.textContent = "불러오기";
  }
}

/* ── ② 초안 ───────────────────────────────────────────── */
async function selectVideo(video) {
  const revision = ++selection;
  ++generation;
  $("#draftText").disabled = true;
  $("#btnGenerate").disabled = true;
  $("#evidenceLine").textContent = "원문을 읽는 중…";
  $("#evidenceLabel").textContent = "초안 근거";
  $("#checkSummary").textContent = "게시 전 검사";
  S.posting = null;
  S.hasComment = false;
  S.selectedId = video.video_id;
  S.selectedVideo = video;
  document.querySelectorAll(".vcard").forEach((c) =>
    c.classList.toggle("selected", c.dataset.id === video.video_id)
  );
  S.draft = "";
  S.validation = null;
  $("#draftEmpty").classList.add("hidden");
  $("#draftBody").classList.remove("hidden");
  $("#selectedCard").innerHTML = `
    <img src="${esc(video.thumbnail)}" alt="" />
    <div style="min-width:0">
      <div class="t">${esc(video.title)}</div>
      <div class="s">${esc(video.channel || "")} · 조회수 ${fmtNum(video.view_count)}</div>
      <a href="${esc(video.url)}" target="_blank" rel="noreferrer">유튜브에서 열기 ↗</a>
    </div>`;
  $("#concernText").textContent = "영상 내용을 읽는 중…";
  $("#draftText").value = "";
  $("#checks").innerHTML = "";
  $("#notes").innerHTML = "";
  $("#commentsList").innerHTML = "";
  $("#commentsCount").textContent = "0";
  $("#tagTranscript").textContent = "자막 확인 중";
  $("#tagTranscript").className = "tag";
  $("#tagComments").textContent = "댓글 확인 중";
  $("#tagComments").className = "tag";
  $("#tagAI").textContent = "초안 준비 중";
  $("#tagAI").className = "tag";
  updatePostState();
  $("#postTarget").textContent = "① " + video.title;
  updateCharCount();

  try {
    const ctx = await api(`/api/videos/${encodeURIComponent(video.video_id)}/context`);
    if (revision !== selection) return;
    S.context = ctx;
    renderContext(ctx);
    await generateDraft(false);
  } catch (err) {
    if (revision !== selection) return;
    $("#concernText").textContent = "영상 맥락을 읽지 못했습니다.";
    toast(err.message, "bad");
  }
}

function renderContext(ctx) {
  $("#tagTranscript").textContent = ctx.transcript_available ? "자막 사용" : "제목·설명 사용";
  $("#tagTranscript").className = "tag " + (ctx.transcript_available ? "ok" : "warn");
  $("#tagComments").textContent = ctx.comments.length ? `인기 댓글 ${ctx.comments.length}개` : "댓글 없음";
  $("#tagComments").className = "tag " + (ctx.comments.length ? "ok" : "warn");
  $("#commentsCount").textContent = ctx.comments.length;
  const list = $("#commentsList");
  list.innerHTML = "";
  ctx.comments.slice(0, 6).forEach((c) => {
    const li = el("li", "", `<span class="likes">♥ ${fmtNum(c.likes)}</span>${esc(c.text)}`);
    list.appendChild(li);
  });
  if (ctx.transcript_excerpt) {
    const li = el("li", "", `<span class="likes">자막</span>${esc(ctx.transcript_excerpt.slice(0, 180))}…`);
    list.appendChild(li);
  }
  renderNotes(ctx.notes);
}

function renderNotes(notes) {
  const box = $("#notes");
  box.innerHTML = "";
  (notes || []).slice(0, 4).forEach((n) => box.appendChild(el("div", "note", esc(n))));
}

async function generateDraft(fresh = true) {
  if (!S.selectedId) return;
  const id = S.selectedId;
  const revision = ++generation;
  const provider = $("#provider").value;
  const btn = $("#btnGenerate");
  btn.disabled = true;
  $("#draftText").disabled = true;
  S.validation = null;
  updatePostState();
  btn.textContent = "생성 중…";
  try {
    const res = await draftRequest(id, provider, Boolean(fresh), fresh ? $("#draftText").value : "");
    if (revision !== generation) return;
    if (fresh) edits.delete(id);
    S.draft = edits.get(id) ?? res.comment ?? "";
    S.validation = res.validation;
    $("#draftText").value = S.draft;
    $("#concernText").textContent = res.concern || "—";
    const label =
      res.provider && res.provider.startsWith("openai")
        ? "OpenAI 초안"
        : res.provider && res.provider.startsWith("gemini")
        ? "Gemini 초안"
        : "로컬 생성 초안";
    $("#tagAI").textContent = label;
    $("#tagAI").className = "tag " + (res.provider === "local" ? "warn" : "ok");
    renderNotes([...(res.context_notes || []), ...(res.notes || [])]);
    updateCharCount();
    const keys = S.settings && S.settings.ai_keys;
    $("#keyline").classList.toggle("hidden", Boolean((keys && (keys.openai || keys.gemini))));
  } catch (err) {
    if (revision === generation) toast(err.message, "bad");
  } finally {
    if (revision !== generation) return;
    btn.disabled = false;
    btn.textContent = "다시 생성";
    $("#draftText").disabled = false;
    await validateNow();
  }
}

function renderChecks(validation, posting) {
  const box = $("#checks");
  box.innerHTML = "";
  if (!validation) return;
  const evidence = validation.stats?.evidence;
  $("#evidenceLabel").textContent = evidence?.source ? evidence.source + " · 초안에 사용한 구절" : "초안 근거";
  const line = $("#evidenceLine");
  line.replaceChildren();
  if (evidence?.phrase) {
    const idx = evidence.line.indexOf(evidence.phrase);
    const mark = document.createElement("mark");
    mark.textContent = evidence.phrase;
    line.append(evidence.line.slice(0, idx), mark, evidence.line.slice(idx + evidence.phrase.length));
  } else line.textContent = "원문과 연결되는 구절을 확인해 주세요.";
  const failures = validation.checks.filter(c => !c.ok).length;
  $("#checkSummary").textContent = failures ? `수정 필요 · ${failures}개 항목` : "문장 검사 통과";
  $("#checkDetails").open = Boolean(failures);
  (validation.checks || []).forEach((c) => {
    const row = el("div", `check ${c.ok ? "ok" : "bad"}`);
    row.innerHTML = `<span class="ico">${c.ok ? "✓" : "!"}</span>
      <span><span class="name">${esc(c.label)}</span>
      ${c.detail ? `<span class="detail"> — ${esc(c.detail)}</span>` : ""}</span>`;
    box.appendChild(row);
  });
  if (posting && !posting.ok) {
    const row = el("div", "check bad");
    row.innerHTML = `<span class="ico">!</span><span><span class="name">게시 가능</span>
      <span class="detail"> — ${esc(posting.message)}</span></span>`;
    box.appendChild(row);
  }
}

function updateCharCount() {
  const text = $("#draftText").value || "";
  const max = (S.settings && S.settings.max_chars) || 120;
  const min = (S.settings && S.settings.min_chars) || 40;
  const count = text.trim().length;
  const node = $("#charCount");
  node.textContent = count;
  const box = node.parentElement;
  box.className = "counter" + (count >= min && count <= max ? " ok" : count > max ? " bad" : "");
}

/* 입력할 때마다 규칙 검사 (0.5초 디바운스) */
let validateTimer = null;
function scheduleValidate() {
  edits.set(S.selectedId, $("#draftText").value);
  S.validation = null;
  updatePostState();
  clearTimeout(validateTimer);
  validateTimer = setTimeout(validateNow, 500);
}

async function validateNow() {
  const revision = selection;
  const draftRevision = generation;
  if (!S.selectedId) return;
  const text = $("#draftText").value.trim();
  if (!text) {
    S.validation = null;
    $("#checks").innerHTML = "";
    $("#evidenceLine").textContent = "초안을 입력해 주세요.";
    $("#checkSummary").textContent = "게시 전 검사";
    updatePostState();
    return;
  }
  try {
    const res = await api("/api/draft/validate", {
      method: "POST",
      body: JSON.stringify({ video_id: S.selectedId, text }),
    });
    if (revision !== selection || draftRevision !== generation || text !== $("#draftText").value.trim()) return;
    S.validation = res.validation;
    S.posting = res.posting;
    S.hasComment = Boolean(res.posting && res.posting.code === "duplicate_video");
    $("#ruleDup").classList.toggle("hidden", !S.hasComment);
    renderChecks(res.validation, res.posting);
  } catch (err) {
    /* 검사 실패는 조용히 */
  }
  updatePostState();
}

/* ── ③ 게시 ───────────────────────────────────────────── */
function updatePostState() {
  const btn = $("#btnPost");
  const hint = $("#postHint");
  const reasons = [];
  if (!S.selectedId) reasons.push("영상을 선택하세요.");
  if (!S.validation || !S.validation.ok) reasons.push("초안이 규칙을 통과해야 합니다.");
  if (S.posting?.ok === false && !S.hasComment) reasons.push(S.posting.message);
  if (S.hasComment) reasons.push("이미 이 영상에 댓글을 달았습니다.");
  if (S.today >= S.dailyMax) reasons.push(`오늘 상한(${S.dailyMax}개)에 도달했습니다.`);
  const readyProfiles = (S.profiles || []).filter((p) => p.ready && p.logged_in !== false);
  if (!readyProfiles.length) reasons.push("사용 가능한 크롬 프로필이 없습니다. '창 열기(로그인)'으로 유튜브에 로그인하세요.");
  const busy = S.posting === true || S.busy;
  btn.disabled = reasons.length > 0 || busy;
  hint.textContent = reasons.length
    ? reasons.join(" ")
    : `'${S.autoRotate ? "자동 배정" : S.selectedProfile}' 프로필로 크롬이 열리고, 입력 → 게시 → 확인까지 화면에 보입니다.`;
}

async function postComment() {
  if (!S.selectedId) return;
  const text = $("#draftText").value.trim();
  if (!text) return toast("댓글 내용이 비어 있습니다.");
  S.posting = true;
  S.busy = true;
  updatePostState();
  $("#progressWrap").classList.remove("hidden");
  $("#postResult").classList.add("hidden");
  $("#steps").innerHTML = "";
  $("#progressBar").style.width = "2%";
  $("#progressMsg").textContent = "프로필 준비 중…";
  try {
    const res = await api("/api/comments", {
      method: "POST",
      body: JSON.stringify({
        video_id: S.selectedId,
        text,
        profile: S.autoRotate ? "auto" : S.selectedProfile,
        video_title: S.selectedVideo ? S.selectedVideo.title : "",
      }),
    });
    toast(`'${res.profile}' 프로필로 게시를 시작했습니다. 크롬 창을 확인하세요.`, "ok");
    pollJob(res.job_id);
  } catch (err) {
    S.posting = false;
    S.busy = false;
    updatePostState();
    const payload = err.payload && err.payload.detail;
    $("#progressMsg").textContent = "게시하지 못했습니다.";
    const box = $("#postResult");
    box.classList.remove("hidden");
    box.className = "result bad";
    box.textContent = err.message;
    if (payload && payload.validation) {
      renderChecks(payload.validation, null);
    }
    toast(err.message, "bad");
  }
}

function pollJob(jobId) {
  clearInterval(S.jobTimer);
  const tick = async () => {
    try {
      const job = await api(`/api/jobs/${jobId}`);
      $("#progressBar").style.width = `${job.progress}%`;
      $("#progressMsg").textContent = job.message;
      $("#liveProgress").classList.toggle("hidden", job.status !== "running");
      $("#liveProgress").textContent = job.profile + " · " + job.message;
      const steps = $("#steps");
      steps.innerHTML = "";
      job.steps.forEach((s, i) => {
        const li = el("li", i === job.steps.length - 1 ? "done" : "", esc(s.message));
        steps.appendChild(li);
      });
      if (["success", "unconfirmed"].includes(job.status)) {
        clearInterval(S.jobTimer);
        S.posting = false;
        S.busy = false;
        S.hasComment = job.video_id === S.selectedId;
        const url = job.result && job.result.comment_url;
        const shot = job.result && job.result.screenshots && job.result.screenshots.slice(-1)[0];
        const box = $("#postResult");
        box.classList.remove("hidden");
        const verified = job.status === "success";
        box.className = verified ? "result ok" : "result";
        box.innerHTML = `${verified ? "게시 확인됨" : "요청 전송 · 노출 확인 대기"} · <a href="${esc(url || ("https://www.youtube.com/watch?v=" + encodeURIComponent(job.video_id)))}" target="_blank" rel="noreferrer">${url ? "댓글 보기" : "영상 열기"} ↗</a>
          ${shot ? `<div><a href="/${esc(shot)}" target="_blank">화면 캡처 보기</a></div>` : ""}`;
        toast(verified ? "게시한 댓글을 확인했습니다." : "노출 확인 대기 · 중복 게시를 막았습니다.");
        loadStatus();
        loadHistory();
        updatePostState();
      } else if (job.status === "failed") {
        clearInterval(S.jobTimer);
        S.posting = false;
        S.busy = false;
        const box = $("#postResult");
        box.classList.remove("hidden");
        box.className = "result bad";
        box.innerHTML = `${esc(job.error || "게시에 실패했습니다.")}
          ${job.screenshot ? `<div><a href="/${esc(job.screenshot)}" target="_blank">실패 화면 캡처 보기</a></div>` : ""}`;
        toast("게시 실패 — " + (job.error || "").split("\n")[0], "bad");
        loadStatus();
        loadHistory();
        updatePostState();
      }
    } catch (err) {
      clearInterval(S.jobTimer);
      S.posting = false;
      S.busy = false;
      updatePostState();
      $("#liveProgress").classList.add("hidden");
      toast("진행 상태를 읽지 못했습니다: " + err.message, "bad");
    }
  };
  tick();
  S.jobTimer = setInterval(tick, 900);
}

/* ── 실행 기록 ────────────────────────────────────────── */
async function loadHistory() {
  try {
    const data = await api("/api/history?limit=60");
    S.today = data.today_count;
    S.dailyMax = data.daily_max;
    $("#todayCount").textContent = data.today_count;
    $("#dailyMax").textContent = data.daily_max;
    $("#ruleToday").textContent = data.today_count;
    $("#ruleDaily").textContent = data.daily_max;
    $("#recordsMeta").textContent = `오늘 ${data.today_count} / ${data.daily_max}개 · 최근 ${data.history.length}건`;
    const body = $("#historyBody");
    body.innerHTML = "";
    if (!data.history.length) {
      body.innerHTML = '<tr><td colspan="6" class="empty-cell">아직 기록이 없습니다.</td></tr>';
      return;
    }
    data.history.forEach((h) => {
      const label = { success: "성공", failed: "실패", pending: "진행중", unconfirmed: "확인 대기" }[h.status] || h.status;
      const tr = el("tr");
      tr.innerHTML = `
        <td class="t">${esc(h.posted_at_kst || h.created_at_kst)}</td>
        <td class="video-cell"><a href="${esc(h.url)}" target="_blank" rel="noreferrer">${esc(
        (h.video_title || h.video_id).slice(0, 46)
      )}</a></td>
        <td>${esc(h.profile || "-")}</td>
        <td class="comment-cell"><div class="txt">${esc(h.text)}</div>
          ${h.reason ? `<div class="reason">${esc(h.reason.split("\n")[0].slice(0, 90))}</div>` : ""}</td>
        <td><span class="status ${h.status}">${label}</span></td>
        <td>${h.comment_url ? `<a href="${esc(h.comment_url)}" target="_blank" rel="noreferrer">보기</a>` : "-"}</td>`;
      body.appendChild(tr);
    });
  } catch (err) {
    /* 무시 */
  }
}

/* ── 설정 ─────────────────────────────────────────────── */
function openSettings() {
  const s = S.settings;
  if (!s) return;
  $("#setDailyMax").value = s.daily_max_comments;
  $("#setMinChars").value = s.min_chars;
  $("#setMaxChars").value = s.max_chars;
  $("#setTyping").value = s.typing_delay_ms;
  $("#setAiProvider").value = s.ai_provider || "";
  $("#setCookies").value = s.cookies_from_browser || "";
  $("#configPath").textContent = "설정 파일: " + s.config_path;
  $("#keyStatus").textContent = `OpenAI ${s.ai_keys.openai ? "O" : "X"} · Gemini ${
    s.ai_keys.gemini ? "O" : "X"
  } · YouTube ${s.youtube_api ? "O" : "X"}`;
  $("#keyOpenai").value = "";
  $("#keyGemini").value = "";
  $("#keyYoutube").value = "";
  $("#settingsSaved").textContent = "";
  $("#settingsDialog").showModal();
}

async function saveSettings() {
  const btn = $("#btnSaveSettings");
  btn.disabled = true;
  try {
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        daily_max_comments: Number($("#setDailyMax").value) || 10,
        min_chars: Number($("#setMinChars").value) || 40,
        max_chars: Number($("#setMaxChars").value) || 120,
        typing_delay_ms: Number($("#setTyping").value),
        ai_provider: $("#setAiProvider").value,
        cookies_from_browser: $("#setCookies").value,
      }),
    });
    $("#settingsSaved").textContent = "저장했습니다.";
    await loadStatus();
  } catch (err) {
    toast(err.message, "bad");
  } finally {
    btn.disabled = false;
  }
}

async function saveKeys() {
  const persist = $("#persistKeys").checked;
  const fields = [
    ["openai", $("#keyOpenai").value.trim()],
    ["gemini", $("#keyGemini").value.trim()],
    ["youtube", $("#keyYoutube").value.trim()],
  ].filter(([, v]) => v);
  if (!fields.length) return toast("입력한 키가 없습니다.");
  try {
    for (const [provider, key] of fields) {
      await api("/api/keys", { method: "POST", body: JSON.stringify({ provider, key, persist }) });
    }
    toast("키를 적용했습니다. 초안을 다시 생성해 보세요.", "ok");
    $("#keyStatus").textContent = "키 적용됨";
    $("#keyOpenai").value = "";
    $("#keyGemini").value = "";
    $("#keyYoutube").value = "";
    await loadStatus();
    if (S.selectedId) generateDraft();
  } catch (err) {
    toast(err.message, "bad");
  }
}

/* 키 입력 줄에서 바로 저장 */
async function saveQuickKey() {
  const value = $("#aiKey").value.trim();
  if (!value) return toast("키를 입력하세요.");
  const provider = value.startsWith("AIza") ? "gemini" : "openai";
  try {
    await api("/api/keys", { method: "POST", body: JSON.stringify({ provider, key: value, persist: false }) });
    $("#aiKey").value = "";
    $("#keyline").classList.add("hidden");
    toast(`${provider} 키를 적용했습니다.`, "ok");
    await loadStatus();
    generateDraft();
  } catch (err) {
    toast(err.message, "bad");
  }
}

/* ── 이벤트 연결 ──────────────────────────────────────── */
$("#btnSearch").addEventListener("click", doSearch);
$("#btnFresh").addEventListener("click", doFresh);
$("#btnUrl").addEventListener("click", loadUrl);
$("#videoUrl").addEventListener("keydown", (e) => {
  if (e.key === "Enter") loadUrl();
});
$("#keyword").addEventListener("keydown", (e) => {
  if (e.key === "Enter") doSearch();
});
$("#btnGenerate").addEventListener("click", generateDraft);
$("#draftText").addEventListener("input", () => {
  updateCharCount();
  scheduleValidate();
});
$("#provider").addEventListener("change", generateDraft);
$("#btnPost").addEventListener("click", postComment);
$("#btnRefreshHistory").addEventListener("click", loadHistory);
$("#btnRefreshProfiles").addEventListener("click", loadStatus);
$("#btnSettings").addEventListener("click", openSettings);
$("#btnSaveSettings").addEventListener("click", (e) => {
  e.preventDefault();
  saveSettings();
});
$("#btnSaveKeys").addEventListener("click", saveKeys);
$("#btnSaveKey").addEventListener("click", saveQuickKey);
$("#autoRotate").addEventListener("change", async (e) => {
  S.autoRotate = e.target.checked;
  if (!S.autoRotate) {
    const ready = S.profiles.find((p) => p.ready);
    S.selectedProfile = ready ? ready.name : "유튜브1";
  }
  renderProfiles();
  updatePostState();
  try {
    await api("/api/config", {
      method: "POST",
      body: JSON.stringify({ auto_rotate: S.autoRotate }),
    });
  } catch (err) {
    /* 무시 */
  }
});

/* 시작 */
loadStatus().then(loadHistory);
setInterval(() => {
  if (!S.busy) loadStatus();
}, 15000);
/* 로그인 창을 닫고 대시보드로 돌아오면 프로필 상태를 바로 갱신한다 */
window.addEventListener("focus", () => {
  if (!S.busy) loadStatus();
});

function openProfileManager() {
  $("#profileDialog").showModal();
  loadStatus();
}
$("#manageProfiles").onclick = openProfileManager;
$("#setupAccount").onclick = openProfileManager;
$("#closeProfiles").onclick = () => $("#profileDialog").close();
$("#accountSelect").onchange = async event => {
  const selected = event.target.value;
  const auto = selected === "auto";
  try {
    await api("/api/config", {method: "POST", body: JSON.stringify({auto_rotate: auto})});
    S.autoRotate = auto;
    S.selectedProfile = selected;
    $("#autoRotate").checked = auto;
    renderProfiles();
    updatePostState();
  } catch (err) { toast(err.message, "bad"); await loadStatus(); }
};
