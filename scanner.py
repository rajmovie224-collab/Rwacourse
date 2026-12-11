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
    save_scanned_course,
    enqueue_termux_job,
    save_checkpoint,
    clear_checkpoint,
    get_active_checkpoints,
    log_error,
)
from server_engine import (
    fetch_server_batches,
    fetch_server_paginated,
    fetch_server_play,
)
from exporters import build_tree_and_flat_txt

# Live Console Ring Buffer for Admin Panel
LIVE_CONSOLE = deque(maxlen=150)
SCAN_STATE = {
    "running": False,
    "stop_requested": False,
    "mode": "idle",
    "server_slug": "",
    "current_course": "",
    "done_courses": 0,
    "total_courses": 0,
    "detail": "Idle",
}


def console_log(msg: str):
    ts = datetime.datetime.now().strftime("%H:%M:%S")
    LIVE_CONSOLE.append(f"[{ts}] {msg}")


async def sync_server_batch_list(server_slug: str) -> dict:
    """Fetches batches from a server and registers stubs in MongoDB Part 1."""
    batches = await fetch_server_batches(server_slug)
    new_cnt = 0
    for b in batches:
        if not b.get("id"):
            continue
        is_new = await register_batch_stub(server_slug, b["id"], b["title"], b.get("thumbnail", ""))
        if is_new:
            new_cnt += 1
    console_log(f"Synced {len(batches)} batches from '{server_slug}' (+{new_cnt} new)")
    return {"total": len(batches), "new": new_cnt}


async def scan_single_course(server_slug: str, course_id: str, force_refresh_links: bool = False, progress_cb=None) -> dict:
    """
    Scans a single course politely, preserving master playlist.m3u8 links.
    Skips already-cached lessons unless force_refresh_links=True (or lesson has no links).
    """
    server = await get_server(server_slug)
    if not server:
        raise ValueError(f"Server '{server_slug}' not found")

    old_doc = await get_scanned_course(server_slug, course_id)
    title = (old_doc or {}).get("title") or f"Batch {course_id}"
    thumb = (old_doc or {}).get("thumbnail") or ""
    skips = (old_doc or {}).get("skips") or {}

    if skips.get("course"):
        console_log(f"Skipping course {title} (marked skipped)")
        return {"skipped": True}

    cached_lessons = {}
    if old_doc and old_doc.get("tree") and not force_refresh_links:
        for s in old_doc["tree"].get("subjects", []):
            for c in s.get("chapters", []):
                for l in c.get("lessons", []):
                    if l.get("video_url") or l.get("pdfs"):
                        cached_lessons[str(l["id"])] = l

    tree = {
        "server_slug": server_slug,
        "course_id": str(course_id),
        "title": title,
        "thumbnail": thumb,
        "subjects": [],
    }

    skip_subs = set(str(x) for x in skips.get("subjects", []))
    skip_chaps = set(str(x) for x in skips.get("chapters", []))
    skip_les = set(str(x) for x in skips.get("lessons", []))

    subjects = await fetch_server_paginated(server, "subjects", course_id, status_cb=progress_cb)
    for s_idx, sub in enumerate(subjects, 1):
        if SCAN_STATE["stop_requested"]:
            break
        sid = str(sub["id"])
        if sid in skip_subs:
            continue

        SCAN_STATE["detail"] = f"Subject {s_idx}/{len(subjects)}: {sub.get('title','')[:30]}"
        chapters = await fetch_server_paginated(server, "chapters", course_id, subject_id=sid, status_cb=progress_cb)
        sub_node = {
            "id": sid,
            "title": sub.get("title", ""),
            "thumbnail": sub.get("thumbnailUrl") or "",
            "chapters": [],
        }

        for c_idx, chap in enumerate(chapters, 1):
            if SCAN_STATE["stop_requested"]:
                break
            chid = str(chap["id"])
            if chid in skip_chaps:
                continue

            lessons = await fetch_server_paginated(server, "lessons", course_id, subject_id=sid, chapter_id=chid, status_cb=progress_cb)
            chap_node = {
                "id": chid,
                "title": chap.get("title", ""),
                "lessons": [],
            }

            for l_idx, les in enumerate(lessons, 1):
                if SCAN_STATE["stop_requested"]:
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
                    continue

                SCAN_STATE["detail"] = f"{sub.get('title','')[:18]} > {les.get('title','')[:26]} ({l_idx}/{len(lessons)})"
                if progress_cb:
                    await progress_cb(SCAN_STATE["detail"])

                play = await fetch_server_play(server, course_id, lid, status_cb=progress_cb)
                chap_node["lessons"].append({
                    "id": lid,
                    "title": les.get("title", ""),
                    "thumbnail": play.get("thumbnail") or les.get("thumbnailUrl") or "",
                    "video_url": play.get("video_url", ""),
                    "pdfs": play.get("pdfs") or [],
                })

            sub_node["chapters"].append(chap_node)
        tree["subjects"].append(sub_node)

    batch_status = (old_doc or {}).get("batch_status", "live")
    txt_tree, txt_flat = build_tree_and_flat_txt(tree, server_name=server.get("name", server_slug), batch_status=batch_status)
    diff = await save_scanned_course(server_slug, course_id, title, thumb, tree, txt_tree, txt_flat)
    console_log(f"Scanned [{server_slug}] {title[:32]}: +{len(diff['new_items'])} new, ~{len(diff['updated_items'])} updated")

    # VIP Watchlist Auto-Queue to Termux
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
        console_log(f"Watchlist Auto-Queued {len(tasks)} new/updated items for Termux: {title[:30]}")

    return diff


