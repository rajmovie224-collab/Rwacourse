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
    instant_upsert_subject,
    instant_upsert_chapter,
    instant_upsert_lesson,
    save_tree_and_refresh_txt,
    record_course_diff_and_status,
    enqueue_termux_job,
    save_checkpoint,
    clear_checkpoint,
    get_active_checkpoints,
    recover_stuck_jobs,
    log_error,
)
from server_engine import fetch_server_batches, fetch_server_paginated, fetch_server_play

LIVE_CONSOLE = deque(maxlen=150)

SCAN_STATE = {
    "running": False,
    "stop_requested": False,
    "mode": "idle",
    "server_slug": "",
    "current_course": "",
    "done_courses": 0,
    "total_courses": 0,
    "subjects_live": [],
    "scan_speed_cpm": 0.0,
    "saved_items_live": 0,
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
        if b.get("id") and await register_batch_stub(server_slug, b["id"], b["title"], b.get("thumbnail", "")):
            new_cnt += 1
    console_log(f"Synced {len(batches)} batches from '{server_slug}' (+{new_cnt} new)")
    return {"total": len(batches), "new": new_cnt}


def _existing_lesson_lookup(doc: dict) -> dict:
    lut = {}
    if doc and doc.get("tree"):
        for s in (doc["tree"].get("subjects") or []):
            for c in (s.get("chapters") or []):
                for l in (c.get("lessons") or []):
                    lut[str(l.get("id"))] = l
    return lut


async def scan_single_course_realtime(server_slug: str, course_id: str, force_refresh_links: bool = False, deadline_ts: float = 0.0) -> dict:
    """Har Subject, Topic, Class, Video & PDF fetch hote hi TURANT MongoDB mein save & merge hota hai."""
    server = await get_server(server_slug)
    if not server:
        raise ValueError(f"Server '{server_slug}' not found")
    sname = server.get("name", server_slug)

    doc = await get_scanned_course(server_slug, course_id)
    title = (doc or {}).get("title") or f"Batch {course_id}"
    skips = (doc or {}).get("skips") or {}

    if skips.get("course"):
        console_log(f"Skipping course {title}")
        return {"skipped": True, "timed_out": False, "new_items": [], "updated_items": []}

    existing_lut = _existing_lesson_lookup(doc)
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
        for s in subjects if str(s["id"]) not in skip_subs
    ]

    new_items, updated_items = [], []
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
            break

        if live_idx < len(SCAN_STATE["subjects_live"]):
            SCAN_STATE["subjects_live"][live_idx]["status"] = "scanning"

        # 1. Subject turant DB mein save
        await instant_upsert_subject(server_slug, course_id, sid, sub.get("title", ""), sub.get("thumbnailUrl") or "")
        SCAN_STATE["detail"] = f"Subject: {sub.get('title','')[:32]}"

        chapters = await fetch_server_paginated(server, "chapters", course_id, subject_id=sid, status_cb=status_cb, stop_check=stop_check)
        sub_classes_cnt = 0

        for chap in chapters:
            if stop_check():
                timed_out = (deadline_ts > 0 and time.time() >= deadline_ts)
                break
            chid = str(chap["id"])
            if chid in skip_chaps:
                continue

            # 2. Topic turant DB mein save
            await instant_upsert_chapter(server_slug, course_id, sid, chid, chap.get("title", ""))
            lessons = await fetch_server_paginated(server, "lessons", course_id, subject_id=sid, chapter_id=chid, status_cb=status_cb, stop_check=stop_check)

            for l_i, les in enumerate(lessons, 1):
                if stop_check():
                    timed_out = (deadline_ts > 0 and time.time() >= deadline_ts)
                    break
                lid = str(les["id"])
                if lid in skip_les:
                    continue

                prev_les = existing_lut.get(lid)
                already_has_media = bool(prev_les and (prev_les.get("video_url") or prev_les.get("pdfs")))

                if already_has_media and not force_refresh_links:
                    lesson_payload = {
                        "id": lid,
                        "title": les.get("title") or prev_les.get("title", ""),
                        "thumbnail": prev_les.get("thumbnail") or les.get("thumbnailUrl") or "",
                        "video_url": prev_les.get("video_url", ""),
                        "pdfs": prev_les.get("pdfs") or [],
                    }
                    await instant_upsert_lesson(server_slug, course_id, sid, chid, lesson_payload, rebuild_txt=False, server_name=sname)
                else:
                    SCAN_STATE["detail"] = f"{sub.get('title','')[:18]} › {les.get('title','')[:26]} ({l_i}/{len(lessons)})"
                    play = await fetch_server_play(server, course_id, lid, status_cb=status_cb, stop_check=stop_check)
                    lesson_payload = {
                        "id": lid,
                        "title": les.get("title", ""),
                        "thumbnail": play.get("thumbnail") or les.get("thumbnailUrl") or "",
                        "video_url": play.get("video_url", ""),
                        "pdfs": play.get("pdfs") or [],
                    }
                    # 3. Har Class/Video/PDF turant DB mein save & merge
                    chg = await instant_upsert_lesson(server_slug, course_id, sid, chid, lesson_payload, rebuild_txt=False, server_name=sname)
                    existing_lut[lid] = lesson_payload
                    if chg == "new":
                        new_items.append((sub, chap, lesson_payload))
                    elif chg == "updated":
                        updated_items.append((sub, chap, lesson_payload))

                sub_classes_cnt += 1
                scanned_classes_session += 1
                SCAN_STATE["saved_items_live"] += 1
                SCAN_STATE["scan_speed_cpm"] = round(scanned_classes_session / max((time.monotonic() - session_start) / 60.0, 0.05), 1)

            fresh_doc = await get_scanned_course(server_slug, course_id)
            if fresh_doc and fresh_doc.get("tree"):
                await save_tree_and_refresh_txt(server_slug, course_id, fresh_doc["tree"], rebuild_txt=True, server_name=sname)

        if live_idx < len(SCAN_STATE["subjects_live"]):
            SCAN_STATE["subjects_live"][live_idx]["status"] = "saved"
            SCAN_STATE["subjects_live"][live_idx]["classes"] = sub_classes_cnt
        console_log(f"✅ Subject Saved & TXT Updated: {sub.get('title','')[:30]} ({sub_classes_cnt} classes)")
        live_idx += 1

    await record_course_diff_and_status(server_slug, course_id, title, new_items, updated_items)

    fresh_meta = await get_scanned_course(server_slug, course_id) or {}
    if fresh_meta.get("watchlist") and (new_items or updated_items):
        changed = new_items + updated_items
        tasks = [({"id": s["id"], "title": s["title"], "thumbnailUrl": s.get("thumbnailUrl", "")}, {"id": c["id"], "title": c["title"]}, l) for s, c, l in changed]
        st = await get_settings()
        q = (fresh_meta.get("custom_rules") or {}).get("quality") or server.get("default_quality") or st.get("quality", "best")
        await enqueue_termux_job(server_slug, course_id, title, job_type="upload_tasks", quality=q, tasks=tasks)

    return {"skipped": False, "timed_out": timed_out, "new_items": new_items, "updated_items": updated_items}


