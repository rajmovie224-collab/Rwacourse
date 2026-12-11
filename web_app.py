import os
import json
import time
import asyncio
import psutil
from fastapi import FastAPI, Request, HTTPException, UploadFile, File, Depends
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

from db import (
    get_settings, update_setting, list_servers, get_server, upsert_server, delete_server,
    get_scanned_course, list_scanned_courses, update_course_meta, edit_mirror_node,
    set_subject_topic_mapping, toggle_granular_skip, get_uploaded_lesson_map,
    set_course_channels, enqueue_termux_job, list_termux_jobs, update_job_control,
    list_workers, send_worker_command, get_error_logs, clear_error_logs, get_recent_diffs,
    verify_staff_login, create_staff_user, list_staff_users, delete_staff_user,
    create_magic_token, verify_magic_token, get_full_dashboard_stats,
    import_legacy_mongo_data, log_error,
)
from server_engine import (
    build_server_template_json, normalize_uploaded_server_json,
    test_server_connection, test_all_proxies, audit_course_links,
)
from exporters import (
    safe_filename, build_tree_and_flat_txt, build_m3u_playlist,
    build_offline_html, build_combo_txt, export_bulk_txt_zip, export_dual_vault_zip,
)
from scanner import (
    LIVE_CONSOLE, SCAN_STATE, sync_server_batch_list, run_batch_force_scan,
    run_daily_auto_scan_all, recheck_single_subject, recheck_single_chapter,
    recheck_single_lesson, console_log,
)

app = FastAPI(title="RWA Hybrid Pro v4 Control Center")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
BOT_NOTIFY_FN = None


@app.exception_handler(Exception)
async def global_crash_shield(request: Request, exc: Exception):
    await log_error("WEB", f"Unhandled web exception on {request.url.path}: {exc}")
    return JSONResponse(status_code=500, content={"ok": False, "detail": str(exc)})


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


@app.get("/health")
async def health():
    return {"ok": True, "status": "alive", "ts": int(time.time())}


@app.get("/", response_class=HTMLResponse)
async def index_page():
    with open(os.path.join(STATIC_DIR, "index.html"), "r", encoding="utf-8") as f:
        return HTMLResponse(f.read())


@app.post("/api/auth/login")
async def api_login(payload: dict):
    user = await verify_staff_login(payload.get("username", "admin"), payload.get("password", ""))
    if not user:
        raise HTTPException(status_code=401, detail="Invalid username or PIN")
    token = await create_magic_token(user["username"], user["role"], ttl_sec=86400 * 7)
    return {"ok": True, "token": token, "user": user}


@app.get("/api/auth/verify")
async def api_verify(user=Depends(require_auth)):
    return {"ok": True, "user": user}


@app.get("/api/dashboard")
async def api_dashboard(server_slug: str = "ALL", user=Depends(require_auth)):
    t0 = time.monotonic()
    stats = await get_full_dashboard_stats(server_slug)
    ping_ms = int((time.monotonic() - t0) * 1000)
    mem = psutil.virtual_memory()
    return {
        "ok": True, "ping_ms": ping_ms,
        "render": {"cpu_pct": psutil.cpu_percent(interval=0.05), "ram_pct": mem.percent},
        "stats": stats, "scan_state": SCAN_STATE,
        "console": list(LIVE_CONSOLE)[-45:], "recent_diffs": await get_recent_diffs(12),
    }


@app.post("/api/vault/import-legacy")
async def api_import_legacy(payload: dict = None, user=Depends(require_auth)):
    slug = (payload or {}).get("server_slug", "rwa_main")
    res = await import_legacy_mongo_data(slug)
    console_log(f"📥 Legacy Import: P1={res['imported_part1']}, P2={res['imported_part2']} ({res['scanned_dbs']})")
    return {"ok": True, "result": res}


@app.get("/api/servers")
async def api_servers(user=Depends(require_auth)):
    return {"ok": True, "servers": await list_servers()}


@app.get("/api/servers/template")
async def api_server_tpl():
    return JSONResponse(content=build_server_template_json(), headers={"Content-Disposition": 'attachment; filename="server_config_template.json"'})


@app.post("/api/servers")
async def api_save_server(payload: dict, user=Depends(require_superadmin)):
    try:
        saved = await upsert_server(normalize_uploaded_server_json(payload))
        return {"ok": True, "server": saved}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/servers/upload-json")
