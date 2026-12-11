let AUTH_TOKEN = localStorage.getItem("rwa_auth_token") || "";
let CURRENT_FOLDER = "dashboard";
let SERVERS = [];
let COURSES = [];
let SELECTED_COURSES = new Set();
let LAST_ERRORS = [];
let hlsInstance = null;
let currentStreamUrl = "";
let ACTIVE_MIRROR_COURSE = null;

function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.style.display = "block";
  setTimeout(() => { el.style.display = "none"; }, 3200);
}

function copyText(txt) {
  navigator.clipboard.writeText(txt || "").then(() => toast("📋 Copied to clipboard!"));
}

async function api(path, opts = {}) {
  const headers = opts.headers || {};
  if (AUTH_TOKEN) headers["X-Auth-Token"] = AUTH_TOKEN;
  if (opts.body && !(opts.body instanceof FormData) && typeof opts.body === "object") {
    headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.body);
  }
  const r = await fetch(path, { ...opts, headers });
  if (r.status === 401) {
    doLogout();
    throw new Error("Unauthorized");
  }
  const ct = r.headers.get("content-type") || "";
  if (ct.includes("application/json")) {
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || "API Error");
    return j;
  }
  return r;
}

function toggleSidebar() {
  document.getElementById("sidebar").classList.toggle("open");
}

// ================= AUTH BOOTSTRAP =================
window.addEventListener("DOMContentLoaded", async () => {
  const urlP = new URLSearchParams(location.search);
  const magic = urlP.get("magic");
  if (magic) {
    AUTH_TOKEN = magic;
    localStorage.setItem("rwa_auth_token", magic);
    history.replaceState({}, "", "/");
  }
  if (AUTH_TOKEN) {
    try {
      const res = await api("/api/auth/verify");
      enterApp(res.user);
      return;
    } catch {}
  }
  document.getElementById("loginScreen").style.display = "flex";
});

async function doLogin() {
  const username = document.getElementById("loginUser").value.trim();
  const password = document.getElementById("loginPass").value.trim();
  document.getElementById("loginErr").textContent = "";
  try {
    const r = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password })
    });
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || "Login failed");
    AUTH_TOKEN = j.token;
    localStorage.setItem("rwa_auth_token", AUTH_TOKEN);
    enterApp(j.user);
  } catch (e) {
    document.getElementById("loginErr").textContent = "❌ " + e.message;
  }
}

function doLogout() {
  localStorage.removeItem("rwa_auth_token");
  AUTH_TOKEN = "";
  document.getElementById("appShell").style.display = "none";
  document.getElementById("loginScreen").style.display = "flex";
}

async function enterApp(user) {
  document.getElementById("loginScreen").style.display = "none";
  document.getElementById("appShell").style.display = "block";
  document.getElementById("userBadge").textContent = `👤 ${user.username} (${user.role})`;
  await loadServersDropdown();
  refreshCurrentFolder();
  setInterval(() => {
    if (AUTH_TOKEN && (CURRENT_FOLDER === "dashboard" || CURRENT_FOLDER === "termux")) {
      refreshCurrentFolder();
    }
  }, 6000);
}

// ================= FOLDER NAVIGATION =================
const FOLDER_TITLES = {
  dashboard: "📊 Dashboard & Control Panel Health",
  servers: "🌐 Multi-Server Manager & Proxy Pool",
  courses: "📚 Courses Explorer & Multi-Select Force Scan",
  mirror: "🎬 Course Mirror (Website View & Granular Control)",
  daily: "⏰ Daily Auto-Scanner & Priority Queue",
  termux: "📱 Termux Workers & Live Upload Queue",
  channels: "📢 Dual Channels, Multi-Bot Pool & Captions",
  vault: "🛠️ 2-Part Vault, Combo Builder & Staff",
  errors: "🚨 A-to-Z Copyable Error Logs"
};

function openFolder(name, btn) {
  CURRENT_FOLDER = name;
  document.querySelectorAll(".folder-view").forEach(v => v.classList.remove("active"));
  document.getElementById("folder-" + name).classList.add("active");
  document.querySelectorAll(".folder-btn").forEach(b => b.classList.remove("active"));
  if (btn) btn.classList.add("active");
  document.getElementById("folderTitle").textContent = FOLDER_TITLES[name] || name;
  document.getElementById("sidebar").classList.remove("open");
  refreshCurrentFolder();
}

function getActiveServerSlug() {
  return document.getElementById("globalServerSelect").value || "rwa_main";
}

async function loadServersDropdown() {
  const res = await api("/api/servers");
  SERVERS = res.servers || [];
  const sel = document.getElementById("globalServerSelect");
  const prev = sel.value;
  sel.innerHTML = SERVERS.map(s => `<option value="${s.slug}">🌐 ${s.name} (${s.slug})</option>`).join("");
  if (prev && SERVERS.some(s => s.slug === prev)) sel.value = prev;
}

function onServerChanged() {
  SELECTED_COURSES.clear();
  refreshCurrentFolder();
}

async function refreshCurrentFolder() {
  try {
    if (CURRENT_FOLDER === "dashboard") await loadDashboard();
    else if (CURRENT_FOLDER === "servers") await loadServersFolder();
    else if (CURRENT_FOLDER === "courses") await loadCoursesFolder();
    else if (CURRENT_FOLDER === "mirror") await loadMirrorFolder();
    else if (CURRENT_FOLDER === "daily") await loadDailyFolder();
    else if (CURRENT_FOLDER === "termux") await loadTermuxFolder();
    else if (CURRENT_FOLDER === "channels") await loadChannelsFolder();
    else if (CURRENT_FOLDER === "vault") await loadVaultFolder();
    else if (CURRENT_FOLDER === "errors") await loadErrorLogs();
  } catch (e) {
    toast("⚠️ " + e.message);
  }
}

