import os
import json
import time
import asyncio
import psutil
from fastapi import FastAPI, Request, HTTPException, UploadFile, File, Depends
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

from config import EXPORT_TMP_DIR
from db import (
    get_settings,
    update_setting,
    add_saved_channel_pair,
    list_servers,
    get_server,
    upsert_server,
    delete_server,
    get_scanned_course,
    list_scanned_courses,
    update_course_meta,
    toggle_granular_skip,
    get_uploaded_course,
    get_uploaded_lesson_map,
    set_course_channels,
    enqueue_termux_job,
    list_termux_jobs,
    update_job_control,
    list_workers,
    send_worker_command,
    get_error_logs,
    clear_error_logs,
    get_recent_diffs,
    verify_staff_login,
    create_staff_user,
    list_staff_users,
    delete_staff_user,
    create_magic_token,
    verify_magic_token,
    save_combo_batch,
    list_combo_batches,
    get_full_dashboard_stats,
    log_error,
)
from server_engine import (
    build_server_template_json,
    normalize_uploaded_server_json,
    test_server_connection,
    test_all_proxies,
    audit_course_links,
)
from exporters import (
    safe_filename,
    build_m3u_playlist,
    build_offline_html,
    build_combo_txt,
    export_bulk_txt_zip,
    export_dual_vault_zip,
)
from scanner import (
    LIVE_CONSOLE,
    SCAN_STATE,
    sync_server_batch_list,
    run_batch_force_scan,
    run_daily_auto_scan_all,
    console_log,
)

app = FastAPI(title="RWA Hybrid Pro Control Center")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# Callback hook set by main.py so web triggers can notify Telegram admins
BOT_NOTIFY_FN = None


async def require_auth(request: Request):
    tok = request.headers.get("X-Auth-Token") or request.query_params.get("token")
    if not tok:
        raise HTTPException(status_code=401, detail="Login required")
    user = await verify_magic_token(tok)
    if not user:
        raise HTTPException(status_code=401, detail="Session expired")
    return user


async def require_superadmin(user=Depends(require_auth)):
    if user.get("role") != "superadmin":
        raise HTTPException(status_code=403, detail="Superadmin permission required")
    return user


# ================= HEALTH & FRONTEND =================
@app.get("/health")
async def health_check():
    return {"ok": True, "status": "alive", "ts": int(time.time())}


@app.get("/", response_class=HTMLResponse)
async def serve_index():
    with open(os.path.join(STATIC_DIR, "index.html"), "r", encoding="utf-8") as f:
        return HTMLResponse(f.read())


# ================= AUTH (PIN / STAFF / MAGIC TOKEN) =================
@app.post("/api/auth/login")
async def api_login(payload: dict):
    username = payload.get("username", "admin")
    password = payload.get("password", "")
    user = await verify_staff_login(username, password)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid username or PIN")
    token = await create_magic_token(user["username"], user["role"], ttl_sec=86400)
    return {"ok": True, "token": token, "user": user}


@app.get("/api/auth/verify")
async def api_verify(user=Depends(require_auth)):
    return {"ok": True, "user": user}


# ================= FOLDER 1: DASHBOARD =================
@app.get("/api/dashboard")
async def api_dashboard(server_slug: str = "ALL", user=Depends(require_auth)):
    t0 = time.monotonic()
    stats = await get_full_dashboard_stats(server_slug)
    ping_ms = int((time.monotonic() - t0) * 1000)
    mem = psutil.virtual_memory()
    return {
        "ok": True,
        "ping_ms": ping_ms,
        "render": {"cpu_pct": psutil.cpu_percent(interval=0.05), "ram_pct": mem.percent},
        "stats": stats,
        "scan_state": SCAN_STATE,
        "console": list(LIVE_CONSOLE)[-45:],
        "recent_diffs": await get_recent_diffs(12),
    }


# ================= FOLDER 2: MULTI-SERVER MANAGER =================
@app.get("/api/servers")
async def api_list_servers(user=Depends(require_auth)):
    return {"ok": True, "servers": await list_servers()}


@app.get("/api/servers/template")
async def api_server_template():
    """Download ready-made JSON format template for adding any new server."""
    tpl = build_server_template_json()
    return JSONResponse(
        content=tpl,
        headers={"Content-Disposition": 'attachment; filename="server_config_template.json"'},
    )


@app.post("/api/servers")
async def api_save_server(payload: dict, user=Depends(require_superadmin)):
    try:
        cleaned = normalize_uploaded_server_json(payload)
        saved = await upsert_server(cleaned)
        console_log(f"Server saved/updated: {saved['name']} ({saved['slug']})")
        return {"ok": True, "server": saved}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/servers/upload-json")
