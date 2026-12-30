# api/index.py — Terabox -> Telegram bot (Ultra UI + Live Progress)
# MODIFIED: direct API call to terabox-dl-pink.vercel.app instead of external solver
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

# New direct API (no solver)
TB_API_BASE = "https://terabox-dl-pink.vercel.app/api"
TB_API_KEY = "7354"

if not all([BOT_TOKEN, WEBHOOK_SECRET]):
    raise ValueError("Missing BOT_TOKEN or WEBHOOK_SECRET environment variable!")

UA = (
    "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/137.0.0.0 Mobile Safari/537.36"
)

COOLDOWN = 5.0
CHUNK = 5

# ================================================================
# TB_HOSTS
# ================================================================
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
        return "🖼"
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
# NEW: direct API fetch (replaces old solver flow)
# ================================================================
def fetch_share_meta(share_url: str) -> list[dict]:
    """
    Call the direct terabox-dl-pink API and normalize the response
    into the list-of-dicts format expected by render_chunk().
    """
    try:
        r = requests.get(
            TB_API_BASE,
            params={"url": share_url, "key": TB_API_KEY},
            headers={"User-Agent": UA, "Accept": "application/json"},
            timeout=60,
        )
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        raise RuntimeError(f"API request failed: {e}") from e

    # Some APIs wrap errors in {ok: false, error: "..."}
    if isinstance(data, dict) and data.get("ok") is False:
        raise RuntimeError(data.get("error") or "API returned ok=false")

    files: list[dict] = []

    # Case 1: response contains a list of files under "list" or "files"
    raw_list = None
    if isinstance(data, dict):
        raw_list = data.get("list") or data.get("files")
    elif isinstance(data, list):
        raw_list = data

    if isinstance(raw_list, list) and raw_list:
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            files.append({
                "name": (
                    item.get("server_filename")
                    or item.get("filename")
                    or item.get("name")
                    or "unknown"
                ),
                "size": (
                    item.get("formatted_size")
                    or item.get("size")
                    or "?"
                ),
                "direct": (
                    item.get("direct_link")
                    or item.get("download_url")
                    or item.get("dlink")
                    or "N/A"
                ),
                "stream": (
                    item.get("stream_url")
                    or item.get("streaming_url")
                    or "N/A"
                ),
            })

    # Case 2: single-file response (e.g. {ok, filename, size, download_url, stream_url})
    if not files and isinstance(data, dict):
        dl = data.get("download_url") or data.get("dlink") or data.get("direct_link")
        st = data.get("stream_url") or data.get("streaming_url")
        if dl or st:
            files.append({
                "name": data.get("filename") or data.get("name") or "unknown",
                "size": data.get("size") or "?",
                "direct": dl or "N/A",
                "stream": st or "N/A",
            })

    if not files:
        raise RuntimeError("API returned no usable file metadata")

    return files

# ================================================================
# render (unchanged UI)
# ================================================================
def render_chunk(chunk, offset, total) -> tuple[str, InlineKeyboardMarkup]:
    pages = max(1, (total + CHUNK - 1) // CHUNK)
    page = offset // CHUNK + 1

    lines = ["🔰 T E R A B O X - B O T 🔰", ""]
    kb = InlineKeyboardBuilder()

    for i, f in enumerate(chunk):
        name = f.get("name") or "unknown"
        size = f.get("size") or "?"
        dl = f.get("direct") or ""
        st = f.get("stream") or ""

        chips = []
        if dl and dl != "N/A":
            chips.append("⬇️ DL")
        if st and st != "N/A":
            chips.append("▶️ STR")
        chip_line = " · ".join(chips) if chips else "no links"

        lines.append(f"{file_icon(name)} `{html.escape(_clip(name, 42))}`")
        lines.append(f"   {html.escape(size)} · {chip_line}")
        lines.append("")

        row1 = []
        if dl and dl != "N/A":
            row1.append(InlineKeyboardButton(text="⬇️ Download Now", url=dl))
        if st and st != "N/A":
            row1.append(InlineKeyboardButton(text="▶️ Stream Now", url=st))
        if row1:
            kb.row(*row1)

        row2 = []
        if dl and dl != "N/A":
            tok = secrets.token_hex(6)
            COPY_CACHE[tok] = dl
            row2.append(InlineKeyboardButton(text="📋 Copy DL Link", callback_data=f"copy:{tok}"))
        if st and st != "N/A":
            tok = secrets.token_hex(6)
            COPY_CACHE[tok] = st
            row2.append(InlineKeyboardButton(text="📋 Copy Stream Link", callback_data=f"copy:{tok}"))
        if row2:
            kb.row(*row2)

    if len(COPY_CACHE) > 1000:
        for k in list(COPY_CACHE.keys())[:200]:
            COPY_CACHE.pop(k, None)

    lines.append("➖➖➖➖➖➖➖➖➖➖➖➖➖➖")
    lines.append(f"📁 {total} file{'s' if total != 1 else ''} · page {page}/{pages}")
    lines.append("➖➖➖➖➖➖➖➖➖➖➖➖➖➖")

    return "\n".join(lines), kb.as_markup()

# ================================================================
# aiogram (unchanged)
# ================================================================
bot = Bot(BOT_TOKEN)
dp = Dispatcher()
router = Router()
dp.include_router(router)

@router.message(CommandStart())
async def cmd_start(msg: Message):
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📖 How to use", callback_data="help"),
         InlineKeyboardButton(text="👨‍💻 Developer", url="https://t.me/shakib2016")]
    ])
    await msg.answer(
        "🔰 T E R A B O X - B O T 🔰\n\n"
        "> STATUS: System Online\n"
        "MODE: ⚡ Turbo Extraction\n"
        "SECURITY: Direct API\n\n"
        "> ⬇️ Download — Save any file to your device.\n"
        "> ▶️ Stream — Watch instantly without downloading.\n\n"
        "⚡ Send a Terabox share link to extract...",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )

