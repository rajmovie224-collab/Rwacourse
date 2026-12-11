import json
import time
import random
import asyncio
import aiohttp
from urllib.parse import urlencode
from config import (
    API_CONCURRENCY,
    REQ_DELAY_MIN,
    REQ_DELAY_MAX,
    RETRY_BACKOFF,
    CIRCUIT_BREAKER_THRESHOLD,
    CIRCUIT_BREAKER_COOLDOWN_SEC,
)
from db import get_settings, update_setting, get_server, log_error, DEFAULT_RWA_SERVER

_SEM = asyncio.Semaphore(API_CONCURRENCY)
_LAST_REQ_TS = 0.0
_WORKER_IDX = 0
_CONSECUTIVE_BLOCKS = 0
_CIRCUIT_OPEN_UNTIL = 0.0

_UA_POOL = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Linux; Android 13; SM-E135F) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Mobile Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
]


def extract_json_path(obj, path: str, default=None):
    """Dot-notation JSON path resolver (e.g., 'data.items', 'video.url')."""
    if obj is None:
        return default
    if not path:
        return obj
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return default
    return cur


def build_server_template_json() -> dict:
    """Downloadable JSON format template for adding any new server via upload."""
    tpl = dict(DEFAULT_RWA_SERVER)
    tpl["slug"] = "my_custom_server"
    tpl["name"] = "My Custom Academy Server"
    tpl["_instructions"] = (
        "Is JSON format mein apna server fill karke Admin Panel -> Multi-Server Manager mein upload karo. "
        "Placeholders allowed in endpoints: {base_url}, {course_id}, {subject_id}, {chapter_id}, {lesson_id}, {cursor}."
    )
    return tpl


def normalize_uploaded_server_json(raw: dict) -> dict:
    """Validates and normalizes an uploaded server JSON config."""
    if not isinstance(raw, dict):
        raise ValueError("Uploaded file must be a JSON object")
    name = (raw.get("name") or "").strip()
    slug = (raw.get("slug") or name).strip().lower().replace(" ", "_")
    base_url = (raw.get("base_url") or "").strip().rstrip("/")
    if not slug or not base_url:
        raise ValueError("'name'/'slug' aur 'base_url' mandatory hain.")
    cleaned = dict(raw)
    cleaned.pop("_instructions", None)
    cleaned["slug"] = slug
    cleaned["name"] = name or slug
    cleaned["base_url"] = base_url
    cleaned.setdefault("adapter_type", "rwa_php")
    cleaned.setdefault("enabled", True)
    cleaned.setdefault("headers", {})
    cleaned.setdefault("cookies", {})
    cleaned.setdefault("extra_params", {})
    cleaned.setdefault("additional_links", {})
    cleaned.setdefault("endpoints", dict(DEFAULT_RWA_SERVER["endpoints"]))
    cleaned.setdefault("response_paths", dict(DEFAULT_RWA_SERVER["response_paths"]))
    return cleaned


def _format_endpoint(server: dict, ep_key: str, **kwargs) -> str:
    eps = server.get("endpoints") or {}
    tpl = eps.get(ep_key) or DEFAULT_RWA_SERVER["endpoints"].get(ep_key, "")
    vals = {
        "base_url": (server.get("base_url") or "").rstrip("/"),
        "course_id": kwargs.get("course_id", ""),
        "subject_id": kwargs.get("subject_id", ""),
        "chapter_id": kwargs.get("chapter_id", ""),
        "lesson_id": kwargs.get("lesson_id", ""),
        "cursor": kwargs.get("cursor", ""),
    }
    url = tpl.format(**vals)
    extra = dict(server.get("extra_params") or {})
    if kwargs.get("cursor") and "{cursor}" not in tpl:
        extra["cursor"] = kwargs["cursor"]
    if extra:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}{urlencode(extra)}"
    return url


def _build_server_headers(server: dict) -> dict:
    h = dict(server.get("headers") or {})
    h.setdefault("User-Agent", random.choice(_UA_POOL))
    cookies = server.get("cookies") or {}
    if isinstance(cookies, dict) and cookies:
        cookie_str = "; ".join(f"{k}={v}" for k, v in cookies.items())
        h["Cookie"] = cookie_str
    elif isinstance(cookies, str) and cookies.strip():
        h["Cookie"] = cookies.strip()
    return h


def _pick_proxy(server: dict, st: dict):
    global _WORKER_IDX
    override = (server.get("proxy_override") or "").strip().rstrip("/")
    if override:
        return override
    if not st.get("use_cf_worker"):
        return None
    disabled = set(st.get("disabled_workers") or [])
    pool = [u.strip().rstrip("/") for u in (st.get("cf_worker_urls") or []) if u.strip() and u.strip().rstrip("/") not in disabled]
    if not pool:
        return None
    w = pool[_WORKER_IDX % len(pool)]
    _WORKER_IDX += 1
    return w