async def api_upload_srv_json(file: UploadFile = File(...), user=Depends(require_superadmin)):
    try:
        data = json.loads((await file.read()).decode("utf-8"))
        saved = [await upsert_server(normalize_uploaded_server_json(x)) for x in (data if isinstance(data, list) else [data])]
        return {"ok": True, "count": len(saved), "servers": saved}
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid JSON: {e}")


@app.delete("/api/servers/{slug}")
async def api_del_server(slug: str, user=Depends(require_superadmin)):
    return {"ok": await delete_server(slug)}


@app.post("/api/servers/{slug}/test")
async def api_test_srv(slug: str, user=Depends(require_auth)):
    srv = await get_server(slug)
    if not srv:
        raise HTTPException(status_code=404, detail="Server not found")
    return {"ok": True, "result": await test_server_connection(srv)}


@app.post("/api/servers/{slug}/sync")
async def api_sync_srv(slug: str, user=Depends(require_auth)):
    return {"ok": True, "result": await sync_server_batch_list(slug)}


@app.post("/api/proxies/test")
async def api_test_proxies(user=Depends(require_auth)):
    return {"ok": True, "proxies": await test_all_proxies()}


@app.get("/api/courses")
async def api_courses(server_slug: str = "rwa_main", only_scanned: bool = False, user=Depends(require_auth)):
    docs = await list_scanned_courses(server_slug, only_scanned=only_scanned)
    out = []
    for d in docs:
        d["uploaded_classes"] = len(await get_uploaded_lesson_map(d["server_slug"], d["course_id"]))
        out.append(d)
    return {"ok": True, "courses": out}


@app.post("/api/courses/bulk-action")
async def api_courses_bulk(payload: dict, user=Depends(require_auth)):
    action = payload.get("action")
    slug = payload.get("server_slug", "rwa_main")
    cids = [str(x) for x in (payload.get("course_ids") or [])]
    if not cids:
        raise HTTPException(status_code=400, detail="Select at least 1 course")

    if action == "force_scan":
        if SCAN_STATE["running"]:
            raise HTTPException(status_code=409, detail="Scan already running")
        asyncio.create_task(run_batch_force_scan(slug, cids, bool(payload.get("force_refresh", False)), "force", 0, BOT_NOTIFY_FN))
        return {"ok": True, "message": f"Real-Time Scan started ({len(cids)} courses)"}

    if action in ("mode_daily", "mode_one_time", "mode_off"):
        mode_val = action.replace("mode_", "")
        for cid in cids:
            await update_course_meta(slug, cid, {"scan_mode": mode_val})
        return {"ok": True, "message": f"Updated {len(cids)} courses to '{mode_val.upper()}'"}

    if action == "mark_recorded":
        for cid in cids:
            await update_course_meta(slug, cid, {"batch_status": "recorded", "scan_mode": "off"})
        return {"ok": True, "message": "Marked as Recorded"}

    if action == "mark_live":
        for cid in cids:
            await update_course_meta(slug, cid, {"batch_status": "live"})
        return {"ok": True, "message": "Marked as Live"}

    if action == "set_priority":
        for cid in cids:
            await update_course_meta(slug, cid, {"priority": int(payload.get("priority", 3))})
        return {"ok": True, "message": "Priority updated"}

    if action == "queue_termux":
        q, cf = payload.get("quality", "best"), payload.get("content_filter", "both")
        jids = []
        for cid in cids:
            doc = await get_scanned_course(slug, cid)
            if doc and doc.get("is_scanned"):
                jids.append(await enqueue_termux_job(slug, cid, doc["title"], "upload_course", q, cf))
        return {"ok": True, "message": f"Queued {len(jids)} courses for Termux ({q})", "job_ids": jids}

    raise HTTPException(status_code=400, detail="Unknown action")


@app.post("/api/courses/stop-scan")
async def api_stop_scan(user=Depends(require_auth)):
    SCAN_STATE["stop_requested"] = True
    return {"ok": True}


@app.post("/api/courses/bulk-txt-zip")
async def api_bulk_txt(payload: dict, user=Depends(require_auth)):
    slug = payload.get("server_slug", "rwa_main")
    cids = [str(x) for x in (payload.get("course_ids") or [])]
    zpath = await export_bulk_txt_zip([(slug, cid) for cid in cids], fmt=payload.get("format", "tree"))
    return FileResponse(zpath, filename=os.path.basename(zpath))


