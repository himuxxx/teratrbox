# api/index.py — Terabox -> Telegram Bot (TeraVortex API)
import os
import html
import logging
import re
import secrets
import time
import asyncio
from typing import Optional, Any

import requests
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

TB_API_BASE = "https://teravortex.vercel.app"
TB_API_URL = f"{TB_API_BASE}/api/resolve"
TB_QUALITY = 480  # অ্যানোনিমাস সেশনে ৪৮০p সর্বোচ্চ

if not all([BOT_TOKEN, WEBHOOK_SECRET]):
    raise ValueError("Missing BOT_TOKEN or WEBHOOK_SECRET environment variable!")

UA = (
    "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/137.0.0.0 Mobile Safari/537.36"
)

COOLDOWN = 5.0
CHUNK = 5

TB_HOSTS = (
    "terabox.com", "terabox.app", "terabox.link", "teraboxapp.com",
    "1024terabox.com", "4funbox.com", "mirrobox.com", "nephobox.com",
    "freeterabox.com", "1024tera.com", "momerybox.com", "tibibox.com",
    "terabox.fun", "4funbox.co", "terasharelink.com", "gibibox.com",
    "teraboxshare.com", "teraboxlink.com", "terasharefile.com",
    "dumbox.com", "terafileshare.com", "teraboxurl.com",
)

URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)

LOG = logging.getLogger("terabot")
LOG.setLevel(logging.INFO)
if not LOG.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOG.addHandler(_h)

COOLDOWN_BY_UID: dict[int, float] = {}
COPY_CACHE: dict[str, str] = {}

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

# ================================================================
# TeraVortex API Parser
# ================================================================
def fetch_share_meta(share_url: str) -> list[dict]:
    try:
        r = requests.post(
            TB_API_URL,
            json={"url": share_url, "quality": TB_QUALITY, "dlink": True},
            headers={"User-Agent": UA, "Accept": "application/json"},
            timeout=60,
        )
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        raise RuntimeError(f"API request failed: {e}") from e

    if not isinstance(data, dict):
        raise RuntimeError("Invalid API response")

    status = data.get("status")
    if status and status != 200:
        msg = data.get("error") or data.get("message") or f"API status: {status}"
        raise RuntimeError(str(msg))

    # TeraVortex রেসপন্সে ফাইল লিস্ট "files" অ্যারেতে থাকতে পারে, অথবা একক ফাইল "file" অবজেক্টে
    raw_files = data.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        # একক ফাইল হলে file অবজেক্টকে লিস্টে রূপান্তর
        single = data.get("file")
        if isinstance(single, dict):
            raw_files = [single]
        else:
            raise RuntimeError("No file data found in API response")

    proxy = data.get("proxy") if isinstance(data.get("proxy"), dict) else {}
    stream_obj = data.get("stream") if isinstance(data.get("stream"), dict) else {}

    playlist_proxy = proxy.get("playlist") or stream_obj.get("playlist_proxy")
    download_proxy = proxy.get("download") or stream_obj.get("download_proxy")
    root_download = data.get("download_url")

    files: list[dict] = []
    for item in raw_files:
        if not isinstance(item, dict):
            continue

        name = item.get("name") or item.get("filename") or "unknown"
        size = format_size(item.get("size_human") or item.get("size"))
        duration = item.get("duration_hms") or ""
        w, h = item.get("width"), item.get("height")
        res = f"{w}x{h}" if (w and h) else ""

        # থাম্বনেইল
        thumbs = item.get("thumbnails") if isinstance(item.get("thumbnails"), dict) else {}
        thumb = (
            thumbs.get("large") or thumbs.get("medium") or thumbs.get("small")
            or thumbs.get("icon") or ""
        )

        # লিংক ম্যাপিং
        # 🔵 Download: download_url (যদি থাকে) -> proxy.download
        dl = item.get("download_url") or root_download or download_proxy or "N/A"
        # 🔴 Stream: proxy.playlist -> stream.playlist_proxy
        st = playlist_proxy or stream_obj.get("playlist_proxy") or "N/A"

        files.append({
            "name": name,
            "size": size,
            "duration": duration,
            "resolution": res,
            "direct": dl,
            "stream": st,
            "thumb": thumb,
        })

    if not files:
        raise RuntimeError("No files extracted")

    return files

# ================================================================
# UI Render (Original Style)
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
    "⚠️ <i>Note: Anonymous access gives ~30s preview and 480p stream. "
    "Full download requires a signed-in cookie on the server.</i>"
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
                "🔁 <i>Link expired / private / API error</i>",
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

    # একক ফাইল: ছবিসহ কার্ড
    if total == 1:
        f = files[0]
        caption, kb = render_single_file_card(f, 1, total)
        thumb = f.get("thumb")
        sent = False
        if thumb:
            try:
                await msg.answer_photo(
                    photo=thumb,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                    reply_markup=kb,
                )
                sent = True
            except Exception as e:
                LOG.warning("send_photo failed: %s", e)
        if not sent:
            try:
                await msg.answer(
                    caption,
                    parse_mode=ParseMode.HTML,
                    reply_markup=kb,
                    disable_web_page_preview=True,
                )
            except Exception as e:
                LOG.exception("send failed: %s", e)
        return

    # মাল্টিপল ফাইল (≤10): প্রতিটির জন্য কার্ড
    if total <= 10:
        for idx, f in enumerate(files, start=1):
            caption, kb = render_single_file_card(f, idx, total)
            thumb = f.get("thumb")
            sent = False
            if thumb:
                try:
                    await msg.answer_photo(
                        photo=thumb,
                        caption=caption,
                        parse_mode=ParseMode.HTML,
                        reply_markup=kb,
                    )
                    sent = True
                except Exception as e:
                    LOG.warning("send_photo failed: %s", e)
            if not sent:
                try:
                    await msg.answer(
                        caption,
                        parse_mode=ParseMode.HTML,
                        reply_markup=kb,
                        disable_web_page_preview=True,
                    )
                except Exception as e:
                    LOG.exception("send failed: %s", e)
                    break
        return

    # বড় ফোল্ডার: চাঙ্ক করা টেক্সট
    for start in range(0, total, CHUNK):
        chunk = files[start:start + CHUNK]
        text, kb = render_chunk(chunk, start, total)
        try:
            await msg.answer(
                text,
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
                disable_web_page_preview=True,
            )
        except Exception as e:
            LOG.exception("send failed: %s", e)
            break

# ================================================================
# FastAPI
# ================================================================
app = FastAPI()

@app.get("/")
async def root():
    return {
        "service": "terabox-bot (TeraVortex)",
        "status": "ok",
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
