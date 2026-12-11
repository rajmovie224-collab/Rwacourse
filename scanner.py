import time
import secrets
import asyncio
import datetime
from collections import deque

from db import (
    get_settings,
    update_setting,
    list_servers,
    get_server,
    get_scanned_course,
    list_scanned_courses,
    register_batch_stub,
    save_incremental_subject,
    finalize_scanned_course_diff,
    enqueue_termux_job,
    save_checkpoint,
    clear_checkpoint,
    get_active_checkpoints,
    recover_stuck_jobs,
    log_error,
)
from server_engine import (
    fetch_server_batches,
    fetch_server_paginated,
    fetch_server_play,
)
from exporters import build_tree_and_flat_txt

LIVE_CONSOLE = deque(maxlen=150)

SCAN_STATE = {
    "running": False,
    "stop_requested": False,
    "mode": "idle",
    "server_slug": "",
    "current_course": "",
    "done_courses": 0,
    "total_courses": 0,
    "subjects_live": [],      # [{"title": "...", "status": "saved"|"scanning"|"queued", "classes": 12}]
    "scan_speed_cpm": 0.0,    # Live Scan Speedometer (classes / min)
    "time_limit_min": 0,
    "started_ts": 0.0,
    "detail": "Idle",
}


def console_log(msg: str):
    ts = datetime.datetime.now().strftime("%H:%M:%S")
    LIVE_CONSOLE.append(f"[{ts}] {msg}")


async def sync_server_batch_list(server_slug: str) -> dict:
    batches = await fetch_server_batches(server_slug)
    new_cnt = 0
    for b in batches:
        if not b.get("id"):
            continue
        if await register_batch_stub(server_slug, b["id"], b["title"], b.get("thumbnail", "")):
            new_cnt += 1
    console_log(f"Synced {len(batches)} batches from '{server_slug}' (+{new_cnt} new)")
    return {"total": len(batches), "new": new_cnt}