async def api_upload_server_json(file: UploadFile = File(...), user=Depends(require_superadmin)):
    """Uploads JSON config file in template format, auto-reads and saves server."""
    try:
        raw_bytes = await file.read()
        data = json.loads(raw_bytes.decode("utf-8"))
        # Supports single server object or list of server objects
        saved_list = []
        if isinstance(data, list):
            for item in data:
                saved_list.append(await upsert_server(normalize_uploaded_server_json(item)))
        else:
            saved_list.append(await upsert_server(normalize_uploaded_server_json(data)))
        return {"ok": True, "count": len(saved_list), "servers": saved_list}
    except Exception as e:
        await log_error("WEB", f"Server JSON upload failed: {e}")
        raise HTTPException(status_code=400, detail=f"Invalid JSON format: {e}")


@app.delete("/api/servers/{slug}")
async def api_delete_server(slug: str, user=Depends(require_superadmin)):
    ok = await delete_server(slug)
    return {"ok": ok}


@app.post("/api/servers/{slug}/test")
async def api_test_server(slug: str, user=Depends(require_auth)):
    srv = await get_server(slug)
    if not srv:
        raise HTTPException(status_code=404, detail="Server not found")
    res = await test_server_connection(srv)
    return {"ok": True, "result": res}


@app.post("/api/servers/{slug}/sync")
async def api_sync_server(slug: str, user=Depends(require_auth)):
    res = await sync_server_batch_list(slug)
    return {"ok": True, "result": res}


@app.post("/api/proxies/test")
async def api_test_proxies(user=Depends(require_auth)):
    res = await test_all_proxies()
    return {"ok": True, "proxies": res}


# ================= FOLDER 3: COURSES & BULK FORCE SCAN =================
@app.get("/api/courses")
async def api_courses(server_slug: str = "rwa_main", only_scanned: bool = False, user=Depends(require_auth)):
    docs = await list_scanned_courses(server_slug, only_scanned=only_scanned)
    # Attach Part 2 uploaded counts
    out = []
    for d in docs:
        up_map = await get_uploaded_lesson_map(d["server_slug"], d["course_id"])
        d["uploaded_classes"] = len(up_map)
        out.append(d)
    return {"ok": True, "courses": out}


@app.post("/api/courses/bulk-action")
async def api_courses_bulk(payload: dict, user=Depends(require_auth)):
    action = payload.get("action")
    server_slug = payload.get("server_slug", "rwa_main")
    course_ids = [str(x) for x in (payload.get("course_ids") or [])]
    if not course_ids:
        raise HTTPException(status_code=400, detail="Select at least 1 course")

    if action == "force_scan":
        if SCAN_STATE["running"]:
            raise HTTPException(status_code=409, detail="Scan already running")
        asyncio.create_task(
            run_batch_force_scan(
                server_slug,
                course_ids,
                force_refresh_links=bool(payload.get("force_refresh", False)),
                mode="force",
                bot_notify_cb=BOT_NOTIFY_FN,
            )
        )
        return {"ok": True, "message": f"Force scan started for {len(course_ids)} courses"}

    if action == "daily_on":
        for cid in course_ids:
            await update_course_meta(server_slug, cid, {"daily_scan": True})
        return {"ok": True, "message": f"Added {len(course_ids)} courses to Daily Scan"}

    if action == "daily_off":
        for cid in course_ids:
            await update_course_meta(server_slug, cid, {"daily_scan": False})
        return {"ok": True, "message": f"Removed {len(course_ids)} courses from Daily Scan"}

    if action == "mark_recorded":
        for cid in course_ids:
            await update_course_meta(server_slug, cid, {"batch_status": "recorded", "daily_scan": False})
        return {"ok": True, "message": "Marked as Recorded"}

    if action == "mark_live":
        for cid in course_ids:
            await update_course_meta(server_slug, cid, {"batch_status": "live"})
        return {"ok": True, "message": "Marked as Live"}

    if action == "set_priority":
        prio = int(payload.get("priority", 3))
        for cid in course_ids:
            await update_course_meta(server_slug, cid, {"priority": prio})
        return {"ok": True, "message": f"Priority set to P{prio}"}

    if action == "queue_termux":
        quality = payload.get("quality", "best")
        cfilter = payload.get("content_filter", "both")
        jids = []
        for cid in course_ids:
            doc = await get_scanned_course(server_slug, cid)
            if doc and doc.get("is_scanned"):
                jids.append(await enqueue_termux_job(server_slug, cid, doc["title"], "upload_course", quality, cfilter))
        return {"ok": True, "message": f"Queued {len(jids)} courses for Termux ({quality})", "job_ids": jids}

    raise HTTPException(status_code=400, detail="Unknown action")


@app.post("/api/courses/stop-scan")
async def api_stop_scan(user=Depends(require_auth)):
    SCAN_STATE["stop_requested"] = True
    return {"ok": True}


