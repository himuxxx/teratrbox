# api/index.py — teratrbox Original UI + xdownder.py Exact TeraBox Engine
import os
import html
import json
import logging
import re
import secrets
import time
import asyncio
from urllib.parse import unquote
from typing import Optional, Any

try:
    from curl_cffi import requests as cffi_requests
except ImportError:
    import requests as cffi_requests

from fastapi import FastAPI, Request, Response
from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ParseMode
from aiogram.filters import CommandStart, Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    Update,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

# ================================================================
# CONFIG
# ================================================================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")

if not all([BOT_TOKEN, WEBHOOK_SECRET]):
    raise ValueError("Missing BOT_TOKEN or WEBHOOK_SECRET environment variable!")

# ─── TERABOX DOWNLOADER (xdownder.py থেকে হুবহু) ─────────────────
# শুধু DEFAULT_NDUS-এ আপনার ndus বসানো হয়েছে
DEFAULT_NDUS = "Yvl6bdSpeHuiuyUXTBP1GgMMiV0EZ_XLiGf95NU1"

TERABOX_COOKIES_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "cookies.txt"
)

TB_HOSTS = (
    "terabox.com", "terabox.app", "terabox.link", "teraboxapp.com",
    "1024terabox.com", "4funbox.com", "mirrobox.com", "nephobox.com",
    "freeterabox.com", "1024tera.com", "momerybox.com", "tibibox.com",
    "terabox.fun", "4funbox.co", "terasharelink.com", "gibibox.com",
    "teraboxshare.com", "teraboxlink.com", "terasharefile.com",
    "dumbox.com", "terafileshare.com", "teraboxurl.com",
)

URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)

COOLDOWN = 5.0
CHUNK = 5
REQ_TIMEOUT = 12  # Vercel 60s timeout এড়াতে

LOG = logging.getLogger("terabot")
LOG.setLevel(logging.INFO)
if not LOG.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOG.addHandler(_h)

COOLDOWN_BY_UID: dict[int, float] = {}
COPY_CACHE: dict[str, str] = {}

# ================================================================
# xdownder.py — Cookie Handling
# ================================================================
def parse_netscape_cookies(content: str) -> dict:
    cookies = {}
    for line in content.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7:
            cookies[parts[5].strip()] = parts[6].strip()
    return cookies