// ================= FOLDER 1: DASHBOARD =================
async function loadDashboard() {
  const slug = getActiveServerSlug();
  const d = await api(`/api/dashboard?server_slug=${encodeURIComponent(slug)}`);
  const s = d.stats;
  const stor = s.storage;

  document.getElementById("dashStatsGrid").innerHTML = `
    <div class="stat-card"><div class="stat-label">Server Health & Ping</div><div class="stat-val" style="color:var(--green)">${d.ping_ms} ms</div><div class="stat-sub">Render CPU ${d.render.cpu_pct}% • RAM ${d.render.ram_pct}%</div></div>
    <div class="stat-card"><div class="stat-label">Courses (${slug})</div><div class="stat-val">${s.scanned_courses} / ${s.total_courses}</div><div class="stat-sub">🔴 ${s.live_courses} Live • 📼 ${s.recorded_courses} Recorded</div></div>
    <div class="stat-card"><div class="stat-label">Part 1 vs Part 2 Media</div><div class="stat-val">${s.part2_videos} / ${s.part1_videos}</div><div class="stat-sub">PDFs: ${s.part2_pdfs}/${s.part1_pdfs} • Today: ${s.today_uploaded_gb} GB</div></div>
    <div class="stat-card"><div class="stat-label">Termux Workers</div><div class="stat-val" style="color:${s.workers_online?'var(--green)':'var(--amber)'}">${s.workers_online} / ${s.workers_total}</div><div class="stat-sub">Errors Logged: ${s.errors_count}</div></div>
  `;

  document.getElementById("mongoMeterBox").innerHTML = `
    <div style="display:flex;justify-content:space-between;font-size:13px">
      <span>Primary Atlas: <b>${stor.primary_mb} MB / 512 MB</b></span>
      <span class="badge ${stor.warning_80pct?'b-red':'b-green'}">${stor.primary_pct}%</span>
    </div>
    <div class="pbar"><div class="pbar-fill" style="width:${Math.min(100,stor.primary_pct)}%"></div></div>
    <div style="font-size:12px;color:var(--muted);margin-top:8px">
      Secondary Overflow DB: <b>${stor.overflow_configured ? `Active (${stor.overflow_mb} MB)` : "Not Configured (Set MONGO_OVERFLOW_URI on Render)"}</b><br>
      Last Daily Auto-Scan: <b>${s.last_daily_scan || "Never"}</b>
    </div>
  `;

  const sc = d.scan_state;
  document.getElementById("scanStatusBox").innerHTML = sc.running
    ? `<span class="badge b-amber">RUNNING (${sc.mode.toUpperCase()})</span>
       <div style="margin-top:8px;font-size:13px"><b>${sc.current_course}</b> (${sc.done_courses}/${sc.total_courses})</div>
       <div style="font-size:12px;color:var(--muted);margin-top:4px">${sc.detail}</div>`
    : `<span class="badge b-green">IDLE</span><div style="font-size:12.5px;color:var(--muted);margin-top:6px">No active scan running. Use Courses or Daily Scanner folder to trigger scans.</div>`;

  document.getElementById("diffFeedBox").innerHTML = (d.recent_diffs || []).length
    ? d.recent_diffs.map(df => `
        <div style="padding:8px 0;border-bottom:1px solid var(--border);font-size:12.5px">
          <b>${df.title}</b> <span class="badge b-blue">${df.server_slug}</span>
          <span class="badge b-green">+${df.new_count} New</span>
          ${df.updated_count ? `<span class="badge b-amber">~${df.updated_count} Upd</span>` : ""}
          <div style="font-size:11px;color:var(--muted);margin-top:2px">${(df.samples||[]).join(" • ")}</div>
        </div>`).join("")
    : `<div style="color:var(--muted);font-size:12.5px">Abhi koi daily diff record nahi hua.</div>`;

  document.getElementById("liveConsoleBox").textContent = (d.console || []).join("\n") || "Console ready...";
}

async function stopActiveScan() {
  await api("/api/courses/stop-scan", { method: "POST" });
  toast("🛑 Stop signal sent to scanner");
}

// ================= FOLDER 2: MULTI-SERVER MANAGER =================
async function loadServersFolder() {
  await loadServersDropdown();
  const tbody = document.getElementById("serversTableBody");
  tbody.innerHTML = SERVERS.map(s => `
    <tr>
      <td><b>${s.name}</b><br><small style="color:var(--muted)">${s.slug}</small></td>
      <td><small>${s.base_url}</small></td>
      <td><span class="badge b-blue">${s.adapter_type || 'rwa_php'}</span></td>
      <td><span class="badge ${s.enabled?'b-green':'b-red'}">${s.enabled?'ACTIVE':'OFF'}</span></td>
      <td class="btn-row" style="margin:0">
        <button class="btn btn-sm btn-ghost" onclick='editServer(${JSON.stringify(s).replace(/'/g,"&#39;")})'>✏️ Edit</button>
        <button class="btn btn-sm btn-amber" onclick="testServerBySlug('${s.slug}')">🧪 Test</button>
        <button class="btn btn-sm btn-green" onclick="syncServerBySlug('${s.slug}')">🔄 Sync</button>
        <button class="btn btn-sm btn-red" onclick="deleteServerBySlug('${s.slug}')">🗑️</button>
      </td>
    </tr>`).join("");

  const stRes = await api("/api/settings");
  const st = stRes.settings;
  document.getElementById("cfWorkerUrlsBox").value = (st.cf_worker_urls || []).join(", ");
  document.getElementById("useCfToggle").checked = !!st.use_cf_worker;
  if (!document.getElementById("srvSlug").value && SERVERS.length) editServer(SERVERS[0]);
}

