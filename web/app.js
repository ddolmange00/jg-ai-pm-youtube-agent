/* 댓글 스튜디오 — 작업 / 실행 기록 / 설정 */
window.__errors = [];
window.addEventListener("error", (e) => window.__errors.push(`${e.message} @${e.lineno}:${e.colno}`));
const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));
const esc = (s) =>
  String(s === undefined || s === null ? "" : s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
const fmt = (n) => (n === null || n === undefined || n === "" ? "—" : Number(n).toLocaleString("ko-KR"));
const clamp = (n, min, max) => Math.max(min, Math.min(max, n));
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

const S = {
  view: "work",
  videos: [],
  freshMode: false,
  selectedVideo: null,
  context: null,
  drafts: {},
  validation: null,
  posting: null,
  hasComment: false,
  busy: false,
  postingNow: false,
  jobTimer: null,
  validateSeq: 0,
  validating: false,
  profiles: [],
  settings: null,
  today: 0,
  dailyMax: 10,
  activeProfile: localStorage.getItem("jg.activeProfile") || "",
  autoRotate: true,
  stats: null,
  history: { days: 0, status: "", profile: "", q: "" },
  historyTimer: null,
  ctxTab: "comments",
  lastDraftAt: 0,
};

/* ── 공통 ─────────────────────────────────────────────────── */
async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  let data = null;
  try { data = await res.json(); } catch (_) { data = null; }
  if (!res.ok) {
    const detail = data && data.detail;
    const message =
      typeof detail === "string" ? detail
      : detail && detail.message ? detail.message
      : `요청 실패 (${res.status})`;
    const err = new Error(message);
    err.payload = data;
    err.status = res.status;
    throw err;
  }
  return data;
}

function toast(message, kind = "") {
  const wrap = $("#toastWrap");
  const node = document.createElement("div");
  node.className = `toast ${kind}`;
  node.textContent = message;
  wrap.appendChild(node);
  setTimeout(() => node.remove(), 4200);
}

function hueFor(name) {
  let hash = 0;
  for (let i = 0; i < String(name).length; i += 1) hash = (hash * 31 + String(name).charCodeAt(i)) % 360;
  return 12 + (hash % 330);
}

function avatarText(name) {
  const digits = (String(name).match(/\d+/) || [])[0];
  if (digits) return digits.slice(-2);
  return String(name || "?").trim().slice(0, 1) || "?";
}

function avatarHtml(name, extra = "") {
  return `<span class="avatar ${extra}" style="--h:${hueFor(name)}">${esc(avatarText(name))}</span>`;
}

function profileByName(name) {
  return S.profiles.find((p) => p.name === name) || null;
}

function activeProfileName() {
  if (S.activeProfile === "auto") return "자동 배정";
  return S.activeProfile || (S.profiles[0] && S.profiles[0].name) || "유튜브1";
}

function activePersona() {
  const p = profileByName(S.activeProfile);
  return p && p.persona ? p.persona : "";
}

function draftKey(profile = S.activeProfile) {
  return `${S.selectedVideo ? S.selectedVideo.video_id : ""}::${profile || "auto"}`;
}

function currentDraft() {
  return S.drafts[draftKey()] || null;
}

function setActiveProfile(name) {
  S.activeProfile = name || "auto";
  localStorage.setItem("jg.activeProfile", S.activeProfile);
}

function providerLabel(provider) {
  if (!provider) return "로컬 생성";
  if (String(provider).startsWith("openai")) return "OpenAI 초안";
  if (String(provider).startsWith("gemini")) return "Gemini 초안";
  return "로컬 생성";
}

// 지금 설정으로 실제 쓰일 공급자·모델·추론 수준
function activeModelInfo() {
  const s = S.settings || {};
  const provider = s.ai_provider || "auto";
  const level = (s.ai_reasoning_level || "medium").toUpperCase();
  const keys = s.ai_keys || {};
  let name = "Local";
  if (provider === "openai") name = s.ai_openai_model || "gpt-4o-mini";
  else if (provider === "gemini") name = s.ai_gemini_model || "gemini-2.5-flash";
  else if (provider !== "local") {
    if (keys.openai) name = s.ai_openai_model || "gpt-4o-mini";
    else if (keys.gemini) name = s.ai_gemini_model || "gemini-2.5-flash";
  }
  return { name, level };
}

function renderActiveModel() {
  const modelEl = $("#activeModelLabel");
  const levelEl = $("#activeReasoningLabel");
  if (!modelEl || !levelEl) return;
  const info = activeModelInfo();
  modelEl.textContent = info.name;
  levelEl.textContent = info.level;
}

/* ── 화면 전환 ────────────────────────────────────────────── */
function showView(name) {
  S.view = name;
  ["work", "history", "settings"].forEach((view) => {
    $(`#view-${view}`).classList.toggle("hidden", view !== name);
  });
  $$(".tab").forEach((tab) => tab.classList.toggle("active", tab.dataset.view === name));
  if (name === "history") loadHistory();
  if (name === "settings") renderSettings();
}

function route() {
  const name = (location.hash || "#/work").replace("#/", "").replace("/", "");
  showView(["work", "history", "settings"].includes(name) ? name : "work");
}

/* ── 상태 ─────────────────────────────────────────────────── */
async function loadStatus() {
  try {
    const data = await api("/api/status");
    S.settings = data.settings;
    S.profiles = data.profiles || [];
    S.today = data.today_count || 0;
    S.dailyMax = data.daily_max || 10;
    S.autoRotate = Boolean(data.settings && data.settings.auto_rotate);
    S.stats = data.stats || S.stats;

    if (S.activeProfile !== "auto" && !S.profiles.some((p) => p.name === S.activeProfile)) {
      const first = S.profiles[0];
      setActiveProfile(first ? first.name : "auto");
    }

    renderTop();
    renderAccountStrip();
    renderProfileFilter();
    if (S.view === "settings") renderSettingsProfiles();
    updatePublishState();
  } catch (err) {
    toast("상태를 읽지 못했습니다: " + err.message, "bad");
  }
}

function renderTop() {
  $("#todayCount").textContent = S.today;
  $("#dailyMax").textContent = S.dailyMax;
  $("#railToday").textContent = S.today;
  $("#railMax").textContent = S.dailyMax;
  const pct = S.dailyMax ? clamp((S.today / S.dailyMax) * 100, 0, 100) : 0;
  $("#todayBar").style.width = `${pct}%`;
  $("#historyBadge").textContent = S.stats ? S.stats.today : S.today;

  const stack = $("#accountStack");
  stack.innerHTML = "";
  const shown = S.profiles.slice(0, 4);
  shown.forEach((p) => {
    const btn = document.createElement("span");
    btn.className = `avatar${p.name === S.activeProfile ? " active" : ""}${p.ready && p.logged_in !== false ? "" : " offline"}`;
    btn.style.setProperty("--h", hueFor(p.name));
    btn.textContent = avatarText(p.name);
    btn.title = `${p.name}${p.persona ? " · " + p.persona : ""}${p.ready ? "" : " (로그인 필요)"}`;
    btn.addEventListener("click", () => {
      setActiveProfile(p.name);
      if (location.hash !== "#/work") location.hash = "#/work";
      renderAccountStrip();
      ensureDraft(p.name);
      updatePublishState();
    });
    stack.appendChild(btn);
  });
  if (!shown.length) {
    stack.innerHTML = `<span class="muted" style="font-size:10.5px">프로필 없음</span>`;
  }
  renderActiveModel();
}

