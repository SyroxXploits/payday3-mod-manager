const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

let state = null;
let selectedMod = null;
let selectedCatalogMod = null;
let catalogDrawerTrigger = null;
let catalogDetailRequest = 0;
let busyCount = 0;
let currentPage = "library";
let catalogTimer = null;
let preflightResult = null;
let rosterRefreshing = false;
let rosterUpdatedAt = 0;
let restoringPageScroll = false;
let catalogScrollFrame = 0;
let catalogScrollArmed = false;
let activeCatalogInstall = null;
let downloadTrayTimer = 0;
let pendingFileMod = null;
let ue4ssPromptShown = false;
let ue4ssInstalling = false;
const catalogCoverCache = new Map();
const catalogImageObserver = "IntersectionObserver" in window ? new IntersectionObserver(entries => {
  for (const entry of entries) {
    if (!entry.isIntersecting) continue;
    catalogImageObserver.unobserve(entry.target);
    loadCatalogCover(entry.target);
  }
}, {root: document.querySelector(".main-content"), rootMargin: "500px 0px"}) : null;
const pageScrollPositions = {library: 0, multiplayer: 0, sources: 0, settings: 0};
const catalog = {mods: [], page: 0, pages: 1, total: 0, query: "", sort: "bumped_at", scope: "all", source: "modworkshop", loaded: false, loading: false, pendingLoad: null, authenticated: true, nexusUser: "", error: ""};
const titles = {
  library: ["MOD LIBRARY", "Your collection"],
  multiplayer: ["MULTIPLAYER", "Online readiness"],
  sources: ["DISCOVER", "Install mods"],
  settings: ["SETTINGS", "Manager setup"],
};

