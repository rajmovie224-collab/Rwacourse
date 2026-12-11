let AUTH_TOKEN = localStorage.getItem("rwa_v4_token") || "";
let CURRENT_VIEW = "dashboard";
let SERVERS = [];
let COURSES = [];
let SELECTED_COURSES = new Set();
let LAST_ERRORS = [];
let hlsInstance = null;
let currentStreamUrl = "";

let MIRROR_DATA = null;
let MIRROR_SUB_IDX = null;
let MIRROR_CHAP_IDX = null;
let MIRROR_TAB = "videos";
let MIRROR_SHOW_ONLY_SAVED = true;

function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.style.display = "block";
  setTimeout(() => { el.style.display = "none"; }, 3200);
}

function copyText(txt) { navigator.clipboard.writeText(txt || "").then(() => toast("📋 Copied!")); }

async function api(path, opts = {}) {
  const headers = opts.headers || {};
  if (AUTH_TOKEN) headers["X-Auth-Token"] = AUTH_TOKEN;
  if (opts.body && !(opts.body instanceof FormData) && typeof opts.body === "object") {
    headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.body);
  }
  const r = await fetch(path, { ...opts, headers });
  if (r.status === 401) { doLogout(); throw new Error("Unauthorized"); }
  const ct = r.headers.get("content-type") || "";
  if (ct.includes("application/json")) {
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || "API Error");
    return j;
  }
  return r;
}

window.addEventListener("DOMContentLoaded", async () => {
  const magic = new URLSearchParams(location.search).get("magic");
  if (magic) { AUTH_TOKEN = magic; localStorage.setItem("rwa_v4_token", magic); history.replaceState({}, "", "/"); }
  if (AUTH_TOKEN) {
    try { enterApp((await api("/api/auth/verify")).user); return; } catch {}
  }
  document.getElementById("loginScreen").style.display = "flex";
});

async function doLogin() {
  const username = document.getElementById("loginUser").value.trim();
  const password = document.getElementById("loginPass").value.trim();
  document.getElementById("loginErr").textContent = "";
  try {
    const r = await fetch("/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ username, password }) });
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || "Login failed");
    AUTH_TOKEN = j.token;
    localStorage.setItem("rwa_v4_token", AUTH_TOKEN);
    enterApp(j.user);
  } catch (e) { document.getElementById("loginErr").textContent = "❌ " + e.message; }
}

function doLogout() {
  localStorage.removeItem("rwa_v4_token"); AUTH_TOKEN = "";
  document.getElementById("appWrap").style.display = "none";
  document.getElementById("loginScreen").style.display = "flex";
}

async function enterApp(user) {
  document.getElementById("loginScreen").style.display = "none";
  document.getElementById("appWrap").style.display = "block";
  document.getElementById("userBadge").textContent = `👤 ${user.username} (${user.role}) • 3D Aasmani Panel`;
  await loadServersDropdown();
  refreshCurrentView();
  setInterval(() => {
    if (AUTH_TOKEN && (CURRENT_VIEW === "dashboard" || CURRENT_VIEW === "termux" || CURRENT_VIEW === "errors")) refreshCurrentView();
  }, 5000);
}

function goHome() { openView("dashboard"); }

function openView(name) {
  CURRENT_VIEW = name;
  document.querySelectorAll(".view-pane").forEach(v => v.classList.remove("active"));
  document.getElementById("view-" + name).classList.add("active");
  window.scrollTo({ top: 0, behavior: "smooth" });
  refreshCurrentView();
}

function getActiveServerSlug() { return document.getElementById("globalServerSelect").value || "rwa_main"; }

async function loadServersDropdown() {
  SERVERS = (await api("/api/servers")).servers || [];
  const sel = document.getElementById("globalServerSelect");
  const prev = sel.value;
  sel.innerHTML = SERVERS.map(s => `<option value="${s.slug}">🌐 ${s.name} (${s.slug})</option>`).join("");
  if (prev && SERVERS.some(s => s.slug === prev)) sel.value = prev;
}

function onServerChanged() { SELECTED_COURSES.clear(); refreshCurrentView(); }

async function importLegacyDbNow() {
  toast("📥 Purane MongoDB databases scan & import ho rahe hain...");
  try {
    const res = await api("/api/vault/import-legacy", { method: "POST", body: { server_slug: getActiveServerSlug() } });
    const r = res.result;
    toast(`✅ Imported! Part 1: ${r.imported_part1} courses | Part 2: ${r.imported_part2} courses`);
    refreshCurrentView();
  } catch (e) { toast("❌ " + e.message); }
}

async function refreshCurrentView() {
  try {
    if (CURRENT_VIEW === "dashboard") await loadDashboard();
    else if (CURRENT_VIEW === "servers") await loadServersFolder();
    else if (CURRENT_VIEW === "courses") await loadCoursesFolder();
    else if (CURRENT_VIEW === "mirror") await loadMirrorFolder();
    else if (CURRENT_VIEW === "daily") await loadDailyFolder();
    else if (CURRENT_VIEW === "termux") await loadTermuxFolder();
    else if (CURRENT_VIEW === "channels") await loadChannelsFolder();
    else if (CURRENT_VIEW === "vault") await loadVaultFolder();
    else if (CURRENT_VIEW === "errors") await loadErrorLogs();
  } catch (e) { toast("⚠️ " + e.message); }
}

