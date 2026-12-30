# api/index.py — Terabox -> Telegram Bot
# UI restored | Direct API with robust parser
import os
import html
import logging
import re
import secrets
import time
import asyncio
from typing import Optional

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

TB_API_URL = "https://terabox-dl-pink.vercel.app/api"
TB_API_KEY = "7354"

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
# helpers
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

# ================================================================
# ROBUST Direct API Parser (supports many field names)
# ================================================================
def fetch_share_meta(share_url: str) -> list[dict]:
    try:
        r = requests.get(
            TB_API_URL,
            params={"url": share_url, "key": TB_API_KEY},
            headers={"User-Agent": UA, "Accept": "application/json"},
            timeout=60,
        )
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        raise RuntimeError(f"API request failed: {e}") from e

    if isinstance(data, dict):
        if data.get("ok") is False or data.get("success") is False:
            err = data.get("error") or data.get("message") or "API error"
            raise RuntimeError(str(err))

    files: list[dict] = []

    # Find the list of file entries in various response shapes
    raw_list = None
    if isinstance(data, dict):
        for key in ("list", "files", "data", "items", "result"):
            val = data.get(key)
            if isinstance(val, list) and val:
                raw_list = val
                break
            if isinstance(val, dict):
                # e.g. {data: {list: [...]}} or {data: {files: [...]}}
                for subkey in ("list", "files", "items"):
                    sub = val.get(subkey)
                    if isinstance(sub, list) and sub:
                        raw_list = sub
                        break
                if raw_list:
                    break
    elif isinstance(data, list):
        raw_list = data

    if isinstance(raw_list, list) and raw_list:
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            # Try many possible name keys
            name = None
            for nk in (
                "server_filename", "filename", "file_name", "name",
                "title", "file", "fileName"
            ):
                v = item.get(nk)
                if v:
                    name = str(v)
                    break
            # Try many possible size keys
            size = None
            for sk in (
                "formatted_size", "size", "file_size", "filesize",
                "human_size", "bytes_formatted"
            ):
                v = item.get(sk)
                if v is not None and str(v).strip() != "":
                    size = str(v)
                    break
            # Try many possible download link keys
            dl = None
            for dk in (
                "direct_link", "download_url", "dlink", "url",
                "downloadUrl", "download", "file_url", "dl_link",
                "original_download_url", "original_url"
            ):
                v = item.get(dk)
                if isinstance(v, str) and v.startswith("http"):
                    dl = v
                    break
            # Try many possible stream link keys
            st = None
            for stk in (
                "stream_url", "streaming_url", "play_url", "streamUrl",
                "playUrl", "hls_url", "m3u8_url"
            ):
                v = item.get(stk)
                if isinstance(v, str) and v.startswith("http"):
                    st = v
                    break
            files.append({
                "name": name or "unknown",
                "size": size or "?",
                "direct": dl or "N/A",
                "stream": st or "N/A",
            })

    # Fallback: single file object at root
    if not files and isinstance(data, dict):
        dl = None
        for dk in (
            "download_url", "dlink", "direct_link", "url",
            "downloadUrl", "file_url", "original_download_url"
        ):
            v = data.get(dk)
            if isinstance(v, str) and v.startswith("http"):
                dl = v
                break
        st = None
        for stk in (
            "stream_url", "streaming_url", "play_url",
            "streamUrl", "hls_url"
        ):
            v = data.get(stk)
            if isinstance(v, str) and v.startswith("http"):
                st = v
                break
        name = None
        for nk in ("filename", "file_name", "name", "title"):
            v = data.get(nk)
            if v:
                name = str(v)
                break
        size = None
        for sk in ("size", "formatted_size", "file_size"):
            v = data.get(sk)
            if v is not None and str(v).strip() != "":
                size = str(v)
                break
        if dl or st:
            files.append({
                "name": name or "unknown",
                "size": size or "?",
                "direct": dl or "N/A",
                "stream": st or "N/A",
            })

    if not files:
        raise RuntimeError("No file metadata found. API response may have an unknown structure.")

    return files

# ================================================================
# Render UI (Original Style)
# ================================================================
def render_chunk(chunk, offset, total) -> tuple[str, InlineKeyboardMarkup]:
    pages = max(1, (total + CHUNK - 1) // CHUNK)
    page = offset // CHUNK + 1

    lines = ["🔥 <b>T E R A B O X - B O T</b> 🔥", ""]
    kb = InlineKeyboardBuilder()

    for f in chunk:
        name = f.get("name") or "unknown"
        size = f.get("size") or "?"
        dl = f.get("direct") or ""
        st = f.get("stream") or ""

        chips = []
        if dl and dl != "N/A":
            chips.append("🔵 Download")
        if st and st != "N/A":
            chips.append("🔴 Stream")
        chip_line = " · ".join(chips) if chips else "No links"

        lines.append(f"{file_icon(name)} <b>{html.escape(_clip(name, 42))}</b>")
        lines.append(f"   <i>{html.escape(str(size))}</i> · {chip_line}")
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
        "service": "terabox-bot",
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