function resetServerForm() {
  document.getElementById("srvName").value = "";
  document.getElementById("srvSlug").value = "";
  document.getElementById("srvBaseUrl").value = "";
  document.getElementById("srvProxyOverride").value = "";
  document.getElementById("srvEndpoints").value = JSON.stringify({
    batches: "{base_url}/batches.php",
    subjects: "{base_url}/owned_content_api.php?type=subjects&course_id={course_id}&limit=50",
    chapters: "{base_url}/owned_content_api.php?type=chapters&course_id={course_id}&subject_id={subject_id}&limit=50",
    lessons: "{base_url}/owned_content_api.php?type=lessons&course_id={course_id}&subject_id={subject_id}&chapter_id={chapter_id}&limit=50",
    play: "{base_url}/play.php?course_id={course_id}&lesson_id={lesson_id}"
  }, null, 2);
  document.getElementById("srvHeaders").value = JSON.stringify({ Origin: "", Referer: "", Accept: "*/*" }, null, 2);
  document.getElementById("srvCookies").value = "{}";
  document.getElementById("srvPaths").value = JSON.stringify({
    batches_list: "batches", batch_id: "id", batch_title: "title", batch_thumb: "thumbnail",
    items_list: "data.items", next_cursor: "data.nextCursor", item_id: "id", item_title: "title",
    item_thumb: "thumbnailUrl", video_url: "video.url", pdfs_list: "pdfs", pdf_title: "title", pdf_url: "url", play_thumb: "thumbnailUrl"
  }, null, 2);
  document.getElementById("srvExtra").value = JSON.stringify({ frontend_url: "", notes: "" }, null, 2);
}

function editServer(s) {
  document.getElementById("srvName").value = s.name || "";
  document.getElementById("srvSlug").value = s.slug || "";
  document.getElementById("srvBaseUrl").value = s.base_url || "";
  document.getElementById("srvQuality").value = s.default_quality || "best";
  document.getElementById("srvProxyOverride").value = s.proxy_override || "";
  document.getElementById("srvEndpoints").value = JSON.stringify(s.endpoints || {}, null, 2);
  document.getElementById("srvHeaders").value = JSON.stringify(s.headers || {}, null, 2);
  document.getElementById("srvCookies").value = JSON.stringify(s.cookies || {}, null, 2);
  document.getElementById("srvPaths").value = JSON.stringify(s.response_paths || {}, null, 2);
  document.getElementById("srvExtra").value = JSON.stringify(s.additional_links || {}, null, 2);
}

async function saveServerForm() {
  try {
    const payload = {
      name: document.getElementById("srvName").value.trim(),
      slug: document.getElementById("srvSlug").value.trim(),
      base_url: document.getElementById("srvBaseUrl").value.trim(),
      default_quality: document.getElementById("srvQuality").value,
      proxy_override: document.getElementById("srvProxyOverride").value.trim(),
      endpoints: JSON.parse(document.getElementById("srvEndpoints").value || "{}"),
      headers: JSON.parse(document.getElementById("srvHeaders").value || "{}"),
      cookies: JSON.parse(document.getElementById("srvCookies").value || "{}"),
      response_paths: JSON.parse(document.getElementById("srvPaths").value || "{}"),
      additional_links: JSON.parse(document.getElementById("srvExtra").value || "{}"),
    };
    await api("/api/servers", { method: "POST", body: payload });
    toast("✅ Server saved successfully!");
    await loadServersFolder();
  } catch (e) {
    toast("❌ " + e.message);
  }
}

async function uploadServerJson(input) {
  if (!input.files || !input.files[0]) return;
  const fd = new FormData();
  fd.append("file", input.files[0]);
  try {
    const res = await api("/api/servers/upload-json", { method: "POST", body: fd });
    toast(`✅ Uploaded & saved ${res.count} server(s)!`);
    await loadServersFolder();
  } catch (e) {
    toast("❌ " + e.message);
  }
  input.value = "";
}

async function testServerBySlug(slug) {
  const box = document.getElementById("serverTestOutput");
  box.style.display = "block";
  box.textContent = `Testing ${slug}...`;
  const res = await api(`/api/servers/${slug}/test`, { method: "POST" });
  box.textContent = JSON.stringify(res.result, null, 2);
}

async function testCurrentServerForm() {
  const slug = document.getElementById("srvSlug").value.trim();
  if (!slug) return toast("Pehle server save karo!");
  await testServerBySlug(slug);
}

async function syncServerBySlug(slug) {
  toast(`🔄 Syncing batches from ${slug}...`);
  const res = await api(`/api/servers/${slug}/sync`, { method: "POST" });
  toast(`✅ ${slug}: ${res.result.total} batches (+${res.result.new} new)`);
}

async function deleteServerBySlug(slug) {
  if (!confirm(`Delete server '${slug}'?`)) return;
  await api(`/api/servers/${slug}`, { method: "DELETE" });
  toast("🗑️ Server deleted");
  await loadServersFolder();
}

async function saveProxySettings() {
  const urls = document.getElementById("cfWorkerUrlsBox").value.split(",").map(x => x.trim()).filter(Boolean);
  await api("/api/settings", {
    method: "POST",
    body: { cf_worker_urls: urls, use_cf_worker: document.getElementById("useCfToggle").checked }
  });
  toast("✅ Proxy pool saved!");
}

async function testProxies() {
  toast("🧪 Testing proxies...");
  const res = await api("/api/proxies/test", { method: "POST" });
  document.getElementById("proxyHealthResults").innerHTML = (res.proxies || []).map(p =>
    `<div style="font-size:12px;margin-top:6px"><span class="badge ${p.ok?'b-green':'b-red'}">${p.ok?p.latency_ms+' ms OK':'DOWN'}</span> ${p.url}</div>`
  ).join("") || "<small>No proxies configured</small>";
}

