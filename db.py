import os
import time
import hashlib
import secrets
import datetime
import dns.resolver
from motor.motor_asyncio import AsyncIOMotorClient
from config import (
    MONGO_URI,
    MONGO_OVERFLOW_URI,
    DB_NAME,
    OVERFLOW_THRESHOLD_MB,
    DEFAULT_CAPTION,
    ADMIN_PIN,
    STUCK_JOB_TIMEOUT_SEC,
)

LEGACY_DB_NAMES = [
    x.strip()
    for x in os.getenv("LEGACY_DB_NAMES", "rwa_ultra_vault_v2,rwa_ultra_vault,rwa_hybrid_pro_v3").split(",")
    if x.strip()
]

try:
    if not os.path.exists("/etc/resolv.conf"):
        dns.resolver.default_resolver = dns.resolver.Resolver(configure=False)
        dns.resolver.default_resolver.nameservers = ["8.8.8.8", "1.1.1.1"]
except Exception:
    pass

primary_client = AsyncIOMotorClient(MONGO_URI, serverSelectionTimeoutMS=12000)
primary_db = primary_client[DB_NAME]

overflow_client = AsyncIOMotorClient(MONGO_OVERFLOW_URI, serverSelectionTimeoutMS=12000) if MONGO_OVERFLOW_URI else None
overflow_db = overflow_client[DB_NAME] if overflow_client else None

servers_col = primary_db["servers"]
scanned_col = primary_db["scanned_raw_vault"]
uploaded_col = primary_db["uploaded_channel_vault"]
thumbs_col = primary_db["thumb_cache"]
jobs_col = primary_db["termux_jobs"]
workers_col = primary_db["termux_workers"]
errors_col = primary_db["error_logs"]
diffs_col = primary_db["daily_diffs"]
checkpoints_col = primary_db["scan_checkpoints"]
staff_col = primary_db["staff_users"]
tokens_col = primary_db["magic_tokens"]
combos_col = primary_db["combo_batches"]
settings_col = primary_db["settings"]

scanned_overflow_col = overflow_db["scanned_raw_vault"] if overflow_db is not None else None


def now_iso() -> str:
    return datetime.datetime.utcnow().isoformat()


def course_key(server_slug: str, course_id: str) -> str:
    return f"{server_slug}::{course_id}"


def hash_pin(pin: str) -> str:
    return hashlib.sha256(f"rwa_salt_v4::{pin}".encode("utf-8")).hexdigest()


def compute_tree_stats(tree: dict) -> dict:
    if not tree or not isinstance(tree, dict):
        return {"subjects": 0, "chapters": 0, "classes": 0, "videos": 0, "pdfs": 0}
    subs = tree.get("subjects") or []
    chap_cnt = class_cnt = vid_cnt = pdf_cnt = 0
    for s in subs:
        chaps = s.get("chapters") or []
        chap_cnt += len(chaps)
        for c in chaps:
            for l in (c.get("lessons") or []):
                class_cnt += 1
                if l.get("video_url"):
                    vid_cnt += 1
                pdf_cnt += len(l.get("pdfs") or [])
    return {"subjects": len(subs), "chapters": chap_cnt, "classes": class_cnt, "videos": vid_cnt, "pdfs": pdf_cnt}


def merge_course_trees(base_tree: dict, incoming_tree: dict) -> dict:
    """Purana data kabhi delete nahi karta — sirf naye Subjects/Topics/Classes/Videos/PDFs merge karta hai."""
    if not base_tree:
        return incoming_tree
    if not incoming_tree:
        return base_tree

    merged = {
        "server_slug": incoming_tree.get("server_slug") or base_tree.get("server_slug", "rwa_main"),
        "course_id": str(incoming_tree.get("course_id") or base_tree.get("course_id", "")),
        "title": incoming_tree.get("title") or base_tree.get("title", ""),
        "thumbnail": incoming_tree.get("thumbnail") or base_tree.get("thumbnail", ""),
        "subjects": list(base_tree.get("subjects") or []),
    }

    for inc_s in (incoming_tree.get("subjects") or []):
        sid = str(inc_s.get("id") or inc_s.get("subject_id") or "")
        if not sid:
            continue
        cur_s = next((s for s in merged["subjects"] if str(s.get("id")) == sid), None)
        if not cur_s:
            cur_s = {"id": sid, "title": inc_s.get("title", ""), "thumbnail": inc_s.get("thumbnail") or inc_s.get("thumbnailUrl") or "", "chapters": []}
            merged["subjects"].append(cur_s)
        else:
            if inc_s.get("title"):
                cur_s["title"] = inc_s["title"]
            if inc_s.get("thumbnail") or inc_s.get("thumbnailUrl"):
                cur_s["thumbnail"] = inc_s.get("thumbnail") or inc_s.get("thumbnailUrl")

        for inc_c in (inc_s.get("chapters") or []):
            chid = str(inc_c.get("id") or inc_c.get("chapter_id") or "")
            if not chid:
                continue
            cur_c = next((c for c in cur_s["chapters"] if str(c.get("id")) == chid), None)
            if not cur_c:
                cur_c = {"id": chid, "title": inc_c.get("title", ""), "lessons": []}
                cur_s["chapters"].append(cur_c)
            elif inc_c.get("title"):
                cur_c["title"] = inc_c["title"]

            for inc_l in (inc_c.get("lessons") or []):
                lid = str(inc_l.get("id") or inc_l.get("lesson_id") or "")
                if not lid:
                    continue
                cur_l = next((l for l in cur_c["lessons"] if str(l.get("id")) == lid), None)
                if not cur_l:
                    cur_c["lessons"].append({
                        "id": lid,
                        "title": inc_l.get("title", ""),
                        "thumbnail": inc_l.get("thumbnail") or inc_l.get("thumbnailUrl") or "",
                        "video_url": inc_l.get("video_url") or "",
                        "pdfs": list(inc_l.get("pdfs") or []),
                    })
                else:
                    if inc_l.get("title"):
                        cur_l["title"] = inc_l["title"]
                    if inc_l.get("thumbnail") or inc_l.get("thumbnailUrl"):
                        cur_l["thumbnail"] = inc_l.get("thumbnail") or inc_l.get("thumbnailUrl")
                    if inc_l.get("video_url"):
                        cur_l["video_url"] = inc_l["video_url"]
                    old_pdfs = list(cur_l.get("pdfs") or [])
                    seen = {p.get("url") for p in old_pdfs if p.get("url")}
                    for p in (inc_l.get("pdfs") or []):
                        if p.get("url") and p["url"] not in seen:
                            old_pdfs.append(p)
                            seen.add(p["url"])
                    cur_l["pdfs"] = old_pdfs
    return merged