// ================= MAIN DASHBOARD =================
async function loadDashboard() {
  const slug = getActiveServerSlug();
  const d = await api(`/api/dashboard?server_slug=${encodeURIComponent(slug)}`);
  const s = d.stats, stor = s.storage, sc = d.scan_state;

  document.getElementById("dashKpiGrid").innerHTML = `
    <div class="kpi-3d"><div class="kpi-lbl">Ping & Render Health</div><div class="kpi-val" style="color:var(--green)">${d.ping_ms} ms</div><div class="kpi-sub">CPU ${d.render.cpu_pct}% • RAM ${d.render.ram_pct}%</div></div>
    <div class="kpi-3d"><div class="kpi-lbl">Saved Courses (${slug})</div><div class="kpi-val">${s.scanned_courses} / ${s.total_courses}</div><div class="kpi-sub">🔴 ${s.live_courses} Live • 📼 ${s.recorded_courses} Rec</div></div>
    <div class="kpi-3d"><div class="kpi-lbl">Media Vault (P2 / P1)</div><div class="kpi-val">${s.part2_videos} / ${s.part1_videos}</div><div class="kpi-sub">PDFs: ${s.part2_pdfs}/${s.part1_pdfs} • Today ${s.today_uploaded_gb} GB</div></div>
    <div class="kpi-3d"><div class="kpi-lbl">Termux Workers</div><div class="kpi-val" style="color:${s.workers_online?'var(--green)':'var(--amber)'}">${s.workers_online} / ${s.workers_total}</div><div class="kpi-sub">Errors: ${s.errors_count} • Servers: ${s.servers_count}</div></div>
  `;

  document.getElementById("dashHealthBadge").className = `badge ${s.errors_count < 25 ? 'b-green' : 'b-amber'}`;
  document.getElementById("dashHealthBadge").textContent = s.errors_count < 25 ? "🟢 HEALTHY" : `🟡 ${s.errors_count} LOGS`;

  document.getElementById("speedometerBox").innerHTML = `
    <div style="background:#f0f9ff;padding:8px;border-radius:12px;border:1.5px solid #bae6fd"><div class="kpi-lbl">Scan Speed</div><div style="font-weight:900;font-size:15px;color:var(--blue-deep)">${sc.scan_speed_cpm || 0} cls/m</div></div>
    <div style="background:#ecfdf5;padding:8px;border-radius:12px;border:1.5px solid #a7f3d0"><div class="kpi-lbl">Download</div><div style="font-weight:900;font-size:15px;color:var(--green)">${s.dl_speed || '0 MB/s'}</div></div>
    <div style="background:#f5f3ff;padding:8px;border-radius:12px;border:1.5px solid #ddd6fe"><div class="kpi-lbl">Upload</div><div style="font-weight:900;font-size:15px;color:var(--purple)">${s.up_speed || '0 MB/s'}</div></div>
  `;

  document.getElementById("mongoTubeBox").innerHTML = `
    <div style="display:flex;justify-content:space-between;font-size:12.5px;font-weight:800">
      <span>🗄️ MongoDB Atlas: ${stor.primary_mb} / 512 MB</span>
      <span class="badge ${stor.warning_80pct?'b-red':'b-green'}">${stor.primary_pct}%</span>
    </div>
    <div class="tube-bar"><div class="tube-fill" style="width:${Math.min(100,stor.primary_pct)}%"></div></div>
    <div style="font-size:11.5px;color:var(--muted);font-weight:700;margin-top:6px">
      Overflow DB: ${stor.overflow_configured ? `ON (${stor.overflow_mb} MB)` : 'Not Configured'} • Last Daily: ${s.last_daily_scan || 'Never'}
    </div>
  `;

  const pills = (sc.subjects_live || []).map(sb => `<span class="sub-pill ${sb.status}">${sb.status==='saved'?'✅':sb.status==='scanning'?'⚡':'⏳'} ${sb.title.slice(0,22)} ${sb.status==='saved'?`(${sb.classes})`:''}</span>`).join("");
  document.getElementById("liveScanPanel").innerHTML = sc.running
    ? `<span class="badge b-amber">LIVE INSTANT-SAVE (${sc.saved_items_live || 0} items saved)</span>
       <div style="font-weight:800;font-size:13.5px;margin-top:6px">${sc.current_course} (${sc.done_courses}/${sc.total_courses})</div>
       <div style="font-size:12px;color:var(--muted);font-weight:600;margin-top:3px">${sc.detail}</div>
       <div class="sub-pill-row">${pills || '<small>Loading subjects...</small>'}</div>`
    : `<span class="badge b-green">IDLE & READY</span>
       <div style="font-size:12.5px;color:var(--muted);font-weight:600;margin-top:6px">
         Har Subject, Topic, Class, Video & PDF fetch hote hi TURANT MongoDB mein save & merge hota hai!
       </div>`;

  document.getElementById("pill-servers").textContent = `${s.servers_count} Server(s)`;
  document.getElementById("pill-courses").textContent = `${s.scanned_courses}/${s.total_courses} Saved`;
  document.getElementById("pill-mirror").textContent = `${s.scanned_courses} Saved Courses`;
  document.getElementById("pill-termux").textContent = `${s.workers_online}/${s.workers_total} Online`;
  document.getElementById("pill-errors").textContent = `${s.errors_count} Errors`;
}

async function stopActiveScan() { await api("/api/courses/stop-scan", { method: "POST" }); toast("🛑 Stopping (fetched items already saved!)"); }

// ================= FOLDER 1: MULTI-SERVER MANAGER =================
async function loadServersFolder() {
  await loadServersDropdown();
  document.getElementById("serversTableBody").innerHTML = SERVERS.map(s => `
    <tr>
      <td><b>${s.name}</b><br><small style="color:var(--muted)">${s.slug}</small></td>
      <td><small>${s.base_url}</small></td>
      <td><span class="badge ${s.enabled?'b-green':'b-red'}">${s.enabled?'ACTIVE':'OFF'}</span></td>
      <td class="btn-row" style="margin:0">
        <button class="btn-3d btn-sm btn-white" onclick='editServer(${JSON.stringify(s).replace(/'/g,"&#39;")})'>✏️ Edit</button>
        <button class="btn-3d btn-sm btn-amber" onclick="testServerBySlug('${s.slug}')">🧪 Test</button>
        <button class="btn-3d btn-sm btn-green" onclick="syncServerBySlug('${s.slug}')">🔄 Sync</button>
        <button class="btn-3d btn-sm btn-red" onclick="deleteServerBySlug('${s.slug}')">🗑️</button>
      </td>
    </tr>`).join("");
  const st = (await api("/api/settings")).settings;
  document.getElementById("cfWorkerUrlsBox").value = (st.cf_worker_urls || []).join(", ");
  document.getElementById("useCfToggle").checked = !!st.use_cf_worker;
  if (!document.getElementById("srvSlug").value && SERVERS.length) editServer(SERVERS[0]);
}

function resetServerForm() {
  document.getElementById("srvName").value = ""; document.getElementById("srvSlug").value = ""; document.getElementById("srvBaseUrl").value = ""; document.getElementById("srvProxyOverride").value = "";
  document.getElementById("srvEndpoints").value = JSON.stringify({ batches: "{base_url}/batches.php", subjects: "{base_url}/owned_content_api.php?type=subjects&course_id={course_id}&limit=50", chapters: "{base_url}/owned_content_api.php?type=chapters&course_id={course_id}&subject_id={subject_id}&limit=50", lessons: "{base_url}/owned_content_api.php?type=lessons&course_id={course_id}&subject_id={subject_id}&chapter_id={chapter_id}&limit=50", play: "{base_url}/play.php?course_id={course_id}&lesson_id={lesson_id}" }, null, 2);
  document.getElementById("srvHeaders").value = JSON.stringify({ Origin: "", Referer: "", Accept: "*/*" }, null, 2);
  document.getElementById("srvCookies").value = "{}";
  document.getElementById("srvPaths").value = JSON.stringify({ batches_list: "batches", batch_id: "id", batch_title: "title", batch_thumb: "thumbnail", items_list: "data.items", next_cursor: "data.nextCursor", item_id: "id", item_title: "title", item_thumb: "thumbnailUrl", video_url: "video.url", pdfs_list: "pdfs", pdf_title: "title", pdf_url: "url", play_thumb: "thumbnailUrl" }, null, 2);
  document.getElementById("srvExtra").value = JSON.stringify({ frontend_url: "", notes: "" }, null, 2);
}

function editServer(s) {
  document.getElementById("srvName").value = s.name || ""; document.getElementById("srvSlug").value = s.slug || ""; document.getElementById("srvBaseUrl").value = s.base_url || "";
  document.getElementById("srvQuality").value = s.default_quality || "best"; document.getElementById("srvProxyOverride").value = s.proxy_override || "";
  document.getElementById("srvEndpoints").value = JSON.stringify(s.endpoints || {}, null, 2); document.getElementById("srvHeaders").value = JSON.stringify(s.headers || {}, null, 2);
  document.getElementById("srvCookies").value = JSON.stringify(s.cookies || {}, null, 2); document.getElementById("srvPaths").value = JSON.stringify(s.response_paths || {}, null, 2);
  document.getElementById("srvExtra").value = JSON.stringify(s.additional_links || {}, null, 2);
}

async function saveServerForm() {
  try {
    await api("/api/servers", { method: "POST", body: {
      name: document.getElementById("srvName").value.trim(), slug: document.getElementById("srvSlug").value.trim(), base_url: document.getElementById("srvBaseUrl").value.trim(),
      default_quality: document.getElementById("srvQuality").value, proxy_override: document.getElementById("srvProxyOverride").value.trim(),
      endpoints: JSON.parse(document.getElementById("srvEndpoints").value || "{}"), headers: JSON.parse(document.getElementById("srvHeaders").value || "{}"),
      cookies: JSON.parse(document.getElementById("srvCookies").value || "{}"), response_paths: JSON.parse(document.getElementById("srvPaths").value || "{}"),
      additional_links: JSON.parse(document.getElementById("srvExtra").value || "{}"),
    }});
    toast("✅ Server saved!"); await loadServersFolder();
  } catch (e) { toast("❌ " + e.message); }
}