// ================= FOLDER 3: COURSES & FORCE SCAN =================
async function loadCoursesFolder() {
  const slug = getActiveServerSlug();
  const res = await api(`/api/courses?server_slug=${encodeURIComponent(slug)}`);
  COURSES = res.courses || [];
  renderCoursesTable();
}

async function syncActiveServer() {
  await syncServerBySlug(getActiveServerSlug());
  await loadCoursesFolder();
}

function getFilteredCourses() {
  const mode = document.getElementById("courseFilterMode").value;
  const q = document.getElementById("courseSearchInput").value.trim().toLowerCase();
  return COURSES.filter(c => {
    if (mode === "scanned" && !c.is_scanned) return false;
    if (mode === "pending" && c.is_scanned) return false;
    if (mode === "live" && c.batch_status !== "live") return false;
    if (mode === "recorded" && c.batch_status !== "recorded") return false;
    if (mode === "daily" && !c.daily_scan) return false;
    if (q && !c.title.toLowerCase().includes(q) && !String(c.course_id).includes(q)) return false;
    return true;
  });
}

function renderCoursesTable() {
  const list = getFilteredCourses();
  document.getElementById("selectedCountBadge").textContent = `${SELECTED_COURSES.size} Selected`;
  document.getElementById("coursesTableBody").innerHTML = list.map(c => {
    const st = c.stats || {};
    const pct = st.classes ? Math.min(100, Math.round((c.uploaded_classes / st.classes) * 100)) : 0;
    const chk = SELECTED_COURSES.has(c.course_id) ? "checked" : "";
    return `<tr>
      <td><input type="checkbox" style="width:auto;margin:0" ${chk} onchange="toggleCourseSel('${c.course_id}', this.checked)"></td>
      <td><code>${c.course_id}</code></td>
      <td><b>${c.title}</b> ${c.daily_scan ? '<span class="badge b-blue">⏰ Daily</span>' : ''} ${c.watchlist ? '<span class="badge b-purple">🔔 VIP</span>' : ''}</td>
      <td>
        <span class="badge ${c.is_scanned?'b-green':'b-gray'}">${c.is_scanned?'Scanned':'Pending'}</span>
        <span class="badge ${c.batch_status==='recorded'?'b-amber':'b-red'}">${c.batch_status==='recorded'?'Recorded':'Live'}</span>
      </td>
      <td><span class="badge b-purple">P${c.priority || 3}</span></td>
      <td>${st.videos||0}V / ${st.pdfs||0}P</td>
      <td>${c.uploaded_classes||0}/${st.classes||0} (${pct}%)<div class="pbar"><div class="pbar-fill" style="width:${pct}%"></div></div></td>
      <td class="btn-row" style="margin:0">
        <button class="btn btn-sm btn-ghost" onclick="openCourseInMirror('${c.server_slug}','${c.course_id}')">🎬 Mirror</button>
        ${c.is_scanned ? `<a class="btn btn-sm btn-green" href="/api/export/${c.server_slug}/${c.course_id}/tree?token=${AUTH_TOKEN}" target="_blank">📄 TXT</a>` : ''}
      </td>
    </tr>`;
  }).join("");
}

function toggleCourseSel(cid, checked) {
  if (checked) SELECTED_COURSES.add(cid);
  else SELECTED_COURSES.delete(cid);
  document.getElementById("selectedCountBadge").textContent = `${SELECTED_COURSES.size} Selected`;
}

function toggleSelectAllVisible(cb) {
  const list = getFilteredCourses();
  list.forEach(c => cb.checked ? SELECTED_COURSES.add(c.course_id) : SELECTED_COURSES.delete(c.course_id));
  renderCoursesTable();
}

function selectFirstN(n) {
  const list = getFilteredCourses().slice(0, n);
  list.forEach(c => SELECTED_COURSES.add(c.course_id));
  renderCoursesTable();
}

function clearCourseSelection() {
  SELECTED_COURSES.clear();
  renderCoursesTable();
}

async function bulkAction(action) {
  if (!SELECTED_COURSES.size) return toast("❌ Kam se kam 1 course tick karo!");
  const res = await api("/api/courses/bulk-action", {
    method: "POST",
    body: {
      action,
      server_slug: getActiveServerSlug(),
      course_ids: Array.from(SELECTED_COURSES),
      quality: document.getElementById("bulkQuality").value
    }
  });
  toast("✅ " + res.message);
  await loadCoursesFolder();
}

async function downloadBulkTxtZip() {
  if (!SELECTED_COURSES.size) return toast("❌ Courses tick karo!");
  const r = await api("/api/courses/bulk-txt-zip", {
    method: "POST",
    body: { server_slug: getActiveServerSlug(), course_ids: Array.from(SELECTED_COURSES), format: "tree" }
  });
  const blob = await r.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "bulk_courses_txt.zip";
  a.click();
}

// ================= FOLDER 4: COURSE MIRROR =================
async function loadMirrorFolder() {
  const slug = getActiveServerSlug();
  const res = await api(`/api/courses?server_slug=${encodeURIComponent(slug)}`);
  COURSES = res.courses || [];
  document.getElementById("mirrorCatalogCard").style.display = "block";
  document.getElementById("mirrorDetailCard").style.display = "none";
  renderMirrorCatalog();
}