DEFAULT_RWA_SERVER = {
    "slug": "rwa_main",
    "name": "RWA Main Server",
    "base_url": "https://rwa.studybeepro.site",
    "adapter_type": "rwa_php",
    "enabled": True,
    "endpoints": {
        "batches": "{base_url}/batches.php",
        "subjects": "{base_url}/owned_content_api.php?type=subjects&course_id={course_id}&limit=50",
        "chapters": "{base_url}/owned_content_api.php?type=chapters&course_id={course_id}&subject_id={subject_id}&limit=50",
        "lessons": "{base_url}/owned_content_api.php?type=lessons&course_id={course_id}&subject_id={subject_id}&chapter_id={chapter_id}&limit=50",
        "play": "{base_url}/play.php?course_id={course_id}&lesson_id={lesson_id}",
    },
    "response_paths": {
        "batches_list": "batches", "batch_id": "id", "batch_title": "title", "batch_thumb": "thumbnail",
        "items_list": "data.items", "next_cursor": "data.nextCursor", "item_id": "id", "item_title": "title",
        "item_thumb": "thumbnailUrl", "video_url": "video.url", "pdfs_list": "pdfs", "pdf_title": "title",
        "pdf_url": "url", "play_thumb": "thumbnailUrl",
    },
    "headers": {"Origin": "https://rwa.sarkarkiiresult.online", "Referer": "https://rwa.sarkarkiiresult.online/", "Accept": "*/*"},
    "cookies": {},
    "extra_params": {},
    "additional_links": {"frontend_url": "https://rwa.sarkarkiiresult.online", "notes": "Default RWA server"},
    "proxy_override": "",
    "default_quality": "best",
    "created_at": now_iso(),
    "updated_at": now_iso(),
}


async def init_db_defaults():
    await get_settings()
    if await servers_col.count_documents({}) == 0:
        await servers_col.insert_one(dict(DEFAULT_RWA_SERVER))
    if await staff_col.count_documents({"username": "admin"}) == 0:
        await staff_col.insert_one({"username": "admin", "password_hash": hash_pin(ADMIN_PIN), "role": "superadmin", "created_at": now_iso()})
    # Startup par hi purane MongoDB databases se saara data auto-import kar lo
    try:
        await import_legacy_mongo_data("rwa_main")
    except Exception:
        pass