async function uploadServerJson(input) {
  if (!input.files || !input.files[0]) return;
  const fd = new FormData(); fd.append("file", input.files[0]);
  try { const r = await api("/api/servers/upload-json", { method: "POST", body: fd }); toast(`✅ Uploaded ${r.count} server(s)!`); await loadServersFolder(); }
  catch (e) { toast("❌ " + e.message); }
  input.value = "";
}

async function testServerBySlug(slug) {
  const box = document.getElementById("serverTestOutput"); box.style.display = "block"; box.textContent = `Testing ${slug}...`;
  box.textContent = JSON.stringify((await api(`/api/servers/${slug}/test`, { method: "POST" })).result, null, 2);
}
async function testCurrentServerForm() { const slug = document.getElementById("srvSlug").value.trim(); if (slug) await testServerBySlug(slug); }
async function syncServerBySlug(slug) { toast(`🔄 Syncing ${slug}...`); const r = await api(`/api/servers/${slug}/sync`, { method: "POST" }); toast(`✅ ${slug}: ${r.result.total} batches (+${r.result.new} new)`); }
async function deleteServerBySlug(slug) { if (!confirm(`Delete '${slug}'?`)) return; await api(`/api/servers/${slug}`, { method: "DELETE" }); await loadServersFolder(); }
async function saveProxySettings() {
  const urls = document.getElementById("cfWorkerUrlsBox").value.split(",").map(x => x.trim()).filter(Boolean);
  await api("/api/settings", { method: "POST", body: { cf_worker_urls: urls, use_cf_worker: document.getElementById("useCfToggle").checked } });
  toast("✅ Proxy pool saved!");
}
async function testProxies() {
  toast("🧪 Testing proxies...");
  const res = await api("/api/proxies/test", { method: "POST" });
  document.getElementById("proxyHealthResults").innerHTML = (res.proxies || []).map(p => `<div style="font-size:12px;margin-top:6px"><span class="badge ${p.ok?'b-green':'b-red'}">${p.ok?p.latency_ms+'ms OK':'DOWN'}</span> ${p.url}</div>`).join("") || "<small>No proxies</small>";
}

// ================= FOLDER 2: COURSES & FORCE SCAN =================
async function loadCoursesFolder() {
  COURSES = (await api(`/api/courses?server_slug=${encodeURIComponent(getActiveServerSlug())}`)).courses || [];
  renderCoursesTable();
}
async function syncActiveServer() { await syncServerBySlug(getActiveServerSlug()); await loadCoursesFolder(); }

function getFilteredCourses() {
  const mode = document.getElementById("courseFilterMode").value;
  const q = document.getElementById("courseSearchInput").value.trim().toLowerCase();
  return COURSES.filter(c => {
    const sm = c.scan_mode || (c.daily_scan ? "daily" : "off");
    if (mode === "scanned" && !c.is_scanned) return false;
    if (mode === "pending" && c.is_scanned) return false;
    if (mode === "daily" && sm !== "daily") return false;
    if (mode === "one_time" && sm !== "one_time") return false;
    if (mode === "live" && c.batch_status !== "live") return false;
    if (mode === "recorded" && c.batch_status !== "recorded") return false;
    if (q && !c.title.toLowerCase().includes(q) && !String(c.course_id).includes(q)) return false;
    return true;
  });
}

function renderCoursesTable() {
  const list = getFilteredCourses();
  document.getElementById("selectedCountBadge").textContent = `${SELECTED_COURSES.size} Selected`;
  document.getElementById("coursesTableBody").innerHTML = list.map(c => {
    const st = c.stats || {}, sm = c.scan_mode || (c.daily_scan ? "daily" : "off");
    const pct = st.classes ? Math.min(100, Math.round((c.uploaded_classes / st.classes) * 100)) : 0;
    return `<tr>
      <td><input type="checkbox" style="width:auto;margin:0" ${SELECTED_COURSES.has(c.course_id)?'checked':''} onchange="toggleCourseSel('${c.course_id}',this.checked)"></td>
      <td><code>${c.course_id}</code></td>
      <td><b>${c.title}</b></td>
      <td><span class="badge ${sm==='daily'?'b-green':sm==='one_time'?'b-amber':'b-gray'}">${sm.toUpperCase()}</span></td>
      <td><span class="badge ${c.is_scanned?'b-blue':'b-gray'}">${c.is_scanned?'Saved':'Pending'}</span> <span class="badge ${c.batch_status==='recorded'?'b-amber':'b-red'}">${c.batch_status||'live'}</span></td>
      <td><span class="badge b-purple">P${c.priority||3}</span></td>
      <td>${st.subjects||0}S • ${st.videos||0}V • ${st.pdfs||0}P</td>
      <td>${c.uploaded_classes||0}/${st.classes||0} (${pct}%)</td>
      <td class="btn-row" style="margin:0">
        <button class="btn-3d btn-sm btn-white" onclick="openCourseInMirror('${c.server_slug}','${c.course_id}')">🎓 Mirror</button>
        ${c.is_scanned ? `<a class="btn-3d btn-sm btn-green" href="/api/export/${c.server_slug}/${c.course_id}/tree?token=${AUTH_TOKEN}" target="_blank">📄 TXT</a>` : ''}
      </td>
    </tr>`;
  }).join("");
}

function toggleCourseSel(cid, ch) { ch ? SELECTED_COURSES.add(cid) : SELECTED_COURSES.delete(cid); document.getElementById("selectedCountBadge").textContent = `${SELECTED_COURSES.size} Selected`; }
function toggleSelectAllVisible(cb) { getFilteredCourses().forEach(c => cb.checked ? SELECTED_COURSES.add(c.course_id) : SELECTED_COURSES.delete(c.course_id)); renderCoursesTable(); }
function selectFirstN(n) { getFilteredCourses().slice(0, n).forEach(c => SELECTED_COURSES.add(c.course_id)); renderCoursesTable(); }
function clearCourseSelection() { SELECTED_COURSES.clear(); renderCoursesTable(); }

async function bulkAction(action) {
  if (!SELECTED_COURSES.size) return toast("❌ Kam se kam 1 course tick karo!");
  const r = await api("/api/courses/bulk-action", { method: "POST", body: { action, server_slug: getActiveServerSlug(), course_ids: Array.from(SELECTED_COURSES), quality: document.getElementById("bulkQuality").value } });
  toast("✅ " + r.message); await loadCoursesFolder();
}

async function downloadBulkTxtZip() {
  if (!SELECTED_COURSES.size) return toast("❌ Courses tick karo!");
  const r = await api("/api/courses/bulk-txt-zip", { method: "POST", body: { server_slug: getActiveServerSlug(), course_ids: Array.from(SELECTED_COURSES), format: "tree" } });
  const a = document.createElement("a"); a.href = URL.createObjectURL(await r.blob()); a.download = "bulk_courses_txt.zip"; a.click();
}

// ================= FOLDER 3: COACHING-APP COURSE MIRROR (SAVED LIST + FULL EDIT & RECHECK) =================
async function loadMirrorFolder() {
  COURSES = (await api(`/api/courses?server_slug=${encodeURIComponent(getActiveServerSlug())}`)).courses || [];
  document.getElementById("mirrorCatalogCard").style.display = "block";
  document.getElementById("mirrorCourseShell").style.display = "none";
  updateResumeBanner();
  renderMirrorCatalog();
}

function updateResumeBanner() {
  const saved = JSON.parse(localStorage.getItem("rwa_v4_resume") || "null");
  const b = document.getElementById("resumeBanner");
  if (saved && saved.url) {
    b.style.display = "flex";
    document.getElementById("resumeTitle").textContent = `${saved.title} (${Math.floor((saved.time||0)/60)}m ${Math.floor((saved.time||0)%60)}s)`;
  } else b.style.display = "none";
}

function resumeLastWatched() {
  const s = JSON.parse(localStorage.getItem("rwa_v4_resume") || "null");
  if (s && s.url) playHlsStream(s.url, s.title, s.time || 0);
}