function renderMirrorCatalog() {
  const q = (document.getElementById("mirrorSearch").value || "").toLowerCase();
  const list = COURSES.filter(c => !q || c.title.toLowerCase().includes(q) || String(c.course_id).includes(q));
  document.getElementById("mirrorGrid").innerHTML = list.map(c => {
    const st = c.stats || {};
    const pct = st.classes ? Math.min(100, Math.round((c.uploaded_classes / st.classes) * 100)) : 0;
    return `<div class="course-card">
      ${c.thumbnail ? `<img src="${c.thumbnail}" loading="lazy">` : `<div style="height:130px;display:flex;align-items:center;justify-content:center;background:#0f172a;color:var(--muted)">No Banner</div>`}
      <div class="course-card-body">
        <div>
          <div class="course-title">${c.title}</div>
          <div style="margin-top:6px">
            <span class="badge ${c.is_scanned?'b-green':'b-gray'}">${c.is_scanned?'Scanned':'Not Scanned'}</span>
            <span class="badge b-purple">P${c.priority||3}</span>
            <span class="badge ${c.batch_status==='recorded'?'b-amber':'b-red'}">${c.batch_status||'live'}</span>
          </div>
          <div style="font-size:11.5px;color:var(--muted);margin-top:6px">
            ${st.subjects||0} Subjects • ${st.videos||0} Videos • ${st.pdfs||0} PDFs • ${pct}% Uploaded
          </div>
        </div>
        <button class="btn btn-sm" style="width:100%;justify-content:center" onclick="openCourseInMirror('${c.server_slug}','${c.course_id}')">Open Mirror →</button>
      </div>
    </div>`;
  }).join("");
}