# ================= AUTO-IMPORT OLD MONGODB DATA (v2 / v3 / LEGACY DBs) =================
async def import_legacy_mongo_data(target_server_slug: str = "rwa_main") -> dict:
    from exporters import build_tree_and_flat_txt

    imported_p1 = imported_p2 = 0
    scanned_dbs = []
    candidate_dbs = list(LEGACY_DB_NAMES)
    try:
        for dn in await primary_client.list_database_names():
            if dn not in ("admin", "local", "config", DB_NAME) and dn not in candidate_dbs:
                candidate_dbs.append(dn)
    except Exception:
        pass

    for db_name in candidate_dbs:
        if db_name == DB_NAME:
            continue
        try:
            old_db = primary_client[db_name]
            cols = await old_db.list_collection_names()
            if not cols:
                continue

            if "scanned_raw_vault" in cols:
                scanned_dbs.append(db_name)
                async for old_doc in old_db["scanned_raw_vault"].find({}):
                    cid = str(old_doc.get("course_id") or "")
                    if not cid:
                        continue
                    srv_slug = old_doc.get("server_slug") or target_server_slug
                    title = old_doc.get("title") or f"Batch {cid}"
                    thumb = old_doc.get("thumbnail") or ""
                    old_tree = old_doc.get("tree")
                    has_tree = bool(old_tree and (old_tree.get("subjects") or []))
                    old_txt = old_doc.get("txt_tree") or old_doc.get("txt_content") or ""

                    ckey = course_key(srv_slug, cid)
                    existing = await get_scanned_course(srv_slug, cid)

                    if has_tree:
                        merged_tree = merge_course_trees((existing or {}).get("tree"), old_tree)
                        stats = compute_tree_stats(merged_tree)
                        txt_tree, txt_flat = build_tree_and_flat_txt(merged_tree, srv_slug, (existing or old_doc).get("batch_status", "live"))
                        is_sc = True
                    else:
                        merged_tree = (existing or {}).get("tree")
                        stats = compute_tree_stats(merged_tree) if merged_tree else (old_doc.get("stats") or {"subjects": 0, "chapters": 0, "classes": 0, "videos": 0, "pdfs": 0})
                        txt_tree = (existing or {}).get("txt_tree") or old_txt
                        txt_flat = (existing or {}).get("txt_flat") or ""
                        is_sc = bool((existing or {}).get("is_scanned") or old_doc.get("is_scanned") or bool(txt_tree))

                    col = await _pick_scanned_col_for_write(ckey)
                    ts = now_iso()
                    await col.update_one(
                        {"_id": ckey},
                        {
                            "$set": {
                                "server_slug": srv_slug, "course_id": cid, "title": title,
                                "thumbnail": thumb or (existing or {}).get("thumbnail", ""),
                                "is_scanned": is_sc, "tree": merged_tree, "txt_tree": txt_tree, "txt_flat": txt_flat,
                                "stats": stats, "updated_at": old_doc.get("updated_at") or ts,
                            },
                            "$setOnInsert": {
                                "batch_status": old_doc.get("batch_status", "live"),
                                "scan_mode": old_doc.get("scan_mode", "off"),
                                "daily_scan": bool(old_doc.get("daily_scan", False)),
                                "priority": int(old_doc.get("priority", 3)),
                                "watchlist": bool(old_doc.get("watchlist", False)),
                                "custom_rules": old_doc.get("custom_rules") or {"quality": "", "caption_template": "", "media_channel_id": None, "thumb_channel_id": None, "subject_topics": {}},
                                "skips": old_doc.get("skips") or {"course": False, "subjects": [], "chapters": [], "lessons": [], "videos": [], "pdfs": []},
                                "last_new_class_at": old_doc.get("last_new_class_at") or ts,
                                "created_at": old_doc.get("created_at") or ts,
                            },
                        },
                        upsert=True,
                    )
                    imported_p1 += 1

            for up_cname in ("uploaded_channel_vault", "courses"):
                if up_cname not in cols:
                    continue
                async for udoc in old_db[up_cname].find({}):
                    cid = str(udoc.get("course_id") or "")
                    if not cid:
                        continue
                    srv_slug = udoc.get("server_slug") or target_server_slug
                    ckey = course_key(srv_slug, cid)
                    if not await uploaded_col.find_one({"_id": ckey}):
                        new_u = dict(udoc)
                        new_u["_id"] = ckey
                        new_u["server_slug"] = srv_slug
                        new_u["course_id"] = cid
                        await uploaded_col.insert_one(new_u)
                        imported_p2 += 1
        except Exception as e:
            await log_error("SCANNER", f"Legacy import warning ({db_name}): {e}")

    # Current DB mein bhi kisi doc ka is_scanned/stats/txt_content normalize kar lo
    async for d in scanned_col.find({}):
        has_data = bool((d.get("tree") and (d["tree"].get("subjects") or [])) or d.get("txt_tree") or d.get("txt_content"))
        upd = {}
        if has_data and not d.get("is_scanned"):
            upd["is_scanned"] = True
        if not d.get("server_slug"):
            upd["server_slug"] = target_server_slug
        if d.get("txt_content") and not d.get("txt_tree"):
            upd["txt_tree"] = d["txt_content"]
        if d.get("tree"):
            st = compute_tree_stats(d["tree"])
            if st != d.get("stats"):
                upd["stats"] = st
        if upd:
            await scanned_col.update_one({"_id": d["_id"]}, {"$set": upd})

    return {"scanned_dbs": scanned_dbs, "imported_part1": imported_p1, "imported_part2": imported_p2}


# ================= SETTINGS & SERVERS =================
async def get_settings() -> dict:
    doc = await settings_col.find_one({"_id": "global"})
    if not doc:
        doc = {
            "_id": "global", "default_media_channel": None, "default_thumb_channel": None,
            "student_announce_channel": None, "auto_create_forum_topics": True, "saved_channels": [],
            "bot_pool": [], "quality": "best", "content_filter": "both", "numbering_mode": "course",
            "speed_limit_mbps": 0, "caption_template": DEFAULT_CAPTION, "delay_multiplier": 1.0,
            "cf_worker_urls": [], "use_cf_worker": False, "disabled_workers": [],
            "daily_scan_enabled": True, "daily_scan_hour": 2, "daily_scan_minute": 0,
            "daily_time_limit_min": 60, "recorded_inactive_days": 25, "last_daily_scan": None,
            "overflow_mongo_uri": MONGO_OVERFLOW_URI, "today_uploaded_bytes": 0,
            "today_date": datetime.date.today().isoformat(), "config_version": 1,
        }
        await settings_col.insert_one(doc)
    return doc


async def update_setting(key: str, value):
    await get_settings()
    await settings_col.update_one({"_id": "global"}, {"$set": {key: value}, "$inc": {"config_version": 1}})


async def add_saved_channel_pair(name: str, media_id: int, thumb_id: int):
    st = await get_settings()
    pairs = [p for p in st.get("saved_channels", []) if p.get("media_id") != media_id]
    pairs.append({"name": name, "media_id": media_id, "thumb_id": thumb_id})
    await update_setting("saved_channels", pairs)


async def list_servers() -> list:
    res = []
    async for doc in servers_col.find({}).sort("name", 1):
        doc.pop("_id", None)
        res.append(doc)
    return res


async def get_server(slug: str):
    doc = await servers_col.find_one({"slug": slug})
    if doc:
        doc.pop("_id", None)
    return doc


