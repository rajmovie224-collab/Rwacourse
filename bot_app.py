import os
import re
import time
import string
import asyncio
import psutil
from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo, Message, CallbackQuery
from pyrogram.errors import MessageNotModified, FloodWait

from config import API_ID, API_HASH, BOT_TOKEN, ADMIN_IDS, PUBLIC_URL, EXPORT_TMP_DIR
from db import (
    list_servers,
    get_server,
    get_scanned_course,
    list_scanned_courses,
    update_course_meta,
    get_uploaded_lesson_map,
    enqueue_termux_job,
    list_workers,
    get_error_logs,
    clear_error_logs,
    create_magic_token,
    get_full_dashboard_stats,
    log_error,
)
from scanner import sync_server_batch_list, run_batch_force_scan, run_daily_auto_scan_all, SCAN_STATE
from exporters import safe_filename, build_m3u_playlist, build_offline_html, export_dual_vault_zip, format_rich_txt_caption

bot = Client("rwa_render_brain_v4", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN, in_memory=True)
BOT_UI = {}


def get_ui(uid: int) -> dict:
    if uid not in BOT_UI:
        BOT_UI[uid] = {"server_slug": "rwa_main", "prompt": None, "multi_sel": set(), "quality": "best"}
    return BOT_UI[uid]


def is_admin(uid: int) -> bool:
    return uid in ADMIN_IDS


async def safe_edit(msg, text: str, kb=None):
    try:
        await msg.edit_text(text, reply_markup=kb, disable_web_page_preview=True)
    except MessageNotModified:
        pass
    except FloodWait as e:
        await asyncio.sleep(e.value)
    except Exception:
        pass


async def notify_admins(text: str):
    for aid in ADMIN_IDS:
        try:
            await bot.send_message(aid, text, disable_web_page_preview=True)
        except Exception:
            pass


def _badge(doc: dict) -> str:
    if not doc.get("is_scanned"):
        return "⬜"
    return "📼" if doc.get("batch_status") == "recorded" else "✅"


@bot.on_message(filters.command(["start", "menu"]) & filters.private)
async def start_cmd(client, message: Message):
    if not is_admin(message.from_user.id):
        return
    ui = get_ui(message.from_user.id)
    srv = await get_server(ui["server_slug"]) or {"name": ui["server_slug"], "slug": ui["server_slug"]}
    stats = await get_full_dashboard_stats(ui["server_slug"])

    rows = []
    if PUBLIC_URL.startswith("https://"):
        tok = await create_magic_token("admin", "superadmin", 86400)
        rows.append([InlineKeyboardButton("🖥️ Open 3D Aasmani Admin Panel", web_app=WebAppInfo(url=f"{PUBLIC_URL}/?magic={tok}"))])

    rows.extend([
        [InlineKeyboardButton(f"🌐 Server: {srv['name'][:20]}", callback_data="pick_server"),
         InlineKeyboardButton("🔄 Sync List", callback_data="sync_srv")],
        [InlineKeyboardButton("🔍 Search Course", callback_data="ask_search"),
         InlineKeyboardButton("🔤 A-Z Courses", callback_data="az_menu")],
        [InlineKeyboardButton("✅ Scanned Courses", callback_data="list_scanned:0"),
         InlineKeyboardButton("☑️ Multi Force Scan", callback_data="multi_scan:0")],
        [InlineKeyboardButton("📊 Pro Stats & Speeds", callback_data="pro_stats"),
         InlineKeyboardButton("🚨 Error Logs", callback_data="err_logs:ALL")],
        [InlineKeyboardButton("⏰ Run Daily Scan", callback_data="run_daily"),
         InlineKeyboardButton("📱 Termux Status", callback_data="termux_st")],
    ])

    await message.reply_text(
        f"⚡ **RWA Hybrid Pro v4 Control Center**\n\n"
        f"🌐 **Server:** `{srv['name']}` (`{srv['slug']}`)\n"
        f"📚 **Courses:** `{stats['scanned_courses']}/{stats['total_courses']}` Scanned | "
        f"🔴 `{stats['live_courses']}` Live | 📼 `{stats['recorded_courses']}` Rec\n"
        f"⚡ **Speeds:** Scan `{SCAN_STATE['scan_speed_cpm']} cls/m` | DL `{stats['dl_speed']}` | UL `{stats['up_speed']}`\n"
        f"📱 **Termux:** `{stats['workers_online']}/{stats['workers_total']}` Online | 🗄️ `{stats['storage']['primary_mb']} MB / 512 MB`",
        reply_markup=InlineKeyboardMarkup(rows),
    )