/* ── 프로필 ───────────────────────────────────────────────── */
function renderAccountStrip() {
  const box = $("#accountStrip");
  if (!box) return;
  box.innerHTML = "";
  if (!S.profiles.length) {
    box.innerHTML = `<button class="account-chip" id="chipAdd">+ 프로필 추가</button>`;
    const add = $("#chipAdd");
    if (add) add.addEventListener("click", openProfileDialog);
    return;
  }
  S.profiles.forEach((p) => {
    const ready = p.ready && p.logged_in !== false;
    const hasDraft = Boolean(S.drafts[`${S.selectedVideo ? S.selectedVideo.video_id : ""}::${p.name}`]);
    const chip = document.createElement("button");
    chip.className = `account-chip${S.activeProfile === p.name ? " active" : ""}`;
    chip.title = `${p.name}${p.persona ? " · " + p.persona : ""}${ready ? "" : " · 로그인 필요"}`;
    chip.innerHTML = `${avatarHtml(p.name)}<span>${esc(p.name)}</span>
      <span class="ready-dot${ready ? "" : " bad"}"></span>
      ${hasDraft ? '<span class="draft-dot"></span>' : ""}`;
    chip.addEventListener("click", () => {
      setActiveProfile(p.name);
      renderAccountStrip();
      ensureDraft(p.name);
      updatePublishState();
    });
    box.appendChild(chip);
  });
  if (S.autoRotate) {
    const chip = document.createElement("button");
    chip.className = `account-chip${S.activeProfile === "auto" ? " active" : ""}`;
    chip.title = "게시할 때마다 사용 가능한 계정을 돌아가며 씁니다";
    chip.innerHTML = `<span class="avatar" style="--h:200">↻</span><span>자동 배정</span>`;
    chip.addEventListener("click", () => {
      setActiveProfile("auto");
      renderAccountStrip();
      ensureDraft("auto");
      updatePublishState();
    });
    box.appendChild(chip);
  }
}

function renderSettingsProfiles() {
  const box = $("#settingsProfiles");
  if (!box) return;
  if (document.activeElement && document.activeElement.closest("#settingsProfiles")) return;
  box.innerHTML = "";
  if (!S.profiles.length) {
    box.innerHTML = `<div class="history-empty">아직 프로필이 없습니다. 아래에서 추가하세요.</div>`;
    return;
  }
  S.profiles.forEach((p) => {
    const ready = p.ready && p.logged_in !== false;
    const row = document.createElement("div");
    row.className = "profile-row";
    row.innerHTML = `
      ${avatarHtml(p.name)}
      <div>
        <div class="profile-name">${esc(p.name)}</div>
        <div class="profile-state ${ready ? "ok" : "bad"}">${ready ? "사용 가능 · 로그인됨" : esc((p.message || "로그인 필요").slice(0, 46))}</div>
      </div>
      <input class="profile-persona" data-profile="${esc(p.name)}" value="${esc(p.persona || "")}" placeholder="말투·페르소나 (예: 20대 직장인, 담담한 존댓말)" />
      <div class="profile-actions">
        <button class="btn btn-ghost" data-act="open" data-profile="${esc(p.name)}">창 열기</button>
        <button class="btn btn-ghost" data-act="copy" data-profile="${esc(p.name)}" title="기존 크롬 프로필을 이 앱 전용 폴더로 복사합니다(보조). 보통은 [창 열기]로 로그인하면 됩니다.">복사</button>
        <button class="btn btn-ghost danger" data-act="delete" data-profile="${esc(p.name)}">삭제</button>
      </div>`;
    box.appendChild(row);
  });
}

async function savePersona(input) {
  const name = input.dataset.profile;
  try {
    await api(`/api/profiles/${encodeURIComponent(name)}`, {
      method: "PATCH",
      body: JSON.stringify({ persona: input.value.trim() }),
    });
    toast(`'${name}' 말투를 저장했습니다.`, "ok");
    await loadStatus();
  } catch (err) {
    toast(err.message, "bad");
  }
}

async function openProfileWindow(name) {
  try {
    const data = await api(`/api/profiles/${encodeURIComponent(name)}/open`, { method: "POST" });
    toast(data.message || "크롬 창을 열었습니다.", "ok");
    await loadStatus();
  } catch (err) {
    toast(err.message, "bad");
  }
}

async function syncProfile(name) {
  const p = profileByName(name);
  if (
    p &&
    p.ready &&
    p.logged_in === true &&
    !confirm(
      `${name} 프로필을 크롬 원본에서 다시 복사할까요?\n지금 로그인된 상태가 복사한 쿠키로 바뀌며, 그 복사본이 복호화되지 않으면 로그인이 풀릴 수 있습니다.`
    )
  ) {
    return;
  }
  try {
    const data = await api(`/api/profiles/${encodeURIComponent(name)}/sync`, { method: "POST" });
    toast(data.message || "복사했습니다.", "ok");
    if (data.profiles) S.profiles = data.profiles;
    await loadStatus();
    renderSettingsProfiles();
  } catch (err) {
    toast(err.message, "bad");
  }
}

async function deleteProfile(name) {
  if (!confirm(`'${name}' 프로필을 목록에서 뺄까요?\n로그인 폴더는 남겨 두어 다시 추가하면 그대로 쓸 수 있습니다.`)) return;
  try {
    const data = await api(`/api/profiles/${encodeURIComponent(name)}`, { method: "DELETE" });
    toast(data.message || "프로필을 뺐습니다.", "ok");
    if (S.activeProfile === name) setActiveProfile("auto");
    await loadStatus();
    renderSettingsProfiles();
  } catch (err) {
    toast(err.message, "bad");
  }
}

function openProfileDialog() {
  let n = S.profiles.length + 1;
  while (S.profiles.some((p) => p.name === `유튜브${n}`)) n += 1;
  $("#profileName").value = `유튜브${n}`;
  $("#profilePersona").value = "";
  $("#profileOpen").checked = true;
  $("#profileDialogMsg").textContent = "";
  $("#profileDialog").showModal();
  setTimeout(() => $("#profileName").focus(), 30);
}

async function requestProfileCreate(name, persona, open) {
  return api("/api/profiles", {
    method: "POST",
    body: JSON.stringify({ name, persona, open_window: open }),
  });
}

async function createProfile() {
  const name = $("#profileName").value.trim();
  const persona = $("#profilePersona").value.trim();
  const open = $("#profileOpen").checked;
  if (!name) return toast("프로필 이름을 입력하세요.", "bad");
  const btn = $("#btnCreateProfile");
  btn.disabled = true;
  btn.textContent = "추가 중…";
  try {
    const data = await requestProfileCreate(name, persona, open);
    toast(data.message || "프로필을 추가했습니다.", "ok");
    $("#profileDialog").close();
    setActiveProfile(name);
    await loadStatus();
    renderSettingsProfiles();
  } catch (err) {
    $("#profileDialogMsg").textContent = err.message;
  } finally {
    btn.disabled = false;
    btn.textContent = "추가하기";
  }
}

async function createProfileFromSettings() {
  const nameInput = $("#newProfileName");
  const personaInput = $("#newProfilePersona");
  const name = nameInput.value.trim();
  const persona = personaInput.value.trim();
  const open = $("#newProfileOpen").checked;
  if (!name) return toast("프로필 이름을 입력하세요.", "bad");
  const btn = $("#btnAddProfileSettings");
  btn.disabled = true;
  btn.textContent = "추가 중…";
  try {
    const data = await requestProfileCreate(name, persona, open);
    toast(data.message || "프로필을 추가했습니다.", "ok");
    nameInput.value = "";
    personaInput.value = "";
    setActiveProfile(name);
    await loadStatus();
    renderSettingsProfiles();
  } catch (err) {
    toast(err.message, "bad");
  } finally {
    btn.disabled = false;
    btn.textContent = "추가";
  }
}