async def upsert_server(server_data: dict) -> dict:
    slug = server_data["slug"].strip().lower().replace(" ", "_")
    server_data["slug"] = slug
    server_data["updated_at"] = now_iso()
    server_data.setdefault("created_at", now_iso())
    server_data.setdefault("enabled", True)
    server_data.setdefault("headers", {})
    server_data.setdefault("cookies", {})
    server_data.setdefault("extra_params", {})
    server_data.setdefault("additional_links", {})
    server_data.setdefault("endpoints", {})
    server_data.setdefault("response_paths", dict(DEFAULT_RWA_SERVER["response_paths"]))
    await servers_col.update_one({"slug": slug}, {"$set": server_data}, upsert=True)
    return await get_server(slug)


async def delete_server(slug: str) -> bool:
    return (await servers_col.delete_one({"slug": slug})).deleted_count > 0


# ================= ERROR LOGS & STORAGE =================
async def log_error(source: str, message: str, details: str = "", server_slug: str = "", course_id: str = ""):
    try:
        await errors_col.insert_one({
            "source": source, "server_slug": server_slug,
            "course_id": str(course_id) if course_id else "",
            "message": str(message)[:500], "details": str(details)[:2500], "created_at": now_iso(),
        })
        cnt = await errors_col.count_documents({})
        if cnt > 1000:
            old_ids = [d["_id"] async for d in errors_col.find({}, {"_id": 1}).sort("created_at", 1).limit(cnt - 1000)]
            if old_ids:
                await errors_col.delete_many({"_id": {"$in": old_ids}})
    except Exception:
        pass


async def get_error_logs(source: str = None, limit: int = 60) -> list:
    q = {"source": source} if source and source != "ALL" else {}
    res = []
    async for d in errors_col.find(q).sort("created_at", -1).limit(limit):
        d["id"] = str(d.pop("_id"))
        res.append(d)
    return res


async def clear_error_logs():
    await errors_col.delete_many({})


async def get_mongo_storage_mb() -> dict:
    p_mb = o_mb = 0.0
    try:
        st = await primary_db.command("dbStats")
        p_mb = round((st.get("dataSize", 0) + st.get("indexSize", 0)) / (1024 * 1024), 2)
    except Exception:
        pass
    if overflow_db is not None:
        try:
            st2 = await overflow_db.command("dbStats")
            o_mb = round((st2.get("dataSize", 0) + st2.get("indexSize", 0)) / (1024 * 1024), 2)
        except Exception:
            pass
    return {
        "primary_mb": p_mb, "primary_limit_mb": 512, "primary_pct": round((p_mb / 512.0) * 100, 1),
        "overflow_configured": overflow_db is not None, "overflow_mb": o_mb, "warning_80pct": p_mb >= 409.6,
    }


async def _pick_scanned_col_for_write(ckey: str):
    if scanned_overflow_col is not None:
        if await scanned_overflow_col.find_one({"_id": ckey}, {"_id": 1}):
            return scanned_overflow_col
        if not await scanned_col.find_one({"_id": ckey}, {"_id": 1}):
            if (await get_mongo_storage_mb())["primary_mb"] >= OVERFLOW_THRESHOLD_MB:
                return scanned_overflow_col
    return scanned_col


# ================= PART 1: REAL-TIME ITEM-BY-ITEM INSTANT DB SAVE =================
async def get_scanned_course(server_slug: str, course_id: str):
    ckey = course_key(server_slug, course_id)
    doc = await scanned_col.find_one({"_id": ckey})
    if not doc and scanned_overflow_col is not None:
        doc = await scanned_overflow_col.find_one({"_id": ckey})
    return doc


async def list_scanned_courses(server_slug: str = None, only_scanned: bool = False) -> list:
    q = {}
    if server_slug and server_slug != "ALL":
        q["server_slug"] = server_slug
    if only_scanned:
        q["is_scanned"] = True
    proj = {"tree": 0, "txt_tree": 0, "txt_flat": 0}
    results, seen = [], set()
    for col in ([scanned_col, scanned_overflow_col] if scanned_overflow_col is not None else [scanned_col]):
        async for doc in col.find(q, proj).sort([("is_scanned", -1), ("priority", 1), ("updated_at", -1)]):
            if doc["_id"] not in seen:
                seen.add(doc["_id"])
                results.append(doc)
    return results


async def register_batch_stub(server_slug: str, course_id: str, title: str, thumbnail: str) -> bool:
    ckey = course_key(server_slug, course_id)
    existing = await get_scanned_course(server_slug, course_id)
    if existing:
        upd = {}
        if title and existing.get("title") != title:
            upd["title"] = title
        if thumbnail and not existing.get("thumbnail"):
            upd["thumbnail"] = thumbnail
        if upd:
            col = await _pick_scanned_col_for_write(ckey)
            await col.update_one({"_id": ckey}, {"$set": upd})
        return False

    col = await _pick_scanned_col_for_write(ckey)
    ts = now_iso()
    await col.insert_one({
        "_id": ckey, "server_slug": server_slug, "course_id": str(course_id),
        "title": title, "thumbnail": thumbnail, "is_scanned": False,
        "batch_status": "live", "scan_mode": "off", "daily_scan": False, "priority": 3, "watchlist": False,
        "custom_rules": {"quality": "", "caption_template": "", "media_channel_id": None, "thumb_channel_id": None, "subject_topics": {}},
        "skips": {"course": False, "subjects": [], "chapters": [], "lessons": [], "videos": [], "pdfs": []},
        "stats": {"subjects": 0, "chapters": 0, "classes": 0, "videos": 0, "pdfs": 0},
        "tree": {"server_slug": server_slug, "course_id": str(course_id), "title": title, "thumbnail": thumbnail, "subjects": []},
        "txt_tree": "", "txt_flat": "", "last_new_class_at": ts, "created_at": ts, "updated_at": ts,
    })
    return True