def load_terabox_cookies() -> dict:
    # 1) cookies.txt beside the script
    if os.path.exists(TERABOX_COOKIES_PATH):
        try:
            with open(TERABOX_COOKIES_PATH, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
            if "\t" in content:
                parsed = parse_netscape_cookies(content)
                if parsed:
                    return parsed
        except Exception:
            pass

    # 2) Environment variables
    for env_key in ["TERABOX_COOKIES", "COOKIE_JSON", "NDUS"]:
        val = os.environ.get(env_key)
        if val:
            if "=" in val:
                result = {}
                for pair in val.split(";"):
                    pair = pair.strip()
                    if "=" in pair:
                        k, v = pair.split("=", 1)
                        result[k.strip()] = v.strip()
                if result:
                    return result
            return {"ndus": val.strip()}

    # 3) Hardcoded fallback ndus (আপনার ndus)
    return {"ndus": DEFAULT_NDUS}

# ================================================================
# xdownder.py — URL / Token Extraction
# ================================================================
def extract_surl(url_or_surl: str) -> tuple[str, str]:
    s = unquote(str(url_or_surl or "").strip())
    param_match = re.search(r'[?&]surl=([a-zA-Z0-9_-]+)', s)
    if param_match:
        key = param_match.group(1)
    else:
        path_match = re.search(r'/(?:s|share|filelist)/([a-zA-Z0-9_-]+)', s)
        if path_match:
            key = path_match.group(1)
        else:
            key = s
    key = re.sub(r'[^a-zA-Z0-9_-]', '', key)
    if key.startswith("1") and len(key) > 1:
        short_url = key[1:]
        surl_param = key
    else:
        short_url = key
        surl_param = "1" + key
    return surl_param, short_url

def extract_jstoken(html_text: str) -> Optional[str]:
    patterns = [
        r'fn%28%22(.*?)%22%29',
        r'fn\("([^"]+)"\)',
        r'jsToken\s*=\s*["\']([^"\']+)["\']',
        r'jsToken["\']?\s*:\s*["\']([^"\']+)["\']',
        r'window\.jsToken\s*=\s*["\']([^"\']+)["\']',
    ]
    for pattern in patterns:
        match = re.search(pattern, html_text)
        if match and match.group(1):
            return match.group(1)
    return None

# ================================================================
# xdownder.py — Core TeraBox Resolver
# ================================================================
def tera_resolve(surl_or_url: str) -> dict:
    surl_or_url = unquote(str(surl_or_url or "").strip())
    surl_param, short_url = extract_surl(surl_or_url)
    cookies = load_terabox_cookies()

    session = cffi_requests.Session(impersonate="chrome120")
    session.cookies.update(cookies)

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.terabox.com/",
    }

    # Step 1: jsToken
    jsToken = None
    for host in ("dm.terabox.app", "www.terabox.com"):
        try:
            r = session.get(
                f"https://{host}/sharing/link?surl={short_url}",
                headers=headers,
                timeout=REQ_TIMEOUT,
            )
            if r.status_code == 200 and r.text:
                jsToken = extract_jstoken(r.text)
                if jsToken:
                    break
        except Exception as e:
            LOG.warning("jsToken host %s failed: %s", host, e)

    if not jsToken:
        raise RuntimeError("jsToken extraction failed (Vercel IP or NDUS cookie issue)")

    # Step 2: /share/list
    api_base = "https://dm.terabox.app"

    def fetch_list(shorturl_val: str, root: str = "1", dir_path: Optional[str] = None) -> dict:
        params = {
            "shorturl": shorturl_val,
            "root": root,
            "web": "1",
            "app_id": "250528",
            "channel": "dubox",
            "clienttype": "0",
            "jsToken": jsToken,
        }
        if dir_path:
            params["dir"] = dir_path
        resp = session.get(
            f"{api_base}/share/list",
            params=params,
            headers={**headers, "Referer": f"{api_base}/"},
            timeout=REQ_TIMEOUT,
        )
        resp.raise_for_status()
        return resp.json()

    data = None
    for cand in (short_url, surl_param):
        try:
            d = fetch_list(cand)
            if d.get("errno") == 0:
                data = d
                break
        except Exception as e:
            LOG.warning("share/list cand=%s failed: %s", cand, e)

    if not data:
        raise RuntimeError("share/list failed (errno != 0)")

    all_files: list[dict] = []

    def collect(items: list):
        for it in items or []:
            if not isinstance(it, dict):
                continue
            if it.get("isdir") == 1 or it.get("is_dir"):
                dir_path = it.get("path")
                if not dir_path:
                    continue
                try:
                    sub = fetch_list(short_url, root="0", dir_path=dir_path)
                    if sub.get("list"):
                        collect(sub["list"])
                except Exception as e:
                    LOG.warning("dir list failed: %s", e)
            else:
                all_files.append(it)

    collect(data.get("list") or [])

    if not all_files:
        raise RuntimeError("No files found in share")

    # Step 3: /share/download for missing dlink
    sign = data.get("sign")
    timestamp = data.get("timestamp")
    need_dl = [it for it in all_files if not it.get("dlink")]

    if need_dl and sign and timestamp:
        try:
            fids = [str(it.get("fs_id")) for it in need_dl if it.get("fs_id")]
            if fids:
                params = {
                    "sign": sign,
                    "timestamp": timestamp,
                    "fidlist": json.dumps(fids),
                    "web": "1",
                    "app_id": "250528",
                    "channel": "dubox",
                    "clienttype": "0",
                    "jsToken": jsToken,
                }
                r = session.get(
                    f"{api_base}/share/download",
                    params=params,
                    headers=headers,
                    timeout=REQ_TIMEOUT,
                )
                dl_data = r.json()
                dl_map = {}
                for x in dl_data.get("list") or []:
                    if isinstance(x, dict) and x.get("dlink"):
                        dl_map[str(x.get("fs_id"))] = x["dlink"]
                for it in need_dl:
                    fid = str(it.get("fs_id"))
                    if fid in dl_map:
                        it["dlink"] = dl_map[fid]
        except Exception as e:
            LOG.warning("share/download failed: %s", e)

    return {
        "title": data.get("title") or "",
        "share_id": data.get("share_id") or "",
        "uk": data.get("uk") or "",
        "files": all_files,
    }