async def recheck_single_subject(server_slug: str, course_id: str, subject_id: str, force_refresh: bool = True) -> dict:
    server = await get_server(server_slug)
    if not server:
        raise ValueError("Server not found")
    sname, sid = server.get("name", server_slug), str(subject_id)
    existing_lut = _existing_lesson_lookup(await get_scanned_course(server_slug, course_id))
    added = updated = 0

    for chap in await fetch_server_paginated(server, "chapters", course_id, subject_id=sid):
        chid = str(chap["id"])
        await instant_upsert_chapter(server_slug, course_id, sid, chid, chap.get("title", ""))
        for les in await fetch_server_paginated(server, "lessons", course_id, subject_id=sid, chapter_id=chid):
            lid = str(les["id"])
            prev = existing_lut.get(lid)
            if not force_refresh and prev and (prev.get("video_url") or prev.get("pdfs")):
                continue
            play = await fetch_server_play(server, course_id, lid)
            payload = {"id": lid, "title": les.get("title", ""), "thumbnail": play.get("thumbnail") or les.get("thumbnailUrl") or "", "video_url": play.get("video_url", ""), "pdfs": play.get("pdfs") or []}
            chg = await instant_upsert_lesson(server_slug, course_id, sid, chid, payload, rebuild_txt=False, server_name=sname)
            if chg == "new":
                added += 1
            elif chg == "updated":
                updated += 1

    fresh = await get_scanned_course(server_slug, course_id)
    if fresh and fresh.get("tree"):
        await save_tree_and_refresh_txt(server_slug, course_id, fresh["tree"], rebuild_txt=True, server_name=sname)
    console_log(f"🔄 Subject {sid} rechecked: +{added} new, ~{updated} upd")
    return {"added": added, "updated": updated}


