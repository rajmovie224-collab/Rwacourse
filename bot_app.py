import os
import re
import time
import string
import asyncio
import psutil
from pyrogram import Client, filters
from pyrogram.types import (
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    WebAppInfo,
    Message,
    CallbackQuery,
)
from pyrogram.errors import MessageNotModified, FloodWait

from config import API_ID, API_HASH, BOT_TOKEN, ADMIN_IDS, PUBLIC_URL, EXPORT_TMP_DIR
from db import (
    get_settings,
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
from exporters import (
    safe_filename,
    build_m3u_playlist,
    build_offline_html,
    export_dual_vault_zip,
    format_rich_txt_caption,
)

bot = Client(
    "rwa_render_brain_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    in_memory=True,
)

BOT_UI = {}


def get_ui(uid: int) -> dict:
    if uid not in BOT_UI:
        BOT_UI[uid] = {
            "server_slug": "rwa_main",
            "prompt": None,
            "multi_sel": set(),
            "sel_course": None,
            "quality": "best",
        }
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


def _course_badge(doc: dict) -> str:
    if not doc.get("is_scanned"):
        return "⬜"
    if doc.get("batch_status") == "recorded":
        return "📼"
    return "✅"


# ================= /start & /panel =================
@bot.on_message(filters.command(["start", "menu"]) & filters.private)
async def start_cmd(client, message: Message):
    if not is_admin(message.from_user.id):
        return
    ui = get_ui(message.from_user.id)
    srv = await get_server(ui["server_slug"]) or {"name": ui["server_slug"], "slug": ui["server_slug"]}
    stats = await get_full_dashboard_stats(ui["server_slug"])

    rows = []
    if PUBLIC_URL.startswith("https://"):
        tok = await create_magic_token("admin", "superadmin", 3600)
        webapp_url = f"{PUBLIC_URL}/?magic={tok}"
        rows.append([InlineKeyboardButton("🖥️ Open Admin Panel (Mini-App)", web_app=WebAppInfo(url=webapp_url))])

    rows.extend([
        [
            InlineKeyboardButton(f"🌐 Server: {srv['name'][:22]}", callback_data="pick_server"),
            InlineKeyboardButton("🔄 Sync List", callback_data="sync_srv_list"),
        ],
        [
            InlineKeyboardButton("🔍 Search Course", callback_data="ask_search"),
            InlineKeyboardButton("🔤 A-Z Courses", callback_data="az_menu"),
        ],
        [
            InlineKeyboardButton("✅ Scanned Courses", callback_data="list_scanned:0"),
            InlineKeyboardButton("☑️ Multi Force Scan", callback_data="multi_scan_ui:0"),
        ],
        [
            InlineKeyboardButton("📊 Pro Bot Stats", callback_data="pro_stats"),
            InlineKeyboardButton("🚨 Error Logs", callback_data="err_logs:ALL"),
        ],
        [
            InlineKeyboardButton("⏰ Run Daily Scan", callback_data="run_daily_now"),
            InlineKeyboardButton("📱 Termux Status", callback_data="termux_status"),
        ],
    ])

    await message.reply_text(
        f"⚡ **RWA Hybrid Pro Control Center (Render + Termux)**\n\n"
        f"🌐 **Active Server:** `{srv['name']}` (`{srv['slug']}`)\n"
        f"📚 **Courses:** `{stats['scanned_courses']}/{stats['total_courses']}` Scanned | "
        f"🔴 `{stats['live_courses']}` Live | 📼 `{stats['recorded_courses']}` Recorded\n"
        f"📱 **Termux Workers Online:** `{stats['workers_online']}/{stats['workers_total']}`\n"
        f"🗄️ **MongoDB:** `{stats['storage']['primary_mb']} MB / 512 MB`",
        reply_markup=InlineKeyboardMarkup(rows),
    )


@bot.on_message(filters.command("panel") & filters.private)
async def panel_cmd(client, message: Message):
    if not is_admin(message.from_user.id):
        return
    tok = await create_magic_token("admin", "superadmin", 3600)
    base = PUBLIC_URL or "http://localhost:10000"
    magic_url = f"{base}/?magic={tok}"
    kb = None
    if base.startswith("https://"):
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🚀 Open Admin Panel (1-Click Login)", web_app=WebAppInfo(url=magic_url))]])
    await message.reply_text(
        f"🛡️ **1-Click Magic Admin Panel Link** *(Valid 1 Hour)*\n\n`{magic_url}`",
        reply_markup=kb,
    )


# ================= TEXT INPUT HANDLER =================
@bot.on_message(filters.text & filters.private & ~filters.command(["start", "menu", "panel"]))
async def text_input_handler(client, message: Message):
    uid = message.from_user.id
    if not is_admin(uid):
        return
    ui = get_ui(uid)
    txt = message.text.strip()

    if ui.get("prompt") == "search_course":
        ui["prompt"] = None
        slug = ui["server_slug"]
        courses = await list_scanned_courses(slug)
        q = txt.lower()
        matches = [c for c in courses if q in c.get("title", "").lower() or q == str(c.get("course_id"))][:15]
        if not matches:
            return await message.reply_text("❌ Koi course nahi mila. Pehle `🔄 Sync List` dabao ya dobara search karo.")
        btns = [
            [InlineKeyboardButton(f"{_course_badge(c)} [P{c.get('priority',3)}] {c['title'][:38]}", callback_data=f"view_c:{c['course_id']}")]
            for c in matches
        ]
        btns.append([InlineKeyboardButton("🔍 Search Again", callback_data="ask_search")])
        return await message.reply_text(f"**{len(matches)} Courses Mile (`{slug}`):**", reply_markup=InlineKeyboardMarkup(btns))


# ================= CALLBACK ROUTER =================
@bot.on_callback_query()
async def cb_router(client, cb: CallbackQuery):
    uid = cb.from_user.id
    if not is_admin(uid):
        return await cb.answer("Not authorized", show_alert=True)
    ui = get_ui(uid)
    data = cb.data
    slug = ui["server_slug"]

    try:
        # --- SERVER PICKER ---
        if data == "pick_server":
            servers = await list_servers()
            btns = [
                [InlineKeyboardButton(f"{'✅ ' if s['slug'] == slug else '🌐 '}{s['name']} ({s['slug']})", callback_data=f"set_srv:{s['slug']}")]
                for s in servers
            ]
            await safe_edit(cb.message, "🌐 **Select Active Server:**", InlineKeyboardMarkup(btns))
            return await cb.answer()

        if data.startswith("set_srv:"):
            ui["server_slug"] = data.split(":")[1]
            ui["multi_sel"].clear()
            await cb.answer(f"Switched to {ui['server_slug']}", show_alert=True)
            return await start_cmd(client, cb.message)

        if data == "sync_srv_list":
            await cb.answer("Syncing courses from server...")
            res = await sync_server_batch_list(slug)
            await cb.message.reply_text(f"✅ Synced `{slug}`: `{res['total']}` total batches (`+{res['new']}` new).")
            return

        if data == "ask_search":
            ui["prompt"] = "search_course"
            await cb.message.reply_text(f"🔍 Course naam ya ID bhejo (`{slug}`):")
            return await cb.answer()

        # --- PRO STATS UI ---
        if data == "pro_stats":
            t0 = time.monotonic()
            stats = await get_full_dashboard_stats(slug)
            ping_ms = int((time.monotonic() - t0) * 1000)
            mem = psutil.virtual_memory()
            cpu = psutil.cpu_percent(interval=0.1)
            stor = stats["storage"]
            bar_n = int(min(10, stor["primary_pct"] // 10))
            mbar = "█" * bar_n + "░" * (10 - bar_n)
            health = "🟢 HEALTHY" if stats["errors_count"] < 25 else "🟡 CHECK LOGS"

            text = (
                f"╔══════════════════════════╗\n"
                f"   📊 **ULTRA PRO SYSTEM STATS**\n"
                f"╚══════════════════════════╝\n\n"
                f"⚡ **Ping:** `{ping_ms} ms` | **Health:** {health}\n"
                f"🖥️ **Render:** CPU `{cpu}%` | RAM `{mem.percent}%`\n"
                f"📱 **Termux Workers:** `{stats['workers_online']}/{stats['workers_total']}` Online\n"
                f"🌐 **Active Servers:** `{stats['servers_count']}`\n\n"
                f"📚 **Courses (`{slug}`):**\n"
                f"• Total on Server: `{stats['total_courses']}`\n"
                f"• ✅ Scanned (Part 1): `{stats['scanned_courses']}`\n"
                f"• ⏳ Pending Scan: `{stats['pending_scan_courses']}`\n"
                f"• 📼 Recorded / Complete: `{stats['recorded_courses']}`\n"
                f"• 🔴 Live / Active: `{stats['live_courses']}`\n\n"
                f"📦 **Media Vault:**\n"
                f"• Part 1 Links: `{stats['part1_videos']}` Videos | `{stats['part1_pdfs']}` PDFs\n"
                f"• Part 2 Uploaded: `{stats['part2_videos']}` Videos | `{stats['part2_pdfs']}` PDFs\n"
                f"• Today Bandwidth: `{stats['today_uploaded_gb']} GB`\n\n"
                f"🗄️ **MongoDB Storage:**\n"
                f"`[{mbar}] {stor['primary_mb']} / 512 MB ({stor['primary_pct']}%)`\n"
                f"• Overflow DB: `{'ON (' + str(stor['overflow_mb']) + ' MB)' if stor['overflow_configured'] else 'Not Configured'}`\n"
                f"• Last Daily Scan: `{stats['last_daily_scan'] or 'Never'}`"
            )
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("🔄 Refresh Stats", callback_data="pro_stats"),
                 InlineKeyboardButton("💾 Export Dual ZIP", callback_data="export_zip")],
            ])
            await safe_edit(cb.message, text, kb)
            return await cb.answer()

        if data == "export_zip":
            await cb.answer("Packing Dual-Vault ZIP...")
            zp = await export_dual_vault_zip(slug)
            await cb.message.reply_document(zp, caption=f"🗄️ **Dual-Vault Backup ZIP (`{slug}`)**")
            return

        # --- COPYABLE A-TO-Z ERROR LOGS ---
        if data.startswith("err_logs:"):
            src = data.split(":")[1]
            logs = await get_error_logs(src, limit=12)
            if not logs:
                body = "✅ Koi error log nahi hai! Sab smooth chal raha hai."
            else:
                lines = []
                for l in logs:
                    lines.append(f"[{l['created_at'][:19]}] [{l['source']}] [{l.get('server_slug','')}] {l['message']}")
                    if l.get("details"):
                        lines.append(f"  > {l['details'][:120]}")
                raw_block = "\n".join(lines)[:3400]
                body = f"🚨 **A-to-Z Error Logs (`{src}`)** *(Tap code block to copy)*:\n```text\n{raw_block}\n```"
            kb = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("ALL", callback_data="err_logs:ALL"),
                    InlineKeyboardButton("API", callback_data="err_logs:API"),
                    InlineKeyboardButton("PROXY", callback_data="err_logs:PROXY"),
                    InlineKeyboardButton("TERMUX", callback_data="err_logs:TERMUX"),
                ],
                [
                    InlineKeyboardButton("🔄 Refresh", callback_data=f"err_logs:{src}"),
                    InlineKeyboardButton("🗑️ Clear Logs", callback_data="clear_errs"),
                ],
            ])
            await safe_edit(cb.message, body, kb)
            return await cb.answer()

        if data == "clear_errs":
            await clear_error_logs()
            return await cb.answer("🗑️ All error logs cleared!", show_alert=True)

        # --- TERMUX LIVE HEARTBEAT STATUS ---
        if data == "termux_status":
            workers = await list_workers()
            if not workers:
                txt = "📱 Koi Termux worker abhi register nahi hua hai.\nApne phone mein `python worker_main.py` chalao."
            else:
                lines = ["📱 **Connected Termux Workers:**\n"]
                for w in workers:
                    st_icon = "🟢 ONLINE" if w.get("online") else "🔴 OFFLINE"
                    lines.append(
                        f"• **{w['id']}** — {st_icon}\n"
                        f"  🔋 Battery: `{w.get('battery_pct', 'N/A')}%` | 💾 Free: `{w.get('free_gb', 'N/A')} GB`\n"
                        f"  ⚙️ Status: `{w.get('current_status', 'Idle')}`"
                    )
                txt = "\n".join(lines)
            await safe_edit(cb.message, txt, InlineKeyboardMarkup([[InlineKeyboardButton("🔄 Refresh", callback_data="termux_status")]]))
            return await cb.answer()

        if data == "run_daily_now":
            if SCAN_STATE["running"]:
                return await cb.answer("⚠️ Ek scan already chal raha hai!", show_alert=True)
            asyncio.create_task(run_daily_auto_scan_all(notify_admins))
            return await cb.answer("⏰ Daily Auto-Scan start ho gaya!", show_alert=True)

        # --- A-Z COURSE BROWSER ---
        if data == "az_menu":
            letters = list(string.ascii_uppercase) + ["0-9", "ALL"]
            rows, row = [], []
            for ch in letters:
                row.append(InlineKeyboardButton(ch, callback_data=f"az:{ch}:0"))
                if len(row) == 6:
                    rows.append(row)
                    row = []
            if row:
                rows.append(row)
            await safe_edit(cb.message, f"🔤 **A-Z Directory (`{slug}`)** — Letter choose karo:", InlineKeyboardMarkup(rows))
            return await cb.answer()

        if data.startswith("az:"):
            _, letter, p_str = data.split(":")
            page = int(p_str)
            courses = await list_scanned_courses(slug)

            def _match(t: str):
                clean = re.sub(r"^[^A-Za-z0-9]+", "", t).upper()
                if letter == "ALL":
                    return True
                if letter == "0-9":
                    return bool(clean) and clean[0].isdigit()
                return bool(clean) and clean.startswith(letter)

            flt = [c for c in courses if _match(c.get("title", ""))]
            flt.sort(key=lambda x: x.get("title", "").lower())
            per = 10
            pages = max(1, (len(flt) + per - 1) // per)
            page = max(0, min(page, pages - 1))
            chunk = flt[page * per : (page + 1) * per]

            btns = [
                [InlineKeyboardButton(f"{_course_badge(c)} {c['title'][:40]} ({c['course_id']})", callback_data=f"view_c:{c['course_id']}")]
                for c in chunk
            ]
            nav = []
            if page > 0:
                nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"az:{letter}:{page - 1}"))
            nav.append(InlineKeyboardButton("🔤 Letters", callback_data="az_menu"))
            if page + 1 < pages:
                nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"az:{letter}:{page + 1}"))
            btns.append(nav)
            await safe_edit(cb.message, f"🔤 **[{letter}] — Page `{page+1}/{pages}` (`{len(flt)}` courses)**\n`✅` Scanned | `📼` Recorded | `⬜` Not Scanned", InlineKeyboardMarkup(btns))
            return await cb.answer()

        # --- SCANNED COURSES LIST ---
        if data.startswith("list_scanned:"):
            page = int(data.split(":")[1])
            courses = await list_scanned_courses(slug, only_scanned=True)
            per = 10
            pages = max(1, (len(courses) + per - 1) // per)
            page = max(0, min(page, pages - 1))
            chunk = courses[page * per : (page + 1) * per]
            btns = [
                [InlineKeyboardButton(f"{_course_badge(c)} [P{c.get('priority',3)}] {c['title'][:36]}", callback_data=f"view_c:{c['course_id']}")]
                for c in chunk
            ]
            nav = []
            if page > 0:
                nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"list_scanned:{page - 1}"))
            if page + 1 < pages:
                nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"list_scanned:{page + 1}"))
            if nav:
                btns.append(nav)
            await safe_edit(cb.message, f"✅ **Scanned Courses (`{slug}`)** — `{len(courses)}` total (Page {page+1}/{pages}):", InlineKeyboardMarkup(btns))
            return await cb.answer()

        # --- MULTI-SELECT FORCE SCAN (5, 10, 16, 50+ courses) ---
        if data.startswith("multi_scan_ui:"):
            page = int(data.split(":")[1])
            courses = await list_scanned_courses(slug)
            per = 10
            pages = max(1, (len(courses) + per - 1) // per)
            page = max(0, min(page, pages - 1))
            chunk = courses[page * per : (page + 1) * per]
            btns = []
            for c in chunk:
                cid = str(c["course_id"])
                sel = "☑️" if cid in ui["multi_sel"] else "⬜"
                btns.append([InlineKeyboardButton(f"{sel} {_course_badge(c)} {c['title'][:36]}", callback_data=f"ms_tog:{cid}:{page}")])
            nav = []
            if page > 0:
                nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"multi_scan_ui:{page - 1}"))
            nav.append(InlineKeyboardButton(f"🚀 Scan Selected ({len(ui['multi_sel'])})", callback_data="ms_run"))
            if page + 1 < pages:
                nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"multi_scan_ui:{page + 1}"))
            btns.append(nav)
            btns.append([
                InlineKeyboardButton("Select Page (10)", callback_data=f"ms_page:{page}"),
                InlineKeyboardButton("Clear Selection", callback_data=f"ms_clear:{page}"),
            ])
            await safe_edit(
                cb.message,
                f"☑️ **Multi-Select Force Scan (`{slug}`)**\nSelected: `{len(ui['multi_sel'])}` courses (Page {page+1}/{pages}):",
                InlineKeyboardMarkup(btns),
            )
            return await cb.answer()

        if data.startswith("ms_tog:"):
            _, cid, p = data.split(":")
            if cid in ui["multi_sel"]:
                ui["multi_sel"].remove(cid)
            else:
                ui["multi_sel"].add(cid)
            cb.data = f"multi_scan_ui:{p}"
            return await cb_router(client, cb)

        if data.startswith("ms_page:"):
            p = int(data.split(":")[1])
            courses = await list_scanned_courses(slug)
            for c in courses[p * 10 : (p + 1) * 10]:
                ui["multi_sel"].add(str(c["course_id"]))
            cb.data = f"multi_scan_ui:{p}"
            return await cb_router(client, cb)

        if data.startswith("ms_clear:"):
            p = data.split(":")[1]
            ui["multi_sel"].clear()
            cb.data = f"multi_scan_ui:{p}"
            return await cb_router(client, cb)

        if data == "ms_run":
            if not ui["multi_sel"]:
                return await cb.answer("❌ Kam se kam 1 course select karo!", show_alert=True)
            if SCAN_STATE["running"]:
                return await cb.answer("⚠️ Ek scan already chal raha hai!", show_alert=True)
            picked = list(ui["multi_sel"])
            ui["multi_sel"].clear()
            asyncio.create_task(run_batch_force_scan(slug, picked, force_refresh_links=False, mode="force", bot_notify_cb=notify_admins))
            return await cb.answer(f"🚀 {len(picked)} courses Priority order mein Force Scan start!", show_alert=True)

        # --- SINGLE COURSE VIEW + RICH TXT + QUALITY TERMUX QUEUE ---
        if data.startswith("view_c:"):
            cid = data.split(":")[1]
            doc = await get_scanned_course(slug, cid)
            if not doc:
                return await cb.answer("Course not found", show_alert=True)
            ui["sel_course"] = cid
            up_map = await get_uploaded_lesson_map(slug, cid)
            st = doc.get("stats") or {}
            q = ui.get("quality", "best")

            kb = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("📄 Tree TXT", callback_data=f"dl_txt:{cid}:tree"),
                    InlineKeyboardButton("📃 Flat TXT", callback_data=f"dl_txt:{cid}:flat"),
                ],
                [
                    InlineKeyboardButton("🎬 M3U Playlist", callback_data=f"dl_m3u:{cid}"),
                    InlineKeyboardButton("🌐 Offline HTML", callback_data=f"dl_html:{cid}"),
                ],
                [
                    InlineKeyboardButton("🔄 Force Scan Now", callback_data=f"fscan_one:{cid}"),
                    InlineKeyboardButton(f"⏰ Daily: {'ON ✅' if doc.get('daily_scan') else 'OFF'}", callback_data=f"tog_daily:{cid}"),
                ],
                [
                    InlineKeyboardButton(f"⭐ Priority: P{doc.get('priority',3)}", callback_data=f"cyc_prio:{cid}"),
                    InlineKeyboardButton(f"📡 {'LIVE 🔴' if doc.get('batch_status','live')=='live' else 'RECORDED 📼'}", callback_data=f"tog_stat:{cid}"),
                ],
                [
                    InlineKeyboardButton(f"🎥 Termux Quality: {q.upper()}", callback_data=f"cyc_q:{cid}"),
                    InlineKeyboardButton("📱 Send to Termux Upload", callback_data=f"send_termux:{cid}"),
                ],
            ])
            await safe_edit(
                cb.message,
                format_rich_txt_caption(doc) + f"\n📦 **Uploaded (Part 2):** `{len(up_map)}/{st.get('classes',0)}` Classes",
                kb,
            )
            return await cb.answer()

        if data.startswith("tog_daily:"):
            cid = data.split(":")[1]
            doc = await get_scanned_course(slug, cid)
            await update_course_meta(slug, cid, {"daily_scan": not doc.get("daily_scan", False)})
            cb.data = f"view_c:{cid}"
            return await cb_router(client, cb)

        if data.startswith("cyc_prio:"):
            cid = data.split(":")[1]
            doc = await get_scanned_course(slug, cid)
            nxt = (int(doc.get("priority", 3)) % 4) + 1
            await update_course_meta(slug, cid, {"priority": nxt})
            cb.data = f"view_c:{cid}"
            return await cb_router(client, cb)

        if data.startswith("tog_stat:"):
            cid = data.split(":")[1]
            doc = await get_scanned_course(slug, cid)
            nxt = "recorded" if doc.get("batch_status", "live") == "live" else "live"
            await update_course_meta(slug, cid, {"batch_status": nxt})
            cb.data = f"view_c:{cid}"
            return await cb_router(client, cb)

        if data.startswith("cyc_q:"):
            cid = data.split(":")[1]
            order = ["best", "1080", "720", "480", "360"]
            ui["quality"] = order[(order.index(ui.get("quality", "best")) + 1) % len(order)]
            cb.data = f"view_c:{cid}"
            return await cb_router(client, cb)

        if data.startswith("fscan_one:"):
            cid = data.split(":")[1]
            if SCAN_STATE["running"]:
                return await cb.answer("⚠️ Ek scan already chal raha hai!", show_alert=True)
            asyncio.create_task(run_batch_force_scan(slug, [cid], force_refresh_links=True, mode="force", bot_notify_cb=notify_admins))
            return await cb.answer("🚀 Force scan start ho gaya!", show_alert=True)

        if data.startswith("send_termux:"):
            cid = data.split(":")[1]
            doc = await get_scanned_course(slug, cid)
            if not doc or not doc.get("is_scanned"):
                return await cb.answer("❌ Pehle is course ko Force Scan karo!", show_alert=True)
            jid = await enqueue_termux_job(slug, cid, doc["title"], job_type="upload_course", quality=ui.get("quality", "best"))
            return await cb.answer(f"📱 Termux Queue mein add ho gaya! Job ID: {jid} ({ui['quality']})", show_alert=True)

        if data.startswith("dl_txt:"):
            _, cid, fmt = data.split(":")
            doc = await get_scanned_course(slug, cid)
            if not doc or not doc.get("is_scanned"):
                return await cb.answer("❌ Pehle Force Scan karo!", show_alert=True)
            content = doc.get("txt_flat") if fmt == "flat" else doc.get("txt_tree")
            fpath = os.path.join(EXPORT_TMP_DIR, f"{slug}_{safe_filename(doc['title'])}_{cid}_{fmt}.txt")
            with open(fpath, "w", encoding="utf-8") as f:
                f.write(content or "")
            srv = await get_server(slug)
            await cb.message.reply_document(fpath, caption=format_rich_txt_caption(doc, (srv or {}).get("name", slug)))
            if os.path.exists(fpath):
                os.remove(fpath)
            return await cb.answer("📄 TXT Sent!")

        if data.startswith("dl_m3u:"):
            cid = data.split(":")[1]
            doc = await get_scanned_course(slug, cid)
            if not doc or not doc.get("tree"):
                return await cb.answer("❌ Pehle Force Scan karo!", show_alert=True)
            fpath = os.path.join(EXPORT_TMP_DIR, f"{slug}_{safe_filename(doc['title'])}_{cid}.m3u")
            with open(fpath, "w", encoding="utf-8") as f:
                f.write(build_m3u_playlist(doc["tree"]))
            await cb.message.reply_document(fpath, caption=f"🎬 **VLC/MX Playlist:** {doc['title']}")
            if os.path.exists(fpath):
                os.remove(fpath)
            return await cb.answer()

        if data.startswith("dl_html:"):
            cid = data.split(":")[1]
            doc = await get_scanned_course(slug, cid)
            if not doc or not doc.get("tree"):
                return await cb.answer("❌ Pehle Force Scan karo!", show_alert=True)
            srv = await get_server(slug)
            fpath = os.path.join(EXPORT_TMP_DIR, f"{slug}_{safe_filename(doc['title'])}_{cid}.html")
            with open(fpath, "w", encoding="utf-8") as f:
                f.write(build_offline_html(doc["tree"], (srv or {}).get("name", slug)))
            await cb.message.reply_document(fpath, caption=f"🌐 **Offline Website Mirror:** {doc['title']}")
            if os.path.exists(fpath):
                os.remove(fpath)
            return await cb.answer()

    except Exception as e:
        await log_error("BOT", f"Callback error ({data}): {e}", "", slug)
        await cb.answer(f"Error: {str(e)[:80]}", show_alert=True)