async def scan_single_course_incremental(
    server_slug: str,
    course_id: str,
    force_refresh_links: bool = False,
    deadline_ts: float = 0.0,
) -> dict:
    """
    SUBJECT-BY-SUBJECT INSTANT SAVE:
    Har ek Subject complete hote hi MongoDB Part 1 aur TXT turant save ho jata hai!
    Time limit cross hone par clean stop + saved progress preserve rehta hai.
    """
    server = await get_server(server_slug)
    if not server:
        raise ValueError(f"Server '{server_slug}' not found")

    old_doc = await get_scanned_course(server_slug, course_id)
    title = (old_doc or {}).get("title") or f"Batch {course_id}"
    thumb = (old_doc or {}).get("thumbnail") or ""
    skips = (old_doc or {}).get("skips") or {}
    batch_status = (old_doc or {}).get("batch_status", "live")

    if skips.get("course"):
        console_log(f"Skipping course {title} (marked skipped)")
        return {"skipped": True, "timed_out": False}

    # Build old map for diff + link caching
    old_map = {}
    cached_lessons = {}
    existing_subjects_map = {}
    if old_doc and old_doc.get("tree"):
        for s in old_doc["tree"].get("subjects", []):
            existing_subjects_map[str(s.get("id"))] = s
            for c in s.get("chapters", []):
                for l in c.get("lessons", []):
                    lid = str(l.get("id"))
                    old_map[lid] = {
                        "video_url": l.get("video_url") or "",
                        "pdf_urls": sorted([p.get("url") or "" for p in (l.get("pdfs") or [])]),
                    }
                    if not force_refresh_links and (l.get("video_url") or l.get("pdfs")):
                        cached_lessons[lid] = l

    stop_check = lambda: SCAN_STATE["stop_requested"] or (deadline_ts > 0 and time.time() >= deadline_ts)

    async def status_cb(msg):
        SCAN_STATE["detail"] = msg
        console_log(msg)

    subjects = await fetch_server_paginated(server, "subjects", course_id, status_cb=status_cb, stop_check=stop_check)
    skip_subs = set(str(x) for x in skips.get("subjects", []))
    skip_chaps = set(str(x) for x in skips.get("chapters", []))
    skip_les = set(str(x) for x in skips.get("lessons", []))

    SCAN_STATE["subjects_live"] = [
        {"id": str(s["id"]), "title": s.get("title", ""), "status": "queued", "classes": 0}
        for s in subjects
        if str(s["id"]) not in skip_subs
    ]

    partial_tree = {
        "server_slug": server_slug,
        "course_id": str(course_id),
        "title": title,
        "thumbnail": thumb,
        "subjects": [],
    }

    scanned_classes_session = 0
    session_start = time.monotonic()
    timed_out = False
    live_idx = 0

    for sub in subjects:
        sid = str(sub["id"])
        if sid in skip_subs:
            continue

        if stop_check():
            timed_out = (deadline_ts > 0 and time.time() >= deadline_ts)
            # Keep previously scanned subjects if cut short
            if sid in existing_subjects_map:
                partial_tree["subjects"].append(existing_subjects_map[sid])
            continue

        if live_idx < len(SCAN_STATE["subjects_live"]):
            SCAN_STATE["subjects_live"][live_idx]["status"] = "scanning"

        SCAN_STATE["detail"] = f"Scanning Subject: {sub.get('title','')[:32]}"
        chapters = await fetch_server_paginated(server, "chapters", course_id, subject_id=sid, status_cb=status_cb, stop_check=stop_check)
        sub_node = {
            "id": sid,
            "title": sub.get("title", ""),
            "thumbnail": sub.get("thumbnailUrl") or "",
            "chapters": [],
        }
        sub_classes_cnt = 0

        for chap in chapters:
            if stop_check():
                timed_out = (deadline_ts > 0 and time.time() >= deadline_ts)
                break
            chid = str(chap["id"])
            if chid in skip_chaps:
                continue

            lessons = await fetch_server_paginated(server, "lessons", course_id, subject_id=sid, chapter_id=chid, status_cb=status_cb, stop_check=stop_check)
            chap_node = {"id": chid, "title": chap.get("title", ""), "lessons": []}

            for l_i, les in enumerate(lessons, 1):
                if stop_check():
                    timed_out = (deadline_ts > 0 and time.time() >= deadline_ts)
                    break
                lid = str(les["id"])
                if lid in skip_les:
                    continue

                if lid in cached_lessons:
                    old_l = cached_lessons[lid]
                    chap_node["lessons"].append({
                        "id": lid,
                        "title": les.get("title") or old_l.get("title", ""),
                        "thumbnail": old_l.get("thumbnail") or les.get("thumbnailUrl") or "",
                        "video_url": old_l.get("video_url", ""),
                        "pdfs": old_l.get("pdfs") or [],
                    })
                else:
                    SCAN_STATE["detail"] = f"{sub.get('title','')[:18]} › {les.get('title','')[:26]} ({l_i}/{len(lessons)})"
                    play = await fetch_server_play(server, course_id, lid, status_cb=status_cb, stop_check=stop_check)
                    chap_node["lessons"].append({
                        "id": lid,
                        "title": les.get("title", ""),
                        "thumbnail": play.get("thumbnail") or les.get("thumbnailUrl") or "",
                        "video_url": play.get("video_url", ""),
                        "pdfs": play.get("pdfs") or [],
                    })

                sub_classes_cnt += 1
                scanned_classes_session += 1
                elapsed_min = max((time.monotonic() - session_start) / 60.0, 0.05)
                SCAN_STATE["scan_speed_cpm"] = round(scanned_classes_session / elapsed_min, 1)

            sub_node["chapters"].append(chap_node)

        partial_tree["subjects"].append(sub_node)

        # === INSTANT INCREMENTAL SAVE AFTER EVERY SINGLE SUBJECT ===
        txt_tree, txt_flat = build_tree_and_flat_txt(partial_tree, server_name=server.get("name", server_slug), batch_status=batch_status)
        await save_incremental_subject(server_slug, course_id, title, thumb, partial_tree, txt_tree, txt_flat)

        if live_idx < len(SCAN_STATE["subjects_live"]):
            SCAN_STATE["subjects_live"][live_idx]["status"] = "saved"
            SCAN_STATE["subjects_live"][live_idx]["classes"] = sub_classes_cnt
        console_log(f"✅ Subject Saved to MongoDB & TXT: {sub.get('title','')[:30]} ({sub_classes_cnt} classes)")
        live_idx += 1

    diff = await finalize_scanned_course_diff(server_slug, course_id, title, old_map, partial_tree, old_doc)
    diff["timed_out"] = timed_out

    # VIP Watchlist Auto-Enqueue to Termux
    if (old_doc or {}).get("watchlist") and (diff["new_items"] or diff["updated_items"]):
        changed = diff["new_items"] + diff["updated_items"]
        tasks = [
            (
                {"id": s["id"], "title": s["title"], "thumbnailUrl": s.get("thumbnail", "")},
                {"id": c["id"], "title": c["title"]},
                l,
            )
            for s, c, l in changed
        ]
        st = await get_settings()
        q = ((old_doc or {}).get("custom_rules") or {}).get("quality") or server.get("default_quality") or st.get("quality", "best")
        await enqueue_termux_job(server_slug, course_id, title, job_type="upload_tasks", quality=q, tasks=tasks)
        console_log(f"🔔 Watchlist Auto-Queued {len(tasks)} new classes for Termux: {title[:30]}")

    return diff