async def recheck_single_chapter(server_slug: str, course_id: str, subject_id: str, chapter_id: str, force_refresh: bool = True) -> dict:
    server = await get_server(server_slug)
    if not server:
        raise ValueError("Server not found")
    sname, sid, chid = server.get("name", server_slug), str(subject_id), str(chapter_id)
    existing_lut = _existing_lesson_lookup(await get_scanned_course(server_slug, course_id))
    added = updated = 0

    for les in await fetch_server_paginated(server, "lessons", course_id, subject_id=sid, chapter_id=chid):
        lid = str(les["id"])
        prev = existing_lut.get(lid)
        if not force_refresh and prev and (prev.get("video_url") or prev.get("pdfs")):
            continue
        play = await fetch_server_play(server, course_id, lid)
        payload = {"id": lid, "title": les.get("title", ""), "thumbnail": play.get("thumbnail") or les.get("thumbnailUrl") or "", "video_url": play.get("video_url", ""), "pdfs": play.get("pdfs") or []}
        chg = await instant_upsert_lesson(server_slug, course_id, sid, chid, payload, rebuild_txt=False, server_name=sname)
        if chg == "new":
            added += 1
        elif chg == "updated":
            updated += 1

    fresh = await get_scanned_course(server_slug, course_id)
    if fresh and fresh.get("tree"):
        await save_tree_and_refresh_txt(server_slug, course_id, fresh["tree"], rebuild_txt=True, server_name=sname)
    console_log(f"🔄 Topic {chid} rechecked: +{added} new, ~{updated} upd")
    return {"added": added, "updated": updated}


async def recheck_single_lesson(server_slug: str, course_id: str, subject_id: str, chapter_id: str, lesson_id: str) -> dict:
    server = await get_server(server_slug)
    if not server:
        raise ValueError("Server not found")
    play = await fetch_server_play(server, course_id, str(lesson_id))
    if not play:
        return {"ok": False, "detail": "play.php returned empty or 403 (check Error Logs)"}
    payload = {"id": str(lesson_id), "title": "", "thumbnail": play.get("thumbnail", ""), "video_url": play.get("video_url", ""), "pdfs": play.get("pdfs") or []}
    chg = await instant_upsert_lesson(server_slug, course_id, str(subject_id), str(chapter_id), payload, rebuild_txt=True, server_name=server.get("name", server_slug))
    console_log(f"🔄 Class {lesson_id} rechecked ({chg})")
    return {"ok": True, "change": chg}