@bot.on_message(filters.command("panel") & filters.private)
async def panel_cmd(client, message: Message):
    if not is_admin(message.from_user.id):
        return
    tok = await create_magic_token("admin", "superadmin", 86400)
    base = PUBLIC_URL or "http://localhost:10000"
    url = f"{base}/?magic={tok}"
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("🚀 Open 3D Aasmani Panel", web_app=WebAppInfo(url=url))]]) if base.startswith("https://") else None
    await message.reply_text(f"🛡️ **1-Click Magic Admin Link (24h):**\n\n`{url}`", reply_markup=kb)


@bot.on_message(filters.text & filters.private & ~filters.command(["start", "menu", "panel"]))
async def text_handler(client, message: Message):
    uid = message.from_user.id
    if not is_admin(uid):
        return
    ui = get_ui(uid)
    if ui.get("prompt") == "search":
        ui["prompt"] = None
        slug = ui["server_slug"]
        courses = await list_scanned_courses(slug)
        q = message.text.strip().lower()
        matches = [c for c in courses if q in c.get("title", "").lower() or q == str(c.get("course_id"))][:15]
        if not matches:
            return await message.reply_text("❌ Koi course nahi mila. Pehle `🔄 Sync List` dabao.")
        btns = [[InlineKeyboardButton(f"{_badge(c)} [P{c.get('priority',3)}] {c['title'][:36]}", callback_data=f"vc:{c['course_id']}")] for c in matches]
        return await message.reply_text(f"**{len(matches)} Courses Mile (`{slug}`):**", reply_markup=InlineKeyboardMarkup(btns))