@app.post("/api/courses/bulk-txt-zip")
async def api_bulk_txt_zip(payload: dict, user=Depends(require_auth)):
    server_slug = payload.get("server_slug", "rwa_main")
    course_ids = [str(x) for x in (payload.get("course_ids") or [])]
    fmt = payload.get("format", "tree")
    pairs = [(server_slug, cid) for cid in course_ids]
    zpath = await export_bulk_txt_zip(pairs, fmt=fmt)
    return FileResponse(zpath, filename=os.path.basename(zpath))


# ================= FOLDER 4: COURSE MIRROR & GRANULAR SKIP/RECHECK =================
@app.get("/api/mirror/{server_slug}/{course_id}")
async def api_course_mirror(server_slug: str, course_id: str, user=Depends(require_auth)):
    doc = await get_scanned_course(server_slug, course_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Course not found")
    up_map = await get_uploaded_lesson_map(server_slug, course_id)
    st = await get_settings()
    workers = st.get("cf_worker_urls") or []
    return {
        "ok": True,
        "course": doc,
        "uploaded_map": up_map,
        "cf_proxy": workers[0] if (st.get("use_cf_worker") and workers) else "",
    }


@app.post("/api/mirror/{server_slug}/{course_id}/skip")
async def api_granular_skip(server_slug: str, course_id: str, payload: dict, user=Depends(require_auth)):
    skips = await toggle_granular_skip(server_slug, course_id, payload.get("scope", ""), payload.get("item_id"))
    return {"ok": True, "skips": skips}


@app.post("/api/mirror/{server_slug}/{course_id}/rules")
async def api_course_rules(server_slug: str, course_id: str, payload: dict, user=Depends(require_auth)):
    updates = {}
    for k in ("priority", "daily_scan", "watchlist", "batch_status", "custom_rules"):
        if k in payload:
            updates[k] = payload[k]
    await update_course_meta(server_slug, course_id, updates)
    rules = payload.get("custom_rules") or {}
    if rules.get("media_channel_id") and rules.get("thumb_channel_id"):
        doc = await get_scanned_course(server_slug, course_id)
        await set_course_channels(
            server_slug,
            course_id,
            (doc or {}).get("title", course_id),
            int(rules["media_channel_id"]),
            int(rules["thumb_channel_id"]),
        )
    return {"ok": True}


@app.get("/api/export/{server_slug}/{course_id}/{fmt}")
async def api_export_course(server_slug: str, course_id: str, fmt: str, user=Depends(require_auth)):
    doc = await get_scanned_course(server_slug, course_id)
    if not doc or not doc.get("tree"):
        raise HTTPException(status_code=404, detail="Course not scanned yet")
    fname = f"{server_slug}_{safe_filename(doc['title'])}_{course_id}"
    if fmt == "tree":
        return PlainTextResponse(doc.get("txt_tree", ""), headers={"Content-Disposition": f'attachment; filename="{fname}_tree.txt"'})
    if fmt == "flat":
        return PlainTextResponse(doc.get("txt_flat", ""), headers={"Content-Disposition": f'attachment; filename="{fname}_flat.txt"'})
    if fmt == "m3u":
        return PlainTextResponse(build_m3u_playlist(doc["tree"]), headers={"Content-Disposition": f'attachment; filename="{fname}.m3u"'})
    if fmt == "html":
        srv = await get_server(server_slug)
        return HTMLResponse(build_offline_html(doc["tree"], (srv or {}).get("name", server_slug)), headers={"Content-Disposition": f'attachment; filename="{fname}.html"'})
    if fmt == "json":
        return JSONResponse(doc["tree"], headers={"Content-Disposition": f'attachment; filename="{fname}.json"'})
    raise HTTPException(status_code=400, detail="Unknown format")


@app.post("/api/audit/{server_slug}/{course_id}")
async def api_audit_course(server_slug: str, course_id: str, user=Depends(require_auth)):
    doc = await get_scanned_course(server_slug, course_id)
    if not doc or not doc.get("tree"):
        raise HTTPException(status_code=404, detail="Course not scanned")
    res = await audit_course_links(server_slug, doc["tree"])
    return {"ok": True, "audit": res}


# ================= FOLDER 5: DAILY AUTO-SCANNER =================
@app.post("/api/daily/run")
async def api_daily_run(user=Depends(require_auth)):
    if SCAN_STATE["running"]:
        raise HTTPException(status_code=409, detail="Scan already running")
    asyncio.create_task(run_daily_auto_scan_all(BOT_NOTIFY_FN))
    return {"ok": True, "message": "Daily Auto-Scan started across all enabled servers"}


# ================= FOLDER 6: TERMUX WORKERS & QUEUE =================
@app.get("/api/termux/overview")
async def api_termux_overview(user=Depends(require_auth)):
    return {
        "ok": True,
        "workers": await list_workers(),
        "jobs": await list_termux_jobs(30),
    }


@app.post("/api/termux/job/{job_id}/control")
async def api_job_control(job_id: str, payload: dict, user=Depends(require_auth)):
    for k in ("pause", "skip", "cancel", "quality_override"):
        if k in payload:
            await update_job_control(job_id, k, payload[k])
    return {"ok": True}


@app.post("/api/termux/worker/{worker_id}/command")
async def api_worker_cmd(worker_id: str, payload: dict, user=Depends(require_auth)):
    await send_worker_command(worker_id, payload.get("cmd", ""), payload.get("payload") or {})
    return {"ok": True}


@app.post("/api/termux/special-job")
async def api_special_termux_job(payload: dict, user=Depends(require_auth)):
    """Triggers Zero-Download Clone or Channel Integrity Sync on Termux."""
    jid = await enqueue_termux_job(
        payload.get("server_slug", "rwa_main"),
        payload.get("course_id", ""),
        payload.get("title", "Special Job"),
        job_type=payload.get("job_type", "verify_channel"),
        extra=payload.get("extra") or {},
    )
    return {"ok": True, "job_id": jid}


# ================= FOLDER 7 & 8: SETTINGS, CHANNELS, COMBO, STAFF, VAULT =================
@app.get("/api/settings")
async def api_get_settings(user=Depends(require_auth)):
    st = await get_settings()
    st.pop("_id", None)
    return {"ok": True, "settings": st}


@app.post("/api/settings")
async def api_update_settings(payload: dict, user=Depends(require_superadmin)):
    for k, v in payload.items():
        if k != "_id":
            await update_setting(k, v)
    return {"ok": True}


@app.post("/api/channels/save-pair")
async def api_save_ch_pair(payload: dict, user=Depends(require_superadmin)):
    await add_saved_channel_pair(payload["name"], int(payload["media_id"]), int(payload["thumb_id"]))
    return {"ok": True}


@app.get("/api/vault/export-zip")
async def api_vault_zip(server_slug: str = "ALL", user=Depends(require_auth)):
    zpath = await export_dual_vault_zip(None if server_slug == "ALL" else server_slug)
    return FileResponse(zpath, filename=os.path.basename(zpath))


@app.get("/api/combos")
async def api_combos(user=Depends(require_auth)):
    return {"ok": True, "combos": await list_combo_batches()}


@app.post("/api/combos")
async def api_create_combo(payload: dict, user=Depends(require_auth)):
    cid = await save_combo_batch(payload.get("name", "Custom Combo"), payload.get("items") or [])
    return {"ok": True, "combo_id": cid}


@app.post("/api/combos/download")
async def api_download_combo(payload: dict, user=Depends(require_auth)):
    txt = await build_combo_txt(payload.get("name", "Combo"), payload.get("items") or [])
    return PlainTextResponse(txt, headers={"Content-Disposition": 'attachment; filename="custom_combo.txt"'})


@app.get("/api/staff")
async def api_staff_list(user=Depends(require_superadmin)):
    return {"ok": True, "staff": await list_staff_users()}


@app.post("/api/staff")
async def api_staff_add(payload: dict, user=Depends(require_superadmin)):
    await create_staff_user(payload["username"], payload["password"], payload.get("role", "operator"))
    return {"ok": True}


@app.delete("/api/staff/{username}")
async def api_staff_del(username: str, user=Depends(require_superadmin)):
    ok = await delete_staff_user(username)
    return {"ok": ok}


# ================= FOLDER 9: ERROR LOGS =================
@app.get("/api/errors")
async def api_errors(source: str = "ALL", limit: int = 80, user=Depends(require_auth)):
    return {"ok": True, "errors": await get_error_logs(source, limit)}


@app.delete("/api/errors")
async def api_clear_errors(user=Depends(require_superadmin)):
    await clear_error_logs()
    return {"ok": True}


# ================= DIRECT PORTAL PUBLIC READ API (/api/vault/...) =================
@app.get("/api/vault/{server_slug}/courses")
async def public_portal_courses(server_slug: str):
    docs = await list_scanned_courses(server_slug, only_scanned=True)
    return {
        "ok": True,
        "server": server_slug,
        "courses": [
            {
                "id": d["course_id"],
                "title": d["title"],
                "thumbnail": d.get("thumbnail", ""),
                "status": d.get("batch_status", "live"),
                "stats": d.get("stats", {}),
            }
            for d in docs
        ],
    }


@app.get("/api/vault/{server_slug}/course/{course_id}")
async def public_portal_course_detail(server_slug: str, course_id: str):
    doc = await get_scanned_course(server_slug, course_id)
    if not doc or not doc.get("tree"):
        raise HTTPException(status_code=404, detail="Not found")
    return {"ok": True, "course": doc["tree"], "stats": doc.get("stats", {})}