/* ── ① 영상 ───────────────────────────────────────────────── */
function renderVideoList(videos, mode) {
  const box = $("#videoList");
  box.innerHTML = "";
  S.videos = videos;
  S.freshMode = mode === "fresh";
  if (!videos.length) {
    box.innerHTML = `
      <div class="empty-state">
        <div class="empty-icon">⌕</div>
        <p>${mode === "fresh" ? "조건에 맞는 영상이 없어요." : "영상이 없어요."}</p>
        <span>${mode === "fresh"
          ? "조회수 1,000~5,000 · 시간당 150회 이상 · 72시간 이내 조건입니다."
          : "검색어를 바꿔 다시 시도해 보세요."}</span>
      </div>`;
    return;
  }
  videos.forEach((v) => {
    const card = document.createElement("div");
    card.className = `vcard${S.selectedVideo && S.selectedVideo.video_id === v.video_id ? " selected" : ""}`;
    card.dataset.id = v.video_id;
    const badges = [];
    if (v.fresh) badges.push(`<span class="badge">▲ 시간당 ${fmt(Math.round(v.views_per_hour || 0))}회</span>`);
    if (v.fresh && v.estimated) badges.push(`<span class="badge teal">추정</span>`);
    if (v.duration_text) badges.push(`<span class="badge gray">${esc(v.duration_text)}</span>`);
    card.innerHTML = `
      <img class="thumb" src="${esc(v.thumbnail)}" alt="" loading="lazy" />
      <div class="meta">
        <div class="title">${esc(v.title)}</div>
        <div class="sub">
          <span>${esc(v.channel || "")}</span><span>·</span>
          <span>${esc(v.published_text || "")}</span><span>·</span>
          <b>${fmt(v.view_count)}회</b>
        </div>
        <div class="badges">${badges.join("")}</div>
        <div class="fresh-draft hidden"></div>
      </div>`;
    card.addEventListener("click", () => selectVideo(v));
    box.appendChild(card);
  });
}

async function doSearch() {
  const btn = $("#btnSearch");
  btn.disabled = true;
  btn.textContent = "불러오는 중";
  $("#listTitle").textContent = "최신 영상";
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
    btn.textContent = "불러오기";
  }
}

async function doFresh() {
  const btn = $("#btnFresh");
  btn.disabled = true;
  btn.innerHTML = '<span class="quick-spark">▲</span> 찾는 중';
  $("#listTitle").textContent = "뜨기 직전";
  $("#listMeta").textContent = "";
  try {
    const data = await api("/api/videos/fresh", {
      method: "POST",
      body: JSON.stringify({ keyword: $("#keyword").value.trim() || "연애" }),
    });
    renderVideoList(data.videos, "fresh");
    const c = data.criteria;
    $("#listMeta").textContent = `${data.count}개 통과 / ${data.scanned}개 확인`;
    $("#listTitle").title = `조회수 ${fmt(c.min_views)}~${fmt(c.max_views)} · 시간당 ${c.min_views_per_hour}회 · ${c.max_age_hours}시간`;
    if (data.videos.length) generateFreshDrafts(data.videos);
    else toast("조건에 맞는 영상이 없습니다. 잠시 뒤 다시 시도해 보세요.");
  } catch (err) {
    toast(err.message, "bad");
  } finally {
    btn.disabled = false;
    btn.innerHTML = '<span class="quick-spark">▲</span> 뜨기 직전';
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
      slot.innerHTML = `<span class="muted">초안 생성 중…</span>`;
      try {
        const res = await api("/api/draft", {
          method: "POST",
          body: JSON.stringify({ video_id: v.video_id, profile: S.activeProfile === "auto" ? "" : S.activeProfile }),
        });
        slot.innerHTML = `<div class="mini-draft">${esc(res.comment || "")}</div>`;
      } catch (err) {
        slot.innerHTML = `<span class="muted">초안 실패: ${esc(err.message)}</span>`;
      }
    }
  };
  await Promise.all([worker(), worker()]);
}

async function loadUrl() {
  const url = $("#videoUrl").value.trim();
  if (!url) return toast("영상 링크를 입력하세요.", "bad");
  const btn = $("#btnUrl");
  btn.disabled = true;
  btn.textContent = "확인 중";
  try {
    const data = await api("/api/videos/from-url", { method: "POST", body: JSON.stringify({ url }) });
    const v = data.video;
    if (!S.videos.some((x) => x.video_id === v.video_id)) S.videos = [v, ...S.videos];
    renderVideoList(S.videos, S.freshMode ? "fresh" : "search");
    $("#videoUrl").value = "";
    $("#urlRow").classList.add("hidden");
    selectVideo(v);
  } catch (err) {
    toast(err.message, "bad");
  } finally {
    btn.disabled = false;
    btn.textContent = "확인";
  }
}

/* ── ② 초안 ───────────────────────────────────────────────── */
async function selectVideo(video) {
  S.selectedVideo = video;
  S.context = null;
  ++S.validateSeq;
  S.validation = null;
  S.validating = false;
  S.hasComment = false;
  S.posting = null;
  $("#studioEmpty").classList.add("hidden");
  $("#studioBody").classList.remove("hidden");
  $("#progressCard").classList.add("hidden");
  $("#postResult").classList.add("hidden");
  $("#postResult").className = "post-result hidden";
  $("#draftText").value = "";
  $("#concernText").textContent = "영상 내용을 읽는 중…";
  $("#commentsList").innerHTML = "";
  $("#commentsCount").textContent = "0";
  $("#transcriptBox").textContent = "자막을 확인하는 중…";
  $("#anchorCloud").innerHTML = "";
  $("#checks").innerHTML = "";
  $("#draftEvidence").hidden = true;
  $("#checkSummary").textContent = "초안을 입력하면 자동으로 검사합니다.";
  $("#humanScore").textContent = "—";
  $("#humanBar").style.width = "0%";
  $("#humanLabel").textContent = "대기 중";
  $("#humanLabel").className = "human-label";
  $("#humanNotes").classList.add("hidden");
  $("#providerChip").textContent = "초안 준비 중";
  $("#personaChip").classList.add("hidden");
  $("#draftLoading").classList.remove("hidden");
  $("#draftLoadingText").textContent = "영상 내용을 읽고 초안을 쓰는 중…";
  updateCharCount();
  updatePublishState();
  renderVideoStrip(video);
  renderAccountStrip();
  document.querySelectorAll(".vcard").forEach((c) =>
    c.classList.toggle("selected", c.dataset.id === video.video_id)
  );

  try {
    const ctx = await api(`/api/videos/${encodeURIComponent(video.video_id)}/context`);
    if (S.selectedVideo !== video) return;
    S.context = ctx;
    renderContext(ctx);
    await ensureDraft(S.activeProfile);
    if (S.selectedVideo === video) $("#draftLoading").classList.add("hidden");
  } catch (err) {
    if (S.selectedVideo !== video) return;
    $("#draftLoading").classList.add("hidden");
    $("#concernText").textContent = "영상 맥락을 읽지 못했습니다.";
    toast(err.message, "bad");
  }
}

function renderVideoStrip(video) {
  $("#videoStripThumb").src = video.thumbnail || "";
  $("#videoStripThumb").alt = "";
  $("#videoStripTitle").textContent = video.title || "";
  const bits = [video.channel || "", `조회수 ${fmt(video.view_count)}`, video.published_text || ""].filter(Boolean);
  $("#videoStripMeta").innerHTML = bits.map((b) => `<span>${esc(b)}</span>`).join("<span>·</span>");
  $("#videoStripLink").href = video.url || "#";
}