const esc = value => String(value ?? "").replace(/[&<>'"]/g, character => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;"}[character]));
const formatNumber = value => new Intl.NumberFormat().format(Number(value || 0));

function busy(on) {
  busyCount = Math.max(0, busyCount + (on ? 1 : -1));
  $("#activity-bar").classList.toggle("busy", busyCount > 0);
}

function toast(message, type = "success") {
  const node = document.createElement("div");
  node.className = `toast ${type}`;
  node.textContent = message;
  $("#toast-stack").append(node);
  setTimeout(() => {
    node.classList.add("out");
    setTimeout(() => node.remove(), 240);
  }, 3400);
}

async function api(path, options = {}, {showMessage = true, showActivity = true} = {}) {
  if (showActivity) busy(true);
  try {
    const response = await fetch(path, {headers: {"Content-Type": "application/json", ...(options.headers || {})}, ...options});
    const value = await response.json();
    if (!response.ok || !value.ok) throw new Error(value.error || "Action failed");
    if (value.data) state = value.data;
    if (value.message && showMessage) toast(value.message);
    return value;
  } finally {
    if (showActivity) busy(false);
  }
}

async function refresh() {
  try {
    const value = await api("/api/state");
    state = value.data;
    render();
  } catch (error) {
    toast(error.message, "error");
  }
}

async function post(path, payload = {}) {
  try {
    const value = await api(path, {method: "POST", body: JSON.stringify(payload)});
    render();
    return value;
  } catch (error) {
    toast(error.message, "error");
    return null;
  }
}

function initials(name) {
  return name.split(/\s+/).slice(0, 2).map(part => part[0] || "").join("").toUpperCase() || "MOD";
}

function scopeLabel(scope) {
  return {client_side: "Multiplayer", shared: "Group required", offline_only: "Offline"}[scope] || scope;
}

function modCard(mod, index) {
  const icon = mod.has_icon ? `background-image:url('/api/icon/${encodeURIComponent(mod.id)}')` : "";
  return `<article class="mod-card ${mod.enabled ? "enabled" : ""} ${mod.error ? "invalid" : ""}" data-mod="${esc(mod.id)}" style="animation-delay:${Math.min(index * 25, 250)}ms">
    <div class="mod-art" style="${icon}"><span class="mod-initials">${esc(initials(mod.name))}</span></div>
    <div class="mod-body">
      <div class="mod-title-line"><h3>${esc(mod.name)}</h3><span class="version">v${esc(mod.version)}</span></div>
      <p class="mod-author">by ${esc(mod.author)}</p>
      <div class="mod-footer"><span class="scope-badge ${esc(mod.online_scope)}">${esc(scopeLabel(mod.online_scope))}</span><button class="button small ${mod.enabled ? "ghost" : "primary"}" data-toggle="${esc(mod.id)}">${mod.enabled ? "Disable" : "Enable"}</button></div>
    </div>
  </article>`;
}

function renderModHealth() {
  const health = state?.mod_health || {ready: true, errors: 0, warnings: 0, issues: []};
  const panel = $("#mod-health");
  const problem = Number(health.errors) > 0;
  const warning = !problem && Number(health.warnings) > 0;
  panel.className = `mod-health ${problem ? "error" : warning ? "warning" : "healthy"}`;
  $("#mod-health-icon").textContent = problem ? "!" : warning ? "i" : "✓";
  $("#mod-health-title").textContent = problem ? `${health.errors} broken enabled mod${health.errors === 1 ? "" : "s"} detected` : warning ? "Compatibility fix will be applied" : "Automatic mod check passed";
  $("#mod-health-message").textContent = problem ? "Play is blocked until these packages are disabled or reinstalled." : warning ? "The manager found a previous PAK-signature crash and will launch with PAK loading support enabled." : state.stats.enabled ? `${state.stats.enabled} enabled mod${state.stats.enabled === 1 ? "" : "s"} passed package and PAK integrity checks.` : "Enabled packages will be checked before PAYDAY 3 starts.";
  const issues = (health.issues || []).slice(0, 4);
  $("#mod-health-issues").innerHTML = issues.map(issue => `<div class="mod-health-issue"><b>${esc(issue.name)}:</b> ${esc(issue.message)}</div>`).join("");
  $("#mod-health-issues").classList.toggle("hidden", issues.length === 0);
  $("#disable-error-mods").classList.toggle("hidden", !problem);
}

function renderGameControl() {
  const button = $("#game-control");
  const status = state?.game_status || "stopped";
  const active = status !== "stopped";
  $("#launch-buttons").classList.toggle("hidden", active);
  button.classList.toggle("hidden", !active);
  button.classList.toggle("running", status === "running");
  button.classList.toggle("starting", status === "starting");
  button.title = status === "starting" ? "Stop PAYDAY 3 while it starts" : "Stop PAYDAY 3";
  $("#game-control-icon").textContent = "■";
  $("#game-control-label").textContent = "Stop";
}

function openLaunchWarning() {
  $("#launch-warning-hide").checked = false;
  $("#launch-warning-backdrop").classList.add("open");
  $("#launch-warning-backdrop").setAttribute("aria-hidden", "false");
  $("#launch-warning-confirm").focus();
}

function closeLaunchWarning() {
  $("#launch-warning-backdrop").classList.remove("open");
  $("#launch-warning-backdrop").setAttribute("aria-hidden", "true");
}

async function saveLaunchWarningPreference(hidden, {quiet = false} = {}) {
  const previous = Boolean(state?.hide_launch_warning);
  if (state) state.hide_launch_warning = Boolean(hidden);
  localStorage.setItem("pd3-hide-launch-warning", hidden ? "1" : "0");
  try {
    const value = await api("/api/settings", {method: "POST", body: JSON.stringify({hide_launch_warning: Boolean(hidden)})}, {showMessage: false, showActivity: false});
    state = value.data;
    if (!quiet) toast(hidden ? "Launch reminder disabled" : "Launch reminder enabled");
    return true;
  } catch (error) {
    if (state) state.hide_launch_warning = previous;
    localStorage.setItem("pd3-hide-launch-warning", previous ? "1" : "0");
    $("#launch-warning-hide").checked = previous;
    toast(`Could not save this setting: ${error.message}`, "error");
    return false;
  }
}

function openUE4SSPrompt() {
  if (state?.ue4ss?.installed || !state?.ue4ss?.game_ready) return;
  ue4ssPromptShown = true;
  $("#ue4ss-backdrop").classList.add("open");
  $("#ue4ss-backdrop").setAttribute("aria-hidden", "false");
  $("#ue4ss-install").focus();
}

function closeUE4SSPrompt() {
  if (ue4ssInstalling) return;
  $("#ue4ss-backdrop").classList.remove("open");
  $("#ue4ss-backdrop").setAttribute("aria-hidden", "true");
}

function renderUE4SS() {
  const status = state?.ue4ss || {installed: false, game_ready: false, version: "", binary_folder: ""};
  const badge = $("#ue4ss-settings-badge");
  badge.textContent = status.installed ? "INSTALLED" : status.game_ready ? "REQUIRED" : "GAME NEEDED";
  badge.className = `valid-badge ${status.installed ? "ready" : "missing"}`;
  $("#ue4ss-settings-path").textContent = status.installed ? `${status.binary_folder} · ${status.version || "detected"}` : status.game_ready ? "UE4SS was not detected in the PAYDAY 3 binaries folder." : "Choose your PAYDAY 3 installation first.";
  const button = $("#ue4ss-settings-install");
  button.textContent = status.installed ? "Installed" : "Install from ModWorkshop";
  button.disabled = status.installed || !status.game_ready || ue4ssInstalling;
  if (!ue4ssPromptShown && status.game_ready && !status.installed) requestAnimationFrame(openUE4SSPrompt);
}

function updateUE4SSProgress(job) {
  const complete = job.status === "completed";
  const percent = Math.max(0, Math.min(100, complete ? 100 : Number(job.progress || 0)));
  $("#ue4ss-progress").classList.remove("hidden");
  $("#ue4ss-progress-stage").textContent = job.stage || "Preparing download";
  $("#ue4ss-progress-percent").textContent = `${percent}%`;
  $("#ue4ss-progress-fill").style.width = `${percent}%`;
  $("#ue4ss-install").textContent = complete ? "Installed" : "Installing...";
}

async function installUE4SS() {
  if (ue4ssInstalling || state?.ue4ss?.installed) return;
  ue4ssInstalling = true;
  $("#ue4ss-install").disabled = true;
  $("#ue4ss-later").disabled = true;
  renderUE4SS();
  try {
    const started = await api("/api/ue4ss/install/start", {method: "POST", body: "{}"}, {showMessage: false});
    let job = started.job;
    while (!["completed", "error"].includes(job.status)) {
      updateUE4SSProgress(job);
      updateDownloadTray(job, "PD3 UE4SS / Allow Pak Mods");
      await wait(220);
      job = (await api(`/api/catalog/install/status?job=${encodeURIComponent(job.id)}`, {}, {showMessage: false, showActivity: false})).job;
    }
    updateUE4SSProgress(job);
    updateDownloadTray(job, "PD3 UE4SS / Allow Pak Mods");
    if (job.status === "error") throw new Error(job.message || "UE4SS could not be installed");
    state = (await api("/api/state", {}, {showMessage: false, showActivity: false})).data;
    render();
    toast(job.message || "PD3 UE4SS is installed");
    dismissDownloadTray();
    setTimeout(() => {
      $("#ue4ss-backdrop").classList.remove("open");
      $("#ue4ss-backdrop").setAttribute("aria-hidden", "true");
    }, 700);
  } catch (error) {
    updateDownloadTray({status: "error", message: error.message, progress: 0}, "PD3 UE4SS / Allow Pak Mods");
    toast(error.message, "error");
    dismissDownloadTray(6000);
  } finally {
    ue4ssInstalling = false;
    $("#ue4ss-install").disabled = false;
    $("#ue4ss-later").disabled = false;
    if (!state?.ue4ss?.installed) $("#ue4ss-install").textContent = "Install UE4SS";
    renderUE4SS();
  }
}

async function startGame(mode) {
  const buttons = [$("#launch-clean"), $("#launch-modded")];
  buttons.forEach(button => { button.disabled = true; });
  try {
    await post(`/api/game/play-${mode}`);
  } finally {
    buttons.forEach(button => { button.disabled = false; });
  }
}

function render() {
  if (!state) return;
  $("#sidebar-profile").textContent = state.profile;
  renderGameControl();
  renderModHealth();
  $("#nav-count").textContent = state.stats.total;
  $("#stat-total").textContent = state.stats.total;
  $("#stat-enabled").textContent = state.stats.enabled;
  $("#stat-client").textContent = state.stats.client;
  $("#stat-shared").textContent = state.stats.shared;
  $("#library-path").textContent = state.library_folder || "Not configured";
  $("#game-path").textContent = state.game_folder || "Not found - choose manually";
  $("#game-path-badge").textContent = state.game_folder ? "READY" : "NEEDED";
  renderUE4SS();
  $("#relay-url").value = state.relay_url || "";
  $("#player-name").value = state.player_name || "";
  $("#profile-select").innerHTML = state.profiles.map(profile => `<option value="${esc(profile)}">${esc(profile)}</option>`).join("");
  $("#profile-select").value = state.profile;
  $("#profile-count").textContent = `${state.profiles.length} PROFILE${state.profiles.length === 1 ? "" : "S"}`;
  $("#profile-delete").disabled = state.profiles.length <= 1;
  renderMods();
  renderSession(state.session || {});
  renderRecentSessions();
}

function renderMods() {
  const query = $("#search").value.trim().toLowerCase();
  const mods = state.mods.filter(mod => [mod.name, mod.author, mod.description, mod.online_scope, mod.deploy_type].join(" ").toLowerCase().includes(query));
  const emptyLibrary = state.mods.length === 0;
  $("#mods-grid").innerHTML = mods.map(modCard).join("");
  $("#mods-grid").classList.toggle("hidden", emptyLibrary);
  $("#empty-state").classList.toggle("hidden", !emptyLibrary);
  if (!mods.length && !emptyLibrary) $("#mods-grid").innerHTML = `<div class="roster-empty">No mods match &ldquo;${esc(query)}&rdquo;.</div>`;
}

function friendlyDuration(seconds) {
  if (seconds <= 0) return "Expired";
  if (seconds < 60) return `${Math.ceil(seconds)}s`;
  const totalMinutes = Math.ceil(seconds / 60);
  if (totalMinutes < 60) return `${totalMinutes}m`;
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  return minutes ? `${hours}h ${minutes}m` : `${hours}h`;
}

function sessionStatusClass(status) {
  const normalized = String(status || "").toLowerCase();
  return normalized === "match" ? "match" : normalized === "mismatch" ? "mismatch" : "neutral";
}

function updateSessionCountdown() {
  const session = state?.session || {};
  if (!session.active || !session.expires_at) return;
  const remaining = session.expires_at - Date.now() / 1000;
  $("#session-expiry").textContent = friendlyDuration(remaining);
  if (remaining <= 0) {
    $("#session-status").textContent = "Expired";
    $("#session-status").className = "status-pill mismatch";
  }
}

function renderSession(session) {
  const active = Boolean(session.active);
  const status = active ? String(session.status || "NOT CONNECTED") : "NOT CONNECTED";
  $("#session-status").textContent = status.replaceAll("_", " ");
  $("#session-status").className = `status-pill ${sessionStatusClass(status)}`;
  $("#session-tools").classList.toggle("hidden", !active);
  $("#compatibility-panel").classList.toggle("hidden", !active || !session.compatibility || typeof session.compatibility.match !== "boolean");
  $("#refresh-roster").disabled = !session.can_view_roster;
  $("#auto-refresh-roster").disabled = !session.can_view_roster;
  $("#relay-url").disabled = active;
  $("#session-code").disabled = active;
  $("#create-session").disabled = active;
  $("#join-session").disabled = active;
  if (!active) {
    $("#roster").innerHTML = '<div class="roster-empty">Create a session to see player readiness.</div>';
    updateRosterSummary([]);
    return;
  }
  $("#session-code").value = session.code || $("#session-code").value;
  $("#session-role").textContent = session.role === "host" ? "Host" : "Player";
  $("#session-players").textContent = session.participant_count || 1;
  $("#leave-session").textContent = session.role === "host" ? "Close session" : "Leave";
  updateSessionCountdown();
  renderCompatibility(session.compatibility || {});
  if (!session.can_view_roster) {
    $("#roster").innerHTML = '<div class="roster-empty">The host sees the live roster. Use “Re-check mods” after changing your profile.</div>';
  }
}

function renderCompatibility(compatibility) {
  const missing = compatibility.missing || [];
  const extra = compatibility.extra || [];
  const changed = compatibility.changed || [];
  const match = Boolean(compatibility.match);
  $("#compatibility-status").textContent = match ? "Match" : "Mismatch";
  $("#compatibility-status").className = `status-pill ${match ? "match" : "mismatch"}`;
  $("#compatibility-copy").textContent = match ? "Your shared packages match this session." : "Fix these shared-package differences, apply the profile, then re-check.";
  $("#compatibility-summary").innerHTML = [
    ["Your shared mods", compatibility.local_count || 0],
    ["Lobby shared mods", compatibility.remote_count || 0],
    ["Missing", missing.length],
    ["Different", changed.length + extra.length],
  ].map(([label, value]) => `<div><span>${label}</span><strong>${value}</strong></div>`).join("");
  const items = [
    ...missing.map(mod => ({kind: "missing", label: "Missing", name: mod.name || mod.id, detail: `Lobby version ${mod.version || "unknown"}`})),
    ...changed.map(mod => ({kind: "changed", label: "Different", name: mod.name || mod.id, detail: `Yours ${mod.local_version} · Lobby ${mod.remote_version}`})),
    ...extra.map(mod => ({kind: "extra", label: "Extra", name: mod.name || mod.id, detail: `Your version ${mod.version || "unknown"}`})),
  ];
  $("#compatibility-list").innerHTML = items.length
    ? items.map(item => `<div class="compatibility-item ${item.kind}"><span class="issue">${item.label}</span><strong>${esc(item.name)}</strong><small>${esc(item.detail)}</small></div>`).join("")
    : '<div class="compatibility-perfect"><span>✓</span>All shared package IDs, versions, and file fingerprints match.</div>';
}

function renderPreflight(result) {
  preflightResult = result;
  for (const check of result.checks || []) {
    const card = $(`[data-check="${check.id}"]`);
    if (!card) continue;
    card.className = `online-check ${check.ok ? "ok" : "fail"}`;
    $(".check-icon", card).textContent = check.ok ? "✓" : "!";
    $("strong", card).textContent = check.label;
    $("small", card).textContent = check.detail;
    card.title = check.detail;
  }
  const relay = (result.checks || []).find(check => check.id === "relay");
  if (relay) setRelayState(relay.ok, relay.ok ? relay.detail : "Offline");
}

function setRelayState(online, label) {
  const stateNode = $("#relay-state").parentElement;
  stateNode.className = `relay-state ${online ? "online" : "offline"}`;
  $("#relay-state").textContent = label;
}

function recentSessions() {
  try { return JSON.parse(localStorage.getItem("pd3-recent-sessions") || "[]").filter(item => item?.code && item?.relay).slice(0, 5); }
  catch { return []; }
}

function rememberSession(code) {
  if (!code) return;
  const relay = $("#relay-url").value.trim();
  const next = [{code, relay, used_at: Date.now()}, ...recentSessions().filter(item => item.code !== code || item.relay !== relay)].slice(0, 5);
  localStorage.setItem("pd3-recent-sessions", JSON.stringify(next));
  renderRecentSessions();
}

function renderRecentSessions() {
  $("#recent-session-codes").innerHTML = recentSessions().map(item => `<option value="${esc(item.code)}">${esc(item.relay)}</option>`).join("");
}

function safeImageUrl(value) {
  const raw = String(value || "").trim();
  if (raw.startsWith("/api/catalog/image/") || raw.startsWith("/api/catalog/full-image/")) return raw;
  try { const parsed = new URL(raw); return parsed.protocol === "https:" ? parsed.href : ""; }
  catch { return ""; }
}

async function staticCatalogCover(url) {
  if (!url.startsWith("/api/catalog/image/")) return url;
  if (catalogCoverCache.has(url)) return catalogCoverCache.get(url);
  const pending = (async () => {
    try {
      const response = await fetch(url, {cache: "force-cache"});
      if (!response.ok) throw new Error("cover unavailable");
      const bitmap = await createImageBitmap(await response.blob());
      const scale = Math.min(1, 640 / Math.max(1, bitmap.width));
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(bitmap.width * scale));
      canvas.height = Math.max(1, Math.round(bitmap.height * scale));
      canvas.getContext("2d", {alpha: false}).drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      bitmap.close?.();
      const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/webp", .8));
      if (!blob) return url;
      const frozen = URL.createObjectURL(blob);
      if (catalogCoverCache.size > 80) {
        const oldest = catalogCoverCache.keys().next().value;
        const oldValue = await catalogCoverCache.get(oldest);
        catalogCoverCache.delete(oldest);
        if (String(oldValue).startsWith("blob:")) URL.revokeObjectURL(oldValue);
      }
      return frozen;
    } catch {
      return url;
    }
  })();
  catalogCoverCache.set(url, pending);
  return pending;
}

async function loadCatalogCover(cover) {
  if (!cover?.isConnected || cover.dataset.coverLoaded === "1") return;
  cover.dataset.coverLoaded = "1";
  const url = await staticCatalogCover(cover.dataset.cover || "");
  if (!cover.isConnected || !url) return;
  cover.style.backgroundImage = `url("${String(url).replaceAll('"', "%22")}")`;
  cover.classList.add("cover-ready");
}

function observeCatalogImages(root = document) {
  $$(".catalog-cover[data-cover]", root).forEach(cover => catalogImageObserver ? catalogImageObserver.observe(cover) : loadCatalogCover(cover));
}

function catalogActionFor(mod) {
  return mod.auth_required ? "connect" : !mod.installable ? "unavailable" : !mod.installed ? "install" : mod.enabled ? "disable" : "enable";
}

function catalogCard(mod, index) {
  const imageUrl = safeImageUrl(mod.image_url);
  const action = catalogActionFor(mod);
  const label = {connect: "Connect to install", unavailable: "Unavailable", install: "Install", enable: "Enable", disable: "Disable"}[action];
  const multiplayer = mod.catalog_scope === "multiplayer";
  const scopeCopy = multiplayer ? "Client-side; other players do not need it" : "Use offline unless the author confirms online support";
  const tags = `<span class="catalog-scope-tag ${multiplayer ? "multiplayer" : "offline"}" title="${esc(scopeCopy)}">${multiplayer ? "Multiplayer" : "Offline"}</span>` + (mod.tags || []).slice(0, 2).map(tag => `<span>${esc(tag)}</span>`).join("");
  return `<article class="catalog-card ${mod.installed ? "is-installed" : ""}" data-catalog-card="${esc(`${mod.source}:${mod.source_id}`)}" role="group" tabindex="0" aria-label="${esc(mod.name)} — click for details" style="animation-delay:${Math.min(index * 25, 250)}ms">
    <div class="catalog-cover"${imageUrl ? ` data-cover="${esc(imageUrl)}"` : ""}><span class="catalog-source">${mod.source === "nexus" ? "NEXUS MODS" : "MODWORKSHOP"}</span>${mod.installed ? '<span class="catalog-installed">INSTALLED</span>' : ""}</div>
    <div class="catalog-body">
      <span class="catalog-category">${esc(mod.category)}</span>
      <h3 title="${esc(mod.name)}">${esc(mod.name)}</h3>
      <p class="catalog-author">by ${esc(mod.author)} &middot; ${esc(mod.version)}</p>
      <p class="catalog-description">${esc(mod.description)}</p>
      <div class="catalog-tags">${tags}</div>
      <div class="catalog-meta"><span>${formatNumber(mod.downloads)} downloads</span><span>${formatNumber(mod.likes)} likes</span></div>
      <div class="catalog-actions">
        ${mod.installed ? '<span class="catalog-installed-action">✓ Installed</span>' : ""}
        <button class="button ${["install", "enable", "connect"].includes(action) ? "primary" : "soft"}" data-catalog-action="${action}" data-source="${esc(mod.source)}" data-source-id="${esc(mod.source_id)}" data-package-id="${esc(mod.package_id)}" ${action === "unavailable" ? "disabled" : ""}>${label}</button>
        ${mod.installed ? `<button class="button danger" data-catalog-action="uninstall" data-package-id="${esc(mod.package_id)}" data-name="${esc(mod.name)}">Uninstall</button>` : ""}
      </div>
    </div>
  </article>`;
}

function visibleCatalogMods() {
  if (catalog.scope === "all") return catalog.mods;
  return catalog.mods.filter(mod => mod.catalog_scope === catalog.scope);
}

function renderCatalog({forceCards = false, skipCards = false} = {}) {
  const visibleMods = visibleCatalogMods();
  const selectedScopeLabel = catalog.scope === "multiplayer" ? "multiplayer" : catalog.scope === "offline" ? "offline" : "";
  const grid = $("#catalog-grid");
  if (!skipCards) {
    if (catalog.error) {
      grid.innerHTML = `<div class="catalog-error">${esc(catalog.error)}</div>`;
    } else {
      const existingCards = $$('[data-catalog-card]', grid);
      const visibleKeys = visibleMods.map(mod => `${mod.source}:${mod.source_id}`);
      const existingKeys = existingCards.map(card => card.dataset.catalogCard);
      const canAppend = !forceCards && existingKeys.every((key, index) => key === visibleKeys[index]);
      if (!canAppend) {
        grid.innerHTML = visibleMods.map(catalogCard).join("");
      } else if (existingCards.length < visibleMods.length) {
        grid.insertAdjacentHTML("beforeend", visibleMods.slice(existingCards.length).map((mod, index) => catalogCard(mod, existingCards.length + index)).join(""));
      }
    }
  }
  $("#catalog-grid").classList.toggle("hidden", visibleMods.length === 0 && !catalog.error);
  $("#catalog-empty").classList.toggle("hidden", visibleMods.length !== 0 || Boolean(catalog.error));
  $("#catalog-empty-copy").textContent = catalog.scope === "all" ? "Try another search or refresh the catalogue." : `No ${selectedScopeLabel} mods are in the loaded results yet. Scroll to load more, or choose another filter.`;
  $("#catalog-total").textContent = catalog.scope === "all" ? `${formatNumber(catalog.total)} mods available` : `${formatNumber(visibleMods.length)} ${selectedScopeLabel} in loaded results`;
  $("#catalog-loaded").textContent = catalog.mods.length ? `${formatNumber(catalog.mods.length)} loaded` : "";
  $("#catalog-source-status").textContent = catalog.source === "nexus" ? (catalog.authenticated ? `Connected as ${catalog.nexusUser}` : "Public Nexus feed") : "Public ModWorkshop catalogue";
  const loader = $("#catalog-loader");
  const hasMore = catalog.page < catalog.pages;
  loader.classList.toggle("loading", catalog.loading);
  loader.classList.toggle("done", !catalog.loading && !hasMore);
  $("strong", loader).textContent = catalog.loading ? "Loading more mods..." : hasMore ? "Scroll to load more" : catalog.source === "nexus" && !catalog.authenticated ? "Connect Nexus Mods to browse more" : "All available mods loaded";
  $("#catalog-load-more").classList.toggle("hidden", catalog.loading || !hasMore);
  $("#catalog-load-more").disabled = catalog.loading;
  const nexusVisible = catalog.source === "nexus";
  $("#nexus-auth").classList.toggle("hidden", !nexusVisible);
  if (nexusVisible) {
    $("#nexus-auth-title").textContent = catalog.authenticated ? `Connected as ${catalog.nexusUser}` : "Connect Nexus Mods";
    $("#nexus-auth-copy").textContent = catalog.authenticated ? (state?.nexus_key_saved ? "Your Personal API Key is encrypted for this Windows account and will reconnect automatically." : "Your Personal API Key is active for this app session only.") : "Paste the complete value shown under Personal API Key in Account Settings > API Access. Nexus keys can contain symbols such as +, =, and --.";
    if (!catalog.authenticated && !$("#nexus-credential-help").classList.contains("error")) {
      setNexusCredentialHelp("Rejected credentials are cleared. Accepted keys are saved only when Remember securely is enabled.");
    }
    if (catalog.authenticated) setNexusCredentialHelp(state?.nexus_key_saved ? "Connected and saved with Windows account encryption." : "Connected securely for this app session.");
    $("#nexus-api-key").classList.toggle("hidden", catalog.authenticated);
    $("#nexus-remember").closest(".remember-key").classList.toggle("hidden", catalog.authenticated);
    $("#nexus-connect").classList.toggle("hidden", catalog.authenticated);
    $("#nexus-disconnect").classList.toggle("hidden", !catalog.authenticated);
  }
  if (!skipCards) requestAnimationFrame(() => observeCatalogImages(grid));
}

function setNexusCredentialHelp(message, error = false) {
  const node = $("#nexus-credential-help");
  node.textContent = message;
  node.classList.toggle("error", error);
}

async function loadCatalog({reset = false, force = false} = {}) {
  if (catalog.loading) {
    if (reset || !catalog.pendingLoad) catalog.pendingLoad = {reset, force};
    return;
  }
  if (!reset && catalog.loaded && catalog.page >= catalog.pages) return;
  catalog.query = $("#catalog-search").value.trim();
  catalog.sort = $("#catalog-sort").value;
  const requestedSource = catalog.source;
  const requestedScope = catalog.scope;
  let requestedPage = reset || !catalog.loaded ? 1 : catalog.page + 1;
  const visibleBefore = visibleCatalogMods().length;
  const desiredVisible = requestedScope === "all" ? visibleBefore + 1 : reset ? 12 : visibleBefore + 12;
  const maximumPagesPerBatch = requestedScope === "all" ? 1 : 8;
  let pagesFetched = 0;
  catalog.loading = true;
  catalog.error = "";
  renderCatalog({skipCards: true});
  try {
    while (pagesFetched < maximumPagesPerBatch) {
      const params = new URLSearchParams({source: requestedSource, query: catalog.query, sort: catalog.sort, page: String(requestedPage)});
      if (force) params.set("refresh", "1");
      const value = await api(`/api/catalog?${params}`, {}, {showMessage: false, showActivity: pagesFetched === 0});
      if (requestedSource !== catalog.source || requestedScope !== catalog.scope) return;
      const incoming = value.catalog || [];
      const replace = reset && pagesFetched === 0;
      const combined = replace ? incoming : [...catalog.mods, ...incoming];
      catalog.mods = [...new Map(combined.map(mod => [`${mod.source}:${mod.source_id}`, mod])).values()];
      catalog.page = value.meta.page;
      catalog.pages = value.meta.pages;
      catalog.total = value.meta.total;
      catalog.authenticated = Boolean(value.meta.authenticated);
      catalog.nexusUser = value.meta.nexus_user || "Nexus user";
      catalog.loaded = true;
      pagesFetched += 1;
      if (catalog.page >= catalog.pages || visibleCatalogMods().length >= desiredVisible) break;
      requestedPage = catalog.page + 1;
    }
  } catch (error) {
    if (requestedSource !== catalog.source) return;
    if (!catalog.mods.length) {
      catalog.error = error.message;
    }
    toast(error.message, "error");
  } finally {
    catalog.loading = false;
    renderCatalog({forceCards: reset});
    if (catalog.pendingLoad) {
      const pending = catalog.pendingLoad;
      catalog.pendingLoad = null;
      queueMicrotask(() => loadCatalog(pending));
    }
  }
}

function navigate(page) {
  if (page === currentPage) return;
  const main = $(".main-content");
  pageScrollPositions[currentPage] = main.scrollTop;
  if (page !== "sources") closeCatalogDrawer({restoreFocus: false});
  currentPage = page;
  $$(".nav-item").forEach(button => button.classList.toggle("active", button.dataset.page === page));
  $$(".page").forEach(section => {
    const active = section.id === `page-${page}`;
    section.classList.toggle("active", active);
    section.classList.toggle("revisited", active && section.dataset.visited === "true");
    if (active) section.dataset.visited = "true";
  });
  $("#page-eyebrow").textContent = titles[page][0];
  $("#page-title").textContent = titles[page][1];
  $("#global-search-wrap").style.display = page === "library" ? "flex" : "none";
  $("#apply-profile").style.display = ["library", "sources"].includes(page) ? "inline-flex" : "none";
  restoringPageScroll = true;
  main.scrollTop = pageScrollPositions[page] || 0;
  requestAnimationFrame(() => { restoringPageScroll = false; });
  if (page === "sources" && !catalog.loaded) loadCatalog({reset: true});
  if (page === "multiplayer") {
    if (!preflightResult) runPreflight({quiet: true});
    if (state?.session?.can_view_roster) {
      $("#roster").innerHTML = '<div class="roster-empty">Refreshing the lobby roster...</div>';
      refreshRoster({quiet: true});
    }
  }
}

function openDrawer(mod) {
  closeCatalogDrawer({restoreFocus: false});
  selectedMod = mod;
  $("#drawer-title").textContent = mod.name;
  $("#drawer-author").textContent = `by ${mod.author} - v${mod.version}`;
  $("#drawer-description").textContent = mod.description;
  $("#drawer-scope").textContent = scopeLabel(mod.online_scope);
  $("#drawer-version").textContent = mod.error ? "Invalid package" : "Installed";
  $("#drawer-type").textContent = mod.deploy_type.toUpperCase();
  $("#drawer-multiplayer").textContent = scopeLabel(mod.online_scope);
  const dependencies = (mod.dependencies || []).map(id => state.mods.find(item => item.id === id)?.name || id);
  $("#drawer-dependencies").textContent = dependencies.length ? dependencies.length : "None";
  $("#drawer-dependencies").title = dependencies.join(", ");
  $("#drawer-toggle").textContent = mod.enabled ? "Disable mod" : "Enable mod";
  $("#drawer-source").style.display = mod.source_url ? "inline-flex" : "none";
  $("#drawer-initials").textContent = initials(mod.name);
  $("#drawer-art").style.backgroundImage = mod.has_icon ? `linear-gradient(0deg,rgba(25,27,32,.25),rgba(25,27,32,.1)),url('/api/icon/${encodeURIComponent(mod.id)}')` : "";
  $("#mod-drawer").classList.add("open");
  $("#drawer-backdrop").classList.add("open");
}

function closeDrawer() {
  $("#mod-drawer").classList.remove("open");
  $("#drawer-backdrop").classList.remove("open");
}

function setCatalogHeroImage(imageUrl) {
  imageUrl = safeImageUrl(imageUrl);
  const art = $("#catalog-detail-art");
  art.style.backgroundImage = imageUrl ? `linear-gradient(0deg,rgba(15,17,21,.5),rgba(15,17,21,.08)),url('${imageUrl}')` : "";
  art.classList.toggle("has-image", Boolean(imageUrl));
  $$("[data-catalog-image]", $("#catalog-detail-gallery")).forEach(button => button.classList.toggle("active", button.dataset.catalogImage === imageUrl));
}

function renderCatalogDrawer(mod) {
  const images = [...new Set((mod.images || [mod.image_url]).map(safeImageUrl).filter(Boolean))];
  setCatalogHeroImage(images[0] || mod.image_url);
  $("#catalog-detail-initials").textContent = initials(mod.name);
  $("#catalog-detail-source").textContent = mod.source === "nexus" ? "NEXUS MODS" : "MODWORKSHOP";
  $("#catalog-detail-installed").classList.toggle("hidden", !mod.installed);
  $("#catalog-detail-category").textContent = mod.category || "Mod";
  $("#catalog-detail-title").textContent = mod.name;
  $("#catalog-detail-author").textContent = `by ${mod.author || "Unknown"}`;
  $("#catalog-detail-description").textContent = mod.description || "No description supplied by the author.";
  $("#catalog-detail-downloads").textContent = formatNumber(mod.downloads);
  $("#catalog-detail-likes").textContent = formatNumber(mod.likes);
  $("#catalog-detail-views").textContent = Number(mod.views) ? formatNumber(mod.views) : "—";
  $("#catalog-detail-version").textContent = mod.version || "latest";
  $("#catalog-detail-status").textContent = mod.installed ? (mod.enabled ? "Enabled" : "Installed") : mod.auth_required ? "Login needed" : mod.installable ? "Available" : "Unavailable";
  const multiplayer = mod.catalog_scope === "multiplayer";
  const scopeCopy = multiplayer ? "Client-side mod: you can use it with players who do not have the mod." : "Not explicitly marked client-side. Keep it offline unless the author confirms multiplayer support.";
  const tags = (mod.tags || []).map(tag => `<span>${esc(tag)}</span>`).join("");
  $("#catalog-detail-tags").innerHTML = `<span class="catalog-scope-tag ${multiplayer ? "multiplayer" : "offline"}">${multiplayer ? "Multiplayer" : "Offline"}</span>` + tags;
  $("#catalog-detail-scope-note").className = `catalog-detail-scope-note ${multiplayer ? "multiplayer" : "offline"}`;
  $("#catalog-detail-scope-icon").textContent = multiplayer ? "◉" : "!";
  $("#catalog-detail-scope-title").textContent = multiplayer ? "Multiplayer" : "Offline";
  $("#catalog-detail-scope-copy").textContent = scopeCopy;
  const gallery = $("#catalog-detail-gallery");
  gallery.innerHTML = images.map((url, index) => `<button type="button" data-catalog-image="${esc(url)}" aria-label="View image ${index + 1}" style="background-image:url('${esc(url)}')"></button>`).join("");
  gallery.classList.toggle("hidden", images.length < 2);
  [["instructions", mod.instructions], ["changelog", mod.changelog]].forEach(([name, copy]) => {
    $("#catalog-detail-" + name).classList.toggle("hidden", !copy);
    $("#catalog-detail-" + name + "-text").textContent = copy || "";
  });
  const action = catalogActionFor(mod);
  const primary = $("#catalog-detail-primary");
  primary.textContent = {connect: "Connect Nexus Mods", unavailable: "Unavailable", install: "Install to library", enable: "Enable mod", disable: "Disable mod"}[action];
  primary.dataset.action = action;
  primary.disabled = action === "unavailable";
  primary.className = `button ${["install", "enable", "connect"].includes(action) ? "primary" : "soft"}`;
  $("#catalog-detail-uninstall").classList.toggle("hidden", !mod.installed);
  const filesButton = $("#catalog-detail-files");
  const hasChoices = Array.isArray(mod.files) && mod.files.length > 1;
  filesButton.classList.toggle("hidden", !mod.installed || !hasChoices);
  filesButton.textContent = mod.file_selection === "single" ? "Change file" : "Add files";
  $("#catalog-detail-page").classList.toggle("hidden", !mod.page_url);
}

async function fetchCatalogDetail(mod) {
  const params = new URLSearchParams({source: mod.source, id: String(mod.source_id)});
  const value = await api(`/api/catalog/detail?${params}`, {}, {showMessage: false, showActivity: false});
  const merged = {...mod, ...value.mod};
  const stored = findCatalogMod(mod.source, mod.source_id);
  if (stored) Object.assign(stored, merged);
  if (selectedCatalogMod && catalogIdentity(selectedCatalogMod) === catalogIdentity(mod)) selectedCatalogMod = merged;
  return merged;
}

async function loadCatalogDetail(mod) {
  if (mod.source === "nexus" && mod.auth_required) return;
  const identity = `${mod.source}:${mod.source_id}`;
  const request = ++catalogDetailRequest;
  $("#catalog-detail-drawer").classList.add("loading-detail");
  try {
    const value = {mod: await fetchCatalogDetail(mod)};
    if (request !== catalogDetailRequest || !selectedCatalogMod || `${selectedCatalogMod.source}:${selectedCatalogMod.source_id}` !== identity) return;
    selectedCatalogMod = {...selectedCatalogMod, ...value.mod};
    renderCatalogDrawer(selectedCatalogMod);
  } catch {
    // Keep the fast card preview if the source is temporarily unavailable.
  } finally {
    if (request === catalogDetailRequest) $("#catalog-detail-drawer").classList.remove("loading-detail");
  }
}

function openCatalogDrawer(mod, trigger = null) {
  closeDrawer();
  selectedCatalogMod = mod;
  catalogDrawerTrigger = trigger || catalogDrawerTrigger;
  $$(".catalog-detail-more").forEach(section => { section.open = false; });
  renderCatalogDrawer(mod);
  const drawer = $("#catalog-detail-drawer");
  drawer.scrollTop = 0;
  drawer.classList.add("open");
  $("#catalog-detail-backdrop").classList.add("open");
  $("#catalog-detail-close").focus();
  loadCatalogDetail(mod);
}

function closeCatalogDrawer({restoreFocus = true} = {}) {
  catalogDetailRequest += 1;
  $("#catalog-detail-drawer").classList.remove("open");
  $("#catalog-detail-drawer").classList.remove("loading-detail");
  $("#catalog-detail-backdrop").classList.remove("open");
  if (restoreFocus && catalogDrawerTrigger?.isConnected) catalogDrawerTrigger.focus();
  catalogDrawerTrigger = null;
  selectedCatalogMod = null;
}

function catalogIdentity(mod) {
  return `${mod.source}:${mod.source_id}`;
}

function catalogCardElement(mod) {
  return $$('[data-catalog-card]', $("#catalog-grid")).find(card => card.dataset.catalogCard === catalogIdentity(mod));
}

function refreshCatalogCard(mod) {
  const card = catalogCardElement(mod);
  const index = visibleCatalogMods().findIndex(item => catalogIdentity(item) === catalogIdentity(mod));
  if (card && index >= 0) {
    const template = document.createElement("template");
    template.innerHTML = catalogCard(mod, index).trim();
    const replacement = template.content.firstElementChild;
    card.replaceWith(replacement);
    observeCatalogImages(replacement);
  }
  if (selectedCatalogMod && catalogIdentity(selectedCatalogMod) === catalogIdentity(mod)) {
    selectedCatalogMod = {...selectedCatalogMod, ...mod};
    renderCatalogDrawer(selectedCatalogMod);
  }
}

function setCatalogInstalling(mod, installing) {
  const card = catalogCardElement(mod);
  card?.classList.toggle("is-downloading", installing);
  const button = card?.querySelector('[data-catalog-action="install"]');
  if (button) {
    button.disabled = installing;
    button.textContent = installing ? "Downloading…" : "Install";
  }
  if (selectedCatalogMod && catalogIdentity(selectedCatalogMod) === catalogIdentity(mod)) {
    const primary = $("#catalog-detail-primary");
    primary.disabled = installing;
    if (installing) primary.textContent = "Downloading…";
  }
}

function formatBytes(value) {
  const bytes = Number(value || 0);
  if (!bytes) return "";
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(bytes < 10 * 1024 * 1024 ? 1 : 0)} MB`;
}

function sourceFileDate(value) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString(undefined, {year: "numeric", month: "short", day: "numeric"});
}

function selectedFileIds() {
  return $$('input[name="source-file"]:checked', $("#file-picker-list"))
    .filter(input => !input.dataset.installed)
    .map(input => input.value);
}

function updateFilePickerSelection() {
  $$(".source-file", $("#file-picker-list")).forEach(row => row.classList.toggle("selected", row.querySelector("input")?.checked));
  const count = selectedFileIds().length;
  const button = $("#file-picker-install");
  button.disabled = count === 0;
  button.textContent = count ? `Install selected (${count})` : "Install selected";
}

function closeFilePicker() {
  const backdrop = $("#file-picker-backdrop");
  backdrop.classList.remove("open");
  backdrop.setAttribute("aria-hidden", "true");
  pendingFileMod = null;
}

function openFilePicker(mod) {
  pendingFileMod = mod;
  const files = Array.isArray(mod.files) ? mod.files : [];
  const single = mod.file_selection === "single";
  const hasInstalled = files.some(file => file.installed);
  let defaultId = "";
  if (!hasInstalled) defaultId = String((files.find(file => file.primary) || files[0] || {}).id || "");
  $("#file-picker-title").textContent = mod.installed ? "Manage files" : "Install files";
  $("#file-picker-subtitle").textContent = `${mod.name} — select ${single ? "one file variant" : "which files"} to install.`;
  $("#file-picker-note").textContent = single ? "Choosing another variant replaces the installed one." : "Installed files stay selected.";
  $("#file-picker-list").innerHTML = files.map(file => {
    const installed = Boolean(file.installed);
    const checked = installed || String(file.id) === defaultId;
    const disabled = installed && !single;
    const description = file.description ? `<p class="source-file-description">${esc(file.description)}</p>` : "";
    const meta = [file.type, formatBytes(file.size), file.version ? `v${file.version}` : "", file.downloads ? `${formatNumber(file.downloads)} downloads` : "", sourceFileDate(file.created_at)].filter(Boolean);
    return `<label class="source-file ${single ? "single" : ""} ${installed ? "installed" : ""} ${checked ? "selected" : ""}">
      <input type="${single ? "radio" : "checkbox"}" name="source-file" value="${esc(file.id)}" ${checked ? "checked" : ""} ${disabled ? "disabled" : ""} ${installed ? 'data-installed="true"' : ""}>
      <span class="source-file-check"></span>
      <span class="source-file-copy"><span class="source-file-title"><strong>${esc(file.name || file.filename || "Download")}</strong>${installed ? '<em class="source-file-installed">Installed</em>' : ""}</span>${description}<span class="source-file-meta">${meta.map(item => `<span>${esc(item)}</span>`).join("")}</span></span>
    </label>`;
  }).join("");
  $("#file-picker-list").onchange = updateFilePickerSelection;
  updateFilePickerSelection();
  const backdrop = $("#file-picker-backdrop");
  backdrop.classList.add("open");
  backdrop.setAttribute("aria-hidden", "false");
  $("#file-picker-x").focus();
}

async function prepareCatalogInstall(mod) {
  try {
    const detail = Array.isArray(mod.files) ? mod : await fetchCatalogDetail(mod);
    if (Array.isArray(detail.files) && detail.files.length > 1) return openFilePicker(detail);
    const fileIds = detail.files?.length === 1 ? [String(detail.files[0].id)] : [];
    return installCatalogMod(detail, fileIds);
  } catch (error) {
    toast(error.message, "error");
  }
}

function updateDownloadTray(job, fallbackName) {
  clearTimeout(downloadTrayTimer);
  const tray = $("#download-tray");
  const failed = job.status === "error";
  const complete = job.status === "completed";
  const percent = Math.max(0, Math.min(100, Number(job.progress || 0)));
  tray.classList.remove("hidden");
  tray.classList.toggle("error", failed);
  tray.classList.toggle("complete", complete);
  $("#download-label").textContent = failed ? "INSTALL FAILED" : complete ? "MOD INSTALLED" : "DOWNLOADING MOD";
  $("#download-name").textContent = complete ? (job.name || fallbackName) : fallbackName;
  $("#download-percent").textContent = failed ? "!" : `${complete ? 100 : percent}%`;
  $("#download-progress-fill").style.width = `${complete ? 100 : percent}%`;
  const indeterminate = !failed && !complete && job.status === "downloading" && !Number(job.total);
  $("#download-progress").classList.toggle("indeterminate", indeterminate);
  const size = job.status === "downloading" && job.downloaded ? ` · ${formatBytes(job.downloaded)}${job.total ? ` / ${formatBytes(job.total)}` : ""}` : "";
  $("#download-stage").textContent = failed ? (job.message || "The package could not be installed.") : complete ? "Ready in your library. Enable it when you are ready." : `${job.stage || "Preparing download"}${size}`;
}

function dismissDownloadTray(delay = 3200) {
  clearTimeout(downloadTrayTimer);
  downloadTrayTimer = setTimeout(() => $("#download-tray").classList.add("hidden"), delay);
}

const wait = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds));

async function installCatalogMod(mod, fileIds = []) {
  if (activeCatalogInstall) {
    toast(`Finish downloading ${activeCatalogInstall.name} first.`, "error");
    return;
  }
  activeCatalogInstall = {identity: catalogIdentity(mod), name: mod.name};
  setCatalogInstalling(mod, true);
  updateDownloadTray({status: "queued", stage: "Preparing download", progress: 1}, mod.name);
  try {
    const started = await api("/api/catalog/install/start", {method: "POST", body: JSON.stringify({source: mod.source, source_id: mod.source_id, file_ids: fileIds})}, {showMessage: false, showActivity: false});
    let job = started.job;
    while (!['completed', 'error'].includes(job.status)) {
      updateDownloadTray(job, mod.name);
      await wait(220);
      const status = await api(`/api/catalog/install/status?job=${encodeURIComponent(job.id)}`, {}, {showMessage: false, showActivity: false});
      job = status.job;
    }
    updateDownloadTray(job, mod.name);
    if (job.status === "error") throw new Error(job.message || "The mod could not be installed");
    const storedMod = findCatalogMod(mod.source, mod.source_id) || mod;
    const installedState = {installed: true, enabled: false, package_id: job.package_id || mod.package_id};
    Object.assign(mod, installedState);
    Object.assign(storedMod, installedState);
    if (Array.isArray(storedMod.files)) storedMod.files.forEach(file => { if (fileIds.includes(String(file.id))) file.installed = true; });
    if (selectedCatalogMod && catalogIdentity(selectedCatalogMod) === catalogIdentity(storedMod)) Object.assign(selectedCatalogMod, storedMod);
    refreshCatalogCard(storedMod);
    const latest = await api("/api/state", {}, {showMessage: false, showActivity: false});
    state = latest.data;
    render();
    toast(job.message || `Installed ${mod.name}`);
    dismissDownloadTray();
  } catch (error) {
    updateDownloadTray({status: "error", message: error.message, progress: 0}, mod.name);
    toast(error.message, "error");
    dismissDownloadTray(6000);
  } finally {
    activeCatalogInstall = null;
    setCatalogInstalling(mod, false);
  }
}

async function uninstallMod(id, name, catalogMod = null) {
  if (!confirm(`Uninstall ${name}? Its manager-deployed files will also be removed from the game.`)) return;
  const value = await post("/api/uninstall", {id});
  if (!value) return;
  if (catalogMod) {
    catalogMod.installed = false;
    catalogMod.enabled = false;
    refreshCatalogCard(catalogMod);
  } else {
    closeDrawer();
  }
}

function findCatalogMod(source, sourceId) {
  return catalog.mods.find(mod => mod.source === source && String(mod.source_id) === String(sourceId));
}

async function performCatalogAction(action, mod) {
  if (!mod) return;
  const storedMod = findCatalogMod(mod.source, mod.source_id) || mod;
  if (action === "connect") {
    closeCatalogDrawer({restoreFocus: false});
    $("#nexus-api-key").focus();
    return;
  }
  if (action === "unavailable") return;
  if (action === "uninstall") return uninstallMod(storedMod.package_id, storedMod.name, storedMod);
  let value = null;
  if (action === "install") return prepareCatalogInstall(storedMod);
  if (action === "enable" || action === "disable") value = await post("/api/toggle", {id: storedMod.package_id, enabled: action === "enable"});
  if (!value) return;
  storedMod.enabled = action === "enable";
  refreshCatalogCard(storedMod);
}

document.addEventListener("click", async event => {
  const galleryImage = event.target.closest("[data-catalog-image]");
  if (galleryImage) {
    setCatalogHeroImage(galleryImage.dataset.catalogImage);
    return;
  }
  const nav = event.target.closest(".nav-item");
  if (nav) return navigate(nav.dataset.page);

  const toggle = event.target.closest("[data-toggle]");
  if (toggle) {
    event.stopPropagation();
    const mod = state.mods.find(item => item.id === toggle.dataset.toggle);
    if (mod) await post("/api/toggle", {id: mod.id, enabled: !mod.enabled});
    return;
  }

  const card = event.target.closest("[data-mod]");
  if (card) {
    const mod = state.mods.find(item => item.id === card.dataset.mod);
    if (mod) openDrawer(mod);
    return;
  }

  const provider = event.target.closest("[data-catalog-source]");
  if (provider) {
    closeCatalogDrawer({restoreFocus: false});
    catalog.source = provider.dataset.catalogSource;
    catalog.loaded = false;
    catalog.page = 0;
    catalog.mods = [];
    catalog.authenticated = catalog.source === "nexus" ? Boolean(state?.nexus_connected) : true;
    catalog.nexusUser = state?.nexus_user || "";
    catalog.error = "";
    $$("[data-catalog-source]").forEach(button => button.classList.toggle("active", button === provider));
    renderCatalog({forceCards: true});
    await loadCatalog({reset: true});
    return;
  }

  const catalogAction = event.target.closest("[data-catalog-action]");
  if (catalogAction) {
    const action = catalogAction.dataset.catalogAction;
    const mod = findCatalogMod(catalogAction.dataset.source, catalogAction.dataset.sourceId)
      || catalog.mods.find(item => item.package_id === catalogAction.dataset.packageId);
    await performCatalogAction(action, mod);
    return;
  }

  const catalogCard = event.target.closest("[data-catalog-card]");
  if (catalogCard) {
    const mod = catalog.mods.find(item => `${item.source}:${item.source_id}` === catalogCard.dataset.catalogCard);
    if (mod) openCatalogDrawer(mod, catalogCard);
    return;
  }

  const browse = event.target.closest("[data-browse]");
  if (browse) return post(`/api/path/${browse.dataset.browse}`);
  const open = event.target.closest("[data-open]");
  if (open) return post("/api/open", {kind: open.dataset.open});
});

$("#search").addEventListener("input", renderMods);
$("#refresh").onclick = () => currentPage === "sources" ? loadCatalog({reset: true, force: true}) : post("/api/scan");
$("#apply-profile").onclick = () => post("/api/apply");
$("#game-control").onclick = async () => {
  const button = $("#game-control");
  if (!confirm("Stop PAYDAY 3 now? Unsaved in-game progress may be lost.")) return;
  button.disabled = true;
  try {
    await post("/api/game/stop");
  } finally {
    button.disabled = false;
  }
};
$("#launch-clean").onclick = () => startGame("clean");
$("#launch-modded").onclick = () => !state?.ue4ss?.installed ? openUE4SSPrompt() : state?.hide_launch_warning || localStorage.getItem("pd3-hide-launch-warning") === "1" ? startGame("modded") : openLaunchWarning();
$("#launch-warning-cancel").onclick = closeLaunchWarning;
$("#launch-warning-hide").onchange = event => saveLaunchWarningPreference(event.target.checked);
$("#launch-warning-confirm").onclick = async () => {
  try {
    if ($("#launch-warning-hide").checked && !await saveLaunchWarningPreference(true, {quiet: true})) return;
    closeLaunchWarning();
    startGame("modded");
  } catch (error) {
    toast(error.message, "error");
  }
};
$("#launch-warning-backdrop").onclick = event => { if (event.target === $("#launch-warning-backdrop")) closeLaunchWarning(); };
document.addEventListener("keydown", event => { if (event.key === "Escape" && $("#launch-warning-backdrop").classList.contains("open")) closeLaunchWarning(); });
$("#ue4ss-install").onclick = installUE4SS;
$("#ue4ss-settings-install").onclick = installUE4SS;
$("#ue4ss-later").onclick = closeUE4SSPrompt;
$("#ue4ss-source-page").onclick = () => window.open("https://modworkshop.net/mod/44048", "_blank", "noopener,noreferrer");
$("#disable-error-mods").onclick = () => confirm("Disable every enabled mod that failed the automatic package check?") && post("/api/mods/disable-errors");
$("#clean-online").onclick = () => confirm("Remove all manager-deployed mods from the game folder?") && post("/api/clean");
$("#enable-all").onclick = () => post("/api/all", {enabled: true});
$("#disable-all").onclick = () => post("/api/all", {enabled: false});
$("#import-mod").onclick = $("#empty-import").onclick = () => $("#import-input").click();
$("#profile-select").onchange = event => post("/api/profile/switch", {name: event.target.value});
async function createProfile(copyCurrent) {
  const input = $("#profile-name");
  const name = input.value.trim();
  if (!name) return toast("Enter a profile name", "error");
  const value = await post("/api/profile/create", {name, copy_current: copyCurrent});
  if (value) input.value = "";
}
$("#profile-create").onclick = () => createProfile(false);
$("#profile-duplicate").onclick = () => createProfile(true);
$("#profile-delete").onclick = () => state.profiles.length > 1 && confirm(`Delete profile ${state.profile}? Your installed mods will stay in the library.`) && post("/api/profile/delete", {name: state.profile});
$("#profile-name").addEventListener("keydown", event => { if (event.key === "Enter") createProfile(false); });

$("#catalog-search").addEventListener("input", () => {
  clearTimeout(catalogTimer);
  catalogTimer = setTimeout(() => loadCatalog({reset: true}), 550);
});
$("#catalog-sort").onchange = () => loadCatalog({reset: true});
$$('[data-catalog-scope]').forEach(button => button.onclick = () => {
  catalog.scope = button.dataset.catalogScope;
  $$('[data-catalog-scope]').forEach(option => {
    const active = option === button;
    option.classList.toggle("active", active);
    option.setAttribute("aria-pressed", String(active));
  });
  closeCatalogDrawer({restoreFocus: false});
  renderCatalog();
  if (catalog.scope !== "all" && catalog.loaded && catalog.page < catalog.pages) loadCatalog();
});
$("#catalog-refresh").onclick = () => loadCatalog({reset: true, force: true});
$("#catalog-load-more").onclick = () => {
  catalogScrollArmed = false;
  loadCatalog();
};
$("#nexus-connect").onclick = async () => {
  const input = $("#nexus-api-key");
  const button = $("#nexus-connect");
  const apiKey = input.value.trim();
  if (!apiKey) {
    setNexusCredentialHelp("Enter the full Personal API Key from the Nexus Mods API Access page.", true);
    return toast("Enter your Nexus Mods Personal API Key", "error");
  }
  button.disabled = true;
  button.textContent = "Checking...";
  try {
    const value = await api("/api/nexus/connect", {method: "POST", body: JSON.stringify({api_key: apiKey, remember: $("#nexus-remember").checked})});
    state = value.data;
    render();
    setNexusCredentialHelp("Connected securely for this app session.");
    await loadCatalog({reset: true, force: true});
  } catch (error) {
    setNexusCredentialHelp(error.message, true);
    toast(error.message, "error");
    input.focus();
  } finally {
    $("#nexus-api-key").value = "";
    button.disabled = false;
    button.textContent = "Connect";
  }
};
$("#nexus-disconnect").onclick = async () => {
  const value = await post("/api/nexus/disconnect");
  if (value) {
    setNexusCredentialHelp("Disconnected. The saved key and session key were removed.");
    await loadCatalog({reset: true, force: true});
  }
};
$("#nexus-key-help").onclick = () => window.open("https://www.nexusmods.com/users/myaccount?tab=api+access", "_blank", "noopener");

$("#import-input").onchange = async event => {
  const file = event.target.files[0];
  if (!file) return;
  busy(true);
  try {
    const response = await fetch(`/api/import?filename=${encodeURIComponent(file.name)}`, {method: "POST", headers: {"Content-Type": "application/octet-stream"}, body: file});
    const value = await response.json();
    if (!response.ok || !value.ok) throw new Error(value.error || "Import failed");
    state = value.data;
    toast(value.message);
    render();
  } catch (error) {
    toast(error.message, "error");
  } finally {
    busy(false);
    event.target.value = "";
  }
};

$("#drawer-close").onclick = $("#drawer-backdrop").onclick = closeDrawer;
$("#catalog-detail-close").onclick = $("#catalog-detail-backdrop").onclick = () => closeCatalogDrawer();
$("#catalog-detail-primary").onclick = () => selectedCatalogMod && performCatalogAction($("#catalog-detail-primary").dataset.action, selectedCatalogMod);
$("#catalog-detail-files").onclick = async () => {
  if (!selectedCatalogMod) return;
  try {
    openFilePicker(await fetchCatalogDetail(selectedCatalogMod));
  } catch (error) {
    toast(error.message, "error");
  }
};
$("#catalog-detail-uninstall").onclick = () => selectedCatalogMod && performCatalogAction("uninstall", selectedCatalogMod);
$("#catalog-detail-page").onclick = () => selectedCatalogMod?.page_url && window.open(selectedCatalogMod.page_url, "_blank", "noopener");
$("#file-picker-x").onclick = $("#file-picker-cancel").onclick = closeFilePicker;
$("#file-picker-backdrop").onclick = event => { if (event.target === $("#file-picker-backdrop")) closeFilePicker(); };
$("#file-picker-install").onclick = () => {
  if (!pendingFileMod) return;
  const mod = pendingFileMod;
  const fileIds = selectedFileIds();
  if (!fileIds.length) return;
  closeFilePicker();
  installCatalogMod(mod, fileIds);
};
$("#drawer-toggle").onclick = async () => {
  if (!selectedMod) return;
  const value = await post("/api/toggle", {id: selectedMod.id, enabled: !selectedMod.enabled});
  if (!value) return;
  selectedMod = state.mods.find(mod => mod.id === selectedMod.id);
  if (selectedMod) openDrawer(selectedMod);
  if (catalog.loaded) loadCatalog({reset: true});
};
$("#drawer-uninstall").onclick = () => selectedMod && uninstallMod(selectedMod.id, selectedMod.name);
$("#drawer-source").onclick = () => selectedMod?.source_url && window.open(selectedMod.source_url, "_blank", "noopener");

async function saveConnection({showMessage = false} = {}) {
  const value = await api("/api/settings", {
    method: "POST",
    body: JSON.stringify({relay_url: $("#relay-url").value, player_name: $("#player-name").value}),
  }, {showMessage});
  render();
  return value;
}

async function runPreflight({quiet = false} = {}) {
  const button = $("#run-preflight");
  button.disabled = true;
  button.textContent = "Checking...";
  $$(".online-check").forEach(card => { card.className = "online-check running"; $(".check-icon", card).textContent = ""; });
  try {
    await saveConnection();
    const value = await api("/api/session/preflight", {method: "POST", body: "{}"}, {showMessage: !quiet});
    render();
    renderPreflight(value.preflight);
    return value.preflight;
  } catch (error) {
    toast(error.message, "error");
    setRelayState(false, "Offline");
    return null;
  } finally {
    button.disabled = false;
    button.textContent = "Run preflight";
  }
}

async function copyText(value, successMessage) {
  if (!value) return toast("There is nothing to copy yet", "error");
  try {
    await navigator.clipboard.writeText(value);
    toast(successMessage);
  } catch {
    const fallback = document.createElement("textarea");
    fallback.value = value;
    fallback.style.position = "fixed";
    fallback.style.opacity = "0";
    document.body.append(fallback);
    fallback.select();
    const copied = document.execCommand("copy");
    fallback.remove();
    toast(copied ? successMessage : "Could not copy to the clipboard", copied ? "success" : "error");
  }
}

async function refreshRoster({quiet = false} = {}) {
  if (rosterRefreshing || !state?.session?.can_view_roster) return null;
  rosterRefreshing = true;
  try {
    const value = await api("/api/session/roster", {method: "POST", body: "{}"}, {showMessage: !quiet, showActivity: !quiet});
    render();
    renderRoster(value.participants || []);
    rosterUpdatedAt = Date.now();
    $("#roster-updated").textContent = "Updated just now";
    return value;
  } catch (error) {
    if (!quiet) toast(error.message, "error");
    return null;
  } finally {
    rosterRefreshing = false;
  }
}

async function heartbeatSession() {
  if (!state?.session?.active) return;
  try {
    const value = await api("/api/session/heartbeat", {
      method: "POST",
      body: JSON.stringify({name: state.player_name}),
    }, {showMessage: false, showActivity: false});
    state = value.data;
    renderSession(state.session || {});
    if (state.session.can_view_roster && currentPage === "multiplayer" && $("#auto-refresh-roster").checked) await refreshRoster({quiet: true});
  } catch {
    // The next foreground action will show a useful connection error.
  }
}

$("#save-settings").onclick = async () => { try { await saveConnection({showMessage: true}); } catch (error) { toast(error.message, "error"); } };
$("#run-preflight").onclick = () => runPreflight();
$("#test-relay").onclick = async () => {
  try {
    await saveConnection();
    const value = await api("/api/relay/test", {method: "POST", body: "{}"});
    render();
    setRelayState(true, value.relay?.service === "pd3-mod-relay" ? "Online" : "Connected");
  } catch (error) {
    setRelayState(false, "Offline");
    toast(error.message, "error");
  }
};
$("#create-session").onclick = async () => {
  try {
    await saveConnection();
    const checks = await runPreflight({quiet: true});
    if (!checks?.ready) return toast("Finish the failed preflight checks before creating a session", "error");
    const value = await post("/api/session/create", {name: $("#player-name").value});
    if (!value) return;
    $("#session-code").value = value.code;
    rememberSession(value.code);
    await refreshRoster({quiet: true});
  } catch (error) { toast(error.message, "error"); }
};
$("#join-session").onclick = async () => {
  const code = $("#session-code").value.trim();
  if (!code) return toast("Enter a session code", "error");
  try {
    await saveConnection();
    const checks = await runPreflight({quiet: true});
    if (!checks?.ready) return toast("Finish the failed preflight checks before joining", "error");
    const value = await post("/api/session/join", {name: $("#player-name").value, code});
    if (value) rememberSession(value.code || code);
  } catch (error) { toast(error.message, "error"); }
};
$("#recheck-session").onclick = async () => {
  const value = await post("/api/session/recheck", {name: $("#player-name").value});
  if (value && state.session.can_view_roster) await refreshRoster({quiet: true});
};
$("#leave-session").onclick = async () => {
  const isHost = state?.session?.role === "host";
  if (isHost && !confirm("Close this session for every player?")) return;
  const value = await post("/api/session/leave");
  if (value) $("#session-code").value = "";
};
$("#refresh-roster").onclick = () => refreshRoster();
$("#copy-code").onclick = () => copyText($("#session-code").value.trim(), "Session code copied");
$("#copy-invite").onclick = () => {
  const code = state?.session?.code || $("#session-code").value.trim();
  const relay = $("#relay-url").value.trim();
  try {
    const host = new URL(relay).hostname.toLowerCase();
    if (["127.0.0.1", "localhost", "::1"].includes(host)) return toast("The local relay works only on this PC. Enter a remote HTTPS relay before sharing an internet invite.", "error");
  } catch {
    return toast("Enter a valid relay URL before copying an invite", "error");
  }
  copyText(`PAYDAY 3 mod session\nCode: ${code}\nRelay: ${relay}\nUse the same shared mods, apply your profile, then join and check in.`, "Invite copied");
};
$("#session-code").addEventListener("input", event => { event.target.value = event.target.value.toUpperCase().replace(/[^A-Z0-9]/g, ""); });
$("#session-code").addEventListener("change", event => {
  const recent = recentSessions().find(item => item.code === event.target.value.trim());
  if (recent) $("#relay-url").value = recent.relay;
});
$("#session-code").addEventListener("keydown", event => { if (event.key === "Enter") $("#join-session").click(); });

function updateRosterSummary(players) {
  const now = Date.now() / 1000;
  const match = players.filter(player => player.status === "MATCH").length;
  const mismatch = players.filter(player => player.status === "MISMATCH").length;
  const stale = players.filter(player => now - player.last_seen > 20).length;
  $("#roster-match").textContent = match;
  $("#roster-mismatch").textContent = mismatch;
  $("#roster-stale").textContent = stale;
}

function renderRoster(players) {
  const now = Date.now() / 1000;
  const sorted = [...players].sort((a, b) => Number(a.status === "MATCH") - Number(b.status === "MATCH") || a.name.localeCompare(b.name));
  updateRosterSummary(sorted);
  $("#roster").innerHTML = sorted.length ? sorted.map(player => {
    const age = Math.max(0, Math.floor(now - player.last_seen));
    const stale = age > 20;
    const isYou = player.name === state.player_name;
    return `<div class="roster-row ${stale ? "stale" : ""}"><div class="roster-name"><strong>${esc(player.name)}</strong><small>${isYou ? "You" : "Lobby member"}</small></div><span class="roster-state ${esc(player.status.toLowerCase())}">${esc(player.status)}</span><span>${new Date(player.last_seen * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", second: "2-digit"})}</span><span class="freshness ${stale ? "stale" : ""}">${stale ? `Stale · ${age}s` : age < 4 ? "Just now" : `${age}s ago`}</span></div>`;
  }).join("") : '<div class="roster-empty">No players have checked in yet.</div>';
}