async def run_batch_force_scan(server_slug: str, course_ids: list, force_refresh_links: bool = False, mode: str = "force", bot_notify_cb=None):
    """Multi-select Force Scanner sorted by Priority (P1 -> P4) with Checkpoint Auto-Resume."""
    if SCAN_STATE["running"]:
        console_log("Scan already running, request ignored.")
        return

    SCAN_STATE.update({
        "running": True,
        "stop_requested": False,
        "mode": mode,
        "server_slug": server_slug,
        "done_courses": 0,
        "total_courses": len(course_ids),
        "current_course": "",
        "detail": "Sorting by priority...",
    })

    # Sort requested course_ids by course priority (P1 first)
    prio_pairs = []
    for cid in course_ids:
        doc = await get_scanned_course(server_slug, str(cid))
        prio = int((doc or {}).get("priority", 3))
        prio_pairs.append((prio, str(cid), (doc or {}).get("title", f"Batch {cid}")))
    prio_pairs.sort(key=lambda x: x[0])

    run_id = f"{mode}_{secrets.token_hex(4)}"
    pending = [x[1] for x in prio_pairs]
    completed = []
    summary_lines = []

    try:
        for prio, cid, title in prio_pairs:
            if SCAN_STATE["stop_requested"]:
                console_log("Force scan stopped by admin.")
                break
            await save_checkpoint(run_id, server_slug, pending, completed)
            SCAN_STATE["current_course"] = f"[P{prio}] {title}"
            try:
                diff = await scan_single_course(server_slug, cid, force_refresh_links=force_refresh_links)
                if not diff.get("skipped"):
                    n_new = len(diff.get("new_items", []))
                    n_upd = len(diff.get("updated_items", []))
                    summary_lines.append(f"• `{cid}` **{title[:35]}**: `+{n_new}` new, `~{n_upd}` upd")
            except Exception as e:
                await log_error("SCANNER", f"Failed scanning {cid}: {e}", "", server_slug, cid)
                console_log(f"ERROR scanning {cid}: {e}")

            completed.append(cid)
            if cid in pending:
                pending.remove(cid)
            SCAN_STATE["done_courses"] += 1

        if not pending:
            await clear_checkpoint(run_id)
    finally:
        SCAN_STATE["running"] = False
        SCAN_STATE["detail"] = "Idle"

    if bot_notify_cb:
        header = f"✅ **{mode.upper()} Scan Complete** (`{server_slug}` | `{len(completed)}/{len(prio_pairs)}` courses)\n\n"
        await bot_notify_cb(header + ("\n".join(summary_lines[:20]) or "No changes."))


async def run_daily_auto_scan_all(bot_notify_cb=None):
    """Runs daily auto-scan across all enabled servers for daily_scan=True courses sorted by Priority."""
    if SCAN_STATE["running"]:
        return
    console_log("⏰ Starting Daily Auto-Scan across enabled servers...")
    servers = await list_servers()
    for srv in servers:
        if not srv.get("enabled", True):
            continue
        slug = srv["slug"]
        try:
            await sync_server_batch_list(slug)
            courses = await list_scanned_courses(slug)
            # Pick courses marked daily_scan=True and not recorded
            targets = [c["course_id"] for c in courses if c.get("daily_scan") and c.get("batch_status") != "recorded"]
            if targets:
                await run_batch_force_scan(slug, targets, force_refresh_links=False, mode="daily", bot_notify_cb=bot_notify_cb)
        except Exception as e:
            await log_error("SCANNER", f"Daily scan error on {slug}: {e}", "", slug)

    await update_setting("last_daily_scan", datetime.datetime.now().strftime("%Y-%m-%d %H:%M"))
    console_log("✅ Daily Auto-Scan cycle finished.")


async def resume_interrupted_checkpoints(bot_notify_cb=None):
    """Auto-resumes any scan checkpoint interrupted by a Render restart."""
    cps = await get_active_checkpoints()
    for cp in cps:
        pending = cp.get("pending_course_ids") or []
        slug = cp.get("server_slug")
        if pending and slug:
            console_log(f"🔄 Resuming interrupted scan checkpoint on '{slug}' ({len(pending)} left)...")
            await clear_checkpoint(cp["_id"])
            asyncio.create_task(run_batch_force_scan(slug, pending, mode="resumed", bot_notify_cb=bot_notify_cb))
            break


async def daily_scheduler_loop(bot_notify_cb=None):
    last_date = None
    await asyncio.sleep(5)
    await resume_interrupted_checkpoints(bot_notify_cb)
    while True:
        try:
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
            await log_error("SCANNER", f"Scheduler loop error: {e}")
        await asyncio.sleep(30)