function setCtxTab(name) {
  S.ctxTab = name === "transcript" ? "transcript" : "comments";
  $$(".ctx-tab").forEach((tab) => tab.classList.toggle("active", tab.dataset.ctx === S.ctxTab));
  $("#ctxComments").classList.toggle("hidden", S.ctxTab !== "comments");
  $("#ctxTranscript").classList.toggle("hidden", S.ctxTab !== "transcript");
}

function renderContext(ctx) {
  const tags = [];
  tags.push(`<span class="tag ${ctx.transcript_available ? "ok" : "warn"}">${ctx.transcript_available ? "자막 사용" : "제목·설명 사용"}</span>`);
  tags.push(`<span class="tag ${ctx.comments && ctx.comments.length ? "ok" : "warn"}">인기 댓글 ${ctx.comments ? ctx.comments.length : 0}개</span>`);
  if (ctx.notes && ctx.notes.length) tags.push(`<span class="tag warn">${esc(ctx.notes[0].slice(0, 34))}</span>`);
  $("#contextTags").innerHTML = tags.join("");
  $("#contextSub").textContent = ctx.transcript_available
    ? "자막과 인기 댓글을 읽고 초안에 반영합니다."
    : "자막이 없어 제목·설명·인기 댓글로 초안을 만듭니다.";
  $("#commentsCount").textContent = ctx.comments ? ctx.comments.length : 0;

  const list = $("#commentsList");
  list.innerHTML = "";
  if (!ctx.comments || !ctx.comments.length) {
    list.innerHTML = `<li class="muted">인기 댓글을 읽지 못했습니다. 자막·제목으로 초안을 만듭니다.</li>`;
  } else {
    ctx.comments.slice(0, 8).forEach((c) => {
      const li = document.createElement("li");
      li.innerHTML = `<span class="likes">♥ ${fmt(c.likes)}</span>${esc(c.text)}`;
      list.appendChild(li);
    });
  }
  $("#transcriptBox").textContent = ctx.transcript_excerpt
    ? ctx.transcript_excerpt.slice(0, 1600)
    : "자막이 없습니다. 제목·설명과 인기 댓글로 초안을 만듭니다.";
  renderAnchors(ctx.anchors || []);
}

function renderAnchors(anchors, matched = []) {
  const box = $("#anchorCloud");
  if (!box) return;
  box.innerHTML = "";
  if (!anchors.length) {
    box.innerHTML = `<span class="muted" style="font-size:10.5px">영상 맥락을 읽으면 이 영상만의 소재가 여기에 나옵니다.</span>`;
    return;
  }
  anchors.slice(0, 18).forEach((a) => {
    const span = document.createElement("span");
    span.className = `anchor${matched.includes(a) ? " hit" : ""}`;
    span.textContent = a;
    box.appendChild(span);
  });
}

async function ensureDraft(profile, { force = false } = {}) {
  if (!S.selectedVideo) return;
  const key = draftKey(profile);
  if (!force && S.drafts[key]) {
    if (profile === S.activeProfile) renderDraft();
    return;
  }
  await generateDraft(profile, force);
}

const generating = new Map();

async function generateDraft(profile, force = false) {
  if (!S.selectedVideo) return;
  const key = draftKey(profile);
  const draft = S.drafts[key];
  const originalText = draft?.comment;
  const token = Symbol();
  generating.set(key, token);
  const isLoadingActive = profile === S.activeProfile;
  if (isLoadingActive) {
    $("#draftLoading").classList.remove("hidden");
    $("#draftLoadingText").textContent = profile === "auto" ? "초안을 쓰는 중…" : `'${profile}' 말투로 초안을 쓰는 중…`;
  }
  try {
    const res = await api("/api/draft", {
      method: "POST",
      body: JSON.stringify({
        video_id: S.selectedVideo.video_id,
        profile: profile === "auto" ? "" : profile,
        provider: (S.settings && S.settings.ai_provider) || "auto",
      }),
    });
    if (generating.get(key) !== token || S.drafts[key] !== draft || draft?.comment !== originalText) return;
    S.drafts[key] = {
      comment: res.comment || "",
      concern: res.concern || "",
      validation: res.validation || null,
      validatedText: res.comment || "",
      provider: res.provider || "local",
      persona: res.persona || "",
      notes: res.notes || [],
      anchors: res.anchors || [],
    };
    S.lastDraftAt = Date.now();
    if (key === draftKey()) {
      renderDraft();
    }
    renderAccountStrip();
  } catch (err) {
    toast("초안을 만들지 못했습니다: " + err.message, "bad");
  } finally {
    if (generating.get(key) === token) {
      generating.delete(key);
      if (key === draftKey()) $("#draftLoading").classList.add("hidden");
    }
  }
}

function renderDraft() {
  $("#draftLoading").classList.toggle("hidden", !generating.has(draftKey()));
  const d = currentDraft();
  if (!d) {
    $("#draftText").value = "";
    S.validation = null;
    S.validating = false;
    updateCharCount();
    updatePublishState();
    return;
  }
  const text = d.comment || "";
  $("#draftText").value = text;
  if (d.validatedText !== undefined && d.validatedText === text) {
    S.validation = d.validation || null;
    S.validating = false;
    renderValidation(d.validation, S.posting);
  } else {
    S.validation = null;
    S.validating = Boolean(text);
    renderValidation(null, null);
    if (text) scheduleValidate();
  }
  $("#concernText").textContent = d.concern || "—";
  $("#providerChip").textContent = providerLabel(d.provider);
  $("#providerChip").className = `provider-chip${String(d.provider || "").startsWith("openai") || String(d.provider || "").startsWith("gemini") ? " ai" : ""}`;
  const persona = d.persona || activePersona();
  $("#personaChip").textContent = persona ? `말투 · ${persona}` : "";
  $("#personaChip").classList.toggle("hidden", !persona);
  updateCharCount();
  updatePublishState();
}

function updateCharCount() {
  const text = $("#draftText").value || "";
  const max = (S.settings && S.settings.max_chars) || 120;
  const min = (S.settings && S.settings.min_chars) || 40;
  const count = text.trim().length;
  $("#charCount").textContent = count;
  $("#charMax").textContent = max;
  const box = $("#charBox");
  box.className = `char-box${count >= min && count <= max ? " ok" : count > max ? " bad" : ""}`;
}

let validateTimer = null;
function scheduleValidate() {
  ++S.validateSeq;
  clearTimeout(validateTimer);
  S.validating = true;
  updatePublishState();
  validateTimer = setTimeout(validateNow, 450);
}

async function validateNow() {
  if (!S.selectedVideo) return;
  const key = draftKey();
  const text = $("#draftText").value.trim();
  if (!text) {
    S.validation = null;
    S.validating = false;
    renderValidation(null, null);
    updatePublishState();
    return;
  }
  const seq = ++S.validateSeq;
  S.validating = true;
  try {
    const res = await api("/api/draft/validate", {
      method: "POST",
      body: JSON.stringify({ video_id: S.selectedVideo.video_id, text }),
    });
    if (seq !== S.validateSeq || key !== draftKey() || text !== $("#draftText").value.trim()) return;
    S.validation = res.validation;
    S.posting = res.posting;
    S.hasComment = Boolean(res.posting && res.posting.code === "duplicate_video");
    const d = currentDraft();
    if (d) {
      d.validation = res.validation;
      d.validatedText = text;
    }
    renderValidation(res.validation, res.posting);
  } catch (err) {
    /* 검사 실패는 조용히 — 게시 버튼은 비활성 유지 */
  } finally {
    if (seq === S.validateSeq && key === draftKey() && text === $("#draftText").value.trim()) {
      S.validating = false;
      updatePublishState();
    }
  }
}