# ================================================================
# Helpers
# ================================================================
def find_terabox_url(text: str) -> Optional[str]:
    for m in URL_RE.finditer(text or ""):
        u = m.group(0).rstrip(").,;!?")
        if any(h in u.lower() for h in TB_HOSTS):
            return u
    return None

def file_icon(name: str) -> str:
    n = (name or "").lower()
    if n.endswith((".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".ts", ".m4v")):
        return "🎬"
    if n.endswith((".mp3", ".flac", ".wav", ".m4a", ".ogg", ".opus", ".aac")):
        return "🎵"
    if n.endswith((".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg")):
        return "🖼️"
    if n.endswith((".zip", ".rar", ".7z", ".tar", ".gz", ".xz", ".bz2")):
        return "📦"
    if n.endswith((".pdf", ".doc", ".docx", ".txt", ".epub", ".mobi", ".csv")):
        return "📄"
    if n.endswith((".apk", ".exe", ".msi", ".dmg", ".deb", ".rpm")):
        return "⚙️"
    if n.endswith((".iso", ".img")):
        return "💿"
    return "📁"

def _clip(s: str, n: int = 42) -> str:
    s = s or ""
    return s if len(s) <= n else s[: n - 3] + "…"

def format_size(val: Any) -> str:
    if val is None:
        return "?"
    if isinstance(val, dict):
        if val.get("text"):
            return str(val["text"])
        b = val.get("bytes")
        if isinstance(b, (int, float)):
            for unit in ("B", "KB", "MB", "GB", "TB"):
                if b < 1024:
                    return f"{b:.2f} {unit}"
                b /= 1024
            return f"{b:.2f} PB"
        return "?"
    if isinstance(val, (int, float)):
        b = float(val)
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if b < 1024:
                return f"{b:.2f} {unit}"
            b /= 1024
        return f"{b:.2f} PB"
    s = str(val).strip()
    return s if s else "?"

def format_duration(val: Any) -> str:
    try:
        sec = int(val)
        if sec <= 0:
            return ""
        h, rem = divmod(sec, 3600)
        m, s = divmod(rem, 60)
        return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
    except Exception:
        return ""

# ================================================================
# Normalize for Bot UI
# ================================================================
def fetch_share_meta(share_url: str) -> list[dict]:
    res = tera_resolve(share_url)
    raw_files = res.get("files") or []
    if not raw_files:
        raise RuntimeError("No files found")

    files = []
    for it in raw_files:
        if not isinstance(it, dict):
            continue
        name = (
            it.get("server_filename")
            or it.get("filename")
            or it.get("name")
            or "unknown"
        )
        size = format_size(it.get("size"))
        duration = format_duration(it.get("duration"))
        w, h = it.get("width"), it.get("height")
        res_str = f"{w}x{h}" if (w and h) else ""

        thumbs = it.get("thumbs") or it.get("thumbnails") or {}
        thumb = ""
        if isinstance(thumbs, dict):
            thumb = (
                thumbs.get("url3")
                or thumbs.get("url2")
                or thumbs.get("url1")
                or thumbs.get("icon")
                or ""
            )
        if not thumb:
            thumb = it.get("thumbnail") or ""

        dlink = it.get("dlink") or ""
        # Download ও Stream দুটোতেই dlink দেওয়া হলো (xdownder-এ আলাদা stream না থাকলে এটাই কাজ করে)
        files.append({
            "name": name,
            "size": size,
            "duration": duration,
            "resolution": res_str,
            "direct": dlink or "N/A",
            "stream": dlink or "N/A",
            "thumb": thumb,
        })
    return files

# ================================================================
# Original teratrbox UI
# ================================================================
def build_meta_line(f: dict) -> str:
    parts = []
    if f.get("size") and f["size"] != "?":
        parts.append(str(f["size"]))
    if f.get("duration"):
        parts.append(str(f["duration"]))
    if f.get("resolution"):
        parts.append(str(f["resolution"]))
    return " · ".join(parts) if parts else "?"

def render_single_file_card(f: dict, index: int, total: int) -> tuple[str, InlineKeyboardMarkup]:
    name = f.get("name") or "unknown"
    dl = f.get("direct") or ""
    st = f.get("stream") or ""
    meta = build_meta_line(f)

    chips = []
    if dl and dl != "N/A":
        chips.append("🔵 Download")
    if st and st != "N/A":
        chips.append("🔴 Stream")
    chip_line = " · ".join(chips) if chips else "No links"

    lines = [
        "🔥 <b>T E R A B O X - B O T</b> 🔥",
        "",
        f"{file_icon(name)} <b>{html.escape(_clip(name, 48))}</b>",
        f"<blockquote>📦 {html.escape(meta)}\n{chip_line}</blockquote>",
        "",
        f"<blockquote>📁 Total: {total} file{'s' if total != 1 else ''} · Page {index}/{total}</blockquote>",
    ]

    kb = InlineKeyboardBuilder()
    row1 = []
    if dl and dl != "N/A":
        row1.append(InlineKeyboardButton(text="🔵 Download", url=dl))
    if st and st != "N/A":
        row1.append(InlineKeyboardButton(text="🔴 Stream", url=st))
    if row1:
        kb.row(*row1)

    row2 = []
    if dl and dl != "N/A":
        tok = secrets.token_hex(6)
        COPY_CACHE[tok] = dl
        row2.append(InlineKeyboardButton(text="📋 Copy DL", callback_data=f"copy:{tok}"))
    if st and st != "N/A":
        tok = secrets.token_hex(6)
        COPY_CACHE[tok] = st
        row2.append(InlineKeyboardButton(text="📋 Copy Stream", callback_data=f"copy:{tok}"))
    if row2:
        kb.row(*row2)

    if len(COPY_CACHE) > 1000:
        for k in list(COPY_CACHE.keys())[:200]:
            COPY_CACHE.pop(k, None)

    return "\n".join(lines), kb.as_markup()

def render_chunk(chunk, offset, total) -> tuple[str, InlineKeyboardMarkup]:
    pages = max(1, (total + CHUNK - 1) // CHUNK)
    page = offset // CHUNK + 1

    lines = ["🔥 <b>T E R A B O X - B O T</b> 🔥", ""]
    kb = InlineKeyboardBuilder()

    for f in chunk:
        name = f.get("name") or "unknown"
        dl = f.get("direct") or ""
        st = f.get("stream") or ""
        meta = build_meta_line(f)

        chips = []
        if dl and dl != "N/A":
            chips.append("🔵 Download")
        if st and st != "N/A":
            chips.append("🔴 Stream")
        chip_line = " · ".join(chips) if chips else "No links"

        lines.append(f"{file_icon(name)} <b>{html.escape(_clip(name, 42))}</b>")
        lines.append(f"   <i>{html.escape(meta)}</i> · {chip_line}")
        lines.append("")

        row1 = []
        if dl and dl != "N/A":
            row1.append(InlineKeyboardButton(text="🔵 Download", url=dl))
        if st and st != "N/A":
            row1.append(InlineKeyboardButton(text="🔴 Stream", url=st))
        if row1:
            kb.row(*row1)

        row2 = []
        if dl and dl != "N/A":
            tok = secrets.token_hex(6)
            COPY_CACHE[tok] = dl
            row2.append(InlineKeyboardButton(text="📋 Copy DL", callback_data=f"copy:{tok}"))
        if st and st != "N/A":
            tok = secrets.token_hex(6)
            COPY_CACHE[tok] = st
            row2.append(InlineKeyboardButton(text="📋 Copy Stream", callback_data=f"copy:{tok}"))
        if row2:
            kb.row(*row2)

    if len(COPY_CACHE) > 1000:
        for k in list(COPY_CACHE.keys())[:200]:
            COPY_CACHE.pop(k, None)

    footer = f"📁 Total: {total} file{'s' if total != 1 else ''} · Page {page}/{pages}"
    lines.append(f"<blockquote>{footer}</blockquote>")

    return "\n".join(lines), kb.as_markup()

# ================================================================
# Aiogram Setup
# ================================================================
bot = Bot(BOT_TOKEN)
dp = Dispatcher()
router = Router()
dp.include_router(router)

HELP_TEXT = (
    "📖 <b>How to use this bot:</b>\n\n"
    "1️⃣ Copy any Terabox link (<code>terabox.com</code>, <code>teraboxlink.com</code>, etc.)\n"
    "2️⃣ Paste it here in the chat.\n"
    "3️⃣ Wait for extraction...\n"
    "4️⃣ Use 🔵 <b>Download</b> or 🔴 <b>Stream</b> buttons.\n\n"
    "⚠️ <i>Note: Links are session-bound and may expire after a few hours.</i>"
)

@router.message(CommandStart())
async def cmd_start(msg: Message):
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📖 How to use", callback_data="help"),
            InlineKeyboardButton(text="👨‍💻 Developer", url="https://t.me/shakib2016"),
        ]
    ])
    text = (
        "🔥 <b>T E R A B O X - B O T</b> 🔥\n\n"
        "<blockquote>STATUS: 🟢 System Online\n"
        "MODE: ⚡ Turbo Extraction\n"
        "SECURITY: 🔓 Bypass Active</blockquote>\n\n"
        "<blockquote>🔵 <b>Download</b> — <i>Save any file to your device.</i>\n"
        "🔴 <b>Stream</b> — <i>Watch instantly without downloading.</i></blockquote>\n\n"
        "⚡ <i>Send a Terabox share link to extract...</i>"
    )
    await msg.answer(text, parse_mode=ParseMode.HTML, reply_markup=kb)