function renderMirrorCatalog() {
  document.getElementById("btnMirrorSaved").className = `btn-3d btn-sm ${MIRROR_SHOW_ONLY_SAVED ? '' : 'btn-white'}`;
  document.getElementById("btnMirrorAll").className = `btn-3d btn-sm ${!MIRROR_SHOW_ONLY_SAVED ? '' : 'btn-white'}`;

  const q = (document.getElementById("mirrorSearch").value || "").toLowerCase();
  const list = COURSES.filter(c => {
    if (MIRROR_SHOW_ONLY_SAVED && !c.is_scanned) return false;
    if (q && !c.title.toLowerCase().includes(q) && !String(c.course_id).includes(q)) return false;
    return true;
  });

  if (!list.length) {
    document.getElementById("mirrorGrid").innerHTML = `
      <div class="card-3d" style="grid-column:1/-1;text-align:center">
        <b>Abhi is filter mein koi saved course nahi hai.</b><br>
        <small style="color:var(--muted)">Upar <b>📥 Import Old DB</b> dabao (purana data laane ke liye) ya <b>All Server Courses</b> par switch karke scan karo!</small>
      </div>`;
    return;
  }

  document.getElementById("mirrorGrid").innerHTML = list.map(c => {
    const st = c.stats || {};
    const pct = st.classes ? Math.min(100, Math.round((c.uploaded_classes / st.classes) * 100)) : 0;
    return `<div class="app-batch-card">
      ${c.thumbnail ? `<img src="${c.thumbnail}" loading="lazy">` : `<div style="height:132px;display:flex;align-items:center;justify-content:center;background:#e0f2fe;font-weight:800;color:var(--blue-deep)">🎓 ${c.course_id}</div>`}
      <div class="app-batch-body">
        <div>
          <div style="font-size:13.5px;font-weight:900;line-height:1.3">${c.title}</div>
          <div style="margin-top:6px">
            <span class="badge ${c.is_scanned?'b-green':'b-gray'}">${c.is_scanned?'Saved ✅':'Pending'}</span>
            <span class="badge b-purple">P${c.priority||3}</span>
            <span class="badge ${c.batch_status==='recorded'?'b-amber':'b-red'}">${c.batch_status||'live'}</span>
          </div>
          <div style="font-size:11.5px;color:var(--muted);font-weight:700;margin-top:6px">
            📚 ${st.subjects||0} Sub • 📂 ${st.chapters||0} Topic • 🎬 ${st.videos||0} Vid • 📑 ${st.pdfs||0} PDF
          </div>
          <div class="tube-bar"><div class="tube-fill" style="width:${pct}%"></div></div>
        </div>
        <button class="btn-3d btn-sm" style="width:100%;justify-content:center" onclick="openCourseInMirror('${c.server_slug}','${c.course_id}')">Open, Edit & Recheck →</button>
      </div>
    </div>`;
  }).join("");
}

async function openCourseInMirror(slug, cid) {
  if (CURRENT_VIEW !== "mirror") openView("mirror");
  MIRROR_DATA = await api(`/api/mirror/${slug}/${cid}`);
  MIRROR_SUB_IDX = null; MIRROR_CHAP_IDX = null; MIRROR_TAB = "videos";
  document.getElementById("mirrorCatalogCard").style.display = "none";
  document.getElementById("mirrorCourseShell").style.display = "block";
  renderMirrorCourseHeader();
  renderMirrorStage();
}

async function reloadActiveMirror() {
  const c = MIRROR_DATA.course;
  MIRROR_DATA = await api(`/api/mirror/${c.server_slug}/${c.course_id}`);
  renderMirrorCourseHeader();
  renderMirrorStage();
}

function renderMirrorCourseHeader() {
  const c = MIRROR_DATA.course, st = c.stats || {}, upCnt = Object.keys(MIRROR_DATA.uploaded_map || {}).length;
  const slug = c.server_slug, cid = c.course_id;
  document.getElementById("mirrorHeaderBox").innerHTML = `
    <div class="btn-row">
      <button class="btn-3d btn-sm btn-white" onclick="loadMirrorFolder()">⬅️ Saved Courses</button>
      <button class="btn-3d btn-sm btn-purple" onclick="openEditCourseModal()">✏️ Edit Course</button>
      <button class="btn-3d btn-sm" onclick="singleForceScan('${slug}','${cid}')">🔄 Recheck Full Course</button>
      <button class="btn-3d btn-sm btn-amber" onclick="auditCourse('${slug}','${cid}')">🩺 Audit Links</button>
      <a class="btn-3d btn-sm btn-green" href="/api/export/${slug}/${cid}/tree?token=${AUTH_TOKEN}" target="_blank">📄 Tree TXT</a>
      <a class="btn-3d btn-sm btn-white" href="/api/export/${slug}/${cid}/flat?token=${AUTH_TOKEN}" target="_blank">📃 Flat TXT</a>
      <a class="btn-3d btn-sm btn-white" href="/api/export/${slug}/${cid}/m3u?token=${AUTH_TOKEN}" target="_blank">🎬 M3U</a>
      <a class="btn-3d btn-sm btn-white" href="/api/export/${slug}/${cid}/html?token=${AUTH_TOKEN}" target="_blank">🌐 HTML</a>
    </div>
    <h2 style="font-size:19px;font-weight:900">${c.title} <small style="color:var(--muted)">(${cid})</small></h2>
    <div class="grid-4" style="margin-top:10px;margin-bottom:8px">
      <div class="kpi-3d" style="padding:10px 12px"><div class="kpi-lbl">Subjects / Topics</div><div style="font-weight:900;font-size:17px">${st.subjects||0} / ${st.chapters||0}</div></div>
      <div class="kpi-3d" style="padding:10px 12px"><div class="kpi-lbl">Videos / PDFs</div><div style="font-weight:900;font-size:17px">${st.videos||0}V / ${st.pdfs||0}P</div></div>
      <div class="kpi-3d" style="padding:10px 12px"><div class="kpi-lbl">Uploaded (Part 2)</div><div style="font-weight:900;font-size:17px;color:var(--green)">${upCnt} / ${st.classes||0}</div></div>
      <div class="kpi-3d" style="padding:10px 12px"><div class="kpi-lbl">Mode & Priority</div><div style="font-weight:900;font-size:15px">${(c.scan_mode||'off').toUpperCase()} • P${c.priority||3}</div></div>
    </div>
    <div id="auditOutputBox"></div>
  `;
}