async def run_batch_force_scan(
    server_slug: str,
    course_ids: list,
    force_refresh_links: bool = False,
    mode: str = "force",
    time_limit_min: int = 0,
    bot_notify_cb=None,
):
    if SCAN_STATE["running"]:
        console_log("Scan already running; ignoring duplicate start.")
        return

    deadline_ts = (time.time() + time_limit_min * 60) if time_limit_min > 0 else 0.0
    SCAN_STATE.update({
        "running": True,
        "stop_requested": False,
        "mode": mode,
        "server_slug": server_slug,
        "done_courses": 0,
        "total_courses": len(course_ids),
        "current_course": "",
        "subjects_live": [],
        "scan_speed_cpm": 0.0,
        "time_limit_min": time_limit_min,
        "started_ts": time.time(),
        "detail": "Sorting by Priority (P1 → P4)...",
    })

    prio_pairs = []
    for cid in course_ids:
        doc = await get_scanned_course(server_slug, str(cid))
        prio_pairs.append((int((doc or {}).get("priority", 3)), str(cid), (doc or {}).get("title", f"Batch {cid}")))
    prio_pairs.sort(key=lambda x: x[0])

    run_id = f"{mode}_{secrets.token_hex(4)}"
    pending = [x[1] for x in prio_pairs]
    completed = []
    summary_lines = []
    hit_limit = False

    try:
        for prio, cid, title in prio_pairs:
            if SCAN_STATE["stop_requested"]:
                console_log("🛑 Scan stopped by admin.")
                break
            if deadline_ts > 0 and time.time() >= deadline_ts:
                hit_limit = True
                console_log(f"⏱️ Time limit ({time_limit_min} min) reached! Checkpoint saved for next run.")
                break

            await save_checkpoint(run_id, server_slug, pending, completed)
            SCAN_STATE["current_course"] = f"[P{prio}] {title}"
            try:
                diff = await scan_single_course_incremental(server_slug, cid, force_refresh_links, deadline_ts=deadline_ts)
                if diff.get("timed_out"):
                    hit_limit = True
                    console_log(f"⏱️ Time limit reached mid-course ({title[:25]}). Saved completed subjects.")
                    break
                if not diff.get("skipped"):
                    summary_lines.append(f"• `{cid}` **{title[:34]}**: `+{len(diff.get('new_items',[]))}` new, `~{len(diff.get('updated_items',[]))}` upd")
            except Exception as e:
                await log_error("SCANNER", f"Failed scanning {cid}: {e}", "", server_slug, cid)
                console_log(f"❌ Error scanning {cid}: {e}")

            completed.append(cid)
            if cid in pending:
                pending.remove(cid)
            SCAN_STATE["done_courses"] += 1

        if not pending and not hit_limit:
            await clear_checkpoint(run_id)
    finally:
        SCAN_STATE["running"] = False
        SCAN_STATE["detail"] = "⏱️ Paused (Time Limit)" if hit_limit else "Idle"

    if bot_notify_cb:
        tag = f"⏱️ Time Limit Reached ({time_limit_min}m)" if hit_limit else "✅ Complete"
        hdr = f"**{mode.upper()} Scan {tag}** (`{server_slug}` | `{len(completed)}/{len(prio_pairs)}` courses)\n\n"
        await bot_notify_cb(hdr + ("\n".join(summary_lines[:20]) or "No new changes."))


