import os
import re
import json
import html
import zipfile
import datetime
from config import EXPORT_TMP_DIR
from db import get_scanned_course, dump_dual_vault


def safe_filename(name: str) -> str:
    clean = re.sub(r'[\\/*?:"<>|]+', "_", str(name)).strip()
    return clean[:70] or "export"


def build_tree_and_flat_txt(tree: dict, server_name: str = "", batch_status: str = "live") -> tuple:
    """
    Returns (tree_txt_str, flat_txt_str).
    Hamesha original master playlist.m3u8 links preserve karta hai.
    """
    cid = tree.get("course_id", "")
    title = tree.get("title", "Untitled Batch")
    c_thumb = tree.get("thumbnail") or "N/A"
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    sub_cnt = len(tree.get("subjects", []))
    chap_cnt = sum(len(s.get("chapters", [])) for s in tree.get("subjects", []))

    tree_lines = [
        "=" * 78,
        f"SERVER          : {server_name}",
        f"BATCH NAME      : {title}",
        f"BATCH ID        : {cid}",
        f"STATUS          : {batch_status.upper()}",
        f"BATCH THUMBNAIL : {c_thumb}",
        f"SUBJECTS/TOPICS : {sub_cnt} Subjects | {chap_cnt} Topics",
        f"EXPORTED AT     : {now_str}",
        "=" * 78,
        "",
    ]
    flat_lines = []

    class_no = 0
    vid_cnt = 0
    pdf_cnt = 0

    for s_idx, sub in enumerate(tree.get("subjects", []), 1):
        s_title = sub.get("title", "")
        s_thumb = sub.get("thumbnail") or "N/A"
        tree_lines.append(f"[SUBJECT {s_idx:02d}] {s_title} (ID: {sub.get('id')})")
        tree_lines.append(f"  Subject Thumbnail : {s_thumb}")

        for c_idx, chap in enumerate(sub.get("chapters", []), 1):
            c_title = chap.get("title", "")
            tree_lines.append(f"  └── [TOPIC {c_idx:02d}] {c_title} (ID: {chap.get('id')})")

            for les in chap.get("lessons", []):
                class_no += 1
                l_title = les.get("title", "")
                l_thumb = les.get("thumbnail") or "N/A"
                vurl = les.get("video_url") or ""
                pdfs = les.get("pdfs") or []

                tree_lines.append(f"        ├── [CLASS {class_no:03d}] {l_title} (ID: {les.get('id')})")
                tree_lines.append(f"        │     ├── Thumbnail     : {l_thumb}")
                if vurl:
                    vid_cnt += 1
                    tree_lines.append(f"        │     ├── Playlist M3U8 : {vurl}")
                    flat_lines.append(f"[{s_title}] [{c_title}] {class_no:03d} - {l_title} : {vurl}")
                else:
                    tree_lines.append("        │     ├── Playlist M3U8 : None")

                if pdfs:
                    for p_i, p in enumerate(pdfs, 1):
                        pdf_cnt += 1
                        p_title = p.get("title") or f"PDF {p_i}"
                        p_url = p.get("url") or "N/A"
                        pref = "└──" if p_i == len(pdfs) else "├──"
                        tree_lines.append(f"        │     {pref} PDF {p_i} ({p_title}) : {p_url}")
                        if p_url != "N/A":
                            flat_lines.append(f"[{s_title}] [{c_title}] {class_no:03d} - {p_title} (PDF) : {p_url}")
                else:
                    tree_lines.append("        │     └── PDFs          : None")
                tree_lines.append("        │")
        tree_lines.append("")

    tree_lines.append("=" * 78)
    tree_lines.append(f"SUMMARY: {sub_cnt} Subjects | {chap_cnt} Topics | {class_no} Classes | {vid_cnt} Videos | {pdf_cnt} PDFs")
    tree_lines.append("=" * 78)

    return "\n".join(tree_lines), "\n".join(flat_lines)


def build_m3u_playlist(tree: dict) -> str:
    lines = ["#EXTM3U", f"#PLAYLIST:{tree.get('title', 'Course')}"]
    idx = 0
    for s in tree.get("subjects", []):
        for c in s.get("chapters", []):
            for l in c.get("lessons", []):
                v = l.get("video_url")
                if v:
                    idx += 1
                    lines.append(f"#EXTINF:-1,[{idx:03d}] {s.get('title')} - {l.get('title')}")
                    lines.append(v)
    return "\n".join(lines)