async function openCourseInMirror(slug, cid) {
  if (CURRENT_FOLDER !== "mirror") {
    openFolder("mirror", document.querySelectorAll(".folder-btn")[3]);
  }
  const res = await api(`/api/mirror/${slug}/${cid}`);
  ACTIVE_MIRROR_COURSE = res;
  const c = res.course;
  const upMap = res.uploaded_map || {};
  const skips = c.skips || {};
  const st = c.stats || {};

  document.getElementById("mirrorCatalogCard").style.display = "none";
  document.getElementById("mirrorDetailCard").style.display = "block";

  document.getElementById("mirrorDetailHeader").innerHTML = `
    <div class="btn-row">
      <button class="btn btn-sm btn-ghost" onclick="loadMirrorFolder()">⬅️ Back to Catalog</button>
      <button class="btn btn-sm" onclick="singleForceScan('${slug}','${cid}')">🔄 Force Recheck Course</button>
      <button class="btn btn-sm btn-amber" onclick="auditCourse('${slug}','${cid}')">🩺 Broken Link Audit</button>
      <a class="btn btn-sm btn-green" href="/api/export/${slug}/${cid}/tree?token=${AUTH_TOKEN}" target="_blank">📄 Tree TXT</a>
      <a class="btn btn-sm btn-ghost" href="/api/export/${slug}/${cid}/flat?token=${AUTH_TOKEN}" target="_blank">📃 Flat TXT</a>
      <a class="btn btn-sm btn-ghost" href="/api/export/${slug}/${cid}/m3u?token=${AUTH_TOKEN}" target="_blank">🎬 M3U</a>
      <a class="btn btn-sm btn-ghost" href="/api/export/${slug}/${cid}/html?token=${AUTH_TOKEN}" target="_blank">🌐 Offline HTML</a>
      <a class="btn btn-sm btn-ghost" href="/api/export/${slug}/${cid}/json?token=${AUTH_TOKEN}" target="_blank">JSON</a>
    </div>
    <h2 style="font-size:18px;margin-bottom:6px">${c.title} <small style="color:var(--muted)">(${cid})</small></h2>
    <div style="font-size:12.5px;color:var(--muted);margin-bottom:10px">
      📚 ${st.subjects||0} Subjects • 📂 ${st.chapters||0} Topics • 🎬 ${st.videos||0} Videos • 📑 ${st.pdfs||0} PDFs • 📦 Uploaded: ${Object.keys(upMap).length}/${st.classes||0}
    </div>
    <div class="btn-row" style="background:var(--card);padding:10px;border-radius:10px">
      <select id="mPrio" style="width:auto;margin:0"><option value="1" ${c.priority==1?'selected':''}>P1 Top</option><option value="2" ${c.priority==2?'selected':''}>P2 High</option><option value="3" ${c.priority==3?'selected':''}>P3 Normal</option><option value="4" ${c.priority==4?'selected':''}>P4 Low</option></select>
      <label style="font-size:12px"><input type="checkbox" id="mDaily" style="width:auto;margin:0" ${c.daily_scan?'checked':''}> Daily Auto-Scan</label>
      <label style="font-size:12px"><input type="checkbox" id="mWatch" style="width:auto;margin:0" ${c.watchlist?'checked':''}> VIP Watchlist</label>
      <input id="mMediaCh" style="width:140px;margin:0" placeholder="Media Ch ID" value="${(c.custom_rules||{}).media_channel_id||''}">
      <input id="mThumbCh" style="width:140px;margin:0" placeholder="Thumb Ch ID" value="${(c.custom_rules||{}).thumb_channel_id||''}">
      <button class="btn btn-sm btn-green" onclick="saveMirrorCourseRules('${slug}','${cid}')">💾 Save Rules</button>
      <button class="btn btn-sm btn-red" onclick="toggleSkipItem('${slug}','${cid}','course','')">${skips.course?'↩️ Unskip Course':'⏭️ Skip Course'}</button>
    </div>
    <div id="auditOutputBox" style="margin-top:8px"></div>
  `;

  if (!c.tree) {
    document.getElementById("mirrorTreeBody").innerHTML = `<div class="card">Course abhi scan nahi hua hai. Upar <b>Force Recheck Course</b> dabao.</div>`;
    return;
  }

  const sSkips = new Set(skips.subjects || []);
  const cSkips = new Set(skips.chapters || []);
  const lSkips = new Set(skips.lessons || []);
  const vSkips = new Set(skips.videos || []);
  const pSkips = new Set(skips.pdfs || []);

  document.getElementById("mirrorTreeBody").innerHTML = (c.tree.subjects || []).map(sub => {
    const sSkipped = sSkips.has(String(sub.id));
    const chapsHtml = (sub.chapters || []).map(ch => {
      const cSkipped = cSkips.has(String(ch.id));
      const lesHtml = (ch.lessons || []).map((l, idx) => {
        const lid = String(l.id);
        const up = upMap[lid];
        const lSkip = lSkips.has(lid);
        const vSkip = vSkips.has(lid);
        const pSkip = pSkips.has(lid);
        const pdfBtns = (l.pdfs || []).map((p, pi) => `<a class="btn btn-sm btn-green" href="${p.url}" target="_blank">📄 PDF ${pi+1}</a>`).join("");
        return `<div class="les-row" style="${lSkip?'opacity:.45':''}">
          <div>
            <b>${idx+1}. ${l.title}</b>
            <span class="badge b-blue">Part 1 ✅</span>
            <span class="badge ${up?'b-green':'b-gray'}">${up?'Part 2 Uploaded':'Part 2 Pending'}</span>
          </div>
          <div class="btn-row" style="margin:0">
            ${l.video_url ? `<button class="btn btn-sm" onclick="playHlsStream('${l.video_url.replace(/'/g,"\\'")}','${l.title.replace(/'/g,"\\'")}')">▶ Play</button>` : ''}
            ${pdfBtns}
            <button class="btn btn-sm btn-ghost" onclick="toggleSkipItem('${slug}','${cid}','lessons','${lid}')">${lSkip?'Unskip':'Skip Class'}</button>
            <button class="btn btn-sm btn-ghost" onclick="toggleSkipItem('${slug}','${cid}','videos','${lid}')">${vSkip?'Unskip Vid':'Skip Vid'}</button>
            <button class="btn btn-sm btn-ghost" onclick="toggleSkipItem('${slug}','${cid}','pdfs','${lid}')">${pSkip?'Unskip PDF':'Skip PDF'}</button>
          </div>
        </div>`;
      }).join("");
      return `<details class="tree-box"><summary>
        <span>📂 ${ch.title} (${(ch.lessons||[]).length}) ${cSkipped?'<span class="badge b-red">SKIPPED</span>':''}</span>
        <button class="btn btn-sm btn-ghost" onclick="event.preventDefault();toggleSkipItem('${slug}','${cid}','chapters','${ch.id}')">${cSkipped?'Unskip Topic':'Skip Topic'}</button>
      </summary><div style="margin-top:8px">${lesHtml}</div></details>`;
    }).join("");
    return `<details class="tree-box" open><summary>
      <span>📚 ${sub.title} ${sSkipped?'<span class="badge b-red">SKIPPED</span>':''}</span>
      <button class="btn btn-sm btn-ghost" onclick="event.preventDefault();toggleSkipItem('${slug}','${cid}','subjects','${sub.id}')">${sSkipped?'Unskip Subject':'Skip Subject'}</button>
    </summary><div style="margin-top:8px">${chapsHtml}</div></details>`;
  }).join("");
}

async function toggleSkipItem(slug, cid, scope, itemId) {
  await api(`/api/mirror/${slug}/${cid}/skip`, { method: "POST", body: { scope, item_id: itemId } });
  toast("✅ Skip state updated");
  await openCourseInMirror(slug, cid);
}

async function saveMirrorCourseRules(slug, cid) {
  await api(`/api/mirror/${slug}/${cid}/rules`, {
    method: "POST",
    body: {
      priority: parseInt(document.getElementById("mPrio").value),
      daily_scan: document.getElementById("mDaily").checked,
      watchlist: document.getElementById("mWatch").checked,
      custom_rules: {
        media_channel_id: document.getElementById("mMediaCh").value ? parseInt(document.getElementById("mMediaCh").value) : null,
        thumb_channel_id: document.getElementById("mThumbCh").value ? parseInt(document.getElementById("mThumbCh").value) : null,
      }
    }
  });
  toast("✅ Course rules & channels saved!");
}

async function singleForceScan(slug, cid) {
  await api("/api/courses/bulk-action", { method: "POST", body: { action: "force_scan", server_slug: slug, course_ids: [cid], force_refresh: true } });
  toast("🚀 Force Recheck started!");
}

async function auditCourse(slug, cid) {
  document.getElementById("auditOutputBox").innerHTML = `<span class="badge b-amber">Checking links...</span>`;
  const res = await api(`/api/audit/${slug}/${cid}`, { method: "POST" });
  const a = res.audit;
  document.getElementById("auditOutputBox").innerHTML = `<div class="console-box">Checked: ${a.checked} | Broken: ${a.broken_count}\n${(a.broken||[]).map(b => `[${b.status}] ${b.title} (${b.type}) -> ${b.url}`).join("\n") || "All links healthy!"}</div>`;
}

// Built-in HLS Player with Quality & Speed Switcher
function playHlsStream(url, title) {
  currentStreamUrl = url;
  const proxy = (ACTIVE_MIRROR_COURSE && ACTIVE_MIRROR_COURSE.cf_proxy) ? ACTIVE_MIRROR_COURSE.cf_proxy : "";
  const playUrl = proxy ? `${proxy}?url=${encodeURIComponent(url)}` : url;
  document.getElementById("playerTitle").textContent = title;
  document.getElementById("playerModal").style.display = "flex";
  const video = document.getElementById("hlsPlayer");
  if (hlsInstance) { hlsInstance.destroy(); hlsInstance = null; }
  if (Hls.isSupported()) {
    hlsInstance = new Hls();
    hlsInstance.loadSource(playUrl);
    hlsInstance.attachMedia(video);
    hlsInstance.on(Hls.Events.MANIFEST_PARSED, (_, data) => {
      const qSel = document.getElementById("hlsQualitySel");
      qSel.innerHTML = `<option value="-1">Auto</option>` + (data.levels || []).map((lv, i) => `<option value="${i}">${lv.height}p</option>`).join("");
      video.play().catch(()=>{});
    });
  } else {
    video.src = playUrl;
    video.play().catch(()=>{});
  }
}

function changeHlsQuality(lvl) {
  if (hlsInstance) hlsInstance.currentLevel = parseInt(lvl);
}

function closePlayer() {
  if (hlsInstance) { hlsInstance.destroy(); hlsInstance = null; }
  document.getElementById("hlsPlayer").pause();
  document.getElementById("playerModal").style.display = "none";
}

// ================= FOLDER 5: DAILY AUTO-SCANNER =================
async function loadDailyFolder() {
  const st = (await api("/api/settings")).settings;
  document.getElementById("dailyEnabledSel").value = String(st.daily_scan_enabled !== false);
  document.getElementById("dailyHour").value = st.daily_scan_hour ?? 2;
  document.getElementById("dailyMin").value = st.daily_scan_minute ?? 0;
  document.getElementById("recordedDays").value = st.recorded_inactive_days ?? 25;
  document.getElementById("delayMult").value = st.delay_multiplier ?? 1.0;

  const courses = (await api(`/api/courses?server_slug=${encodeURIComponent(getActiveServerSlug())}`)).courses;
  const daily = courses.filter(c => c.daily_scan).sort((a,b) => (a.priority||3) - (b.priority||3));
  document.getElementById("dailyQueueList").innerHTML = daily.length
    ? daily.map(c => `<div class="les-row"><span><span class="badge b-purple">P${c.priority||3}</span> <b>${c.title}</b> (${c.course_id})</span><span class="badge b-green">${c.batch_status}</span></div>`).join("")
    : `<small style="color:var(--muted)">Abhi koi course Daily Auto-Scan mein add nahi hai. Courses folder se add karo.</small>`;
}

async function saveDailySettings() {
  await api("/api/settings", {
    method: "POST",
    body: {
      daily_scan_enabled: document.getElementById("dailyEnabledSel").value === "true",
      daily_scan_hour: parseInt(document.getElementById("dailyHour").value),
      daily_scan_minute: parseInt(document.getElementById("dailyMin").value),
      recorded_inactive_days: parseInt(document.getElementById("recordedDays").value),
      delay_multiplier: parseFloat(document.getElementById("delayMult").value),
    }
  });
  toast("✅ Daily schedule saved!");
}

async function runDailyNow() {
  await api("/api/daily/run", { method: "POST" });
  toast("⏰ Daily Auto-Scan started!");
}

// ================= FOLDER 6: TERMUX WORKERS & QUEUE =================
async function loadTermuxFolder() {
  const res = await api("/api/termux/overview");
  document.getElementById("workersGrid").innerHTML = (res.workers || []).length
    ? res.workers.map(w => `
      <div class="stat-card">
        <div style="display:flex;justify-content:space-between;align-items:center">
          <b>📱 ${w.id}</b>
          <span class="badge ${w.online?'b-green':'b-red'}">${w.online?'ONLINE':'OFFLINE'}</span>
        </div>
        <div class="stat-sub">🔋 Battery: <b>${w.battery_pct ?? 'N/A'}%</b> | 💾 Free: <b>${w.free_gb ?? 'N/A'} GB</b></div>
        <div class="stat-sub" style="margin-bottom:8px">Status: ${w.current_status || 'Idle'}</div>
        <div class="btn-row" style="margin:0">
          <button class="btn btn-sm btn-ghost" onclick="sendWorkerCmd('${w.id}','clear_cache')">🧹 Clear Cache</button>
          <button class="btn btn-sm btn-amber" onclick="sendWorkerCmd('${w.id}','pull_config')">🔄 Pull Config</button>
          <button class="btn btn-sm btn-red" onclick="sendWorkerCmd('${w.id}','restart')">🔁 Restart</button>
        </div>
      </div>`).join("")
    : `<div style="color:var(--muted);font-size:13px">No Termux workers connected yet. Run <code>python worker_main.py</code> on Termux.</div>`;

  document.getElementById("jobsTableBody").innerHTML = (res.jobs || []).map(j => {
    const p = j.progress || {};
    return `<tr>
      <td><code>${j.id}</code></td>
      <td><b>${j.title}</b><br><small style="color:var(--muted)">${j.server_slug} • ${j.course_id}</small></td>
      <td><span class="badge b-blue">${j.job_type}</span> <span class="badge b-purple">${j.quality}</span></td>
      <td><span class="badge ${j.status==='completed'?'b-green':j.status==='running'?'b-amber':'b-gray'}">${j.status}</span></td>
      <td style="min-width:160px">
        <small>${p.stage || ''}</small>
        <div class="pbar"><div class="pbar-fill" style="width:${p.pct||0}%"></div></div>
        <small style="color:var(--muted)">${p.current||0}/${p.total||0} • ${p.speed||''} ${p.eta||''}</small>
      </td>
      <td class="btn-row" style="margin:0">
        <button class="btn btn-sm btn-amber" onclick="ctrlJob('${j.id}',{pause:true})">⏸️</button>
        <button class="btn btn-sm btn-green" onclick="ctrlJob('${j.id}',{pause:false})">▶️</button>
        <button class="btn btn-sm btn-ghost" onclick="ctrlJob('${j.id}',{skip:true})">⏭️</button>
        <button class="btn btn-sm btn-red" onclick="ctrlJob('${j.id}',{cancel:true})">🛑</button>
      </td>
    </tr>`;
  }).join("");
}

async function ctrlJob(jid, body) {
  await api(`/api/termux/job/${jid}/control`, { method: "POST", body });
  toast("✅ Job control sent!");
  await loadTermuxFolder();
}

async function sendWorkerCmd(wid, cmd) {
  await api(`/api/termux/worker/${wid}/command`, { method: "POST", body: { cmd } });
  toast(`📡 Sent '${cmd}' to ${wid}`);
}

// ================= FOLDER 7: CHANNELS & MULTI-BOT =================
async function loadChannelsFolder() {
  const st = (await api("/api/settings")).settings;
  document.getElementById("defMediaCh").value = st.default_media_channel || "";
  document.getElementById("defThumbCh").value = st.default_thumb_channel || "";
  document.getElementById("announceCh").value = st.student_announce_channel || "";
  document.getElementById("botPoolBox").value = (st.bot_pool || []).join("\n");
  document.getElementById("globalQuality").value = st.quality || "best";
  document.getElementById("globalNumbering").value = st.numbering_mode || "course";
  document.getElementById("captionTplBox").value = st.caption_template || "";
}

async function saveChannelBotSettings() {
  const parseId = v => v.trim() ? parseInt(v.trim()) : null;
  const pool = document.getElementById("botPoolBox").value.split("\n").map(x => x.trim()).filter(Boolean);
  await api("/api/settings", {
    method: "POST",
    body: {
      default_media_channel: parseId(document.getElementById("defMediaCh").value),
      default_thumb_channel: parseId(document.getElementById("defThumbCh").value),
      student_announce_channel: parseId(document.getElementById("announceCh").value),
      bot_pool: pool,
      quality: document.getElementById("globalQuality").value,
      numbering_mode: document.getElementById("globalNumbering").value,
      caption_template: document.getElementById("captionTplBox").value,
    }
  });
  toast("✅ Channels, Multi-Bot Pool & Caption saved!");
}

// ================= FOLDER 8: VAULT, COMBO & STAFF =================
async function loadVaultFolder() {
  const origin = location.origin;
  const slug = getActiveServerSlug();
  document.getElementById("portalApiEndpoints").textContent =
    `GET ${origin}/api/vault/${slug}/courses\nGET ${origin}/api/vault/${slug}/course/{course_id}\nGET ${origin}/health (Cloudflare Keepalive Cron)`;
  try {
    const res = await api("/api/staff");
    document.getElementById("staffListBox").innerHTML = (res.staff || []).map(u => `
      <div class="les-row">
        <span><b>${u.username}</b> <span class="badge b-blue">${u.role}</span></span>
        ${u.username !== 'admin' ? `<button class="btn btn-sm btn-red" onclick="delStaff('${u.username}')">Delete</button>` : ''}
      </div>`).join("");
  } catch {
    document.getElementById("staffListBox").innerHTML = `<small style="color:var(--muted)">Superadmin required to manage staff.</small>`;
  }
}

async function addStaffUser() {
  await api("/api/staff", {
    method: "POST",
    body: {
      username: document.getElementById("staffUser").value.trim(),
      password: document.getElementById("staffPass").value.trim(),
      role: document.getElementById("staffRole").value,
    }
  });
  toast("✅ Staff user saved!");
  await loadVaultFolder();
}

async function delStaff(u) {
  await api(`/api/staff/${u}`, { method: "DELETE" });
  toast("🗑️ Staff deleted");
  await loadVaultFolder();
}

function downloadVaultZip() {
  window.open(`/api/vault/export-zip?server_slug=${getActiveServerSlug()}&token=${AUTH_TOKEN}`, "_blank");
}

async function downloadComboTxt() {
  const name = document.getElementById("comboName").value.trim() || "Custom_Combo";
  const items = JSON.parse(document.getElementById("comboItemsJson").value);
  const r = await api("/api/combos/download", { method: "POST", body: { name, items } });
  const blob = await r.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${name}.txt`;
  a.click();
}

// ================= FOLDER 9: A-TO-Z ERROR LOGS =================
async function loadErrorLogs() {
  const src = document.getElementById("errSourceFilter").value;
  const res = await api(`/api/errors?source=${src}&limit=80`);
  LAST_ERRORS = res.errors || [];
  document.getElementById("errorLogsBox").innerHTML = LAST_ERRORS.length
    ? LAST_ERRORS.map((e, i) => `
      <div class="err-item">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
          <div><span class="badge b-red">${e.source}</span> ${e.server_slug ? `<span class="badge b-blue">${e.server_slug}</span>` : ''} <b>${e.message}</b></div>
          <button class="btn btn-sm btn-ghost" onclick="copyOneError(${i})">📋 Copy</button>
        </div>
        <div class="err-code">[${e.created_at}] ${e.details || ''}</div>
      </div>`).join("")
    : `<div style="color:var(--green);font-size:13px">✅ Zero errors logged!</div>`;
}

function copyOneError(idx) {
  const e = LAST_ERRORS[idx];
  if (!e) return;
  copyText(`[${e.created_at}] [${e.source}] [${e.server_slug}] ${e.message}\n${e.details || ''}`);
}

function copyAllErrors() {
  const txt = LAST_ERRORS.map(e => `[${e.created_at}] [${e.source}] [${e.server_slug}] ${e.message} | ${e.details || ''}`).join("\n");
  copyText(txt);
}

async function clearAllErrors() {
  await api("/api/errors", { method: "DELETE" });
  toast("🗑️ Error logs cleared");
  await loadErrorLogs();
}