@bot.on_callback_query()
async def cb_router(client, cb: CallbackQuery):
    uid = cb.from_user.id
    if not is_admin(uid):
        return await cb.answer("Not authorized", show_alert=True)
    ui = get_ui(uid)
    data = cb.data
    slug = ui["server_slug"]

    try:
        if data == "pick_server":
            servers = await list_servers()
            btns = [[InlineKeyboardButton(f"{'✅ ' if s['slug']==slug else '🌐 '}{s['name']}", callback_data=f"set_srv:{s['slug']}")] for s in servers]
            await safe_edit(cb.message, "🌐 **Select Active Server:**", InlineKeyboardMarkup(btns))
            return await cb.answer()

        if data.startswith("set_srv:"):
            ui["server_slug"] = data.split(":")[1]
            ui["multi_sel"].clear()
            await cb.answer(f"Switched to {ui['server_slug']}")
            return await start_cmd(client, cb.message)

        if data == "sync_srv":
            await cb.answer("Syncing server...")
            r = await sync_server_batch_list(slug)
            return await cb.message.reply_text(f"✅ `{slug}` Synced: `{r['total']}` courses (`+{r['new']}` new)")

        if data == "ask_search":
            ui["prompt"] = "search"
            await cb.message.reply_text(f"🔍 Course naam ya ID bhejo (`{slug}`):")
            return await cb.answer()

        if data == "pro_stats":
            t0 = time.monotonic()
            st = await get_full_dashboard_stats(slug)
            ping = int((time.monotonic() - t0) * 1000)
            mem = psutil.virtual_memory()
            cpu = psutil.cpu_percent(interval=0.05)
            stor = st["storage"]
            mbar = "█" * int(min(10, stor["primary_pct"] // 10)) + "░" * (10 - int(min(10, stor["primary_pct"] // 10)))
            text = (
                f"📊 **HYBRID PRO v4 STATS (`{slug}`)**\n"
                f"━━━━━━━━━━━━━━━━━━━━━━\n"
                f"⚡ **Ping:** `{ping}ms` | **Render:** CPU `{cpu}%` RAM `{mem.percent}%`\n"
                f"🏎️ **Live Speeds:**\n"
                f"  • Scan: `{SCAN_STATE['scan_speed_cpm']} cls/min`\n"
                f"  • Download: `{st['dl_speed']}` | Upload: `{st['up_speed']}`\n\n"
                f"📚 **Courses:** `{st['scanned_courses']}/{st['total_courses']}` Scanned\n"
                f"  • 🔴 Live: `{st['live_courses']}` | 📼 Recorded: `{st['recorded_courses']}` | ⬜ Pending: `{st['pending_scan_courses']}`\n"
                f"📦 **Media:** P1 `{st['part1_videos']}V / {st['part1_pdfs']}P` | P2 `{st['part2_videos']}V / {st['part2_pdfs']}P`\n"
                f"📱 **Termux:** `{st['workers_online']}/{st['workers_total']}` Online | Today `{st['today_uploaded_gb']} GB`\n"
                f"🗄️ **MongoDB:** `[{mbar}] {stor['primary_mb']}/512 MB ({stor['primary_pct']}%)`"
            )
            await safe_edit(cb.message, text, InlineKeyboardMarkup([[InlineKeyboardButton("🔄 Refresh", callback_data="pro_stats"), InlineKeyboardButton("💾 Dual ZIP", callback_data="dl_zip")]]))
            return await cb.answer()

        if data == "dl_zip":
            await cb.answer("Creating Dual-Vault ZIP...")
            zp = await export_dual_vault_zip(slug)
            return await cb.message.reply_document(zp, caption=f"🗄️ **Dual-Vault Backup (`{slug}`)**")

        if data.startswith("err_logs:"):
            src = data.split(":")[1]
            logs = await get_error_logs(src, 12)
            body = "✅ Zero errors!" if not logs else f"🚨 **Error Logs (`{src}`)** *(Tap to copy)*:\n```text\n" + "\n".join(f"[{l['created_at'][:19]}] [{l['source']}] {l['message']}" for l in logs)[:3400] + "\n```"
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton(x, callback_data=f"err_logs:{x}") for x in ("ALL", "API", "PROXY", "TERMUX")],
                [InlineKeyboardButton("🔄 Refresh", callback_data=f"err_logs:{src}"), InlineKeyboardButton("🗑️ Clear", callback_data="clr_err")],
            ])
            await safe_edit(cb.message, body, kb)
            return await cb.answer()

        if data == "clr_err":
            await clear_error_logs()
            return await cb.answer("🗑️ Logs cleared!", show_alert=True)

        if data == "termux_st":
            ws = await list_workers()
            txt = "📱 No Termux worker online." if not ws else "\n".join(
                f"• **{w['id']}** {'🟢 ONLINE' if w.get('online') else '🔴 OFFLINE'} | 🔋 `{w.get('battery_pct','?')}%` | 💾 `{w.get('free_gb','?')}GB`\n  `{w.get('current_status','Idle')}`"
                for w in ws
            )
            await safe_edit(cb.message, f"📱 **Termux Workers:**\n\n{txt}", InlineKeyboardMarkup([[InlineKeyboardButton("🔄 Refresh", callback_data="termux_st")]]))
            return await cb.answer()

        if data == "run_daily":
            if SCAN_STATE["running"]:
                return await cb.answer("⚠️ Scan already running!", show_alert=True)
            asyncio.create_task(run_daily_auto_scan_all(notify_admins))
            return await cb.answer("⏰ Daily Auto-Scan started!", show_alert=True)

        if data == "az_menu":
            letters = list(string.ascii_uppercase) + ["0-9", "ALL"]
            rows = [ [InlineKeyboardButton(ch, callback_data=f"az:{ch}:0") for ch in letters[i:i+6]] for i in range(0, len(letters), 6) ]
            await safe_edit(cb.message, f"🔤 **A-Z Courses (`{slug}`):**", InlineKeyboardMarkup(rows))
            return await cb.answer()

        if data.startswith("az:"):
            _, letter, ps = data.split(":")
            page = int(ps)
            courses = await list_scanned_courses(slug)
            flt = [c for c in courses if letter == "ALL" or (re.sub(r"^[^A-Za-z0-9]+", "", c.get("title","")).upper().startswith(letter) if letter != "0-9" else bool(re.match(r"^\d", c.get("title",""))))]
            flt.sort(key=lambda x: x.get("title", "").lower())
            pages = max(1, (len(flt) + 9) // 10)
            page = max(0, min(page, pages - 1))
            btns = [[InlineKeyboardButton(f"{_badge(c)} {c['title'][:38]} ({c['course_id']})", callback_data=f"vc:{c['course_id']}")] for c in flt[page*10:(page+1)*10]]
            nav = ([InlineKeyboardButton("⬅️", callback_data=f"az:{letter}:{page-1}")] if page > 0 else []) + [InlineKeyboardButton("🔤", callback_data="az_menu")] + ([InlineKeyboardButton("➡️", callback_data=f"az:{letter}:{page+1}")] if page+1 < pages else [])
            btns.append(nav)
            await safe_edit(cb.message, f"🔤 **[{letter}] Page {page+1}/{pages}** (`{len(flt)}` total):", InlineKeyboardMarkup(btns))
            return await cb.answer()

        if data.startswith("list_scanned:"):
            page = int(data.split(":")[1])
            courses = await list_scanned_courses(slug, only_scanned=True)
            pages = max(1, (len(courses) + 9) // 10)
            page = max(0, min(page, pages - 1))
            btns = [[InlineKeyboardButton(f"{_badge(c)} [P{c.get('priority',3)}] {c['title'][:36]}", callback_data=f"vc:{c['course_id']}")] for c in courses[page*10:(page+1)*10]]
            nav = ([InlineKeyboardButton("⬅️", callback_data=f"list_scanned:{page-1}")] if page > 0 else []) + ([InlineKeyboardButton("➡️", callback_data=f"list_scanned:{page+1}")] if page+1 < pages else [])
            if nav:
                btns.append(nav)
            await safe_edit(cb.message, f"✅ **Scanned Courses (`{slug}`)** — `{len(courses)}` total:", InlineKeyboardMarkup(btns))
            return await cb.answer()

        if data.startswith("multi_scan:"):
            page = int(data.split(":")[1])
            courses = await list_scanned_courses(slug)
            pages = max(1, (len(courses) + 9) // 10)
            page = max(0, min(page, pages - 1))
            btns = [
                [InlineKeyboardButton(f"{'☑️' if str(c['course_id']) in ui['multi_sel'] else '⬜'} {_badge(c)} {c['title'][:34]}", callback_data=f"mst:{c['course_id']}:{page}")]
                for c in courses[page*10:(page+1)*10]
            ]
            nav = ([InlineKeyboardButton("⬅️", callback_data=f"multi_scan:{page-1}")] if page > 0 else []) + [InlineKeyboardButton(f"🚀 Scan ({len(ui['multi_sel'])})", callback_data="ms_go")] + ([InlineKeyboardButton("➡️", callback_data=f"multi_scan:{page+1}")] if page+1 < pages else [])
            btns.append(nav)
            btns.append([InlineKeyboardButton("Select Page (10)", callback_data=f"msp:{page}"), InlineKeyboardButton("Clear", callback_data=f"msc:{page}")])
            await safe_edit(cb.message, f"☑️ **Multi-Select Force Scan (`{slug}`)** — Selected: `{len(ui['multi_sel'])}`:", InlineKeyboardMarkup(btns))
            return await cb.answer()

        if data.startswith("mst:"):
            _, cid, p = data.split(":")
            ui["multi_sel"].discard(cid) if cid in ui["multi_sel"] else ui["multi_sel"].add(cid)
            cb.data = f"multi_scan:{p}"
            return await cb_router(client, cb)

        if data.startswith("msp:"):
            p = int(data.split(":")[1])
            courses = await list_scanned_courses(slug)
            for c in courses[p*10:(p+1)*10]:
                ui["multi_sel"].add(str(c["course_id"]))
            cb.data = f"multi_scan:{p}"
            return await cb_router(client, cb)

        if data.startswith("msc:"):
            ui["multi_sel"].clear()
            cb.data = f"multi_scan:{data.split(':')[1]}"
            return await cb_router(client, cb)

        if data == "ms_go":
            if not ui["multi_sel"]:
                return await cb.answer("❌ Select at least 1 course!", show_alert=True)
            picked = list(ui["multi_sel"])
            ui["multi_sel"].clear()
            asyncio.create_task(run_batch_force_scan(slug, picked, mode="force", bot_notify_cb=notify_admins))
            return await cb.answer(f"🚀 Scanning {len(picked)} courses (Subject-by-Subject Save)!", show_alert=True)

        if data.startswith("vc:"):
            cid = data.split(":")[1]
            doc = await get_scanned_course(slug, cid)
            if not doc:
                return await cb.answer("Not found", show_alert=True)
            up_map = await get_uploaded_lesson_map(slug, cid)
            st = doc.get("stats") or {}
            sm = doc.get("scan_mode", "off")
            q = ui.get("quality", "best")
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("📄 Tree TXT", callback_data=f"dl:{cid}:tree"), InlineKeyboardButton("📃 Flat TXT", callback_data=f"dl:{cid}:flat")],
                [InlineKeyboardButton("🎬 M3U", callback_data=f"dl:{cid}:m3u"), InlineKeyboardButton("🌐 Offline HTML", callback_data=f"dl:{cid}:html")],
                [InlineKeyboardButton("🔄 Force Scan", callback_data=f"fs1:{cid}"), InlineKeyboardButton(f"🔄 Mode: {sm.upper()}", callback_data=f"csm:{cid}")],
                [InlineKeyboardButton(f"⭐ P{doc.get('priority',3)}", callback_data=f"cpr:{cid}"), InlineKeyboardButton(f"📡 {doc.get('batch_status','live').upper()}", callback_data=f"cst:{cid}")],
                [InlineKeyboardButton(f"🎥 Q: {q.upper()}", callback_data=f"cq:{cid}"), InlineKeyboardButton("📱 Queue Termux", callback_data=f"qt:{cid}")],
            ])
            await safe_edit(cb.message, format_rich_txt_caption(doc) + f"\n📦 **Uploaded (Part 2):** `{len(up_map)}/{st.get('classes',0)}`", kb)
            return await cb.answer()

        if data.startswith("csm:"):
            cid = data.split(":")[1]
            doc = await get_scanned_course(slug, cid)
            order = ["off", "daily", "one_time"]
            nxt = order[(order.index(doc.get("scan_mode", "off")) + 1) % 3]
            await update_course_meta(slug, cid, {"scan_mode": nxt})
            cb.data = f"vc:{cid}"
            return await cb_router(client, cb)

        if data.startswith("cpr:"):
            cid = data.split(":")[1]
            doc = await get_scanned_course(slug, cid)
            await update_course_meta(slug, cid, {"priority": (int(doc.get("priority", 3)) % 4) + 1})
            cb.data = f"vc:{cid}"
            return await cb_router(client, cb)

        if data.startswith("cst:"):
            cid = data.split(":")[1]
            doc = await get_scanned_course(slug, cid)
            await update_course_meta(slug, cid, {"batch_status": "recorded" if doc.get("batch_status","live") == "live" else "live"})
            cb.data = f"vc:{cid}"
            return await cb_router(client, cb)

        if data.startswith("cq:"):
            cid = data.split(":")[1]
            order = ["best", "1080", "720", "480", "360"]
            ui["quality"] = order[(order.index(ui.get("quality", "best")) + 1) % 5]
            cb.data = f"vc:{cid}"
            return await cb_router(client, cb)

        if data.startswith("fs1:"):
            cid = data.split(":")[1]
            asyncio.create_task(run_batch_force_scan(slug, [cid], force_refresh_links=True, mode="force", bot_notify_cb=notify_admins))
            return await cb.answer("🚀 Subject-by-Subject Force Scan started!", show_alert=True)

        if data.startswith("qt:"):
            cid = data.split(":")[1]
            doc = await get_scanned_course(slug, cid)
            if not doc or not doc.get("is_scanned"):
                return await cb.answer("❌ Pehle scan karo!", show_alert=True)
            jid = await enqueue_termux_job(slug, cid, doc["title"], "upload_course", ui.get("quality", "best"))
            return await cb.answer(f"📱 Termux Queue #{jid} ({ui['quality']}) added!", show_alert=True)

        if data.startswith("dl:"):
            _, cid, fmt = data.split(":")
            doc = await get_scanned_course(slug, cid)
            if not doc or not doc.get("is_scanned"):
                return await cb.answer("❌ Course abhi scan nahi hua!", show_alert=True)
            ext = "txt" if fmt in ("tree", "flat") else fmt
            fpath = os.path.join(EXPORT_TMP_DIR, f"{slug}_{safe_filename(doc['title'])}_{cid}.{ext}")
            if fmt == "tree":
                content = doc.get("txt_tree", "")
            elif fmt == "flat":
                content = doc.get("txt_flat", "")
            elif fmt == "m3u":
                content = build_m3u_playlist(doc["tree"])
            else:
                content = build_offline_html(doc["tree"], slug)
            with open(fpath, "w", encoding="utf-8") as f:
                f.write(content)
            srv = await get_server(slug)
            await cb.message.reply_document(fpath, caption=format_rich_txt_caption(doc, (srv or {}).get("name", slug)))
            if os.path.exists(fpath):
                os.remove(fpath)
            return await cb.answer()

    except Exception as e:
        await log_error("BOT", f"Callback err ({data}): {e}", "", slug)
        await cb.answer(f"Error: {str(e)[:70]}", show_alert=True)