document.addEventListener("keydown", event => {
  if (currentPage === "sources" && !event.target.closest?.("input, textarea, select") && ["ArrowDown", "PageDown", "End", " "].includes(event.key)) armCatalogScroll();
  const catalogCard = event.target.closest?.("[data-catalog-card]");
  if (catalogCard && !event.target.closest?.("button") && ["Enter", " "].includes(event.key)) {
    event.preventDefault();
    const mod = catalog.mods.find(item => `${item.source}:${item.source_id}` === catalogCard.dataset.catalogCard);
    if (mod) openCatalogDrawer(mod, catalogCard);
    return;
  }
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    navigate("library");
    $("#search").focus();
  }
  if (event.key === "Escape") {
    closeFilePicker();
    closeDrawer();
    closeCatalogDrawer();
  }
});

function loadMoreOnCatalogScroll() {
  catalogScrollFrame = 0;
  if (!catalogScrollArmed || restoringPageScroll || currentPage !== "sources" || !catalog.loaded || catalog.loading || catalog.page >= catalog.pages) return;
  const main = $(".main-content");
  const loader = $("#catalog-loader");
  const rootBottom = main.getBoundingClientRect().bottom;
  if (loader.getBoundingClientRect().top <= rootBottom + 180) {
    catalogScrollArmed = false;
    loadCatalog();
  }
}