async def _ensure_tree_on_doc(server_slug: str, course_id: str, title: str = "", thumbnail: str = "") -> tuple:
    doc = await get_scanned_course(server_slug, course_id)
    if not doc:
        await register_batch_stub(server_slug, course_id, title or f"Batch {course_id}", thumbnail)
        doc = await get_scanned_course(server_slug, course_id)
    tree = doc.get("tree")
    if not tree or not isinstance(tree, dict):
        tree = {"server_slug": server_slug, "course_id": str(course_id), "title": doc.get("title", title), "thumbnail": doc.get("thumbnail", thumbnail), "subjects": []}
    tree.setdefault("subjects", [])
    return doc, tree


async def save_tree_and_refresh_txt(server_slug: str, course_id: str, tree: dict, rebuild_txt: bool = True, server_name: str = ""):
    from exporters import build_tree_and_flat_txt

    ckey = course_key(server_slug, course_id)
    col = await _pick_scanned_col_for_write(ckey)
    doc = await get_scanned_course(server_slug, course_id) or {}
    stats = compute_tree_stats(tree)
    upd = {
        "tree": tree, "stats": stats,
        "is_scanned": True if (stats["subjects"] > 0 or stats["classes"] > 0) else bool(doc.get("is_scanned")),
        "updated_at": now_iso(),
    }
    if tree.get("title"):
        upd["title"] = tree["title"]
    if tree.get("thumbnail"):
        upd["thumbnail"] = tree["thumbnail"]
    if rebuild_txt:
        t_tree, t_flat = build_tree_and_flat_txt(tree, server_name=server_name or server_slug, batch_status=doc.get("batch_status", "live"))
        upd["txt_tree"] = t_tree
        upd["txt_flat"] = t_flat
    await col.update_one({"_id": ckey}, {"$set": upd}, upsert=True)
    return stats


async def instant_upsert_subject(server_slug: str, course_id: str, sub_id: str, title: str, thumbnail: str = "") -> bool:
    doc, tree = await _ensure_tree_on_doc(server_slug, course_id)
    sid = str(sub_id)
    cur = next((s for s in tree["subjects"] if str(s.get("id")) == sid), None)
    is_new = False
    if not cur:
        tree["subjects"].append({"id": sid, "title": title, "thumbnail": thumbnail, "chapters": []})
        is_new = True
    else:
        if title:
            cur["title"] = title
        if thumbnail:
            cur["thumbnail"] = thumbnail
    await save_tree_and_refresh_txt(server_slug, course_id, tree, rebuild_txt=False)
    return is_new


async def instant_upsert_chapter(server_slug: str, course_id: str, sub_id: str, chap_id: str, title: str) -> bool:
    doc, tree = await _ensure_tree_on_doc(server_slug, course_id)
    sid, chid = str(sub_id), str(chap_id)
    sub = next((s for s in tree["subjects"] if str(s.get("id")) == sid), None)
    if not sub:
        sub = {"id": sid, "title": f"Subject {sid}", "thumbnail": "", "chapters": []}
        tree["subjects"].append(sub)
    cur = next((c for c in sub["chapters"] if str(c.get("id")) == chid), None)
    is_new = False
    if not cur:
        sub["chapters"].append({"id": chid, "title": title, "lessons": []})
        is_new = True
    elif title:
        cur["title"] = title
    await save_tree_and_refresh_txt(server_slug, course_id, tree, rebuild_txt=False)
    return is_new


async def instant_upsert_lesson(server_slug: str, course_id: str, sub_id: str, chap_id: str, lesson_obj: dict, rebuild_txt: bool = False, server_name: str = "") -> str:
    doc, tree = await _ensure_tree_on_doc(server_slug, course_id)
    sid, chid, lid = str(sub_id), str(chap_id), str(lesson_obj["id"])
    sub = next((s for s in tree["subjects"] if str(s.get("id")) == sid), None)
    if not sub:
        sub = {"id": sid, "title": f"Subject {sid}", "thumbnail": "", "chapters": []}
        tree["subjects"].append(sub)
    chap = next((c for c in sub["chapters"] if str(c.get("id")) == chid), None)
    if not chap:
        chap = {"id": chid, "title": f"Topic {chid}", "lessons": []}
        sub["chapters"].append(chap)

    cur = next((l for l in chap["lessons"] if str(l.get("id")) == lid), None)
    change_type = "unchanged"
    inc_v = lesson_obj.get("video_url") or ""
    inc_pdfs = list(lesson_obj.get("pdfs") or [])

    if not cur:
        chap["lessons"].append({
            "id": lid, "title": lesson_obj.get("title") or "",
            "thumbnail": lesson_obj.get("thumbnail") or "",
            "video_url": inc_v, "pdfs": inc_pdfs,
        })
        change_type = "new"
    else:
        old_v = cur.get("video_url") or ""
        old_pdfs = list(cur.get("pdfs") or [])
        seen = {p.get("url") for p in old_pdfs if p.get("url")}
        added_pdf = False
        for p in inc_pdfs:
            if p.get("url") and p["url"] not in seen:
                old_pdfs.append(p)
                seen.add(p["url"])
                added_pdf = True
        if lesson_obj.get("title"):
            cur["title"] = lesson_obj["title"]
        if lesson_obj.get("thumbnail"):
            cur["thumbnail"] = lesson_obj["thumbnail"]
        if inc_v and inc_v != old_v:
            cur["video_url"] = inc_v
            change_type = "updated"
        if added_pdf:
            cur["pdfs"] = old_pdfs
            change_type = "updated"

    await save_tree_and_refresh_txt(server_slug, course_id, tree, rebuild_txt=rebuild_txt, server_name=server_name)
    return change_type