def build_offline_html(tree: dict, server_name: str = "") -> str:
    """Single standalone Offline HTML Course Website file."""
    title = html.escape(tree.get("title", "Course"))
    c_thumb = html.escape(tree.get("thumbnail") or "")
    sections = []
    for s in tree.get("subjects", []):
        chaps_html = []
        for c in s.get("chapters", []):
            les_html = []
            for idx, l in enumerate(c.get("lessons", []), 1):
                v = l.get("video_url") or ""
                v_btn = f'<a class="btn vid" href="{html.escape(v)}" target="_blank">▶ Playlist M3U8</a>' if v else ""
                p_btns = "".join(
                    f'<a class="btn pdf" href="{html.escape(p.get("url",""))}" target="_blank">📄 PDF {i}</a>'
                    for i, p in enumerate(l.get("pdfs") or [], 1)
                )
                les_html.append(
                    f'<div class="les"><span>{idx:02d}. {html.escape(l.get("title",""))}</span>'
                    f'<div class="acts">{v_btn}{p_btns}</div></div>'
                )
            chaps_html.append(
                f'<details><summary>📂 {html.escape(c.get("title",""))} ({len(c.get("lessons",[]))})</summary>'
                f'{"".join(les_html)}</details>'
            )
        sections.append(
            f'<div class="sub"><h2>📚 {html.escape(s.get("title",""))}</h2>{"".join(chaps_html)}</div>'
        )

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>
body{{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;margin:0;padding:18px;max-width:960px;margin:auto}}
.hdr{{display:flex;gap:16px;align-items:center;background:#1e293b;padding:16px;border-radius:14px;margin-bottom:18px}}
.hdr img{{width:90px;height:60px;object-fit:cover;border-radius:10px}}
.sub{{background:#1e293b;padding:14px;border-radius:12px;margin-bottom:14px}}
details{{background:#0f172a;padding:10px;border-radius:8px;margin:8px 0}}
summary{{cursor:pointer;font-weight:600;color:#38bdf8}}
.les{{display:flex;justify-content:space-between;align-items:center;padding:8px 0;border-bottom:1px solid #1e293b;gap:10px;flex-wrap:wrap}}
.btn{{text-decoration:none;padding:5px 10px;border-radius:6px;font-size:12px;font-weight:600;margin-left:6px}}
.vid{{background:#2563eb;color:#fff}}.pdf{{background:#059669;color:#fff}}
</style></head><body>
<div class="hdr">{f'<img src="{c_thumb}">' if c_thumb else ''}<div><h1 style="margin:0;font-size:20px">{title}</h1><small>{html.escape(server_name)} • Offline Course Mirror</small></div></div>
{"".join(sections)}
</body></html>"""


async def build_combo_txt(name: str, items: list) -> str:
    """Builds a merged TXT from multiple courses/subjects selected by admin."""
    lines = ["=" * 72, f"CUSTOM COMBO BATCH: {name}", "=" * 72, ""]
    idx = 0
    for it in items:
        doc = await get_scanned_course(it["server_slug"], it["course_id"])
        if not doc or not doc.get("tree"):
            continue
        target_sid = str(it.get("subject_id") or "")
        for s in doc["tree"].get("subjects", []):
            if target_sid and str(s.get("id")) != target_sid:
                continue
            lines.append(f"\n[SOURCE: {doc.get('title')} | SUBJECT: {s.get('title')}]")
            for c in s.get("chapters", []):
                lines.append(f"  Topic: {c.get('title')}")
                for l in c.get("lessons", []):
                    idx += 1
                    lines.append(f"    {idx:03d}. {l.get('title')} | {l.get('video_url') or 'No Video'}")
                    for p in l.get("pdfs") or []:
                        lines.append(f"         PDF: {p.get('title')} -> {p.get('url')}")
    return "\n".join(lines)


async def export_bulk_txt_zip(pairs: list, fmt: str = "tree") -> str:
    """Exports multiple courses' TXT files into a single ZIP."""
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    zpath = os.path.join(EXPORT_TMP_DIR, f"bulk_txt_{fmt}_{stamp}.zip")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
        for server_slug, course_id in pairs:
            doc = await get_scanned_course(server_slug, course_id)
            if not doc:
                continue
            content = doc.get("txt_flat") if fmt == "flat" else doc.get("txt_tree")
            if not content:
                continue
            fname = f"{server_slug}/{safe_filename(doc.get('title', course_id))}_{course_id}.txt"
            zf.writestr(fname, content)
    return zpath


async def export_dual_vault_zip(server_slug: str = None) -> str:
    p1, p2 = await dump_dual_vault(server_slug)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    zpath = os.path.join(EXPORT_TMP_DIR, f"dual_vault_{server_slug or 'all'}_{stamp}.zip")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("part1_scanned_raw_vault.json", json.dumps(p1, ensure_ascii=False, indent=2))
        zf.writestr("part2_uploaded_channel_vault.json", json.dumps(p2, ensure_ascii=False, indent=2))
    return zpath


def format_rich_txt_caption(doc: dict, server_name: str = "") -> str:
    st = doc.get("stats") or {}
    status = "🔴 LIVE" if doc.get("batch_status", "live") == "live" else "📼 RECORDED"
    return (
        f"📄 **{doc.get('title', 'Course')}**\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🌐 **Server:** `{server_name or doc.get('server_slug')}`\n"
        f"🆔 **Batch ID:** `{doc.get('course_id')}`\n"
        f"📚 **Total Subjects:** `{st.get('subjects', 0)}`\n"
        f"📂 **Total Topics:** `{st.get('chapters', 0)}`\n"
        f"🎬 **Total Videos:** `{st.get('videos', 0)}`\n"
        f"📑 **Total PDFs:** `{st.get('pdfs', 0)}`\n"
        f"📡 **Batch Status:** {status}\n"
        f"⭐ **Priority:** `P{doc.get('priority', 3)}`\n"
        f"🕒 **Updated:** `{(doc.get('updated_at') or '')[:16].replace('T', ' ')} UTC`"
    )