@router.message(Command("help"))
async def cmd_help(msg: Message):
    await msg.answer(HELP_TEXT, parse_mode=ParseMode.HTML)

@router.message(Command("id"))
async def cmd_id(msg: Message):
    await msg.answer(f"<code>{msg.from_user.id}</code>", parse_mode=ParseMode.HTML)

@router.callback_query(F.data == "help")
async def cb_help(cb: CallbackQuery):
    await cb.message.answer(HELP_TEXT, parse_mode=ParseMode.HTML)
    await cb.answer()

@router.callback_query(F.data.startswith("copy:"))
async def cb_copy(cb: CallbackQuery):
    tok = cb.data.split(":", 1)[1]
    link = COPY_CACHE.get(tok)
    if not link:
        await cb.answer("Link expired, please re-extract.", show_alert=True)
        return
    await cb.message.answer(
        f"<code>{html.escape(link)}</code>\n\n👆 <i>Tap the link above to copy</i>",
        parse_mode=ParseMode.HTML,
    )
    await cb.answer("Copied!")

@router.message(F.text)
async def on_text(msg: Message):
    url = find_terabox_url(msg.text or "")
    if not url:
        return

    uid = msg.from_user.id
    now = time.time()
    last = COOLDOWN_BY_UID.get(uid, 0)
    if now - last < COOLDOWN:
        await msg.reply(f"⏳ slow down — {int(COOLDOWN - (now - last))}s")
        return
    COOLDOWN_BY_UID[uid] = now

    status = await msg.reply(
        "⏳ <i>Processing your link...</i>\n"
        "🔥 <b>T E R A B O X - B O T</b> 🔥\n\n"
        "<blockquote>🔗 Contacting API...\n"
        "<code>[██░░░░░░░░] 20%</code></blockquote>",
        parse_mode=ParseMode.HTML,
    )

    stop_progress = asyncio.Event()

    async def update_progress():
        start = time.time()
        stages = [
            (0, "🔗 Contacting API...", "[██░░░░░░░░] 20%"),
            (5, "⚙️ Extracting metadata...", "[█████░░░░░] 50%"),
            (10, "🖇️ Generating links...", "[████████░░] 80%"),
            (15, "✨ Almost done...", "[██████████] 99%"),
        ]
        current_stage = 0
        while not stop_progress.is_set():
            elapsed = time.time() - start
            if current_stage < len(stages) and elapsed >= stages[current_stage][0]:
                _, text, bar = stages[current_stage]
                try:
                    await status.edit_text(
                        "⏳ <i>Processing your link...</i>\n"
                        "🔥 <b>T E R A B O X - B O T</b> 🔥\n\n"
                        f"<blockquote>{text}\n<code>{bar}</code></blockquote>",
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass
                current_stage += 1
            await asyncio.sleep(0.5)

    progress_task = asyncio.create_task(update_progress())

    try:
        files = await asyncio.to_thread(fetch_share_meta, url)
    except Exception as e:
        stop_progress.set()
        progress_task.cancel()
        COOLDOWN_BY_UID.pop(uid, None)
        LOG.exception("fetch failed")
        try:
            await status.edit_text(
                "❌ <b>Extraction Failed</b>\n\n"
                f"<blockquote><code>{html.escape(str(e))[:500]}</code></blockquote>\n\n"
                "🔁 <i>Link expired / private / Cookie error</i>",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
        return

    stop_progress.set()
    progress_task.cancel()

    try:
        await status.delete()
    except Exception:
        pass

    total = len(files)
    if total == 1:
        f = files[0]
        caption, kb = render_single_file_card(f, 1, total)
        thumb = f.get("thumb")
        sent = False
        if thumb:
            try:
                await msg.answer_photo(photo=thumb, caption=caption, parse_mode=ParseMode.HTML, reply_markup=kb)
                sent = True
            except Exception as e:
                LOG.warning("send_photo failed: %s", e)
        if not sent:
            await msg.answer(caption, parse_mode=ParseMode.HTML, reply_markup=kb, disable_web_page_preview=True)
        return

    if total <= 10:
        for idx, f in enumerate(files, start=1):
            caption, kb = render_single_file_card(f, idx, total)
            thumb = f.get("thumb")
            sent = False
            if thumb:
                try:
                    await msg.answer_photo(photo=thumb, caption=caption, parse_mode=ParseMode.HTML, reply_markup=kb)
                    sent = True
                except Exception as e:
                    LOG.warning("send_photo failed: %s", e)
            if not sent:
                await msg.answer(caption, parse_mode=ParseMode.HTML, reply_markup=kb, disable_web_page_preview=True)
        return

    for start in range(0, total, CHUNK):
        chunk = files[start:start + CHUNK]
        text, kb = render_chunk(chunk, start, total)
        await msg.answer(text, parse_mode=ParseMode.HTML, reply_markup=kb, disable_web_page_preview=True)

# ================================================================
# FastAPI
# ================================================================
app = FastAPI()

@app.get("/")
async def root():
    return {
        "service": "terabox-bot (xdownder engine)",
        "status": "ok",
        "ndus_preview": DEFAULT_NDUS[:8] + "...",
        "webhook": "/api/webhook",
        "test": "/api/test?url=...",
    }

@app.get("/api/test")
async def test_extract(url: str):
    try:
        t0 = time.time()
        files = fetch_share_meta(url)
        return {
            "ok": True,
            "elapsed_s": round(time.time() - t0, 1),
            "count": len(files),
            "files": files,
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}

@app.post("/api/webhook")
async def webhook(request: Request) -> Response:
    if request.headers.get("X-Telegram-Bot-Api-Secret-Token") != WEBHOOK_SECRET:
        return Response(status_code=403)
    data = await request.json()
    update = Update.model_validate(data, context={"bot": bot})
    await dp.feed_update(bot, update)
    return Response(status_code=200)

@app.get("/api/webhook")
async def health():
    return {"status": "ok", "service": "terabox-bot"}