async def edit_mirror_node(server_slug: str, course_id: str, level: str, payload: dict) -> dict:
    doc, tree = await _ensure_tree_on_doc(server_slug, course_id)
    srv = await get_server(server_slug) or {}
    action = payload.get("action", "edit")

    if level == "course":
        if payload.get("title"):
            tree["title"] = payload["title"].strip()
        if "thumbnail" in payload:
            tree["thumbnail"] = (payload.get("thumbnail") or "").strip()
    elif level == "subject":
        sid = str(payload.get("subject_id", ""))
        if action == "delete":
            tree["subjects"] = [s for s in tree["subjects"] if str(s.get("id")) != sid]
        else:
            s = next((x for x in tree["subjects"] if str(x.get("id")) == sid), None)
            if s:
                if payload.get("title"):
                    s["title"] = payload["title"].strip()
                if "thumbnail" in payload:
                    s["thumbnail"] = (payload.get("thumbnail") or "").strip()
    elif level == "chapter":
        sid, chid = str(payload.get("subject_id", "")), str(payload.get("chapter_id", ""))
        s = next((x for x in tree["subjects"] if str(x.get("id")) == sid), None)
        if s:
            if action == "delete":
                s["chapters"] = [c for c in s["chapters"] if str(c.get("id")) != chid]
            else:
                c = next((x for x in s["chapters"] if str(x.get("id")) == chid), None)
                if c and payload.get("title"):
                    c["title"] = payload["title"].strip()
    elif level == "lesson":
        sid, chid, lid = str(payload.get("subject_id", "")), str(payload.get("chapter_id", "")), str(payload.get("lesson_id", ""))
        s = next((x for x in tree["subjects"] if str(x.get("id")) == sid), None)
        c = next((x for x in (s or {}).get("chapters", []) if str(x.get("id")) == chid), None)
        if c:
            if action == "delete":
                c["lessons"] = [l for l in c["lessons"] if str(l.get("id")) != lid]
            else:
                l = next((x for x in c["lessons"] if str(x.get("id")) == lid), None)
                if l:
                    if payload.get("title"):
                        l["title"] = payload["title"].strip()
                    if "video_url" in payload:
                        l["video_url"] = (payload.get("video_url") or "").strip()
                    if "thumbnail" in payload:
                        l["thumbnail"] = (payload.get("thumbnail") or "").strip()
                    if "pdfs" in payload and isinstance(payload["pdfs"], list):
                        l["pdfs"] = [{"title": str(p.get("title", "")).strip(), "url": str(p.get("url", "")).strip()} for p in payload["pdfs"] if str(p.get("url", "")).strip()]

    return await save_tree_and_refresh_txt(server_slug, course_id, tree, rebuild_txt=True, server_name=srv.get("name", server_slug))


async def update_course_meta(server_slug: str, course_id: str, updates: dict):
    ckey = course_key(server_slug, course_id)
    col = await _pick_scanned_col_for_write(ckey)
    if "scan_mode" in updates:
        updates["daily_scan"] = (updates["scan_mode"] == "daily")
    elif "daily_scan" in updates and "scan_mode" not in updates:
        updates["scan_mode"] = "daily" if updates["daily_scan"] else "off"
    updates["updated_at"] = now_iso()
    await col.update_one({"_id": ckey}, {"$set": updates})


async def set_subject_topic_mapping(server_slug: str, course_id: str, subject_id: str, topic_thread_id):
    doc = await get_scanned_course(server_slug, course_id)
    if not doc:
        return {}
    rules = doc.get("custom_rules") or {}
    topics = dict(rules.get("subject_topics") or {})
    if topic_thread_id in (None, "", 0, "0"):
        topics.pop(str(subject_id), None)
    else:
        topics[str(subject_id)] = int(topic_thread_id)
    rules["subject_topics"] = topics
    await update_course_meta(server_slug, course_id, {"custom_rules": rules})
    return topics


async def toggle_granular_skip(server_slug: str, course_id: str, scope: str, item_id: str = None) -> dict:
    doc = await get_scanned_course(server_slug, course_id)
    if not doc:
        return {}
    skips = doc.get("skips") or {"course": False, "subjects": [], "chapters": [], "lessons": [], "videos": [], "pdfs": []}
    if scope == "course":
        skips["course"] = not skips.get("course", False)
    elif scope in ("subjects", "chapters", "lessons", "videos", "pdfs") and item_id is not None:
        arr = [str(x) for x in skips.get(scope, [])]
        sid = str(item_id)
        arr.remove(sid) if sid in arr else arr.append(sid)
        skips[scope] = arr
    await update_course_meta(server_slug, course_id, {"skips": skips})
    return skips