function renderValidation(validation, posting) {
  const grid = $("#checks");
  grid.innerHTML = "";
  if (!validation) {
    $("#draftEvidence").hidden = true;
    $("#checkSummary").textContent = "초안을 입력하면 자동으로 검사합니다.";
    $("#humanScore").textContent = "—";
    $("#humanBar").style.width = "0%";
    $("#humanLabel").textContent = "대기 중";
    $("#humanLabel").className = "human-label";
    $("#humanNotes").classList.add("hidden");
    renderAnchors((S.context && S.context.anchors) || [], []);
    return;
  }
  const checks = [...(validation.checks || [])];
  const evidence = validation.stats?.evidence;
  const source = $("#draftEvidence");
  source.hidden = !evidence?.phrase;
  source.replaceChildren();
  if (evidence?.phrase) {
    const start = evidence.line.indexOf(evidence.phrase);
    const highlight = document.createElement("mark");
    highlight.textContent = evidence.phrase;
    source.append(`${evidence.source} · `, evidence.line.slice(0, start), highlight,
                  evidence.line.slice(start + evidence.phrase.length));
  }
  const okCount = checks.filter((c) => c.ok).length;
  if (posting && !posting.ok) {
    checks.push({ label: "게시 가능", ok: false, detail: posting.message });
  }
  checks.forEach((c) => {
    const row = document.createElement("div");
    row.className = `check ${c.ok ? "ok" : "bad"}`;
    row.innerHTML = `<span class="ico">${c.ok ? "✓" : "!"}</span>
      <span><span class="name">${esc(c.label)}</span>
      ${c.detail ? `<span class="detail">${esc(c.detail)}</span>` : ""}</span>`;
    grid.appendChild(row);
  });
  const bad = checks.filter((c) => !c.ok).length;
  $("#checkSummary").textContent = bad === 0
    ? "모든 규칙을 통과했어요. 게시할 수 있습니다."
    : `${bad}개 항목을 고치면 게시할 수 있어요. (${okCount}/${checks.length} 통과)`;

  const human = validation.stats && validation.stats.human;
  if (human) {
    const score = Number(human.score) || 0;
    $("#humanScore").textContent = score;
    $("#humanBar").style.width = `${score}%`;
    $("#humanLabel").textContent = human.label || "";
    $("#humanLabel").className = `human-label${score >= 80 ? " good" : score < 60 ? " bad" : ""}`;
    const notes = human.notes || [];
    $("#humanNotes").innerHTML = notes.map((n) => `<div>· ${esc(n)}</div>`).join("");
    $("#humanNotes").classList.toggle("hidden", !notes.length);
  }
  renderAnchors((S.context && S.context.anchors) || [], (validation.stats && validation.stats.anchors_matched) || []);
}

/* ── ③ 게시 ───────────────────────────────────────────────── */
function updatePublishState() {
  const btn = $("#btnPost");
  if (!btn) return;
  const d = currentDraft();
  const reasons = [];
  if (!S.selectedVideo) reasons.push("영상을 선택하세요.");
  if (!d || !d.comment) reasons.push("초안을 먼저 만드세요.");
  if (d && S.validation && !S.validation.ok) reasons.push("초안이 규칙을 통과해야 합니다.");
  if (d && d.comment && (S.validating || !S.validation)) reasons.push("초안을 검사하는 중입니다.");
  if (S.hasComment) reasons.push("이미 이 영상에 댓글을 달았습니다.");
  if (S.today >= S.dailyMax) reasons.push(`오늘 상한(${S.dailyMax}개)에 도달했습니다.`);
  const ready = S.profiles.filter((p) => p.ready && p.logged_in !== false);
  if (!ready.length) reasons.push("사용 가능한 프로필이 없습니다. 설정에서 로그인하세요.");
  const busy = S.postingNow || S.busy;
  btn.disabled = reasons.length > 0 || busy;
  $("#publishHint").textContent = reasons.length
    ? reasons[0]
    : `${activeProfileName()} 계정으로 크롬이 열리고, 입력 → 게시 → 확인까지 화면에 보입니다.`;
  $("#publishAccount").textContent = activeProfileName();
  const p = profileByName(S.activeProfile);
  const av = $("#publishAvatar");
  av.textContent = S.activeProfile === "auto" ? "↻" : avatarText(S.activeProfile);
  av.style.setProperty("--h", S.activeProfile === "auto" ? 200 : hueFor(S.activeProfile));
  av.title = p && p.persona ? p.persona : "";
  $("#ruleMini").textContent = `오늘 ${S.today} / ${S.dailyMax}`;
}

async function postComment() {
  if (!S.selectedVideo) return;
  const d = currentDraft();
  if (!d || !d.comment) return toast("초안이 비어 있습니다.", "bad");
  S.postingNow = true;
  S.busy = true;
  updatePublishState();
  $("#progressCard").classList.remove("hidden");
  $("#postResult").classList.add("hidden");
  $("#postResult").className = "post-result hidden";
  $("#steps").innerHTML = "";
  $("#progressBar").style.width = "2%";
  $("#progressPct").textContent = "0%";
  $("#progressMsg").textContent = "프로필 준비 중…";
  try {
    const res = await api("/api/comments", {
      method: "POST",
      body: JSON.stringify({
        video_id: S.selectedVideo.video_id,
        text: d.comment,
        profile: S.activeProfile || "auto",
        video_title: S.selectedVideo.title || "",
      }),
    });
    toast(`'${res.profile}' 프로필로 게시를 시작했습니다. 크롬 창을 확인하세요.`, "ok");
    pollJob(res.job_id);
  } catch (err) {
    S.postingNow = false;
    S.busy = false;
    updatePublishState();
    $("#progressMsg").textContent = "게시하지 못했습니다.";
    const box = $("#postResult");
    box.classList.remove("hidden");
    box.className = "post-result bad";
    box.textContent = err.message;
    toast(err.message, "bad");
  }
}

function pollJob(jobId) {
  clearInterval(S.jobTimer);
  const tick = async () => {
    try {
      const job = await api(`/api/jobs/${jobId}`);
      $("#progressBar").style.width = `${job.progress}%`;
      $("#progressPct").textContent = `${job.progress}%`;
      $("#progressMsg").textContent = job.message;
      const steps = $("#steps");
      steps.innerHTML = "";
      job.steps.forEach((s, i) => {
        const li = document.createElement("li");
        li.className = i === job.steps.length - 1 ? "done" : "";
        li.textContent = s.message;
        steps.appendChild(li);
      });
      if (["success", "unconfirmed"].includes(job.status)) {
        clearInterval(S.jobTimer);
        S.postingNow = false;
        S.busy = false;
        S.hasComment = job.video_id === S.selectedVideo?.video_id;
        const url = job.result && job.result.comment_url;
        const shot = job.result?.screenshots?.at(-1) || job.screenshot;
        const box = $("#postResult");
        box.classList.remove("hidden");
        const confirmed = job.status === "success";
        box.className = confirmed ? "post-result ok" : "post-result";
        box.innerHTML = `${confirmed ? "게시 확인됨" : "게시 확인 대기"}
          ${url ? ` · <a href="${esc(url)}" target="_blank" rel="noreferrer">댓글 보기 ↗</a>` : ""}
          ${shot ? `<div><a href="/${esc(shot)}" target="_blank">화면 캡처 보기</a></div>` : ""}`;
        toast(confirmed ? "게시한 댓글을 확인했습니다." : "댓글 노출 확인 대기 중입니다.");
        loadStatus();
        loadHistory();
        updatePublishState();
      } else if (job.status === "failed") {
        clearInterval(S.jobTimer);
        S.postingNow = false;
        S.busy = false;
        const box = $("#postResult");
        box.classList.remove("hidden");
        box.className = "post-result bad";
        box.innerHTML = `${esc(job.error || "게시에 실패했습니다.")}
          ${job.screenshot ? `<div><a href="/${esc(job.screenshot)}" target="_blank">실패 화면 캡처 보기</a></div>` : ""}`;
        toast("게시 실패 — " + (job.error || "").split("\n")[0], "bad");
        loadStatus();
        loadHistory();
        updatePublishState();
      }
    } catch (err) {
      clearInterval(S.jobTimer);
      S.postingNow = false;
      S.busy = false;
      updatePublishState();
      toast("진행 상태를 읽지 못했습니다: " + err.message, "bad");
    }
  };
  tick();
  S.jobTimer = setInterval(tick, 900);
}