@router.message(Command("help"))
async def cmd_help(msg: Message):
    await msg.answer(
        "📖 How to use this bot:\n\n"
        "1️⃣ Copy any Terabox link (terabox.com, 1024terabox.com, etc.)\n"
        "2️⃣ Paste it here in the chat.\n"
        "3️⃣ Wait for extraction...\n"
        "4️⃣ Use ⬇️ Download or ▶️ Stream buttons.\n\n"
        "⚠️ Note: Links are session-bound and may expire after a few hours.",
        parse_mode=ParseMode.HTML,
    )

@router.message(Command("id"))
async def cmd_id(msg: Message):
    await msg.answer(f"`{msg.from_user.id}`", parse_mode=ParseMode.HTML)

@router.callback_query(F.data == "help")
async def cb_help(cb: CallbackQuery):
    await cb.message.answer(
        "📖 How to use this bot:\n\n"
        "1️⃣ Copy any Terabox link (terabox.com, 1024terabox.com, etc.)\n"
        "2️⃣ Paste it here in the chat.\n"
        "3️⃣ Wait for extraction...\n"
        "4️⃣ Use ⬇️ Download or ▶️ Stream buttons.\n\n"
        "⚠️ Note: Links are session-bound and may expire after a few hours.",
        parse_mode=ParseMode.HTML,
    )
    await cb.answer()

@router.callback_query(F.data.startswith("copy:"))
async def cb_copy(cb: CallbackQuery):
    tok = cb.data.split(":", 1)[1]
    link = COPY_CACHE.get(tok)
    if not link:
        await cb.answer("Link expired, please re-extract the URL.", show_alert=True)
        return
    await cb.message.answer(
        f"`{html.escape(link)}`\n\n" "👆 tap the text above to copy",
        parse_mode=ParseMode.HTML,
    )
    await cb.answer("Sent!")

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
        "⏳ Processing your link...\n"
        "🔰 T E R A B O X - B O T 🔰\n\n"
        "🔗 Contacting API...\n"
        "`[██░░░░░░░░] 20%`",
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
                        f"⏳ Processing your link...\n"
                        f"🔰 T E R A B O X - B O T 🔰\n\n"
                        f"{text}\n"
                        f"`{bar}`",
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
        LOG.exception("fetch failed")
        try:
            await status.edit_text(
                "❌ Extraction Failed\n\n"
                f"`{html.escape(str(e))[:600]}`\n\n"
                "link expired / private / API error",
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
# fastapi
# ================================================================
app = FastAPI()

@app.get("/")
async def root():
    return {"service": "terabox-bot", "status": "ok", "webhook": "/api/webhook", "test": "/api/test?url=..."}

@app.get("/api/test")
async def test_extract(url: str):
    try:
        t0 = time.time()
        files = fetch_share_meta(url)
        return {"ok": True, "elapsed_s": round(time.time() - t0, 1), "count": len(files), "files": files}
    except Exception as e:
        return {"ok": False, "error": str(e)}

@app.get("/api/api-health")
async def api_health():
    """Optional health check for the direct API."""
    try:
        r = requests.get(TB_API_BASE, params={"url": "https://www.terabox.com/s/1test", "key": TB_API_KEY}, timeout=10)
        return {"ok": True, "status_code": r.status_code}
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