@app.get("/api/mirror/{server_slug}/{course_id}")
async def api_mirror(server_slug: str, course_id: str, user=Depends(require_auth)):
    doc = await get_scanned_course(server_slug, course_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Course not found")
    up_map = await get_uploaded_lesson_map(server_slug, course_id)
    st = await get_settings()
    workers = st.get("cf_worker_urls") or []
    return {"ok": True, "course": doc, "uploaded_map": up_map, "cf_proxy": workers[0] if (st.get("use_cf_worker") and workers) else ""}


@app.post("/api/mirror/{server_slug}/{course_id}/edit/{level}")
async def api_mirror_edit(server_slug: str, course_id: str, level: str, payload: dict, user=Depends(require_auth)):
    return {"ok": True, "stats": await edit_mirror_node(server_slug, course_id, level, payload)}


@app.post("/api/mirror/{server_slug}/{course_id}/recheck")
async def api_mirror_recheck(server_slug: str, course_id: str, payload: dict, user=Depends(require_auth)):
    level = payload.get("level")
    if level == "subject":
        return {"ok": True, "result": await recheck_single_subject(server_slug, course_id, str(payload["subject_id"]), bool(payload.get("force_refresh", True)))}
    if level == "chapter":
        return {"ok": True, "result": await recheck_single_chapter(server_slug, course_id, str(payload["subject_id"]), str(payload["chapter_id"]), bool(payload.get("force_refresh", True)))}
    if level == "lesson":
        res = await recheck_single_lesson(server_slug, course_id, str(payload["subject_id"]), str(payload["chapter_id"]), str(payload["lesson_id"]))
        return {"ok": res.get("ok", False), "result": res}
    raise HTTPException(status_code=400, detail="Unknown recheck level")


@app.post("/api/mirror/{server_slug}/{course_id}/skip")
async def api_skip(server_slug: str, course_id: str, payload: dict, user=Depends(require_auth)):
    return {"ok": True, "skips": await toggle_granular_skip(server_slug, course_id, payload.get("scope", ""), payload.get("item_id"))}


@app.post("/api/mirror/{server_slug}/{course_id}/subject-topic")
async def api_sub_topic(server_slug: str, course_id: str, payload: dict, user=Depends(require_auth)):
    return {"ok": True, "subject_topics": await set_subject_topic_mapping(server_slug, course_id, str(payload.get("subject_id")), payload.get("topic_thread_id"))}


@app.post("/api/mirror/{server_slug}/{course_id}/rules")
async def api_rules(server_slug: str, course_id: str, payload: dict, user=Depends(require_auth)):
    updates = {k: payload[k] for k in ("priority", "scan_mode", "daily_scan", "watchlist", "batch_status", "custom_rules") if k in payload}
    await update_course_meta(server_slug, course_id, updates)
    rules = payload.get("custom_rules") or {}
    if rules.get("media_channel_id") and rules.get("thumb_channel_id"):
        doc = await get_scanned_course(server_slug, course_id)
        await set_course_channels(server_slug, course_id, (doc or {}).get("title", course_id), int(rules["media_channel_id"]), int(rules["thumb_channel_id"]))
    return {"ok": True}


@app.get("/api/export/{server_slug}/{course_id}/{fmt}")
async def api_export(server_slug: str, course_id: str, fmt: str, user=Depends(require_auth)):
    doc = await get_scanned_course(server_slug, course_id)
    if not doc or not (doc.get("tree") or doc.get("txt_tree")):
        raise HTTPException(status_code=404, detail="Course not scanned yet")
    fname = f"{server_slug}_{safe_filename(doc['title'])}_{course_id}"
    if fmt == "tree":
        txt = doc.get("txt_tree") or build_tree_and_flat_txt(doc["tree"], server_slug, doc.get("batch_status", "live"))[0]
        return PlainTextResponse(txt, headers={"Content-Disposition": f'attachment; filename="{fname}_tree.txt"'})
    if fmt == "flat":
        txt = doc.get("txt_flat") or build_tree_and_flat_txt(doc["tree"], server_slug, doc.get("batch_status", "live"))[1]
        return PlainTextResponse(txt, headers={"Content-Disposition": f'attachment; filename="{fname}_flat.txt"'})
    if fmt == "m3u":
        return PlainTextResponse(build_m3u_playlist(doc["tree"]), headers={"Content-Disposition": f'attachment; filename="{fname}.m3u"'})
    if fmt == "html":
        srv = await get_server(server_slug)
        return HTMLResponse(build_offline_html(doc["tree"], (srv or {}).get("name", server_slug)), headers={"Content-Disposition": f'attachment; filename="{fname}.html"'})
    if fmt == "json":
        return JSONResponse(doc["tree"], headers={"Content-Disposition": f'attachment; filename="{fname}.json"'})
    raise HTTPException(status_code=400, detail="Unknown format")


@app.post("/api/audit/{server_slug}/{course_id}")
async def api_audit(server_slug: str, course_id: str, user=Depends(require_auth)):
    doc = await get_scanned_course(server_slug, course_id)
    if not doc or not doc.get("tree"):
        raise HTTPException(status_code=404, detail="Course not scanned")
    return {"ok": True, "audit": await audit_course_links(server_slug, doc["tree"])}


@app.post("/api/daily/run")
async def api_daily_run(user=Depends(require_auth)):
    if SCAN_STATE["running"]:
        raise HTTPException(status_code=409, detail="Scan already running")
    asyncio.create_task(run_daily_auto_scan_all(BOT_NOTIFY_FN))
    return {"ok": True, "message": "Daily Auto-Scan started!"}


@app.get("/api/termux/overview")
async def api_termux(user=Depends(require_auth)):
    return {"ok": True, "workers": await list_workers(), "jobs": await list_termux_jobs(35)}


@app.post("/api/termux/job/{job_id}/control")
async def api_job_ctrl(job_id: str, payload: dict, user=Depends(require_auth)):
    for k in ("pause", "skip", "cancel", "quality_override"):
        if k in payload:
            await update_job_control(job_id, k, payload[k])
    return {"ok": True}


@app.post("/api/termux/worker/{worker_id}/command")
async def api_worker_cmd(worker_id: str, payload: dict, user=Depends(require_auth)):
    await send_worker_command(worker_id, payload.get("cmd", ""), payload.get("payload") or {})
    return {"ok": True}


@app.get("/api/settings")
async def api_get_set(user=Depends(require_auth)):
    st = await get_settings()
    st.pop("_id", None)
    return {"ok": True, "settings": st}


@app.post("/api/settings")
async def api_upd_set(payload: dict, user=Depends(require_superadmin)):
    for k, v in payload.items():
        if k != "_id":
            await update_setting(k, v)
    return {"ok": True}


@app.get("/api/vault/export-zip")
async def api_vault_zip(server_slug: str = "ALL", user=Depends(require_auth)):
    zp = await export_dual_vault_zip(None if server_slug == "ALL" else server_slug)
    return FileResponse(zp, filename=os.path.basename(zp))


@app.post("/api/combos/download")
async def api_combo_dl(payload: dict, user=Depends(require_auth)):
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
    return {"ok": await delete_staff_user(username)}


@app.get("/api/errors")
async def api_errors(source: str = "ALL", limit: int = 80, user=Depends(require_auth)):
    return {"ok": True, "errors": await get_error_logs(source, limit)}


@app.delete("/api/errors")
async def api_clear_errs(user=Depends(require_superadmin)):
    await clear_error_logs()
    return {"ok": True}


@app.get("/api/vault/{server_slug}/courses")
async def portal_courses(server_slug: str):
    docs = await list_scanned_courses(server_slug, only_scanned=True)
    return {"ok": True, "server": server_slug, "courses": [{"id": d["course_id"], "title": d["title"], "thumbnail": d.get("thumbnail", ""), "status": d.get("batch_status", "live"), "stats": d.get("stats", {})} for d in docs]}


@app.get("/api/vault/{server_slug}/course/{course_id}")
async def portal_course_detail(server_slug: str, course_id: str):
    doc = await get_scanned_course(server_slug, course_id)
    if not doc or not doc.get("tree"):
        raise HTTPException(status_code=404, detail="Not found")
    return {"ok": True, "course": doc["tree"], "stats": doc.get("stats", {})}