/* ── AI 다듬기 / 3안 / 계정별 초안 ────────────────────────── */
const TONE_INSTRUCTIONS = {
  natural: "결론적으로·첫째 같은 설명문 말투를 걷어내고, 친구에게 말하듯 자연스럽게 다듬어 주세요.",
  short: "원문의 장면은 유지하고, 40~70자 정도로 짧고 힘 있게 줄여 주세요.",
  casual: "원문의 뜻은 유지하되, 20대가 친구에게 말하듯 반말로 바꿔 주세요.",
  formal: "원문의 뜻은 유지하되, 차분한 존댓말로 바꿔 주세요.",
  calm: "과장된 표현과 감탄을 줄이고, 담담하게 말하듯 다듬어 주세요.",
};

function closeRefinePop() { $("#refinePop").classList.add("hidden"); }

async function doRefine(instruction) {
  const d = currentDraft();
  if (!S.selectedVideo || !d) return toast("영상을 먼저 선택하세요.", "bad");
  const key = draftKey();
  const originalText = d.comment;
  const text = $("#draftText").value.trim();
  if (!text) return toast("다듬을 초안이 비어 있습니다.", "bad");
  closeRefinePop();
  const btn = $("#btnRefine");
  const label = btn.innerHTML;
  btn.disabled = true;
  btn.textContent = "다듬는 중…";
  $("#draftLoading").classList.remove("hidden");
  $("#draftLoadingText").textContent = "사람이 쓴 것처럼 다듬는 중…";
  try {
    const res = await api("/api/draft/refine", {
      method: "POST",
      body: JSON.stringify({
        video_id: S.selectedVideo.video_id,
        text,
        profile: S.activeProfile === "auto" ? "" : S.activeProfile,
        provider: (S.settings && S.settings.ai_provider) || "auto",
        instruction,
      }),
    });
    const before = res.before && res.before.stats && res.before.stats.human;
    const after = res.validation && res.validation.stats && res.validation.stats.human;
    if (typeof res.comment !== "string" || !res.comment.trim()) {
      throw new Error("다듬기 결과가 비어 있습니다.");
    }
    const refined = res.comment.trim();
    if (S.drafts[key] !== d || d.comment !== originalText) return;
    d.comment = refined;
    d.validation = res.validation || null;
    d.validatedText = refined;
    d.provider = res.provider || d.provider;
    d.notes = res.notes || [];
    if (key !== draftKey()) return;
    S.validation = res.validation || null;
    renderDraft();

    const delta = before && after ? after.score - before.score : 0;
    toast(
      res.changed
        ? `초안을 다듬었습니다.${delta ? ` 사람처럼 보이는 정도 ${before.score} → ${after.score}` : ""}`
        : "다듬기 결과가 원문과 같습니다.",
      "ok"
    );
  } catch (err) {
    toast(err.message, "bad");
  } finally {
    btn.disabled = false;
    btn.innerHTML = label;
    if (key === draftKey()) $("#draftLoading").classList.add("hidden");
  }
}

async function showVariants() {
  if (!S.selectedVideo) return toast("영상을 먼저 선택하세요.", "bad");
  const key = draftKey();
  const dialog = $("#variantDialog");
  dialog.querySelector("h2").textContent = "초안 3안 비교";
  $("#variantMeta").textContent = "같은 영상에 쓸 서로 다른 문장입니다. 마음에 드는 안을 고르세요.";
  $("#variantList").innerHTML = `<div class="history-empty"><b>초안을 쓰는 중…</b>잠시만 기다려 주세요.</div>`;
  dialog.showModal();
  try {
    const res = await api("/api/draft/variants", {
      method: "POST",
      body: JSON.stringify({
        video_id: S.selectedVideo.video_id,
        profile: S.activeProfile === "auto" ? "" : S.activeProfile,
        provider: (S.settings && S.settings.ai_provider) || "auto",
        count: 3,
      }),
    });
    if (dialog.open && key === draftKey()) renderVariantCards(res.variants || [], key);
  } catch (err) {
    $("#variantList").innerHTML = `<div class="history-empty"><b>초안을 만들지 못했습니다.</b>${esc(err.message)}</div>`;
  }
}

function renderVariantCards(variants, key) {
  const box = $("#variantList");
  box.innerHTML = "";
  if (!variants.length) {
    box.innerHTML = `<div class="history-empty"><b>초안이 없습니다.</b>다시 시도해 주세요.</div>`;
    return;
  }
  variants.forEach((v, index) => {
    const human = v.validation && v.validation.stats && v.validation.stats.human;
    const checks = (v.validation && v.validation.checks) || [];
    const bad = checks.filter((c) => !c.ok).length;
    const card = document.createElement("div");
    card.className = "variant-card";
    card.innerHTML = `
      <div class="variant-text">${esc(v.comment)}</div>
      <div class="variant-meta">
        <div class="variant-tags">
          <span class="tag">${esc((v.comment || "").trim().length)}자</span>
          <span class="tag ${bad ? "warn" : "ok"}">${bad ? bad + "개 미통과" : "규칙 통과"}</span>
          <span class="tag">${esc(providerLabel(v.provider))}</span>
        </div>
        <div style="display:flex;align-items:center;gap:8px">
          <span class="variant-score ${human && human.score < 70 ? "bad" : ""}">사람 ${human ? human.score : "—"}</span>
          <button class="btn btn-dark variant-pick" data-index="${index}">이 초안 쓰기</button>
        </div>
      </div>`;
    card.querySelector("button").addEventListener("click", () => {
      if (key !== draftKey()) return;
      const d = currentDraft();
      if (!d) return;
      d.comment = v.comment;
      d.concern = v.concern || d.concern;
      d.validation = v.validation;
      d.validatedText = v.comment;
      d.provider = v.provider;
      $("#draftText").value = v.comment;
      S.validation = v.validation;
      renderDraft();
      $("#variantDialog").close();
      toast("초안을 적용했습니다.", "ok");
    });
    box.appendChild(card);
  });
}