async def record_course_diff_and_status(server_slug: str, course_id: str, title: str, new_items: list, updated_items: list):
    doc = await get_scanned_course(server_slug, course_id) or {}
    ts = now_iso()
    st = await get_settings()
    inactive_days = int(st.get("recorded_inactive_days", 25))
    last_new_at = doc.get("last_new_class_at") or ts
    batch_status = doc.get("batch_status") or "live"
    scan_mode = doc.get("scan_mode") or ("daily" if doc.get("daily_scan") else "off")

    if new_items or updated_items:
        last_new_at = ts
        batch_status = "live"
    else:
        try:
            if (datetime.datetime.utcnow() - datetime.datetime.fromisoformat(last_new_at)).days >= inactive_days:
                batch_status = "recorded"
                if scan_mode == "daily":
                    scan_mode = "off"
        except Exception:
            pass

    if scan_mode == "one_time":
        scan_mode = "off"

    await update_course_meta(server_slug, course_id, {"batch_status": batch_status, "scan_mode": scan_mode, "last_new_class_at": last_new_at})
    if new_items or updated_items:
        await diffs_col.insert_one({
            "server_slug": server_slug, "course_id": str(course_id), "title": title,
            "new_count": len(new_items), "updated_count": len(updated_items),
            "samples": [l.get("title", "")[:60] for _, _, l in (new_items + updated_items)[:8]],
            "created_at": ts,
        })


async def get_recent_diffs(limit: int = 25) -> list:
    res = []
    async for d in diffs_col.find({}).sort("created_at", -1).limit(limit):
        d["id"] = str(d.pop("_id"))
        res.append(d)
    return res


# ================= PART 2, TERMUX JOBS, STAFF & STATS =================
async def get_uploaded_course(server_slug: str, course_id: str):
    return await uploaded_col.find_one({"_id": course_key(server_slug, course_id)})


async def get_uploaded_lesson_map(server_slug: str, course_id: str) -> dict:
    doc = await get_uploaded_course(server_slug, course_id)
    out = {}
    if not doc:
        return out
    for s in doc.get("subjects", []):
        for c in s.get("chapters", []):
            for l in c.get("lessons", []):
                out[str(l.get("lesson_id"))] = {"has_video": bool(l.get("video")), "pdf_count": len(l.get("pdfs") or []), "video": l.get("video"), "pdfs": l.get("pdfs") or []}
    return out


async def set_course_channels(server_slug: str, course_id: str, title: str, media_id: int, thumb_id: int):
    ckey = course_key(server_slug, course_id)
    await uploaded_col.update_one(
        {"_id": ckey},
        {"$set": {"server_slug": server_slug, "course_id": str(course_id), "title": title, "channels": {"media_channel_id": media_id, "thumb_channel_id": thumb_id}, "updated_at": now_iso()}, "$setOnInsert": {"course_thumb": None, "index_msg_id": None, "subjects": []}},
        upsert=True,
    )
    p1 = await get_scanned_course(server_slug, course_id)
    if p1:
        rules = p1.get("custom_rules") or {}
        rules["media_channel_id"] = media_id
        rules["thumb_channel_id"] = thumb_id
        await update_course_meta(server_slug, course_id, {"custom_rules": rules})


async def enqueue_termux_job(server_slug: str, course_id: str, title: str, job_type: str = "upload_course", quality: str = "best", content_filter: str = "both", tasks: list = None, extra: dict = None) -> str:
    jid = secrets.token_hex(6)
    await jobs_col.insert_one({
        "_id": jid, "server_slug": server_slug, "course_id": str(course_id), "title": title,
        "job_type": job_type, "quality": quality, "content_filter": content_filter,
        "tasks": tasks, "extra": extra or {}, "status": "queued", "worker_id": None,
        "progress": {"current": 0, "total": 0, "pct": 0, "stage": "Waiting for Termux...", "dl_speed": "0 MB/s", "up_speed": "0 MB/s", "eta": "--:--"},
        "control": {"pause": False, "skip": False, "cancel": False, "quality_override": ""},
        "created_at": now_iso(), "updated_at": now_iso(),
    })
    return jid


async def list_termux_jobs(limit: int = 35) -> list:
    res = []
    async for d in jobs_col.find({}).sort("created_at", -1).limit(limit):
        d["id"] = d.pop("_id")
        res.append(d)
    return res


async def update_job_control(job_id: str, field: str, value):
    await jobs_col.update_one({"_id": job_id}, {"$set": {f"control.{field}": value, "updated_at": now_iso()}})


async def list_workers() -> list:
    res, now_ts = [], time.time()
    async for w in workers_col.find({}):
        w["id"] = w.pop("_id")
        w["online"] = (now_ts - float(w.get("last_heartbeat_ts", 0))) < 45
        res.append(w)
    return res


async def send_worker_command(worker_id: str, command: str, payload: dict = None):
    await workers_col.update_one({"_id": worker_id}, {"$push": {"pending_commands": {"cmd": command, "payload": payload or {}, "ts": now_iso()}}})


async def recover_stuck_jobs() -> int:
    workers = {w["id"]: w for w in await list_workers()}
    now_ts, recovered = time.time(), 0
    async for job in jobs_col.find({"status": "running"}):
        w = workers.get(job.get("worker_id"))
        if (now_ts - (float(w.get("last_heartbeat_ts", 0)) if w else 0)) > STUCK_JOB_TIMEOUT_SEC:
            await jobs_col.update_one({"_id": job["_id"]}, {"$set": {"status": "queued", "worker_id": None, "progress.stage": "🔄 Auto-recovered", "updated_at": now_iso()}})
            recovered += 1
    return recovered