async def run_batch_force_scan(server_slug: str, course_ids: list, force_refresh_links: bool = False, mode: str = "force", time_limit_min: int = 0, bot_notify_cb=None):
    if SCAN_STATE["running"]:
        console_log("Scan already running.")
        return

    deadline_ts = (time.time() + time_limit_min * 60) if time_limit_min > 0 else 0.0
    SCAN_STATE.update({
        "running": True, "stop_requested": False, "mode": mode, "server_slug": server_slug,
        "done_courses": 0, "total_courses": len(course_ids), "current_course": "",
        "subjects_live": [], "scan_speed_cpm": 0.0, "saved_items_live": 0,
        "time_limit_min": time_limit_min, "started_ts": time.time(), "detail": "Sorting by Priority...",
    })

    prio_pairs = []
    for cid in course_ids:
        doc = await get_scanned_course(server_slug, str(cid))
        prio_pairs.append((int((doc or {}).get("priority", 3)), str(cid), (doc or {}).get("title", f"Batch {cid}")))
    prio_pairs.sort(key=lambda x: x[0])

    run_id = f"{mode}_{secrets.token_hex(4)}"
    pending = [x[1] for x in prio_pairs]
    completed, summary_lines, hit_limit = [], [], False

    try:
        for prio, cid, title in prio_pairs:
            if SCAN_STATE["stop_requested"]:
                console_log("🛑 Stopped by admin (fetched items already saved!).")
                break
            if deadline_ts > 0 and time.time() >= deadline_ts:
                hit_limit = True
                break

            await save_checkpoint(run_id, server_slug, pending, completed)
            SCAN_STATE["current_course"] = f"[P{prio}] {title}"
            try:
                diff = await scan_single_course_realtime(server_slug, cid, force_refresh_links, deadline_ts=deadline_ts)
                if diff.get("timed_out"):
                    hit_limit = True
                    break
                if not diff.get("skipped"):
                    summary_lines.append(f"• `{cid}` **{title[:34]}**: `+{len(diff['new_items'])}` new, `~{len(diff['updated_items'])}` upd")
            except Exception as e:
                await log_error("SCANNER", f"Failed scanning {cid}: {e}", "", server_slug, cid)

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
        tag = f"⏱️ Time Limit ({time_limit_min}m)" if hit_limit else "✅ Complete"
        await bot_notify_cb(f"**{mode.upper()} Scan {tag}** (`{server_slug}` | `{len(completed)}/{len(prio_pairs)}`)\n\n" + ("\n".join(summary_lines[:20]) or "No new changes."))


async def run_daily_auto_scan_all(bot_notify_cb=None):
    if SCAN_STATE["running"]:
        return
    st = await get_settings()
    tlim = int(st.get("daily_time_limit_min", 60))
    for srv in await list_servers():
        if not srv.get("enabled", True):
            continue
        slug = srv["slug"]
        try:
            await sync_server_batch_list(slug)
            courses = await list_scanned_courses(slug)
            targets = [c["course_id"] for c in courses if (c.get("scan_mode") in ("daily", "one_time") or c.get("daily_scan")) and c.get("batch_status") != "recorded"]
            if targets:
                await run_batch_force_scan(slug, targets, False, "daily", tlim, bot_notify_cb)
        except Exception as e:
            await log_error("SCANNER", f"Daily scan error on {slug}: {e}", "", slug)
    await update_setting("last_daily_scan", datetime.datetime.now().strftime("%Y-%m-%d %H:%M"))


async def resume_interrupted_checkpoints(bot_notify_cb=None):
    for cp in await get_active_checkpoints():
        pending, slug = cp.get("pending_course_ids") or [], cp.get("server_slug")
        if pending and slug:
            await clear_checkpoint(cp["_id"])
            asyncio.create_task(run_batch_force_scan(slug, pending, mode="resumed", bot_notify_cb=bot_notify_cb))
            break


async def background_maintenance_loop(bot_notify_cb=None):
    last_date = None
    await asyncio.sleep(5)
    try:
        await resume_interrupted_checkpoints(bot_notify_cb)
    except Exception:
        pass
    tick = 0
    while True:
        try:
            tick += 1
            if tick % 2 == 0:
                rec = await recover_stuck_jobs()
                if rec:
                    console_log(f"🔄 Auto-recovered {rec} stuck job(s).")
            st = await get_settings()
            if st.get("daily_scan_enabled", True):
                now = datetime.datetime.now()
                today = now.strftime("%Y-%m-%d")
                if now.hour == int(st.get("daily_scan_hour", 2)) and now.minute == int(st.get("daily_scan_minute", 0)) and last_date != today:
                    last_date = today
                    asyncio.create_task(run_daily_auto_scan_all(bot_notify_cb))
        except Exception as e:
            await log_error("SCANNER", f"Maintenance loop error: {e}")
        await asyncio.sleep(30)