function armCatalogScroll() {
  if (currentPage === "sources" && !catalog.loading) catalogScrollArmed = true;
}

$(".main-content").addEventListener("wheel", armCatalogScroll, {passive: true});
$(".main-content").addEventListener("touchmove", armCatalogScroll, {passive: true});
$(".main-content").addEventListener("scroll", () => {
  if (!catalogScrollArmed || currentPage !== "sources" || restoringPageScroll || catalogScrollFrame) return;
  catalogScrollFrame = requestAnimationFrame(loadMoreOnCatalogScroll);
}, {passive: true});

setInterval(() => fetch("/api/heartbeat").catch(() => {}), 5000);
setInterval(async () => {
  if (!state) return;
  try {
    const value = await api("/api/game/status", {}, {showMessage: false, showActivity: false});
    state.game_status = value.game_status;
    state.game_running = value.game_running;
    renderGameControl();
  } catch {
    // Keep the last known state while the local manager is restarting.
  }
}, 2000);
setInterval(updateSessionCountdown, 1000);
setInterval(heartbeatSession, 15000);
setInterval(() => {
  if (currentPage === "multiplayer" && state?.session?.can_view_roster && $("#auto-refresh-roster").checked) refreshRoster({quiet: true});
  if (rosterUpdatedAt) {
    const age = Math.floor((Date.now() - rosterUpdatedAt) / 1000);
    $("#roster-updated").textContent = age < 5 ? "Updated just now" : `Updated ${age}s ago`;
  }
}, 5000);
refresh();