async def save_checkpoint(run_id: str, server_slug: str, pending_ids: list, completed_ids: list):
    await checkpoints_col.update_one({"_id": run_id}, {"$set": {"server_slug": server_slug, "pending_course_ids": pending_ids, "completed_ids": completed_ids, "updated_at": now_iso()}}, upsert=True)


async def clear_checkpoint(run_id: str):
    await checkpoints_col.delete_one({"_id": run_id})


async def get_active_checkpoints() -> list:
    return [d async for d in checkpoints_col.find({})]


async def verify_staff_login(username: str, password: str):
    u = await staff_col.find_one({"username": username.strip().lower()})
    if u and u.get("password_hash") == hash_pin(password):
        return {"username": u["username"], "role": u.get("role", "viewer")}
    return None


async def create_staff_user(username: str, password: str, role: str = "operator"):
    uname = username.strip().lower()
    await staff_col.update_one({"username": uname}, {"$set": {"username": uname, "password_hash": hash_pin(password), "role": role, "updated_at": now_iso()}}, upsert=True)


async def list_staff_users() -> list:
    res = []
    async for u in staff_col.find({}, {"password_hash": 0}):
        u.pop("_id", None)
        res.append(u)
    return res


async def delete_staff_user(username: str) -> bool:
    if username == "admin":
        return False
    return (await staff_col.delete_one({"username": username})).deleted_count > 0


async def create_magic_token(username: str = "admin", role: str = "superadmin", ttl_sec: int = 86400 * 7) -> str:
    tok = secrets.token_urlsafe(24)
    await tokens_col.insert_one({"_id": tok, "username": username, "role": role, "expires_at": time.time() + ttl_sec})
    return tok


async def verify_magic_token(tok: str):
    if not tok:
        return None
    doc = await tokens_col.find_one({"_id": tok})
    if not doc:
        return None
    if time.time() > float(doc.get("expires_at", 0)):
        await tokens_col.delete_one({"_id": tok})
        return None
    return {"username": doc["username"], "role": doc["role"]}


async def save_combo_batch(name: str, items: list) -> str:
    cid = secrets.token_hex(4)
    await combos_col.insert_one({"_id": cid, "name": name, "items": items, "created_at": now_iso()})
    return cid


async def list_combo_batches() -> list:
    res = []
    async for d in combos_col.find({}).sort("created_at", -1):
        d["id"] = d.pop("_id")
        res.append(d)
    return res


async def get_full_dashboard_stats(server_slug: str = None) -> dict:
    q = {"server_slug": server_slug} if server_slug and server_slug != "ALL" else {}
    total_courses = scanned_courses = recorded_courses = live_courses = total_videos = total_pdfs = 0
    seen = set()

    for col in ([scanned_col, scanned_overflow_col] if scanned_overflow_col is not None else [scanned_col]):
        async for d in col.find(q, {"is_scanned": 1, "batch_status": 1, "stats": 1}):
            if d["_id"] in seen:
                continue
            seen.add(d["_id"])
            total_courses += 1
            if d.get("is_scanned"):
                scanned_courses += 1
            if d.get("batch_status") == "recorded":
                recorded_courses += 1
            else:
                live_courses += 1
            st = d.get("stats") or {}
            total_videos += st.get("videos", 0)
            total_pdfs += st.get("pdfs", 0)

    up_courses = await uploaded_col.count_documents(q)
    up_videos = up_pdfs = 0
    async for d in uploaded_col.find(q, {"subjects": 1}):
        for s in d.get("subjects", []):
            for c in s.get("chapters", []):
                for l in c.get("lessons", []):
                    if l.get("video"):
                        up_videos += 1
                    up_pdfs += len(l.get("pdfs") or [])

    storage = await get_mongo_storage_mb()
    workers = await list_workers()
    active_job = await jobs_col.find_one({"status": "running"})
    gset = await get_settings()

    return {
        "servers_count": await servers_col.count_documents({}),
        "total_courses": total_courses, "scanned_courses": scanned_courses,
        "pending_scan_courses": max(0, total_courses - scanned_courses),
        "recorded_courses": recorded_courses, "live_courses": live_courses,
        "part1_videos": total_videos, "part1_pdfs": total_pdfs,
        "part2_courses": up_courses, "part2_videos": up_videos, "part2_pdfs": up_pdfs,
        "thumbs_cached": await thumbs_col.count_documents({}),
        "workers_total": len(workers), "workers_online": sum(1 for w in workers if w.get("online")),
        "dl_speed": ((active_job or {}).get("progress") or {}).get("dl_speed", "0 MB/s"),
        "up_speed": ((active_job or {}).get("progress") or {}).get("up_speed", "0 MB/s"),
        "errors_count": await errors_col.count_documents({}),
        "storage": storage, "today_uploaded_gb": round((gset.get("today_uploaded_bytes", 0)) / (1024 ** 3), 2),
        "last_daily_scan": gset.get("last_daily_scan"),
    }


async def dump_dual_vault(server_slug: str = None) -> tuple:
    q = {"server_slug": server_slug} if server_slug and server_slug != "ALL" else {}
    p1, seen = [], set()
    for col in ([scanned_col, scanned_overflow_col] if scanned_overflow_col is not None else [scanned_col]):
        async for d in col.find(q):
            if d["_id"] not in seen:
                seen.add(d["_id"])
                p1.append(d)
    p2 = [d async for d in uploaded_col.find(q)]
    return p1, p2