async def run_daily_auto_scan_all(bot_notify_cb=None):
    if SCAN_STATE["running"]:
        return
    st = await get_settings()
    tlim = int(st.get("daily_time_limit_min", 60))
    console_log(f"⏰ Starting Daily Auto-Scan (Time Limit: {tlim or 'Unlimited'} min)...")

    servers = await list_servers()
    for srv in servers:
        if not srv.get("enabled", True):
            continue
        slug = srv["slug"]
        try:
            await sync_server_batch_list(slug)
            courses = await list_scanned_courses(slug)
            # Include courses in 'daily' or 'one_time' scan mode (and not recorded)
            targets = [
                c["course_id"]
                for c in courses
                if (c.get("scan_mode") in ("daily", "one_time") or c.get("daily_scan"))
                and c.get("batch_status") != "recorded"
            ]
            if targets:
                await run_batch_force_scan(slug, targets, force_refresh_links=False, mode="daily", time_limit_min=tlim, bot_notify_cb=bot_notify_cb)
        except Exception as e:
            await log_error("SCANNER", f"Daily scan error on {slug}: {e}", "", slug)

    await update_setting("last_daily_scan", datetime.datetime.now().strftime("%Y-%m-%d %H:%M"))
    console_log("✅ Daily Auto-Scan finished.")


async def resume_interrupted_checkpoints(bot_notify_cb=None):
    cps = await get_active_checkpoints()
    for cp in cps:
        pending = cp.get("pending_course_ids") or []
        slug = cp.get("server_slug")
        if pending and slug:
            console_log(f"🔄 Resuming interrupted scan checkpoint on '{slug}' ({len(pending)} left)...")
            await clear_checkpoint(cp["_id"])
            asyncio.create_task(run_batch_force_scan(slug, pending, mode="resumed", bot_notify_cb=bot_notify_cb))
            break


async def background_maintenance_loop(bot_notify_cb=None):
    """Runs Daily Scheduler + Smart Stuck-Job Recovery every 30s (Crash-Free)."""
    last_date = None
    await asyncio.sleep(5)
    try:
        await resume_interrupted_checkpoints(bot_notify_cb)
    except Exception as e:
        await log_error("SCANNER", f"Checkpoint resume err: {e}")

    tick = 0
    while True:
        try:
            tick += 1
            # Smart Stuck-Job Recovery every 60s
            if tick % 2 == 0:
                rec = await recover_stuck_jobs()
                if rec:
                    console_log(f"🔄 Auto-recovered {rec} stuck Termux job(s) back to queue.")

            # Daily Auto-Scan time check
            st = await get_settings()
            if st.get("daily_scan_enabled", True):
                now = datetime.datetime.now()
                th = int(st.get("daily_scan_hour", 2))
                tm = int(st.get("daily_scan_minute", 0))
                today = now.strftime("%Y-%m-%d")
                if now.hour == th and now.minute == tm and last_date != today:
                    last_date = today
                    asyncio.create_task(run_daily_auto_scan_all(bot_notify_cb))
        except Exception as e:
            await log_error("SCANNER", f"Maintenance loop error: {e}")
        await asyncio.sleep(30)