async def polite_server_get(server: dict, url: str, status_cb=None):
    """
    Multi-Server Anti-Block Request Engine with Circuit Breaker + Rotating Proxies.
    """
    global _LAST_REQ_TS, _CONSECUTIVE_BLOCKS, _CIRCUIT_OPEN_UNTIL
    st = await get_settings()
    mult = float(st.get("delay_multiplier", 1.0))
    slug = server.get("slug", "unknown")

    # Circuit Breaker check
    now_real = time.time()
    if now_real < _CIRCUIT_OPEN_UNTIL:
        wait_cb = int(_CIRCUIT_OPEN_UNTIL - now_real)
        if status_cb:
            await status_cb(f"🛡️ Anti-Block Circuit Breaker active ({wait_cb}s remaining)...")
        await asyncio.sleep(min(wait_cb, 30))

    async with _SEM:
        now = time.monotonic()
        gap = random.uniform(REQ_DELAY_MIN, REQ_DELAY_MAX) * mult
        if gap - (now - _LAST_REQ_TS) > 0:
            await asyncio.sleep(gap - (now - _LAST_REQ_TS))

        target_headers = _build_server_headers(server)

        async with aiohttp.ClientSession() as sess:
            for attempt in range(len(RETRY_BACKOFF) + 1):
                proxy_url = _pick_proxy(server, st)
                req_url = proxy_url if proxy_url else url
                req_params = {"url": url} if proxy_url else None
                send_headers = (
                    {
                        "User-Agent": target_headers.get("User-Agent", _UA_POOL[0]),
                        "X-Target-Headers": json.dumps(target_headers),
                    }
                    if proxy_url
                    else target_headers
                )

                try:
                    _LAST_REQ_TS = time.monotonic()
                    async with sess.get(req_url, params=req_params, headers=send_headers, timeout=30) as resp:
                        if resp.status == 200:
                            _CONSECUTIVE_BLOCKS = 0
                            try:
                                return await resp.json(content_type=None)
                            except Exception as je:
                                txt = await resp.text()
                                await log_error("API", f"Invalid JSON from {slug}", f"{je} | {txt[:300]}", slug)
                                return None

                        if resp.status in (403, 429, 500, 502, 503, 504):
                            _CONSECUTIVE_BLOCKS += 1
                            await log_error(
                                "PROXY" if proxy_url else "API",
                                f"HTTP {resp.status} on {slug}",
                                f"URL: {url} | Proxy: {proxy_url or 'Direct'}",
                                slug,
                            )
                            if _CONSECUTIVE_BLOCKS >= CIRCUIT_BREAKER_THRESHOLD:
                                _CIRCUIT_OPEN_UNTIL = time.time() + CIRCUIT_BREAKER_COOLDOWN_SEC
                                _CONSECUTIVE_BLOCKS = 0
                                await log_error("PROXY", f"Circuit Breaker triggered ({CIRCUIT_BREAKER_COOLDOWN_SEC}s cooldown)", url, slug)
                                return None
                            if attempt < len(RETRY_BACKOFF):
                                cool = RETRY_BACKOFF[attempt] + random.uniform(1, 3)
                                if status_cb:
                                    await status_cb(f"⏳ HTTP {resp.status} ({slug}) — {int(cool)}s cooldown...")
                                await asyncio.sleep(cool)
                                continue
                        return None
                except Exception as e:
                    await log_error("API", f"Network exception on {slug}: {e}", url, slug)
                    if attempt < len(RETRY_BACKOFF):
                        await asyncio.sleep(RETRY_BACKOFF[attempt])
                    else:
                        return None
    return None


# ================= UNIFIED DATA FETCHERS FOR ANY SERVER =================
async def fetch_server_batches(server_slug: str) -> list:
    server = await get_server(server_slug)
    if not server:
        return []
    url = _format_endpoint(server, "batches")
    res = await polite_server_get(server, url)
    if not res:
        return []
    paths = server.get("response_paths") or DEFAULT_RWA_SERVER["response_paths"]
    raw_list = extract_json_path(res, paths.get("batches_list", "batches"), [])
    if not isinstance(raw_list, list):
        return []
    out = []
    for item in raw_list:
        out.append({
            "id": str(extract_json_path(item, paths.get("batch_id", "id"), "")),
            "title": str(extract_json_path(item, paths.get("batch_title", "title"), "Untitled")),
            "thumbnail": str(extract_json_path(item, paths.get("batch_thumb", "thumbnail"), "") or ""),
        })
    return out


async def fetch_server_paginated(server: dict, ep_key: str, course_id: str, subject_id: str = "", chapter_id: str = "", status_cb=None) -> list:
    paths = server.get("response_paths") or DEFAULT_RWA_SERVER["response_paths"]
    items = []
    cursor = None
    seen = set()
    while True:
        url = _format_endpoint(
            server,
            ep_key,
            course_id=course_id,
            subject_id=subject_id,
            chapter_id=chapter_id,
            cursor=cursor or "",
        )
        res = await polite_server_get(server, url, status_cb=status_cb)
        if not res:
            break
        batch = extract_json_path(res, paths.get("items_list", "data.items"), [])
        if not isinstance(batch, list):
            break
        for raw in batch:
            items.append({
                "id": str(extract_json_path(raw, paths.get("item_id", "id"), "")),
                "title": str(extract_json_path(raw, paths.get("item_title", "title"), "")),
                "thumbnailUrl": str(extract_json_path(raw, paths.get("item_thumb", "thumbnailUrl"), "") or ""),
                "raw": raw,
            })
        nxt = extract_json_path(res, paths.get("next_cursor", "data.nextCursor"))
        if not nxt or nxt in seen:
            break
        seen.add(nxt)
        cursor = nxt
    return items