function renderMirrorStage() {
  const c = MIRROR_DATA.course, slug = c.server_slug, cid = c.course_id;
  const skips = c.skips || {}, rules = c.custom_rules || {}, subTopics = rules.subject_topics || {}, upMap = MIRROR_DATA.uploaded_map || {};
  const bc = document.getElementById("mirrorBreadcrumb"), body = document.getElementById("mirrorStageBox");

  if (!c.tree || !(c.tree.subjects || []).length) {
    bc.innerHTML = `<b>No Subjects Saved Yet</b>`;
    body.innerHTML = `<div class="app-row"><span>Upar <b>🔄 Recheck Full Course</b> dabao — har Subject, Topic & Class turant MongoDB mein save honge!</span></div>`;
    return;
  }

  const subs = c.tree.subjects;

  if (MIRROR_SUB_IDX === null) {
    bc.innerHTML = `<button class="btn-3d btn-sm" onclick="MIRROR_TAB='subjects';renderMirrorStage()">📚 Subjects (${subs.length})</button>
                    <button class="btn-3d btn-sm btn-white" onclick="MIRROR_TAB='settings';renderMirrorStage()">⚙️ Channels, Modes & Forum Topics</button>`;

    if (MIRROR_TAB === "settings") {
      const sm = c.scan_mode || (c.daily_scan ? "daily" : "off");
      body.innerHTML = `
        <div class="grid-2">
          <div>
            <label class="flbl">Scan Mode</label><select id="mScanMode"><option value="daily" ${sm==='daily'?'selected':''}>🔄 Daily</option><option value="one_time" ${sm==='one_time'?'selected':''}>1️⃣ One-Time</option><option value="off" ${sm==='off'?'selected':''}>⏸️ Off</option></select>
            <label class="flbl">Priority</label><select id="mPrio"><option value="1" ${c.priority==1?'selected':''}>P1 Top</option><option value="2" ${c.priority==2?'selected':''}>P2 High</option><option value="3" ${c.priority==3?'selected':''}>P3 Normal</option><option value="4" ${c.priority==4?'selected':''}>P4 Low</option></select>
            <label style="display:flex;align-items:center;gap:6px;font-weight:700;font-size:13px"><input type="checkbox" id="mWatch" style="width:auto;margin:0" ${c.watchlist?'checked':''}> 🔔 VIP Watchlist</label>
          </div>
          <div>
            <label class="flbl">Media Channel / Forum Group ID</label><input id="mMediaCh" value="${rules.media_channel_id||''}">
            <label class="flbl">Thumbnail Channel ID</label><input id="mThumbCh" value="${rules.thumb_channel_id||''}">
            <label class="flbl">Quality Override</label><select id="mQual"><option value="">Global</option><option value="best" ${rules.quality==='best'?'selected':''}>Best</option><option value="1080" ${rules.quality==='1080'?'selected':''}>1080p</option><option value="720" ${rules.quality==='720'?'selected':''}>720p</option><option value="480" ${rules.quality==='480'?'selected':''}>480p</option><option value="360" ${rules.quality==='360'?'selected':''}>360p</option></select>
          </div>
        </div>
        <div class="btn-row">
          <button class="btn-3d btn-green" onclick="saveMirrorCourseRules('${slug}','${cid}')">💾 Save Course Rules</button>
          <button class="btn-3d btn-red" onclick="toggleSkipItem('${slug}','${cid}','course','')">${skips.course?'↩️ Unskip Course':'⏭️ Skip Course'}</button>
        </div>`;
      return;
    }

    const sSkips = new Set(skips.subjects || []);
    body.innerHTML = subs.map((s, idx) => {
      let vCnt = 0, pCnt = 0;
      (s.chapters || []).forEach(ch => (ch.lessons || []).forEach(l => { if (l.video_url) vCnt++; pCnt += (l.pdfs || []).length; }));
      const isSkip = sSkips.has(String(s.id));
      return `<div class="app-row" style="${isSkip?'opacity:.5':''}">
        <div style="cursor:pointer;flex:1" onclick="MIRROR_SUB_IDX=${idx};MIRROR_CHAP_IDX=null;renderMirrorStage()">
          <div style="font-weight:900;font-size:14.5px">📚 ${s.title} ${isSkip?'<span class="badge b-red">SKIPPED</span>':''}</div>
          <div style="font-size:12px;color:var(--muted);font-weight:700;margin-top:3px">📂 ${(s.chapters||[]).length} Topics • 🎬 ${vCnt} Videos • 📑 ${pCnt} PDFs</div>
        </div>
        <div class="btn-row" style="margin:0">
          <input id="topicMap_${s.id}" value="${subTopics[String(s.id)]||''}" placeholder="Topic ID" style="width:92px;margin:0;padding:5px 7px;font-size:11px">
          <button class="btn-3d btn-sm btn-green" onclick="saveSubjectTopic('${slug}','${cid}','${s.id}')">📌</button>
          <button class="btn-3d btn-sm btn-amber" onclick="recheckNode('subject','${s.id}','','')">🔄 Recheck</button>
          <button class="btn-3d btn-sm btn-purple" onclick="openEditSubjectModal(${idx})">✏️</button>
          <button class="btn-3d btn-sm btn-white" onclick="toggleSkipItem('${slug}','${cid}','subjects','${s.id}')">${isSkip?'Unskip':'Skip'}</button>
          <button class="btn-3d btn-sm" onclick="MIRROR_SUB_IDX=${idx};MIRROR_CHAP_IDX=null;renderMirrorStage()">Open →</button>
        </div>
      </div>`;
    }).join("");
    return;
  }

  const curSub = subs[MIRROR_SUB_IDX];

  if (MIRROR_CHAP_IDX === null) {
    bc.innerHTML = `<button class="btn-3d btn-sm btn-white" onclick="MIRROR_SUB_IDX=null;renderMirrorStage()">📚 Subjects</button><span style="font-weight:900">› ${curSub.title}</span>`;
    const cSkips = new Set(skips.chapters || []);
    body.innerHTML = (curSub.chapters || []).map((ch, cidx) => {
      const les = ch.lessons || [], vCnt = les.filter(l => l.video_url).length, pCnt = les.reduce((a, l) => a + (l.pdfs || []).length, 0);
      const isSkip = cSkips.has(String(ch.id));
      return `<div class="app-row" style="${isSkip?'opacity:.5':''}">
        <div style="cursor:pointer;flex:1" onclick="MIRROR_CHAP_IDX=${cidx};MIRROR_TAB='videos';renderMirrorStage()">
          <div style="font-weight:900;font-size:14px">📂 ${ch.title} ${isSkip?'<span class="badge b-red">SKIPPED</span>':''}</div>
          <div style="font-size:12px;color:var(--muted);font-weight:700;margin-top:2px">🎬 ${vCnt} Videos • 📑 ${pCnt} PDFs (${les.length} Classes)</div>
        </div>
        <div class="btn-row" style="margin:0">
          <button class="btn-3d btn-sm btn-amber" onclick="recheckNode('chapter','${curSub.id}','${ch.id}','')">🔄 Recheck</button>
          <button class="btn-3d btn-sm btn-purple" onclick="openEditChapterModal(${MIRROR_SUB_IDX},${cidx})">✏️</button>
          <button class="btn-3d btn-sm btn-white" onclick="toggleSkipItem('${slug}','${cid}','chapters','${ch.id}')">${isSkip?'Unskip':'Skip'}</button>
          <button class="btn-3d btn-sm" onclick="MIRROR_CHAP_IDX=${cidx};MIRROR_TAB='videos';renderMirrorStage()">Open →</button>
        </div>
      </div>`;
    }).join("");
    return;
  }

  const curChap = curSub.chapters[MIRROR_CHAP_IDX];
  const lessons = curChap.lessons || [];
  const lSkips = new Set(skips.lessons || []), vSkips = new Set(skips.videos || []), pSkips = new Set(skips.pdfs || []);

  bc.innerHTML = `
    <button class="btn-3d btn-sm btn-white" onclick="MIRROR_SUB_IDX=null;MIRROR_CHAP_IDX=null;renderMirrorStage()">📚 Subjects</button>
    <button class="btn-3d btn-sm btn-white" onclick="MIRROR_CHAP_IDX=null;renderMirrorStage()">📂 ${curSub.title.slice(0,22)}</button>
    <span style="font-weight:900">› ${curChap.title}</span>
  `;

  const vidLessons = lessons.map((l, origIdx) => ({ l, origIdx }));
  const pdfItems = [];
  lessons.forEach((l, origIdx) => (l.pdfs || []).forEach((p, pi) => pdfItems.push({ les: l, origIdx, pdf: p, pi: pi + 1 })));

  let tabContent = "";
  if (MIRROR_TAB === "videos") {
    tabContent = vidLessons.length ? vidLessons.map(({ l, origIdx }, i) => {
      const lid = String(l.id), up = upMap[lid], isLS = lSkips.has(lid), isVS = vSkips.has(lid);
      return `<div class="app-row" style="${(isLS||isVS)?'opacity:.5':''}">
        <div style="flex:1">
          <div style="font-weight:900;font-size:13.5px">🎬 ${i+1}. ${l.title}</div>
          <div style="margin-top:4px">
            <span class="badge ${l.video_url?'b-blue':'b-amber'}">${l.video_url?'M3U8 Saved ✅':'No Video Link'}</span>
            <span class="badge b-gray">${(l.pdfs||[]).length} PDFs</span>
            <span class="badge ${up&&up.has_video?'b-green':'b-gray'}">${up&&up.has_video?'Uploaded':'Pending'}</span>
          </div>
        </div>
        <div class="btn-row" style="margin:0">
          ${l.video_url ? `<button class="btn-3d btn-sm" onclick="playHlsStream('${l.video_url.replace(/'/g,"\\'")}','${l.title.replace(/'/g,"\\'")}',0)">▶ Play</button>` : ''}
          <button class="btn-3d btn-sm btn-amber" onclick="recheckNode('lesson','${curSub.id}','${curChap.id}','${lid}')">🔄 Recheck</button>
          <button class="btn-3d btn-sm btn-purple" onclick="openEditLessonModal(${MIRROR_SUB_IDX},${MIRROR_CHAP_IDX},${origIdx})">✏️ Edit</button>
          <button class="btn-3d btn-sm btn-white" onclick="toggleSkipItem('${slug}','${cid}','lessons','${lid}')">${isLS?'Unskip':'Skip'}</button>
        </div>
      </div>`;
    }).join("") : `<div class="app-row">Is topic mein koi class nahi hai.</div>`;
  } else {
    tabContent = pdfItems.length ? pdfItems.map(item => {
      const lid = String(item.les.id), up = upMap[lid], isPS = pSkips.has(lid);
      return `<div class="app-row" style="${isPS?'opacity:.5':''}">
        <div style="flex:1">
          <div style="font-weight:900;font-size:13.5px">📄 ${item.pdf.title || item.les.title}</div>
          <div style="margin-top:4px"><span class="badge b-blue">PDF #${item.pi}</span> <span class="badge ${up&&up.pdf_count>0?'b-green':'b-gray'}">${up&&up.pdf_count>0?'Uploaded':'Pending'}</span></div>
        </div>
        <div class="btn-row" style="margin:0">
          <a class="btn-3d btn-sm btn-green" href="${item.pdf.url}" target="_blank">👁️ Open</a>
          <button class="btn-3d btn-sm btn-purple" onclick="openEditLessonModal(${MIRROR_SUB_IDX},${MIRROR_CHAP_IDX},${item.origIdx})">✏️ Edit</button>
          <button class="btn-3d btn-sm btn-white" onclick="toggleSkipItem('${slug}','${cid}','pdfs','${lid}')">${isPS?'Unskip':'Skip'}</button>
        </div>
      </div>`;
    }).join("") : `<div class="app-row">Is topic mein koi PDF nahi hai.</div>`;
  }

  body.innerHTML = `
    <div class="app-tabs">
      <button class="app-tab ${MIRROR_TAB==='videos'?'active':''}" onclick="MIRROR_TAB='videos';renderMirrorStage()">🎬 Classes & Videos (${vidLessons.length})</button>
      <button class="app-tab ${MIRROR_TAB==='pdfs'?'active':''}" onclick="MIRROR_TAB='pdfs';renderMirrorStage()">📑 Class Notes / PDFs (${pdfItems.length})</button>
    </div>
    ${tabContent}
  `;
}

// ================= GRANULAR RECHECK & FULL EDIT MODALS =================
async function recheckNode(level, sid, chid, lid) {
  const c = MIRROR_DATA.course;
  toast(`🔄 Rechecking ${level}... (instant save to DB)`);
  try {
    const res = await api(`/api/mirror/${c.server_slug}/${c.course_id}/recheck`, {
      method: "POST", body: { level, subject_id: sid, chapter_id: chid, lesson_id: lid, force_refresh: true }
    });
    toast(`✅ Recheck done! ${JSON.stringify(res.result).slice(0, 70)}`);
    await reloadActiveMirror();
  } catch (e) { toast("❌ " + e.message); }
}

function openEditModal(title, html) {
  document.getElementById("editModalTitle").textContent = title;
  document.getElementById("editModalBody").innerHTML = html;
  document.getElementById("editModal").style.display = "flex";
}
function closeEditModal() { document.getElementById("editModal").style.display = "none"; }

function openEditCourseModal() {
  const c = MIRROR_DATA.course;
  openEditModal("✏️ Edit Course Details", `
    <label class="flbl">Batch Title</label><input id="edTitle" value="${(c.title||'').replace(/"/g,'&quot;')}">
    <label class="flbl">Batch Thumbnail URL</label><input id="edThumb" value="${(c.thumbnail||'').replace(/"/g,'&quot;')}">
    <button class="btn-3d btn-green" onclick="submitNodeEdit('course',{title:document.getElementById('edTitle').value,thumbnail:document.getElementById('edThumb').value})">💾 Save Changes</button>
  `);
}

function openEditSubjectModal(sIdx) {
  const s = MIRROR_DATA.course.tree.subjects[sIdx];
  openEditModal("✏️ Edit Subject", `
    <label class="flbl">Subject Title</label><input id="edTitle" value="${(s.title||'').replace(/"/g,'&quot;')}">
    <label class="flbl">Thumbnail URL</label><input id="edThumb" value="${(s.thumbnail||'').replace(/"/g,'&quot;')}">
    <div class="btn-row">
      <button class="btn-3d btn-green" onclick="submitNodeEdit('subject',{subject_id:'${s.id}',title:document.getElementById('edTitle').value,thumbnail:document.getElementById('edThumb').value})">💾 Save</button>
      <button class="btn-3d btn-red" onclick="if(confirm('Delete Subject?')) submitNodeEdit('subject',{subject_id:'${s.id}',action:'delete'})">🗑️ Delete Subject</button>
    </div>
  `);
}

function openEditChapterModal(sIdx, cIdx) {
  const s = MIRROR_DATA.course.tree.subjects[sIdx], ch = s.chapters[cIdx];
  openEditModal("✏️ Edit Topic / Chapter", `
    <label class="flbl">Topic Title</label><input id="edTitle" value="${(ch.title||'').replace(/"/g,'&quot;')}">
    <div class="btn-row">
      <button class="btn-3d btn-green" onclick="submitNodeEdit('chapter',{subject_id:'${s.id}',chapter_id:'${ch.id}',title:document.getElementById('edTitle').value})">💾 Save</button>
      <button class="btn-3d btn-red" onclick="if(confirm('Delete Topic?')) submitNodeEdit('chapter',{subject_id:'${s.id}',chapter_id:'${ch.id}',action:'delete'})">🗑️ Delete Topic</button>
    </div>
  `);
}

function openEditLessonModal(sIdx, cIdx, lIdx) {
  const s = MIRROR_DATA.course.tree.subjects[sIdx], ch = s.chapters[cIdx], l = ch.lessons[lIdx];
  openEditModal("✏️ Edit Class / Video / PDFs", `
    <label class="flbl">Class Title</label><input id="edTitle" value="${(l.title||'').replace(/"/g,'&quot;')}">
    <label class="flbl">Video Playlist M3U8 URL</label><input id="edVideo" value="${(l.video_url||'').replace(/"/g,'&quot;')}">
    <label class="flbl">Thumbnail URL</label><input id="edThumb" value="${(l.thumbnail||'').replace(/"/g,'&quot;')}">
    <label class="flbl">PDFs JSON Array [{"title":"...","url":"..."}]</label>
    <textarea id="edPdfs">${JSON.stringify(l.pdfs || [], null, 2)}</textarea>
    <div class="btn-row">
      <button class="btn-3d btn-green" onclick="saveLessonEdit('${s.id}','${ch.id}','${l.id}')">💾 Save Class & Update TXT</button>
      <button class="btn-3d btn-red" onclick="if(confirm('Delete Class?')) submitNodeEdit('lesson',{subject_id:'${s.id}',chapter_id:'${ch.id}',lesson_id:'${l.id}',action:'delete'})">🗑️ Delete Class</button>
    </div>
  `);
}

async function saveLessonEdit(sid, chid, lid) {
  try {
    const pdfs = JSON.parse(document.getElementById("edPdfs").value || "[]");
    await submitNodeEdit("lesson", {
      subject_id: sid, chapter_id: chid, lesson_id: lid,
      title: document.getElementById("edTitle").value,
      video_url: document.getElementById("edVideo").value,
      thumbnail: document.getElementById("edThumb").value,
      pdfs,
    });
  } catch (e) { toast("❌ Invalid PDFs JSON: " + e.message); }
}

async function submitNodeEdit(level, payload) {
  const c = MIRROR_DATA.course;
  await api(`/api/mirror/${c.server_slug}/${c.course_id}/edit/${level}`, { method: "POST", body: payload });
  closeEditModal();
  toast("✅ Saved to MongoDB & TXT updated!");
  if (payload.action === "delete" && level === "subject") MIRROR_SUB_IDX = null;
  if (payload.action === "delete" && level === "chapter") MIRROR_CHAP_IDX = null;
  await reloadActiveMirror();
}

async function saveSubjectTopic(slug, cid, sid) {
  await api(`/api/mirror/${slug}/${cid}/subject-topic`, { method: "POST", body: { subject_id: sid, topic_thread_id: document.getElementById("topicMap_" + sid).value.trim() } });
  toast("📌 Forum Topic saved!");
  await reloadActiveMirror();
}

async function toggleSkipItem(slug, cid, scope, itemId) {
  await api(`/api/mirror/${slug}/${cid}/skip`, { method: "POST", body: { scope, item_id: itemId } });
  toast("✅ Skip updated!"); await reloadActiveMirror();
}

async function saveMirrorCourseRules(slug, cid) {
  const prevTopics = ((MIRROR_DATA.course.custom_rules || {}).subject_topics) || {};
  await api(`/api/mirror/${slug}/${cid}/rules`, { method: "POST", body: {
    scan_mode: document.getElementById("mScanMode").value, priority: parseInt(document.getElementById("mPrio").value), watchlist: document.getElementById("mWatch").checked,
    custom_rules: {
      media_channel_id: document.getElementById("mMediaCh").value ? parseInt(document.getElementById("mMediaCh").value) : null,
      thumb_channel_id: document.getElementById("mThumbCh").value ? parseInt(document.getElementById("mThumbCh").value) : null,
      quality: document.getElementById("mQual").value, subject_topics: prevTopics,
    }
  }});
  toast("✅ Course rules saved!"); await reloadActiveMirror();
}

async function singleForceScan(slug, cid) {
  await api("/api/courses/bulk-action", { method: "POST", body: { action: "force_scan", server_slug: slug, course_ids: [cid], force_refresh: true } });
  toast("🚀 Real-Time Course Scan started!");
}

async function auditCourse(slug, cid) {
  document.getElementById("auditOutputBox").innerHTML = `<span class="badge b-amber">Auditing links...</span>`;
  const a = (await api(`/api/audit/${slug}/${cid}`, { method: "POST" })).audit;
  document.getElementById("auditOutputBox").innerHTML = `<div class="console-3d" style="margin-top:8px">Checked: ${a.checked} | Broken: ${a.broken_count}\n${(a.broken||[]).map(b=>`[${b.status}] ${b.title} (${b.type}) -> ${b.url}`).join("\n") || "✅ All links healthy!"}</div>`;
}

function playHlsStream(url, title, seekSec = 0) {
  currentStreamUrl = url;
  const proxy = (MIRROR_DATA && MIRROR_DATA.cf_proxy) ? MIRROR_DATA.cf_proxy : "";
  const playUrl = proxy ? `${proxy}?url=${encodeURIComponent(url)}` : url;
  document.getElementById("playerTitle").textContent = title;
  document.getElementById("playerModal").style.display = "flex";
  const video = document.getElementById("hlsPlayer");
  if (hlsInstance) { hlsInstance.destroy(); hlsInstance = null; }
  if (Hls.isSupported()) {
    hlsInstance = new Hls(); hlsInstance.loadSource(playUrl); hlsInstance.attachMedia(video);
    hlsInstance.on(Hls.Events.MANIFEST_PARSED, (_, data) => {
      document.getElementById("hlsQualitySel").innerHTML = `<option value="-1">Auto</option>` + (data.levels || []).map((lv, i) => `<option value="${i}">${lv.height}p</option>`).join("");
      if (seekSec > 2) video.currentTime = seekSec;
      video.play().catch(()=>{});
    });
  } else { video.src = playUrl; if (seekSec > 2) video.currentTime = seekSec; video.play().catch(()=>{}); }
  video.ontimeupdate = () => { if (video.currentTime > 5) localStorage.setItem("rwa_v4_resume", JSON.stringify({ url, title, time: Math.floor(video.currentTime) })); };
}

function closePlayer() { if (hlsInstance) { hlsInstance.destroy(); hlsInstance = null; } document.getElementById("hlsPlayer").pause(); document.getElementById("playerModal").style.display = "none"; updateResumeBanner(); }

// ================= DAILY, TERMUX, CHANNELS, VAULT, ERRORS =================
async function loadDailyFolder() {
  const st = (await api("/api/settings")).settings;
  document.getElementById("dailyEnabledSel").value = String(st.daily_scan_enabled !== false);
  document.getElementById("dailyHour").value = st.daily_scan_hour ?? 2; document.getElementById("dailyMin").value = st.daily_scan_minute ?? 0;
  document.getElementById("dailyTimeLimit").value = st.daily_time_limit_min ?? 60; document.getElementById("recordedDays").value = st.recorded_inactive_days ?? 25; document.getElementById("delayMult").value = st.delay_multiplier ?? 1.0;
  const courses = (await api(`/api/courses?server_slug=${encodeURIComponent(getActiveServerSlug())}`)).courses;
  const active = courses.filter(c => (c.scan_mode === "daily" || c.scan_mode === "one_time" || c.daily_scan)).sort((a,b) => (a.priority||3) - (b.priority||3));
  document.getElementById("dailyQueueList").innerHTML = active.length ? active.map(c => `<div class="app-row"><span><span class="badge b-purple">P${c.priority||3}</span> <b>${c.title}</b></span><span class="badge ${c.scan_mode==='one_time'?'b-amber':'b-green'}">${(c.scan_mode||'daily').toUpperCase()}</span></div>`).join("") : `<small>No daily courses yet.</small>`;
  const dash = await api(`/api/dashboard?server_slug=${encodeURIComponent(getActiveServerSlug())}`);
  document.getElementById("dailyDiffsBox").innerHTML = (dash.recent_diffs || []).length ? dash.recent_diffs.map(df => `<div class="app-row"><div><b>${df.title}</b> <span class="badge b-green">+${df.new_count} New</span> <span class="badge b-amber">~${df.updated_count} Upd</span></div></div>`).join("") : `<small>No diffs yet.</small>`;
}
async function saveDailySettings() {
  await api("/api/settings", { method: "POST", body: { daily_scan_enabled: document.getElementById("dailyEnabledSel").value === "true", daily_scan_hour: parseInt(document.getElementById("dailyHour").value), daily_scan_minute: parseInt(document.getElementById("dailyMin").value), daily_time_limit_min: parseInt(document.getElementById("dailyTimeLimit").value || "0"), recorded_inactive_days: parseInt(document.getElementById("recordedDays").value), delay_multiplier: parseFloat(document.getElementById("delayMult").value) } });
  toast("✅ Daily rules saved!");
}
async function runDailyNow() { await api("/api/daily/run", { method: "POST" }); toast("⏰ Daily Auto-Scan started!"); }

async function loadTermuxFolder() {
  const res = await api("/api/termux/overview");
  document.getElementById("workersGrid").innerHTML = (res.workers || []).length ? res.workers.map(w => `
    <div class="kpi-3d">
      <div style="display:flex;justify-content:space-between;align-items:center"><b>📱 ${w.id}</b><span class="badge ${w.online?'b-green':'b-red'}">${w.online?'🟢 ONLINE':'🔴 OFFLINE'}</span></div>
      <div class="kpi-sub" style="margin:6px 0">🔋 ${w.battery_pct ?? 'N/A'}% • 💾 ${w.free_gb ?? 'N/A'} GB</div>
      <div style="font-size:12px;color:var(--muted);font-weight:700;margin-bottom:8px">${w.current_status || 'Idle'}</div>
      <div class="btn-row" style="margin:0"><button class="btn-3d btn-sm btn-white" onclick="sendWorkerCmd('${w.id}','clear_cache')">🧹 Cache</button><button class="btn-3d btn-sm btn-amber" onclick="sendWorkerCmd('${w.id}','pull_config')">🔄 Sync</button><button class="btn-3d btn-sm btn-red" onclick="sendWorkerCmd('${w.id}','restart')">🔁 Restart</button></div>
    </div>`).join("") : `<small>No Termux worker online.</small>`;
  document.getElementById("jobsTableBody").innerHTML = (res.jobs || []).map(j => { const p = j.progress || {}; return `<tr><td><code>${j.id}</code></td><td><b>${j.title}</b></td><td><span class="badge b-purple">${j.quality}</span></td><td><span class="badge ${j.status==='completed'?'b-green':j.status==='running'?'b-amber':'b-gray'}">${j.status}</span></td><td style="min-width:190px"><small><b>${p.stage||''}</b></small><div class="tube-bar"><div class="tube-fill" style="width:${p.pct||0}%"></div></div><small>DL: ${p.dl_speed||'0'} • UL: ${p.up_speed||'0'}</small></td><td class="btn-row" style="margin:0"><button class="btn-3d btn-sm btn-amber" onclick="ctrlJob('${j.id}',{pause:true})">⏸️</button><button class="btn-3d btn-sm btn-green" onclick="ctrlJob('${j.id}',{pause:false})">▶️</button><button class="btn-3d btn-sm btn-white" onclick="ctrlJob('${j.id}',{skip:true})">⏭️</button><button class="btn-3d btn-sm btn-red" onclick="ctrlJob('${j.id}',{cancel:true})">🛑</button></td></tr>`; }).join("");
}
async function ctrlJob(jid, body) { await api(`/api/termux/job/${jid}/control`, { method: "POST", body }); toast("✅ Sent!"); await loadTermuxFolder(); }
async function sendWorkerCmd(wid, cmd) { await api(`/api/termux/worker/${wid}/command`, { method: "POST", body: { cmd } }); toast(`📡 '${cmd}' sent`); }

async function loadChannelsFolder() {
  const st = (await api("/api/settings")).settings;
  document.getElementById("defMediaCh").value = st.default_media_channel || ""; document.getElementById("defThumbCh").value = st.default_thumb_channel || "";
  document.getElementById("announceCh").value = st.student_announce_channel || ""; document.getElementById("autoForumTopics").checked = st.auto_create_forum_topics !== false;
  document.getElementById("botPoolBox").value = (st.bot_pool || []).join("\n"); document.getElementById("globalQuality").value = st.quality || "best";
  document.getElementById("globalNumbering").value = st.numbering_mode || "course"; document.getElementById("speedLimitMbps").value = st.speed_limit_mbps || 0;
  document.getElementById("captionTplBox").value = st.caption_template || "";
}
async function saveChannelBotSettings() {
  const pId = v => v.trim() ? parseInt(v.trim()) : null;
  await api("/api/settings", { method: "POST", body: { default_media_channel: pId(document.getElementById("defMediaCh").value), default_thumb_channel: pId(document.getElementById("defThumbCh").value), student_announce_channel: pId(document.getElementById("announceCh").value), auto_create_forum_topics: document.getElementById("autoForumTopics").checked, bot_pool: document.getElementById("botPoolBox").value.split("\n").map(x => x.trim()).filter(Boolean), quality: document.getElementById("globalQuality").value, numbering_mode: document.getElementById("globalNumbering").value, speed_limit_mbps: parseFloat(document.getElementById("speedLimitMbps").value || "0"), caption_template: document.getElementById("captionTplBox").value } });
  toast("✅ Live synced!");
}

async function loadVaultFolder() {
  const slug = getActiveServerSlug();
  document.getElementById("portalApiEndpoints").textContent = `GET ${location.origin}/api/vault/${slug}/courses\nGET ${location.origin}/api/vault/${slug}/course/{course_id}\nGET ${location.origin}/health`;
  try {
    const res = await api("/api/staff");
    document.getElementById("staffListBox").innerHTML = (res.staff || []).map(u => `<div class="app-row"><span><b>${u.username}</b> <span class="badge b-blue">${u.role}</span></span>${u.username!=='admin'?`<button class="btn-3d btn-sm btn-red" onclick="delStaff('${u.username}')">Delete</button>`:''}</div>`).join("");
  } catch { document.getElementById("staffListBox").innerHTML = `<small>Superadmin required.</small>`; }
}
async function addStaffUser() { await api("/api/staff", { method: "POST", body: { username: document.getElementById("staffUser").value.trim(), password: document.getElementById("staffPass").value.trim(), role: document.getElementById("staffRole").value } }); toast("✅ Staff added!"); await loadVaultFolder(); }
async function delStaff(u) { await api(`/api/staff/${u}`, { method: "DELETE" }); await loadVaultFolder(); }
function downloadVaultZip() { window.open(`/api/vault/export-zip?server_slug=${getActiveServerSlug()}&token=${AUTH_TOKEN}`, "_blank"); }
async function downloadComboTxt() { const name = document.getElementById("comboName").value.trim() || "Combo"; const r = await api("/api/combos/download", { method: "POST", body: { name, items: JSON.parse(document.getElementById("comboItemsJson").value) } }); const a = document.createElement("a"); a.href = URL.createObjectURL(await r.blob()); a.download = `${name}.txt`; a.click(); }

async function loadErrorLogs() {
  const src = document.getElementById("errSourceFilter").value;
  const [eRes, dRes] = await Promise.all([api(`/api/errors?source=${src}&limit=80`), api(`/api/dashboard?server_slug=${encodeURIComponent(getActiveServerSlug())}`)]);
  document.getElementById("liveConsoleBox").textContent = (dRes.console || []).join("\n") || "Console ready...";
  LAST_ERRORS = eRes.errors || [];
  document.getElementById("errorLogsBox").innerHTML = LAST_ERRORS.length ? LAST_ERRORS.map((e, i) => `
    <div class="err-card">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
        <div><span class="badge b-red">${e.source}</span> ${e.server_slug?`<span class="badge b-blue">${e.server_slug}</span>`:''} <b>${e.message}</b></div>
        <button class="btn-3d btn-sm btn-white" onclick="copyOneError(${i})">📋 Copy</button>
      </div>
      <div style="font-family:monospace;font-size:11px;color:#7f1d1d;margin-top:4px;word-break:break-all">[${e.created_at}] ${e.details||''}</div>
    </div>`).join("") : `<div style="color:var(--green);font-weight:800">✅ Zero errors logged!</div>`;
}
function copyOneError(i) { const e = LAST_ERRORS[i]; if (e) copyText(`[${e.created_at}] [${e.source}] [${e.server_slug}] ${e.message}\n${e.details||''}`); }
function copyAllErrors() { copyText(LAST_ERRORS.map(e => `[${e.created_at}] [${e.source}] [${e.server_slug}] ${e.message} | ${e.details||''}`).join("\n")); }
async function clearAllErrors() { await api("/api/errors", { method: "DELETE" }); toast("🗑️ Cleared!"); await loadErrorLogs(); }