async function generateAllAccountDrafts() {
  if (!S.selectedVideo) return toast("영상을 먼저 선택하세요.", "bad");
  if (!S.profiles.length) return toast("프로필을 먼저 추가하세요.", "bad");
  const videoId = S.selectedVideo.video_id;
  const originals = new Map(S.profiles.map(({name}) => {
    const draft = S.drafts[`${videoId}::${name}`];
    return [name, {draft, text: draft?.comment}];
  }));
  const btn = $("#btnAllDrafts");
  btn.disabled = true;
  btn.textContent = "계정별로 쓰는 중…";
  try {
    const res = await api("/api/draft/accounts", {
      method: "POST",
      body: JSON.stringify({
        video_id: videoId,
        profiles: S.profiles.map((p) => p.name),
        provider: (S.settings && S.settings.ai_provider) || "auto",
      }),
    });
    const drafts = res.drafts || [];
    drafts.forEach((d) => {
      const key = `${videoId}::${d.profile}`;
      const before = originals.get(d.profile);
      if (!before || S.drafts[key] !== before.draft || S.drafts[key]?.comment !== before.text) return;
      S.drafts[key] = {
        comment: d.comment,
        concern: d.concern,
        validation: d.validation,
        validatedText: d.comment,
        provider: d.provider,
        persona: d.persona,
        notes: d.notes || [],
        anchors: d.anchors || [],
      };
    });
    if (S.selectedVideo?.video_id !== videoId) return;
    renderAccountStrip();
    const dialog = $("#variantDialog");
    dialog.querySelector("h2").textContent = "계정별 초안";
    $("#variantMeta").textContent = "같은 영상이라도 계정마다 말투와 관점이 다르게 나옵니다. 작업할 계정을 고르세요.";
    const box = $("#variantList");
    box.innerHTML = "";
    drafts.forEach((d) => {
      const human = d.validation && d.validation.stats && d.validation.stats.human;
      const card = document.createElement("div");
      card.className = "variant-card";
      card.innerHTML = `
        <div style="display:flex;align-items:center;gap:7px;margin-bottom:7px">
          ${avatarHtml(d.profile)}
          <b style="font-size:12px">${esc(d.profile)}</b>
          <span class="tag">${esc(d.persona || "일반 시청자")}</span>
          <span class="variant-score" style="margin-left:auto">사람 ${human ? human.score : "—"}</span>
        </div>
        <div class="variant-text">${esc(d.comment)}</div>
        <div class="variant-meta">
          <div class="variant-tags">
            <span class="tag">${esc((d.comment || "").trim().length)}자</span>
            <span class="tag ok">${esc(providerLabel(d.provider))}</span>
          </div>
          <button class="btn btn-dark variant-pick" data-profile="${esc(d.profile)}">이 계정으로 작업</button>
        </div>`;
      card.querySelector("button").addEventListener("click", () => {
        setActiveProfile(d.profile);
        renderAccountStrip();
        renderDraft();
        dialog.close();
      });
      box.appendChild(card);
    });
    dialog.showModal();
    toast(`계정 ${drafts.length}개 초안을 만들었습니다.`, "ok");
  } catch (err) {
    toast(err.message, "bad");
  } finally {
    btn.disabled = false;
    btn.textContent = "계정별 초안 만들기";
  }
}

/* ── 실행 기록 ────────────────────────────────────────────── */
function historyQuery() {
  const h = S.history;
  const params = new URLSearchParams({ limit: "120" });
  if (h.days) params.set("days", h.days);
  if (h.status) params.set("status", h.status);
  if (h.profile) params.set("profile", h.profile);
  if (h.q) params.set("q", h.q);
  return params.toString();
}

async function loadHistory() {
  try {
    const data = await api(`/api/history?${historyQuery()}`);
    S.stats = data.stats || S.stats;
    S.today = data.today_count;
    S.dailyMax = data.daily_max;
    renderTop();
    renderStats(data.stats);
    renderHistory(data.history || []);
    $("#historyBadge").textContent = data.stats ? data.stats.today : data.today_count;
  } catch (err) {
    toast("기록을 읽지 못했습니다: " + err.message, "bad");
  }
}

function renderStats(stats) {
  const box = $("#statGrid");
  if (!box || !stats) return;
  const topProfile = (stats.by_profile || [])[0];
  const days = stats.by_day || [];
  const maxDay = Math.max(1, ...days.map((d) => d.total));
  const spark = days.map((d) => `<i style="height:${Math.max(8, Math.round((d.total / maxDay) * 100))}%" title="${d.label} · ${d.total}건"></i>`).join("");
  box.innerHTML = `
    <div class="stat-card accent">
      <div class="stat-label">오늘 게시</div>
      <div class="stat-value">${stats.today}<small> / ${S.dailyMax}</small></div>
      <div class="stat-sub">게시 확인 기준 · 남은 ${Math.max(0, S.dailyMax - S.today)}개</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">최근 ${stats.days}일</div>
      <div class="stat-value">${stats.recent_success}<small> / ${stats.recent_total}</small></div>
      <div class="stat-spark">${spark}</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">성공률</div>
      <div class="stat-value">${stats.success_rate}<small>%</small></div>
      <div class="stat-sub">성공 ${stats.success} · 실패 ${stats.failed} · 진행 ${stats.pending} · 확인 대기 ${stats.unconfirmed || 0}</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">사용 계정</div>
      <div class="stat-value">${(stats.by_profile || []).length}<small>개</small></div>
      <div class="stat-sub">${topProfile ? `가장 활발: ${esc(topProfile.name)} (${topProfile.total}건)` : "아직 기록이 없습니다"}</div>
    </div>`;
}

function renderHistory(items) {
  const box = $("#historyList");
  box.innerHTML = "";
  if (!items.length) {
    box.innerHTML = `<div class="history-empty"><b>아직 기록이 없습니다.</b>작업 탭에서 첫 댓글을 달면 여기에 자동으로 쌓입니다.</div>`;
    return;
  }
  items.forEach((h) => {
    const when = h.posted_at_kst || h.created_at_kst || "";
    const [date, time] = when.split(" ");
    const label = { success: "성공", failed: "실패", pending: "진행중", unconfirmed: "확인 대기" }[h.status] || h.status;
    const item = document.createElement("div");
    item.className = "history-item";
    item.innerHTML = `
      <div class="history-time"><b>${esc(time || "")}</b>${esc(date || "")}</div>
      <div class="status-dot ${esc(h.status)}"></div>
      <div class="history-main">
        <div class="history-title">
          <a href="${esc(h.url)}" target="_blank" rel="noreferrer">${esc((h.video_title || h.video_id || "").slice(0, 70))}</a>
          <span class="status-label ${esc(h.status)}">${label}</span>
        </div>
        <div class="history-comment">${esc(h.text)}</div>
        ${h.reason ? `<div class="history-reason">${esc((h.reason || "").split("\n")[0].slice(0, 140))}</div>` : ""}
        <div class="history-links">
          ${h.comment_url ? `<a href="${esc(h.comment_url)}" target="_blank" rel="noreferrer">댓글 보기 ↗</a>` : ""}
          ${h.screenshot ? `<a href="/${esc(h.screenshot)}" target="_blank" rel="noreferrer">화면 캡처</a>` : ""}
        </div>
      </div>
      <div class="history-account">${avatarHtml(h.profile || "?")}<span>${esc(h.profile || "미지정")}</span></div>`;
    box.appendChild(item);
  });
}

function renderProfileFilter() {
  const select = $("#filterProfile");
  if (!select) return;
  let current = select.value;
  if (current && !S.profiles.some((p) => p.name === current)) {
    current = "";
    S.history.profile = "";
  }
  select.innerHTML = `<option value="">모든 계정</option>` +
    S.profiles.map((p) => `<option value="${esc(p.name)}">${esc(p.name)}</option>`).join("");
  select.value = current;
}

/* ── 설정 ─────────────────────────────────────────────────── */
function renderSettings() {
  const s = S.settings;
  if (!s) return;
  $("#setDailyMax").value = s.daily_max_comments;
  $("#setMinChars").value = s.min_chars;
  $("#setMaxChars").value = s.max_chars;
  $("#setTyping").value = s.typing_delay_ms;
  $("#setAiProvider").value = s.ai_provider || "auto";
  if ($("#setOpenaiModel")) $("#setOpenaiModel").value = s.ai_openai_model || "gpt-4o-mini";
  if ($("#setGeminiModel")) $("#setGeminiModel").value = s.ai_gemini_model || "gemini-2.5-flash";
  if ($("#setAiReasoning")) $("#setAiReasoning").value = s.ai_reasoning_level || "medium";
  $("#setCookies").value = s.cookies_from_browser || "";
  $("#configPath").textContent = s.config_path || "";
  const keys = s.ai_keys || {};
  $("#keyStatus").textContent = `OpenAI ${keys.openai ? "O" : "X"} · Gemini ${keys.gemini ? "O" : "X"} · YouTube ${s.youtube_api ? "O" : "X"}`;
  renderSettingsProfiles();
  renderActiveModel();
}