async def fetch_server_play(server: dict, course_id: str, lesson_id: str, status_cb=None) -> dict:
    paths = server.get("response_paths") or DEFAULT_RWA_SERVER["response_paths"]
    url = _format_endpoint(server, "play", course_id=course_id, lesson_id=lesson_id)
    res = await polite_server_get(server, url, status_cb=status_cb)
    if not res:
        return {}
    # Always preserve original master playlist.m3u8 URL!
    video_url = extract_json_path(res, paths.get("video_url", "video.url"), "") or ""
    raw_pdfs = extract_json_path(res, paths.get("pdfs_list", "pdfs"), []) or []
    pdfs = []
    if isinstance(raw_pdfs, list):
        for p in raw_pdfs:
            if isinstance(p, dict):
                pdfs.append({
                    "title": str(extract_json_path(p, paths.get("pdf_title", "title"), "") or ""),
                    "url": str(extract_json_path(p, paths.get("pdf_url", "url"), "") or ""),
                })
    thumb = extract_json_path(res, paths.get("play_thumb", "thumbnailUrl"), "") or ""
    return {"video_url": str(video_url), "pdfs": pdfs, "thumbnail": str(thumb)}


# ================= LIVE SERVER TESTER & PROXY HEALTH CHECKER =================
async def test_server_connection(server: dict) -> dict:
    t0 = time.monotonic()
    url = _format_endpoint(server, "batches")
    headers = _build_server_headers(server)
    try:
        async with aiohttp.ClientSession() as sess:
            async with sess.get(url, headers=headers, timeout=20) as resp:
                ms = int((time.monotonic() - t0) * 1000)
                text = await resp.text()
                sample_count = 0
                ok = resp.status == 200
                if ok:
                    try:
                        data = json.loads(text)
                        paths = server.get("response_paths") or DEFAULT_RWA_SERVER["response_paths"]
                        lst = extract_json_path(data, paths.get("batches_list", "batches"), [])
                        sample_count = len(lst) if isinstance(lst, list) else 0
                    except Exception:
                        ok = False
                return {
                    "ok": ok,
                    "http_status": resp.status,
                    "latency_ms": ms,
                    "batches_detected": sample_count,
                    "tested_url": url,
                    "preview": text[:280],
                }
    except Exception as e:
        return {"ok": False, "http_status": 0, "latency_ms": 0, "error": str(e), "tested_url": url}


async def test_all_proxies() -> list:
    st = await get_settings()
    urls = [u.strip().rstrip("/") for u in (st.get("cf_worker_urls") or []) if u.strip()]
    results = []
    disabled = []
    async with aiohttp.ClientSession() as sess:
        for u in urls:
            t0 = time.monotonic()
            try:
                async with sess.get(u, timeout=12) as r:
                    ms = int((time.monotonic() - t0) * 1000)
                    healthy = r.status == 200
                    if not healthy:
                        disabled.append(u)
                    results.append({"url": u, "ok": healthy, "status": r.status, "latency_ms": ms})
            except Exception as e:
                disabled.append(u)
                results.append({"url": u, "ok": False, "status": 0, "latency_ms": 0, "error": str(e)})
    await update_setting("disabled_workers", disabled)
    return results


# ================= BROKEN LINK AUDITOR =================
async def audit_course_links(server_slug: str, tree: dict) -> dict:
    """Checks a lightweight HEAD/GET on video & PDF links to detect 403/404 dead links."""
    server = await get_server(server_slug)
    headers = _build_server_headers(server) if server else {"User-Agent": _UA_POOL[0]}
    broken = []
    checked = 0

    async with aiohttp.ClientSession(headers=headers) as sess:
        for s in tree.get("subjects", []):
            for c in s.get("chapters", []):
                for l in c.get("lessons", []):
                    urls_to_check = []
                    if l.get("video_url"):
                        urls_to_check.append(("video", l["video_url"]))
                    for p in l.get("pdfs") or []:
                        if p.get("url"):
                            urls_to_check.append(("pdf", p["url"]))
                    for kind, u in urls_to_check:
                        checked += 1
                        try:
                            async with sess.head(u, timeout=10, allow_redirects=True) as r:
                                if r.status >= 400:
                                    broken.append({
                                        "lesson_id": l.get("id"),
                                        "title": l.get("title"),
                                        "type": kind,
                                        "status": r.status,
                                        "url": u,
                                    })
                        except Exception as e:
                            broken.append({
                                "lesson_id": l.get("id"),
                                "title": l.get("title"),
                                "type": kind,
                                "status": 0,
                                "url": u,
                                "error": str(e),
                            })
                        await asyncio.sleep(0.15)
    return {"checked": checked, "broken_count": len(broken), "broken": broken}