async function saveRules() {
  const btn = $("#btnSaveRules");
  btn.disabled = true;
  try {
    const res = await api("/api/settings", {
      method: "POST",
      body: JSON.stringify({
        daily_max_comments: Number($("#setDailyMax").value) || 10,
        min_chars: Number($("#setMinChars").value) || 40,
        max_chars: Number($("#setMaxChars").value) || 120,
        typing_delay_ms: Number($("#setTyping").value),
        ai_provider: $("#setAiProvider").value || "auto",
        ai_openai_model: ($("#setOpenaiModel") && $("#setOpenaiModel").value.trim()) || "gpt-4o-mini",
        ai_gemini_model: ($("#setGeminiModel") && $("#setGeminiModel").value.trim()) || "gemini-2.5-flash",
        ai_reasoning_level: ($("#setAiReasoning") && $("#setAiReasoning").value) || "medium",
        cookies_from_browser: $("#setCookies").value,
      }),
    });
    if (res && res.settings) S.settings = res.settings;
    renderSettings();
    renderActiveModel();
    $("#rulesSaved").textContent = "저장했습니다.";
    setTimeout(() => { $("#rulesSaved").textContent = ""; }, 2500);
    await loadStatus();
  } catch (err) {
    toast(err.message, "bad");
  } finally {
    btn.disabled = false;
  }
}

async function saveKeys() {
  const fields = [
    ["openai", $("#keyOpenai").value.trim()],
    ["gemini", $("#keyGemini").value.trim()],
    ["youtube", $("#keyYoutube").value.trim()],
  ].filter(([, v]) => v);
  if (!fields.length) return toast("입력한 키가 없습니다.", "bad");
  const persist = $("#persistKeys").checked;
  try {
    for (const [provider, key] of fields) {
      await api("/api/keys", { method: "POST", body: JSON.stringify({ provider, key, persist }) });
    }
    toast("키를 적용했습니다. 초안을 다시 만들면 반영됩니다.", "ok");
    $("#keyOpenai").value = "";
    $("#keyGemini").value = "";
    $("#keyYoutube").value = "";
    await loadStatus();
    renderSettings();
    if (S.selectedVideo && currentDraft()) generateDraft(S.activeProfile, true);
  } catch (err) {
    toast(err.message, "bad");
  }
}

/* ── 이벤트 ───────────────────────────────────────────────── */
$("#btnSearch").addEventListener("click", doSearch);
$("#btnFresh").addEventListener("click", doFresh);
$("#btnUrlToggle").addEventListener("click", () => {
  $("#urlRow").classList.toggle("hidden");
  if (!$("#urlRow").classList.contains("hidden")) $("#videoUrl").focus();
});
$("#btnUrl").addEventListener("click", loadUrl);
$("#videoUrl").addEventListener("keydown", (e) => { if (e.key === "Enter") loadUrl(); });
$("#keyword").addEventListener("keydown", (e) => { if (e.key === "Enter") doSearch(); });

$("#btnGenerate").addEventListener("click", () => generateDraft(S.activeProfile, true));
$("#btnVariants").addEventListener("click", showVariants);
$("#btnAllDrafts").addEventListener("click", generateAllAccountDrafts);
$("#toneRow").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-tone]");
  if (!btn) return;
  doRefine(TONE_INSTRUCTIONS[btn.dataset.tone] || "");
});
$$(".ctx-tab").forEach((tab) => {
  tab.addEventListener("click", () => setCtxTab(tab.dataset.ctx));
});
$("#btnRefine").addEventListener("click", (e) => {
  e.stopPropagation();
  $("#refinePop").classList.toggle("hidden");
});
$("#refinePop").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-refine]");
  if (btn) doRefine(btn.dataset.refine);
});
document.addEventListener("click", (e) => {
  if (!e.target.closest("#refinePop") && !e.target.closest("#btnRefine")) closeRefinePop();
});
$("#draftText").addEventListener("input", () => {
  const d = currentDraft();
  if (d) d.comment = $("#draftText").value;
  updateCharCount();
  scheduleValidate();
});
$("#btnPost").addEventListener("click", postComment);

$("#btnRefreshProfiles").addEventListener("click", loadStatus);
$("#btnAddProfile").addEventListener("click", openProfileDialog);
$("#btnAddProfileSettings").addEventListener("click", createProfileFromSettings);
$("#newProfileName").addEventListener("keydown", (e) => {
  if (e.key === "Enter") createProfileFromSettings();
});
$("#newProfilePersona").addEventListener("keydown", (e) => {
  if (e.key === "Enter") createProfileFromSettings();
});
$("#btnSettings").addEventListener("click", () => { location.hash = "#/settings"; });
$("#btnCreateProfile").addEventListener("click", (e) => { e.preventDefault(); createProfile(); });
$("#profileForm").addEventListener("submit", (e) => {
  if (e.submitter && e.submitter.id === "btnCreateProfile") return;
  e.preventDefault();
});

$("#settingsProfiles").addEventListener("change", (e) => {
  const input = e.target.closest(".profile-persona");
  if (input) savePersona(input);
});
$("#settingsProfiles").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && e.target.classList.contains("profile-persona")) e.target.blur();
});
$("#settingsProfiles").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-act]");
  if (!btn) return;
  if (btn.dataset.act === "open") openProfileWindow(btn.dataset.profile);
  if (btn.dataset.act === "copy") syncProfile(btn.dataset.profile);
  if (btn.dataset.act === "delete") deleteProfile(btn.dataset.profile);
});

$("#btnSaveRules").addEventListener("click", saveRules);
$("#btnSaveKeys").addEventListener("click", saveKeys);
$("#historyRefresh").addEventListener("click", loadHistory);
$("#btnExport").addEventListener("click", () => {
  window.location.href = `/api/history/export?${historyQuery().replace(/limit=\d+&?/, "")}`;
});

$("#periodSeg").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-days]");
  if (!btn) return;
  $$("#periodSeg button").forEach((b) => b.classList.toggle("active", b === btn));
  S.history.days = Number(btn.dataset.days) || 0;
  loadHistory();
});
$("#filterStatus").addEventListener("change", (e) => {
  S.history.status = e.target.value;
  loadHistory();
});
$("#filterProfile").addEventListener("change", (e) => {
  S.history.profile = e.target.value;
  loadHistory();
});
let filterTimer = null;
$("#filterQ").addEventListener("input", (e) => {
  clearTimeout(filterTimer);
  filterTimer = setTimeout(() => {
    S.history.q = e.target.value.trim();
    loadHistory();
  }, 350);
});
$("#btnCloseVariants").addEventListener("click", () => $("#variantDialog").close());
$("#variantDialog").addEventListener("click", (e) => {
  if (e.target === $("#variantDialog")) $("#variantDialog").close();
});

/* ── 시작 ─────────────────────────────────────────────────── */
route();
loadStatus().then(loadHistory);
window.addEventListener("hashchange", route);
window.addEventListener("focus", () => { if (!S.busy) loadStatus(); });
setInterval(() => {
  if (!S.busy && S.view === "work") loadStatus();
}, 20000);
setInterval(() => {
  if (S.view === "history" && !S.postingNow) loadHistory();
}, 8000);
