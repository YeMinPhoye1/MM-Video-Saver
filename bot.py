import asyncio
import base64
import ctypes
from datetime import datetime, timedelta, timezone
import gc
import hashlib
import hmac
import html
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
import threading
import time
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse
import uuid

import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQuery,
    InlineQueryResultArticle,
    InlineQueryResultCachedAudio,
    InlineQueryResultCachedVideo,
    InputMediaPhoto,
    InputTextMessageContent,
    LinkPreviewOptions,
    MenuButtonWebApp,
    Message,
    ReplyParameters,
    WebAppInfo,
)
import requests
import yt_dlp

# JS Runtime Memory ကန့်သတ်ချက်များ
os.environ.setdefault("NODE_OPTIONS", "--max-old-space-size=96")
os.environ.setdefault("DENO_V8_FLAGS", "--max-old-space-size=192")

try:
    sys.stdout.reconfigure(line_buffering=True)
    sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass

# Telethon နှင့် ShazamIO ကို စတက်ချိန် RAM ထဲ မတင်သေးဘဲ လိုအပ်မှ Import လုပ်မည်
HAS_TELETHON = importlib.util.find_spec("telethon") is not None
HAS_SHAZAMIO = importlib.util.find_spec("shazamio") is not None

try:
    import firebase_admin
    from firebase_admin import credentials, firestore

    HAS_FIREBASE = True
except ImportError:
    HAS_FIREBASE = False

# ================= Setting များ (.env / Environment မှ ဖတ်မည်) =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise RuntimeError("❌ BOT_TOKEN Environment Variable မထည့်ရသေးပါ!")

RAW_CHANNEL_ID = os.getenv("CHANNEL_ID", "@MelodyScript").strip()
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/MelodyScript").strip()
RAW_OWNER_IDS = os.getenv("OWNER_IDS", "5573233402").strip()
RAW_WATCH_IDS = os.getenv("WATCH_IDS", "").strip()
RENDER_URL = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
PROXY_URL = os.getenv("PROXY_URL", "").strip()

# Worker Queue Setting (Render Free=1, VPS=3 စသည်ဖြင့် Environment မှာ ပြောင်းနိုင်)
MAX_WORKERS = max(1, int(os.getenv("MAX_WORKERS", "1")))
MAX_QUEUE_SIZE = max(3, int(os.getenv("MAX_QUEUE_SIZE", "8")))
DEFAULT_DAILY_LIMIT = max(0, int(os.getenv("DAILY_LIMIT", "0")))
SUB_CHECK_TTL = max(0, int(os.getenv("SUB_CHECK_TTL", "60")))  # Live Force-Sub ပြန်စစ်မည့် စက္ကန့် (60s)

# Telethon (MTProto 2GB Upload - 50MB ကျော်မှသာ On-Demand ဖွင့်မည်)
RAW_API_ID = os.getenv("API_ID", "").strip()
API_HASH = os.getenv("API_HASH", "").strip()
API_ID = int(RAW_API_ID) if RAW_API_ID.isdigit() else 0

# Gemini AI (Multi-Key Auto-Rotation — Supports multiple AIza AI Studio & AQ. Vertex Express keys separated by commas/newlines)
def _parse_gemini_keys_raw(*raw_values: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in raw_values:
        if not raw:
            continue
        for tok in re.split(r"[\s,;]+", str(raw).strip()):
            k = tok.strip().strip('"').strip("'")
            if len(k) >= 12 and k not in seen:
                seen.add(k)
                out.append(k)
    return out


GEMINI_API_KEYS: list[str] = _parse_gemini_keys_raw(
    os.getenv("GEMINI_API_KEYS", ""),
    os.getenv("GEMINI_API_KEY", ""),
)
GEMINI_API_KEY = GEMINI_API_KEYS[0] if GEMINI_API_KEYS else ""
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "").strip()
GEMINI_USE_WARP = os.getenv("GEMINI_USE_WARP", "auto").strip().lower()  # auto | 1 (always WARP) | 0 (direct only)

# GramADS Bot Monetization (Optional — Configure via .env or /setads)
GRAMADS_TOKEN = os.getenv("GRAMADS_TOKEN", "").strip()
GRAMADS_FREQ = max(1, int(os.getenv("GRAMADS_FREQ", "3")))
GRAMADS_ENABLED = os.getenv("GRAMADS_ENABLED", "1").strip().lower() not in ("0", "false", "off", "no")

# Lyric Card Branding Footer
LYRIC_CARD_CHANNEL_TEXT = os.getenv("LYRIC_CARD_CHANNEL", CHANNEL_URL.replace("https://", "").replace("http://", "")).strip() or "t.me/MelodyScript"

# Telegram Mini App (All-in-One VPS + Cloudflare Tunnel)
WEBAPP_URL = os.getenv("WEBAPP_URL", "https://mmvideosaver.online").strip().rstrip("/")
WEBAPP_HOST = os.getenv("WEBAPP_HOST", "127.0.0.1").strip()
WEBAPP_PORT = int(os.getenv("WEBAPP_PORT", os.getenv("PORT", "8080")))
# ==============================================================================

try:
    CHANNEL_ID = int(RAW_CHANNEL_ID)
except ValueError:
    CHANNEL_ID = RAW_CHANNEL_ID

OWNER_IDS = {int(x.strip()) for x in RAW_OWNER_IDS.split(",") if x.strip().isdigit()}
WATCH_IDS = {int(x.strip()) for x in RAW_WATCH_IDS.split(",") if x.strip().isdigit()}
WEBHOOK_SECRET = hashlib.sha256(BOT_TOKEN.encode("utf-8")).hexdigest()[:24]
WEBHOOK_PATH = f"/webhook/{WEBHOOK_SECRET}"

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

DOWNLOAD_DIR = "downloads"
USERS_FILE = "verified_users.json"
COOKIES_LOCAL_FILE = "cookies.txt"
WARP_DIR = "/tmp/warp" if os.name != "nt" else "warp_data"
TELETHON_SESSION_PATH = "/tmp/telethon_bot" if os.name != "nt" else "telethon_bot"
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )
}
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif")
DIRECT_CDN_MAX_BYTES = int(19.5 * 1024 * 1024)  # Telegram URL fetch limit = 20MB
GROUP_AUTO_DOMAINS = (
    "tiktok.com",
    "instagram.com",
    "facebook.com",
    "fb.watch",
    "fb.com",
    "x.com",
    "twitter.com",
    "pinterest.com",
    "pin.it",
)
TRACKING_QUERY_PARAMS = {
    "si",
    "feature",
    "pp",
    "fbclid",
    "igshid",
    "igsh",
    "is_from_webapp",
    "sender_device",
    "sender_web_id",
    "_r",
    "_t",
    "u_code",
    "checksum",
    "sec_uid",
    "share_app_id",
    "share_link_id",
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
}

# Locks & Async Queues
users_lock = threading.Lock()
db_init_lock = threading.Lock()
warp_lock = threading.Lock()
cache_lock = threading.Lock()

main_loop: asyncio.AbstractEventLoop | None = None
download_queue: asyncio.Queue | None = None
photo_semaphore: asyncio.Semaphore | None = None
extract_semaphore: asyncio.Semaphore | None = None
media_tools_semaphore: asyncio.Semaphore | None = None
telethon_upload_lock: asyncio.Lock | None = None
webhook_lock: asyncio.Lock | None = None
broadcast_lock: asyncio.Lock | None = None
update_lock: asyncio.Lock | None = None

BOT_USERNAME = ""
user_links: dict[str, str] = {}
user_link_titles: dict[str, str] = {}
media_cache: dict[str, dict] = {}
pending_broadcasts: dict[str, dict] = {}
pending_start_payloads: dict[int, str] = {}
pending_referrers: dict[int, int] = {}
pending_trim_sessions: dict[int, dict] = {}
pending_tag_sessions: dict[int, dict] = {}
user_media_items: dict[str, dict] = {}
known_file_titles: dict[str, dict] = {}
user_playlists: dict[str, dict] = {}
spotify_collections: dict[str, dict] = {}
disabled_auto_groups: set[int] = set()
recent_group_links: dict[tuple[int, str], float] = {}
active_user_jobs: set[int] = set()
webapp_user_jobs: dict[int, dict] = {}
queued_job_ids: list[str] = []
active_workers_count = 0
direct_cdn_hits = 0
cache_hits = 0
group_auto_hits = 0
inline_query_hits = 0
media_tools_hits = 0
spotify_hits = 0
lyrics_search_hits = 0
voice_search_hits = 0
artist_search_hits = 0
lyrics_fetch_hits = 0
lyric_card_hits = 0
yt_summary_hits = 0
favorites_hits = 0
gramads_sent_hits = 0
user_artist_lists: dict[str, dict] = {}
lyrics_text_cache: dict[str, dict] = {}
lyric_card_store: dict[str, dict] = {}
summary_text_cache: dict[str, dict] = {}
user_favorites: dict[int, list[dict]] = {}
gramads_user_counters: dict[int, int] = {}
user_search_queries: dict[str, str] = {}
gemini_key_lock = threading.Lock()
gemini_rr_index = 0
gemini_key_cooldowns: dict[tuple[str, str], float] = {}
gemini_key_last_errors: dict[str, str] = {}
gemini_no_search_fps: set[str] = set()
gemini_vertex_disabled_fps: set[str] = set()
gemini_aistudio_ok_fps: set[str] = set()
gemini_last_ok_model = ""
gemini_force_warp = False
broadcast_running = False

# Security & Health Alerts
banned_users: dict[int, str] = {}
daily_download_limit = DEFAULT_DAILY_LIMIT
daily_user_counts: dict[tuple[int, str], int] = {}
user_profiles: dict[int, dict] = {}
last_cookie_alert_ts = 0.0
last_disk_alert_ts = 0.0
last_ram_alert_ts = 0.0

warp_proc = None
warp_proxy_url = None
warp_last_ok = 0.0
warp_status_msg = "⏳ Starting..."

telethon_status_msg = (
    "💤 Standby (50MB+ မှသာ ဖွင့်မည်)" if (API_ID and API_HASH and HAS_TELETHON) else "❌ API_ID/API_HASH မထည့်ရသေးပါ"
)
webhook_status_msg = "⏳ Starting..." if RENDER_URL else "💻 Local Async Polling"

firestore_db = None
db_status_msg = "⚠️ Local JSON (firebase.json မထည့်ရသေးပါ)"
all_users: set[int] = set()
verified_users: set[int] = set()
sub_check_cache: dict[int, float] = {}
blocked_users: set[int] = set()
total_downloads = 0

try:
    _LIBC = ctypes.CDLL("libc.so.6")
except Exception:
    _LIBC = None


def free_memory():
    gc.collect()
    if _LIBC is not None:
        try:
            _LIBC.malloc_trim(0)
        except Exception:
            pass


def get_yt_js_runtimes() -> dict:
    """QuickJS -> Node -> Deno အစဉ်အတိုင်း ရှိတဲ့တစ်ခုတည်းကိုသာ ပေးမည်"""
    qjs = shutil.which("qjs") or shutil.which("quickjs")
    if qjs:
        return {"quickjs": {"path": qjs}}
    node = shutil.which("node") or shutil.which("nodejs")
    if node:
        return {"node": {"path": node}}
    deno = shutil.which("deno")
    if deno:
        return {"deno": {"path": deno}}
    return {}


def get_js_runtime_label() -> str:
    rt = get_yt_js_runtimes()
    if not rt:
        return "❌ None"
    if "quickjs" in rt:
        return "✅ QuickJS (Ultra Low-RAM)"
    if "node" in rt:
        return "✅ Node(96MB)"
    if "deno" in rt:
        return "✅ Deno(192MB)"
    return "❌ None"


def format_media_label(mode: str, quality: str) -> str:
    if mode == "mp3":
        return "Audio (M4A)" if quality == "m4a" else f"MP3 ({quality}kbps)"
    return f"Video ({quality}p)"


def format_quality_tag(mode: str, quality: str) -> str:
    if mode == "mp3":
        return "M4A" if quality == "m4a" else f"{quality}kbps"
    return f"{quality}p"


def format_duration_str(seconds) -> str:
    try:
        sec = int(float(seconds or 0))
    except Exception:
        return ""
    if sec <= 0:
        return ""
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def bot_signature() -> str:
    return f"\n\n📥 Downloaded via @{BOT_USERNAME}" if BOT_USERNAME else ""


def clean_media_title(raw: str | None) -> str:
    if not raw:
        return ""
    lines = [ln.strip() for ln in str(raw).splitlines() if ln.strip()]
    picked = ""
    for ln in lines:
        if "downloaded via @" in ln.lower():
            continue
        picked = ln
        break
    if not picked:
        return ""
    # Strip leading bot/media emojis and whitespace
    picked = re.sub(r"^[\s🎬🎵🎶🎧✂️🌙🔊🖼📥🛠⭕🔥✨⚡📱📦🎤🎹🎸🎻🥁🎺🎷]+", "", picked).strip()
    # Strip trailing bot quality/effect/trim tags iteratively
    tag_pattern = re.compile(
        r"\s*\((?:\d{3,4}p|HD|SD|M4A|\d{2,3}kbps|TikTok Audio|MP3 Extracted|Slowed \+ Reverb|Bass Boosted|\d{1,2}:\d{2}(?::\d{2})?-\d{1,2}:\d{2}(?::\d{2})?)\)\s*$",
        re.IGNORECASE,
    )
    for _ in range(3):
        updated = tag_pattern.sub("", picked).strip()
        if updated == picked:
            break
        picked = updated
    return picked[:90].strip()


def is_ugly_internal_filename(name: str | None) -> bool:
    if not name:
        return True
    stem = os.path.splitext(str(name).strip())[0].strip()
    if not stem:
        return True
    # Old bot temp filenames: {chat_id}_{link_id}_{hex}_{id} or mt_{chat_id}_{hex}_...
    if re.match(r"^\d{5,}_[0-9a-fA-F]{6,}_", stem):
        return True
    if re.match(r"^mt_\d+_[0-9a-fA-F]{6,}_", stem, re.IGNORECASE):
        return True
    # Generic phone / Telegram / random hex filenames
    if re.fullmatch(r"(?:VID|AUD|IMG|DOC|PTT|VIDEO|AUDIO|FILE|VOICE)[-_]?\d{4,}[_\-\da-zA-Z]*", stem, re.IGNORECASE):
        return True
    if re.fullmatch(r"[0-9a-fA-F_-]{10,}", stem):
        return True
    if re.fullmatch(r"\d{6,}", stem):
        return True
    return False


def sanitize_filename(title: str | None, ext: str, fallback: str = "Media") -> str:
    clean_ext = re.sub(r"[^a-zA-Z0-9]", "", (ext or "").lstrip(".")) or "bin"
    base = clean_media_title(title) or fallback
    # Replace filesystem-invalid characters
    base = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", base)
    base = re.sub(r"\s+", " ", base).strip(" .-")
    if not base or is_ugly_internal_filename(base):
        base = fallback
    if len(base) > 75:
        base = base[:75].rstrip(" .-")
    return f"{base}.{clean_ext}"


def remember_sent_file_meta(sent_msg: Message | None, title: str, performer: str = ""):
    if not sent_msg:
        return
    clean_t = clean_media_title(title)
    if not clean_t or is_ugly_internal_filename(clean_t):
        return
    clean_p = (performer or "").strip()[:64]
    if clean_p.lower() == "unknown":
        clean_p = ""
    uid_key = None
    if sent_msg.audio:
        uid_key = sent_msg.audio.file_unique_id
    elif sent_msg.video:
        uid_key = sent_msg.video.file_unique_id
    elif sent_msg.document:
        uid_key = sent_msg.document.file_unique_id
    if not uid_key:
        return
    with cache_lock:
        if len(known_file_titles) >= 1500:
            known_file_titles.pop(next(iter(known_file_titles)), None)
        known_file_titles[uid_key] = {"title": clean_t, "performer": clean_p}


def probe_file_metadata_sync(file_path: str) -> tuple[str, str]:
    if not shutil.which("ffprobe"):
        return "", ""
    try:
        res = subprocess.run(
            [
                "ffprobe",
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_format",
                file_path,
            ],
            capture_output=True,
            text=True,
            timeout=8,
        )
        if res.returncode != 0 or not res.stdout:
            return "", ""
        tags = (json.loads(res.stdout).get("format") or {}).get("tags") or {}
        lower_tags = {str(k).lower(): str(v).strip() for k, v in tags.items() if v}
        raw_t = lower_tags.get("title") or ""
        raw_a = lower_tags.get("artist") or lower_tags.get("album_artist") or ""
        clean_t = clean_media_title(raw_t)
        if clean_t and is_ugly_internal_filename(clean_t):
            clean_t = ""
        if raw_a.lower() == "unknown":
            raw_a = ""
        return clean_t[:80], raw_a[:64]
    except Exception:
        return "", ""


def store_user_link(url: str, title: str | None = None) -> str:
    if len(user_links) >= 1000:
        oldest_key = next(iter(user_links))
        user_links.pop(oldest_key, None)
        user_link_titles.pop(oldest_key, None)
    link_id = uuid.uuid4().hex[:8]
    user_links[link_id] = url
    if title:
        user_link_titles[link_id] = title
    return link_id


def extract_first_url(text: str) -> str | None:
    if not text:
        return None
    m = re.search(r"https?://[^\s<>\"']+", text)
    if not m:
        return None
    return m.group(0).rstrip(".,);!?'\"")


def _strip_status_html(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", "", str(raw or ""))
    txt = html.unescape(txt)
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
    return (lines[0] if lines else "")[:140]


def _webapp_job_get(user_id: int) -> dict | None:
    now = time.time()
    job = webapp_user_jobs.get(user_id)
    if not job:
        return None
    if job.get("active"):
        if (now - float(job.get("updated_at") or job.get("started_at") or 0)) > 300.0:
            job["active"] = False
            job["status"] = "error"
            job["stage_text"] = "အချိန်ကြာလွန်း၍ ရပ်လိုက်ပါသည်"
            job["finished_at"] = now
            active_user_jobs.discard(user_id)
        else:
            return dict(job)
    if (now - float(job.get("finished_at") or 0)) <= 15.0:
        return dict(job)
    return None


def _webapp_job_is_busy(user_id: int) -> bool:
    job = _webapp_job_get(user_id)
    if job and job.get("active"):
        return True
    return user_id in active_user_jobs


def _webapp_job_start(user_id: int, title: str, label: str, stage_text: str, msg_id: int = 0) -> dict:
    now = time.time()
    entry = {
        "job_id": uuid.uuid4().hex[:8],
        "active": True,
        "status": "running",
        "title": (clean_media_title(title) or title or "Media")[:90],
        "label": (label or "Download")[:40],
        "stage_text": _strip_status_html(stage_text) or "စတင်နေပါတယ်...",
        "progress": 6,
        "msg_id": int(msg_id or 0),
        "started_at": now,
        "updated_at": now,
        "finished_at": 0.0,
    }
    webapp_user_jobs[user_id] = entry
    return dict(entry)


def _webapp_job_sync_text(chat_id: int, msg_id: int, raw_text: str):
    job = webapp_user_jobs.get(chat_id)
    if not job or not job.get("active"):
        return
    if job.get("msg_id") and msg_id and int(job["msg_id"]) != int(msg_id):
        return
    clean = _strip_status_html(raw_text)
    if not clean:
        return
    job["stage_text"] = clean
    job["updated_at"] = time.time()
    m_pct = re.search(r"(\d{1,3})\s*%", clean)
    if m_pct:
        pct = max(0, min(100, int(m_pct.group(1))))
        if "တင်နေ" in clean or "ပို့နေ" in clean:
            job["status"] = "uploading"
            job["progress"] = max(85, min(99, 85 + int(pct * 0.14)))
        else:
            job["status"] = "running"
            job["progress"] = max(8, min(82, int(pct * 0.80)))
    elif "တန်းစီ" in clean:
        job["status"] = "queued"
        job["progress"] = max(int(job.get("progress") or 5), 10)
    elif "ပြင်ဆင်" in clean or "ခွဲထုတ်" in clean:
        job["status"] = "running"
        job["progress"] = max(int(job.get("progress") or 10), 84)
    elif "တင်နေ" in clean or "ပို့နေ" in clean:
        job["status"] = "uploading"
        job["progress"] = max(int(job.get("progress") or 10), 92)


def _webapp_job_finish(user_id: int, ok: bool, stage_text: str):
    job = webapp_user_jobs.get(user_id)
    if not job:
        return
    now = time.time()
    job["active"] = False
    job["status"] = "done" if ok else "error"
    job["progress"] = 100 if ok else 0
    job["stage_text"] = _strip_status_html(stage_text) or ("Chat ထဲသို့ ပို့ပြီးပါပြီ!" if ok else "မအောင်မြင်ပါ")
    job["updated_at"] = now
    job["finished_at"] = now


async def safe_edit_text(
    text: str,
    chat_id: int,
    msg_id: int,
    reply_markup: InlineKeyboardMarkup | None = None,
    disable_web_page_preview: bool = True,
    parse_mode: str | None = None,
):
    _webapp_job_sync_text(chat_id, msg_id, text)
    try:
        await bot.edit_message_text(
            text=text,
            chat_id=chat_id,
            message_id=msg_id,
            reply_markup=reply_markup,
            link_preview_options=LinkPreviewOptions(is_disabled=disable_web_page_preview),
            parse_mode=parse_mode,
        )
    except Exception:
        pass


# ================= Special Watch Alert (WATCH_IDS) =================
def notify_if_watched(user, action_text: str):
    if not user or user.id not in WATCH_IDS:
        return

    full_name = " ".join(filter(None, [user.first_name, getattr(user, "last_name", None)])).strip() or "No Name"
    username_str = f"@{user.username}" if user.username else "Username မရှိပါ"
    mm_time = datetime.now(timezone(timedelta(hours=6, minutes=30))).strftime("%Y-%m-%d %I:%M:%S %p")

    alert_text = (
        f"👀 <b>Special Alert!</b>\n\n"
        f"• နာမည်: <a href=\"tg://user?id={user.id}\">{html.escape(full_name)}</a>\n"
        f"• Username: {html.escape(username_str)}\n"
        f"• ID: <code>{user.id}</code>\n"
        f"• အချိန်: {mm_time}\n"
        f"• လုပ်ဆောင်ချက်: {html.escape(action_text)}"
    )

    async def _send_alert():
        for owner_id in OWNER_IDS:
            try:
                await bot.send_message(
                    owner_id,
                    alert_text,
                    parse_mode=ParseMode.HTML,
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
            except Exception as e:
                print(f"[Watch Alert Error]: {e}")

    asyncio.create_task(_send_alert())


# ================= Auto-Retry & Auto-Heal Webhook Watchdog =================
async def set_webhook_with_retry(drop_pending: bool = False, max_attempts: int = 5) -> bool:
    global webhook_status_msg
    if not RENDER_URL:
        webhook_status_msg = "💻 Local Async Polling"
        return False

    webhook_url = f"{RENDER_URL}{WEBHOOK_PATH}"
    delays = [2, 5, 10, 15, 30]

    async with webhook_lock:
        for attempt in range(max_attempts):
            try:
                await bot.set_webhook(
                    url=webhook_url,
                    drop_pending_updates=drop_pending,
                    max_connections=40,
                )
                webhook_status_msg = "✅ Active (Auto-Heal ON)"
                print(f"✅ Webhook ချိတ်ဆက်ပြီးပါပြီ (Attempt {attempt + 1}): {RENDER_URL}/webhook/****")
                return True
            except Exception as e:
                webhook_status_msg = f"⚠️ Retry {attempt + 1}: {str(e)[:60]}"
                print(f"❌ Webhook Attempt {attempt + 1} Error: {e}")
                if attempt < max_attempts - 1:
                    await asyncio.sleep(delays[min(attempt, len(delays) - 1)])

        webhook_status_msg = "❌ Failed (Watchdog retrying...)"
        return False


async def webhook_watchdog_loop():
    global webhook_status_msg
    await asyncio.sleep(2)
    await set_webhook_with_retry(drop_pending=False, max_attempts=5)

    expected_url = f"{RENDER_URL}{WEBHOOK_PATH}"

    while True:
        await asyncio.sleep(300)
        try:
            info = await bot.get_webhook_info()
            if info.url != expected_url:
                print("⚠️ Webhook ပြုတ်နေသည်ကို တွေ့ရှိရသဖြင့် အလိုအလျောက် ပြန်ချိတ်နေပါသည်...")
                await set_webhook_with_retry(drop_pending=False, max_attempts=3)
            elif info.last_error_message:
                err_short = str(info.last_error_message)[:60]
                webhook_status_msg = f"⚠️ Active (Last err: {err_short})"
                if (info.pending_update_count or 0) > 0:
                    print(f"⚠️ Webhook pending={info.pending_update_count}, err={err_short} -> Re-registering...")
                    await set_webhook_with_retry(drop_pending=False, max_attempts=2)
            else:
                webhook_status_msg = "✅ Active (Auto-Heal ON)"
        except Exception as e:
            print(f"[Webhook Watchdog Error]: {e}")
            await set_webhook_with_retry(drop_pending=False, max_attempts=2)


# ================= Firebase Firestore Database =================
def load_local_users():
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            with users_lock:
                for uid in data:
                    if isinstance(uid, int):
                        verified_users.add(uid)
                        all_users.add(uid)
        except Exception:
            pass


def save_local_users():
    try:
        with users_lock:
            snapshot = list(verified_users)
        with open(USERS_FILE, "w", encoding="utf-8") as f:
            json.dump(snapshot, f)
    except Exception:
        pass


def load_firebase_cred_dict() -> tuple[dict | None, str]:
    for path in ("firebase.json", "/etc/secrets/firebase.json"):
        if os.path.exists(path) and os.path.getsize(path) > 0:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f), path

    env_val = os.getenv("FIREBASE_CRED_JSON", "").strip()
    if env_val:
        try:
            if not env_val.startswith("{"):
                env_val = base64.b64decode(env_val).decode("utf-8")
            return json.loads(env_val), "ENV:FIREBASE_CRED_JSON"
        except Exception as e:
            return None, f"ENV Error: {str(e)[:50]}"

    return None, "None"


def sync_users_from_firestore(client) -> int:
    loaded_all = set()
    loaded_verified = set()
    loaded_blocked = set()
    loaded_profiles = {}

    for doc in client.collection("bot_users").stream():
        data = doc.to_dict() or {}
        uid = data.get("user_id")
        if uid is None and doc.id.isdigit():
            uid = int(doc.id)
        if isinstance(uid, int):
            loaded_all.add(uid)
            if data.get("verified", True):
                loaded_verified.add(uid)
            if data.get("blocked", False):
                loaded_blocked.add(uid)
            loaded_profiles[uid] = {
                "first_name": str(data.get("first_name") or "User")[:40],
                "username": str(data.get("username") or "")[:40],
                "referrals": int(data.get("referrals") or 0),
                "downloads": int(data.get("downloads") or 0),
                "referred_by": data.get("referred_by"),
            }
            raw_favs = data.get("favorites")
            if isinstance(raw_favs, list) and raw_favs:
                clean_favs = []
                for it in raw_favs[:30]:
                    if isinstance(it, dict) and it.get("url"):
                        clean_favs.append(
                            {
                                "id": str(it.get("id") or uuid.uuid4().hex[:8])[:12],
                                "url": str(it.get("url")),
                                "title": str(it.get("title") or "Saved Track")[:90],
                            }
                        )
                if clean_favs:
                    user_favorites[uid] = clean_favs

    with users_lock:
        all_users.update(loaded_all)
        verified_users.update(loaded_verified)
        blocked_users.clear()
        blocked_users.update(loaded_blocked)
        for uid, prof in loaded_profiles.items():
            existing = user_profiles.get(uid) or {}
            user_profiles[uid] = {
                "first_name": prof["first_name"] or existing.get("first_name") or "User",
                "username": prof["username"] or existing.get("username") or "",
                "referrals": max(int(existing.get("referrals") or 0), prof["referrals"]),
                "downloads": max(int(existing.get("downloads") or 0), prof["downloads"]),
                "referred_by": prof["referred_by"] if prof["referred_by"] is not None else existing.get("referred_by"),
            }
        return len(all_users)


def init_database() -> bool:
    global firestore_db, db_status_msg, total_downloads

    with db_init_lock:
        if firestore_db is not None:
            return True

        if not HAS_FIREBASE:
            db_status_msg = "❌ firebase-admin မရှိပါ"
            return False

        try:
            cred_dict, src = load_firebase_cred_dict()
            if not cred_dict:
                db_status_msg = f"⚠️ Local JSON (firebase.json မတွေ့ပါ: {src})"
                return False

            if not firebase_admin._apps:
                cred = credentials.Certificate(cred_dict)
                firebase_admin.initialize_app(cred)

            client = firestore.client()
            user_count = sync_users_from_firestore(client)

            stats_doc = client.collection("bot_meta").document("stats").get()
            loaded_downloads = 0
            if stats_doc.exists:
                loaded_downloads = int((stats_doc.to_dict() or {}).get("total_downloads", 0))

            with users_lock:
                total_downloads = max(total_downloads, loaded_downloads)

            try:
                grp_doc = client.collection("bot_meta").document("group_settings").get()
                if grp_doc.exists:
                    raw_disabled = (grp_doc.to_dict() or {}).get("disabled_groups") or []
                    with users_lock:
                        disabled_auto_groups.clear()
                        for gid in raw_disabled:
                            if isinstance(gid, int):
                                disabled_auto_groups.add(gid)
            except Exception as ge:
                print(f"[Firestore Group Settings Load Error]: {ge}")

            try:
                sec_doc = client.collection("bot_meta").document("security").get()
                if sec_doc.exists:
                    sec_data = sec_doc.to_dict() or {}
                    raw_banned = sec_data.get("banned_users") or {}
                    loaded_limit = sec_data.get("daily_limit")
                    with users_lock:
                        banned_users.clear()
                        if isinstance(raw_banned, dict):
                            for k, v in raw_banned.items():
                                if str(k).isdigit():
                                    banned_users[int(k)] = str(v or "Banned")[:120]
                        if isinstance(loaded_limit, int) and loaded_limit >= 0:
                            globals()["daily_download_limit"] = loaded_limit
            except Exception as se:
                print(f"[Firestore Security Load Error]: {se}")

            try:
                ads_doc = client.collection("bot_meta").document("ads").get()
                if ads_doc.exists:
                    ads_data = ads_doc.to_dict() or {}
                    if ads_data.get("token") and not globals().get("GRAMADS_TOKEN"):
                        globals()["GRAMADS_TOKEN"] = str(ads_data["token"]).strip()
                    if isinstance(ads_data.get("freq"), int) and ads_data["freq"] >= 1:
                        globals()["GRAMADS_FREQ"] = ads_data["freq"]
                    if isinstance(ads_data.get("enabled"), bool):
                        globals()["GRAMADS_ENABLED"] = ads_data["enabled"]
            except Exception as ae:
                print(f"[Firestore Ads Settings Load Error]: {ae}")

            firestore_db = client
            db_status_msg = f"✅ Firebase Firestore ({src})"
            print(f"✅ Firebase Firestore ချိတ်ဆက်ပြီးပါပြီ (Users: {user_count}, Downloads: {total_downloads})")
            free_memory()
            return True

        except Exception as e:
            db_status_msg = f"❌ Firebase Error: {str(e)[:80]}"
            print(f"[Firebase Init Error]: {e}")
            return False


def _write_user_to_firestore(user_id: int, username: str, first_name: str, verified: bool):
    if firestore_db is None:
        return
    try:
        now_iso = datetime.now(timezone.utc).isoformat()
        doc_ref = firestore_db.collection("bot_users").document(str(user_id))
        payload = {
            "user_id": user_id,
            "username": username,
            "first_name": first_name,
            "verified": verified,
            "blocked": False,
            "last_seen": now_iso,
        }
        if not doc_ref.get().exists:
            payload["joined_at"] = now_iso
            payload["downloads"] = 0
        doc_ref.set(payload, merge=True)
    except Exception as e:
        print(f"[Firestore User Save Error]: {e}")


def _mark_user_blocked_sync(user_id: int):
    if firestore_db is not None:
        try:
            firestore_db.collection("bot_users").document(str(user_id)).set(
                {"blocked": True, "blocked_at": datetime.now(timezone.utc).isoformat()},
                merge=True,
            )
        except Exception:
            pass


def mark_user_blocked(user_id: int):
    with users_lock:
        blocked_users.add(user_id)
    asyncio.create_task(asyncio.to_thread(_mark_user_blocked_sync, user_id))


def save_user_record(user, verified: bool = False):
    user_id = user.id
    username = user.username or ""
    first_name = user.first_name or ""

    should_sync = False
    with users_lock:
        is_new = user_id not in all_users
        newly_verified = verified and (user_id not in verified_users)
        newly_unverified = (not verified) and (user_id in verified_users)
        was_blocked = user_id in blocked_users
        prof = user_profiles.get(user_id) or {"first_name": first_name or "User", "username": username, "referrals": 0, "downloads": 0, "referred_by": None}
        if first_name:
            prof["first_name"] = first_name[:40]
        if username:
            prof["username"] = username[:40]
        user_profiles[user_id] = prof
        if is_new:
            all_users.add(user_id)
            should_sync = True
        if newly_verified:
            verified_users.add(user_id)
            should_sync = True
        if newly_unverified:
            verified_users.discard(user_id)
            should_sync = True
        if was_blocked:
            blocked_users.discard(user_id)
            should_sync = True

    if not should_sync:
        return

    if firestore_db is not None:
        asyncio.create_task(asyncio.to_thread(_write_user_to_firestore, user_id, username, first_name, verified))
    elif newly_verified or newly_unverified:
        asyncio.create_task(asyncio.to_thread(save_local_users))


def _increment_download_firestore(user_id: int):
    if firestore_db is None:
        return
    try:
        now_iso = datetime.now(timezone.utc).isoformat()
        firestore_db.collection("bot_meta").document("stats").set(
            {"total_downloads": firestore.Increment(1), "updated_at": now_iso},
            merge=True,
        )
        firestore_db.collection("bot_users").document(str(user_id)).set(
            {"downloads": firestore.Increment(1), "last_seen": now_iso, "blocked": False},
            merge=True,
        )
    except Exception as e:
        print(f"[Firestore Download Stat Error]: {e}")


def get_mm_today_str() -> str:
    return datetime.now(timezone(timedelta(hours=6, minutes=30))).strftime("%Y-%m-%d")


def record_download_stat(user_id: int):
    global total_downloads
    today_key = (user_id, get_mm_today_str())
    with users_lock:
        total_downloads += 1
        daily_user_counts[today_key] = daily_user_counts.get(today_key, 0) + 1
        if len(daily_user_counts) > 5000:
            today_str = today_key[1]
            for k in [k for k in daily_user_counts if k[1] != today_str]:
                daily_user_counts.pop(k, None)
        prof = user_profiles.get(user_id)
        if prof is not None:
            prof["downloads"] = int(prof.get("downloads") or 0) + 1
    if firestore_db is not None:
        asyncio.create_task(asyncio.to_thread(_increment_download_firestore, user_id))


def _save_security_firestore_sync(banned_snapshot: dict[str, str], limit_val: int):
    if firestore_db is None:
        return
    try:
        firestore_db.collection("bot_meta").document("security").set(
            {
                "banned_users": banned_snapshot,
                "daily_limit": limit_val,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            merge=True,
        )
    except Exception as e:
        print(f"[Firestore Security Save Error]: {e}")


def _save_ads_firestore_sync(token: str, enabled: bool, freq: int):
    if firestore_db is None:
        return
    try:
        firestore_db.collection("bot_meta").document("ads").set(
            {
                "token": token,
                "enabled": enabled,
                "freq": freq,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            merge=True,
        )
    except Exception as e:
        print(f"[Firestore Ads Save Error]: {e}")


async def _send_gramads_post_async(chat_id: int, token: str) -> tuple[bool, int, str]:
    try:
        timeout = aiohttp.ClientTimeout(total=8)
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                "https://api.gramads.net/ad/SendPost",
                headers=headers,
                json={"SendToChatId": int(chat_id)},
            ) as resp:
                body = (await resp.text())[:200]
                return (200 <= resp.status < 300), resp.status, body
    except Exception as e:
        return False, 0, str(e)[:150]


def maybe_show_gramads(chat_id: int, user_id: int):
    """Non-blocking GramADS impression trigger every GRAMADS_FREQ downloads in private chats (skips owners)."""
    if not GRAMADS_ENABLED or not GRAMADS_TOKEN:
        return
    if chat_id <= 0 or user_id in OWNER_IDS:
        return
    with users_lock:
        cnt = gramads_user_counters.get(user_id, 0) + 1
        gramads_user_counters[user_id] = cnt
        if len(gramads_user_counters) > 5000:
            gramads_user_counters.pop(next(iter(gramads_user_counters)), None)
    if cnt % max(1, GRAMADS_FREQ) != 0:
        return

    token_snap = GRAMADS_TOKEN

    async def _fire():
        global gramads_sent_hits
        await asyncio.sleep(1.2)
        ok, status_code, body = await _send_gramads_post_async(chat_id, token_snap)
        if ok:
            gramads_sent_hits += 1
        elif status_code not in (0, 204):
            print(f"[GramADS Skip HTTP {status_code}]: {body[:120]}")

    asyncio.create_task(_fire())


def _save_user_favorites_firestore_sync(user_id: int, fav_list: list[dict]):
    if firestore_db is None:
        return
    try:
        firestore_db.collection("bot_users").document(str(user_id)).set(
            {
                "favorites": fav_list[:30],
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            merge=True,
        )
    except Exception as e:
        print(f"[Firestore Favorites Save Error]: {e}")


def add_user_favorite(user_id: int, url: str, title: str = "") -> tuple[bool, int]:
    """Adds track/video to user's favorites (max 30). Returns (added_newly, total_count)."""
    global favorites_hits
    norm_u = normalize_url_for_cache(url)
    yt_id = extract_youtube_id(url) if is_youtube_url(url) else None
    clean_t = clean_media_title(title) or (f"YouTube ({yt_id})" if yt_id else "Saved Media")

    with users_lock:
        cur = list(user_favorites.get(user_id) or [])
        for existing in cur:
            ex_u = existing.get("url") or ""
            if yt_id and is_youtube_url(ex_u) and extract_youtube_id(ex_u) == yt_id:
                return False, len(cur)
            if normalize_url_for_cache(ex_u) == norm_u:
                return False, len(cur)
        new_item = {
            "id": uuid.uuid4().hex[:8],
            "url": url,
            "title": clean_t[:90],
        }
        cur.insert(0, new_item)
        if len(cur) > 30:
            cur = cur[:30]
        user_favorites[user_id] = cur
        snap = list(cur)

    favorites_hits += 1
    if firestore_db is not None:
        asyncio.create_task(asyncio.to_thread(_save_user_favorites_firestore_sync, user_id, snap))
    return True, len(snap)


def remove_user_favorite(user_id: int, fav_id: str) -> tuple[bool, str]:
    removed_title = ""
    with users_lock:
        cur = list(user_favorites.get(user_id) or [])
        new_list = []
        for it in cur:
            if it.get("id") == fav_id and not removed_title:
                removed_title = it.get("title") or "Saved Track"
                continue
            new_list.append(it)
        if not removed_title:
            return False, ""
        user_favorites[user_id] = new_list
        snap = list(new_list)
    if firestore_db is not None:
        asyncio.create_task(asyncio.to_thread(_save_user_favorites_firestore_sync, user_id, snap))
    return True, removed_title


def remove_user_favorite_by_index(user_id: int, index_1based: int) -> tuple[bool, str]:
    with users_lock:
        cur = list(user_favorites.get(user_id) or [])
        if index_1based < 1 or index_1based > len(cur):
            return False, ""
        removed = cur.pop(index_1based - 1)
        user_favorites[user_id] = cur
        snap = list(cur)
    if firestore_db is not None:
        asyncio.create_task(asyncio.to_thread(_save_user_favorites_firestore_sync, user_id, snap))
    return True, (removed.get("title") or "Saved Track")


def clear_user_favorites(user_id: int) -> int:
    with users_lock:
        cur = list(user_favorites.get(user_id) or [])
        count = len(cur)
        user_favorites[user_id] = []
    if count > 0 and firestore_db is not None:
        asyncio.create_task(asyncio.to_thread(_save_user_favorites_firestore_sync, user_id, []))
    return count


def render_favorites_page(user_id: int, page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    with users_lock:
        items = list(user_favorites.get(user_id) or [])
    if not items:
        return (
            "❤️ <b>ကိုယ်ပိုင် Playlist (Favorites)</b>\n\n"
            "သိမ်းထားတဲ့ သီချင်း / ဗီဒီယို မရှိသေးပါဘူး။\n\n"
            "👉 သီချင်းရှာပြီး (သို့) Link ပို့ပြီး <b>❤️ Save</b> ခလုတ်ကို နှိပ်သိမ်းထားရင် ဒီနေရာကနေ အချိန်မရွေး ၁ ချက်တည်းနဲ့ ပြန်ဖွင့်/ပြန်ဒေါင်းနိုင်ပါတယ်။",
            InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ ပိတ်မယ်", callback_data="close_msg")]]),
        )

    per_page = 8
    total_pages = max(1, (len(items) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    start = page * per_page
    chunk = items[start : start + per_page]

    lines = [
        f"❤️ <b>ကိုယ်ပိုင် Playlist (Favorites)</b>",
        f"📄 စာမျက်နှာ {page + 1}/{total_pages} (စုစုပေါင်း {len(items)} ပုဒ် / အများဆုံး 30)\n",
    ]
    buttons = []
    for offset, it in enumerate(chunk):
        idx = start + offset + 1
        t = it.get("title") or "Saved Track"
        lines.append(f"<b>{idx}.</b> {html.escape(t[:68])}")
        btn_lbl = f"🎵 {idx}. {t[:28]}{'…' if len(t) > 28 else ''}"
        buttons.append(
            [
                InlineKeyboardButton(text=btn_lbl, callback_data=f"fav|open|{it['id']}|{page}"),
                InlineKeyboardButton(text="🗑", callback_data=f"fav|del|{it['id']}|{page}"),
            ]
        )

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️ ရှေ့", callback_data=f"fav|page|{page - 1}"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton(text="နောက် ▶️", callback_data=f"fav|page|{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append(
        [
            InlineKeyboardButton(text="🗑 အားလုံးဖျက်မယ်", callback_data=f"fav|clear|ask|{page}"),
            InlineKeyboardButton(text="❌ ပိတ်မယ်", callback_data="close_msg"),
        ]
    )
    lines.append("\n👇 ဖွင့်ချင်ရင် သီချင်းနာမည်နှိပ်ပါ • မကြိုက်တာဖျက်ချင်ရင် ဘေးက <b>🗑</b> ကို နှိပ်ပါ:")
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


def is_user_banned(user_id: int) -> bool:
    if user_id in OWNER_IDS:
        return False
    return user_id in banned_users


def check_daily_limit(user_id: int) -> tuple[bool, int, int]:
    """Returns (allowed, used_today, limit)."""
    if user_id in OWNER_IDS or daily_download_limit <= 0:
        return True, 0, daily_download_limit
    used = daily_user_counts.get((user_id, get_mm_today_str()), 0)
    return (used < daily_download_limit), used, daily_download_limit


def _credit_referral_firestore_sync(referrer_id: int, new_user_id: int):
    if firestore_db is None:
        return
    try:
        now_iso = datetime.now(timezone.utc).isoformat()
        firestore_db.collection("bot_users").document(str(referrer_id)).set(
            {"referrals": firestore.Increment(1), "last_referral_at": now_iso},
            merge=True,
        )
        firestore_db.collection("bot_users").document(str(new_user_id)).set(
            {"referred_by": referrer_id},
            merge=True,
        )
    except Exception as e:
        print(f"[Firestore Referral Credit Error]: {e}")


async def credit_referral_if_pending(user):
    if not user:
        return
    referrer_id = pending_referrers.pop(user.id, None)
    if not referrer_id or referrer_id == user.id:
        return

    with users_lock:
        prof = user_profiles.get(user.id) or {"first_name": user.first_name or "User", "username": user.username or "", "referrals": 0, "downloads": 0, "referred_by": None}
        if prof.get("referred_by"):
            return
        prof["referred_by"] = referrer_id
        user_profiles[user.id] = prof

        ref_prof = user_profiles.get(referrer_id) or {"first_name": "User", "username": "", "referrals": 0, "downloads": 0, "referred_by": None}
        ref_prof["referrals"] = int(ref_prof.get("referrals") or 0) + 1
        new_ref_total = ref_prof["referrals"]
        user_profiles[referrer_id] = ref_prof

    if firestore_db is not None:
        asyncio.create_task(asyncio.to_thread(_credit_referral_firestore_sync, referrer_id, user.id))

    try:
        new_name = html.escape((user.first_name or "သူငယ်ချင်း")[:40])
        await bot.send_message(
            referrer_id,
            f"🎉 <b>ဖိတ်ခေါ်မှု အောင်မြင်ပါတယ်!</b>\n\n"
            f"• ဝင်ရောက်လာသူ: <b>{new_name}</b>\n"
            f"• သင်စုစုပေါင်း ဖိတ်ခေါ်ပြီး: <b>{new_ref_total} ဦး</b>\n\n"
            f"🏆 အဆင့်ကြည့်ရန် <code>/top</code> ကို နှိပ်နိုင်ပါတယ်။",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass


# ================= VPS Health Monitor & Auto Alerts =================
def get_vps_system_stats() -> dict:
    info = {
        "ram_used_mb": None,
        "ram_total_mb": None,
        "ram_avail_mb": None,
        "ram_pct": None,
        "disk_used_gb": None,
        "disk_total_gb": None,
        "disk_free_gb": None,
        "disk_pct": None,
        "uptime_str": None,
    }
    try:
        if os.path.exists("/proc/meminfo"):
            mem = {}
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        mem[parts[0].rstrip(":")] = int(parts[1])
            total_kb = mem.get("MemTotal", 0)
            avail_kb = mem.get("MemAvailable", mem.get("MemFree", 0))
            if total_kb > 0:
                used_kb = max(0, total_kb - avail_kb)
                info["ram_total_mb"] = round(total_kb / 1024)
                info["ram_avail_mb"] = round(avail_kb / 1024)
                info["ram_used_mb"] = round(used_kb / 1024)
                info["ram_pct"] = round(used_kb * 100.0 / total_kb, 1)
    except Exception:
        pass

    try:
        du = shutil.disk_usage(".")
        if du.total > 0:
            info["disk_total_gb"] = round(du.total / (1024 ** 3), 2)
            info["disk_used_gb"] = round(du.used / (1024 ** 3), 2)
            info["disk_free_gb"] = round(du.free / (1024 ** 3), 2)
            info["disk_pct"] = round(du.used * 100.0 / du.total, 1)
    except Exception:
        pass

    try:
        if os.path.exists("/proc/uptime"):
            with open("/proc/uptime", "r", encoding="utf-8") as f:
                secs = int(float(f.read().split()[0]))
            days, rem = divmod(secs, 86400)
            hours, rem = divmod(rem, 3600)
            mins, _ = divmod(rem, 60)
            info["uptime_str"] = f"{days}d {hours}h {mins}m" if days > 0 else f"{hours}h {mins}m"
    except Exception:
        pass

    return info


async def notify_owners_alert(text: str):
    for owner_id in OWNER_IDS:
        try:
            await bot.send_message(
                owner_id,
                text,
                parse_mode=ParseMode.HTML,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
        except Exception:
            pass


def trigger_cookie_expiry_alert(sample_url: str = ""):
    global last_cookie_alert_ts
    now = time.time()
    if now - last_cookie_alert_ts < 1800:
        return
    last_cookie_alert_ts = now
    url_part = f"\n• Link: <code>{html.escape(sample_url[:100])}</code>" if sample_url else ""
    alert_msg = (
        f"🍪 <b>Auto Alert: YouTube Cookies သက်တမ်းကုန်နေနိုင်ပါတယ်!</b>\n\n"
        f"YouTube က Bot စစ်နေလို့ ဒေါင်းမရဖြစ်နေပါတယ်။{url_part}\n\n"
        f"👉 <code>cookies.txt</code> အသစ်ကို ဒီ Chat ထဲပို့ပြီး <code>/setcookies</code> နဲ့ ချက်ချင်းလဲလိုက်ပါ။"
    )
    asyncio.create_task(notify_owners_alert(alert_msg))


async def vps_health_monitor_loop():
    global last_disk_alert_ts, last_ram_alert_ts
    await asyncio.sleep(60)
    while True:
        try:
            st = get_vps_system_stats()
            now = time.time()
            if st["disk_pct"] is not None and st["disk_pct"] >= 85.0 and (now - last_disk_alert_ts >= 21600):
                last_disk_alert_ts = now
                await notify_owners_alert(
                    f"⚠️ <b>VPS Disk Alert!</b>\n\n"
                    f"• Disk Usage: <b>{st['disk_used_gb']} GB / {st['disk_total_gb']} GB ({st['disk_pct']}%)</b>\n"
                    f"• Free Space: <b>{st['disk_free_gb']} GB</b>\n\n"
                    f"👉 ဖိုင်အဟောင်းများ စစ်ဆေးဖျက်ပေးပါ။"
                )
            if st["ram_avail_mb"] is not None and st["ram_avail_mb"] <= 150 and (now - last_ram_alert_ts >= 21600):
                last_ram_alert_ts = now
                await notify_owners_alert(
                    f"⚠️ <b>VPS RAM Low Alert!</b>\n\n"
                    f"• RAM Used: <b>{st['ram_used_mb']} MB / {st['ram_total_mb']} MB ({st['ram_pct']}%)</b>\n"
                    f"• Available: <b>{st['ram_avail_mb']} MB</b>\n\n"
                    f"👉 လိုအပ်ရင် <code>/update force</code> နဲ့ Bot Restart ချပေးပါ။"
                )
        except Exception as e:
            print(f"[VPS Health Monitor Error]: {e}")
        await asyncio.sleep(1800)


load_local_users()


# ================= Telegram file_id Caching (1-Second Instant Resend) =================
def normalize_url_for_cache(url: str) -> str:
    try:
        p = urlparse(url.strip())
        scheme = (p.scheme or "https").lower()
        netloc = (p.netloc or "").lower()
        path = p.path.rstrip("/")
        filtered_q = [
            (k, v)
            for k, v in parse_qsl(p.query, keep_blank_values=False)
            if k.lower() not in TRACKING_QUERY_PARAMS
        ]
        filtered_q.sort()
        return urlunparse((scheme, netloc, path, "", urlencode(filtered_q), ""))
    except Exception:
        return url.strip()


def make_cache_key(url: str, mode: str, quality: str) -> str:
    clean_mode = re.sub(r"[^a-z0-9]", "", mode.lower()) or "media"
    clean_q = re.sub(r"[^a-z0-9]", "", quality.lower()) or "best"
    if is_youtube_url(url):
        yt_id = extract_youtube_id(url)
        if yt_id:
            return f"yt_{yt_id}_{clean_mode}_{clean_q}"
    norm = normalize_url_for_cache(url)
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:24]
    return f"u_{digest}_{clean_mode}_{clean_q}"


def _fetch_cache_firestore_sync(cache_key: str) -> dict | None:
    if firestore_db is None:
        return None
    try:
        doc = firestore_db.collection("media_cache").document(cache_key).get()
        if doc.exists:
            data = doc.to_dict() or {}
            if data.get("file_id") and data.get("media_type"):
                return data
    except Exception as e:
        print(f"[Cache Firestore Read Error]: {e}")
    return None


def _save_cache_firestore_sync(cache_key: str, entry: dict):
    if firestore_db is None:
        return
    try:
        payload = dict(entry)
        payload["updated_at"] = datetime.now(timezone.utc).isoformat()
        firestore_db.collection("media_cache").document(cache_key).set(payload, merge=True)
    except Exception as e:
        print(f"[Cache Firestore Write Error]: {e}")


def _delete_cache_firestore_sync(cache_key: str):
    if firestore_db is None:
        return
    try:
        firestore_db.collection("media_cache").document(cache_key).delete()
    except Exception:
        pass


def _increment_cache_hit_firestore_sync(cache_key: str):
    if firestore_db is None:
        return
    try:
        firestore_db.collection("media_cache").document(cache_key).set(
            {"hits": firestore.Increment(1), "last_hit_at": datetime.now(timezone.utc).isoformat()},
            merge=True,
        )
    except Exception:
        pass


def save_media_cache(
    url: str,
    mode: str,
    quality: str,
    file_id: str | None,
    media_type: str,
    title: str,
    size_mb: float = 0.0,
):
    if not file_id:
        return
    cache_key = make_cache_key(url, mode, quality)
    entry = {
        "file_id": file_id,
        "media_type": media_type,
        "title": (title or "Media")[:100],
        "mode": mode,
        "quality": quality,
        "size_mb": round(float(size_mb or 0.0), 2),
    }
    with cache_lock:
        if len(media_cache) >= 1000:
            media_cache.pop(next(iter(media_cache)), None)
        media_cache[cache_key] = entry
    if firestore_db is not None:
        asyncio.create_task(asyncio.to_thread(_save_cache_firestore_sync, cache_key, entry))


def save_sent_message_cache(
    url: str,
    mode: str,
    quality: str,
    sent_msg: Message | None,
    title: str,
    size_mb: float = 0.0,
    performer: str = "",
):
    if not sent_msg:
        return
    remember_sent_file_meta(sent_msg, title, performer=performer)
    file_id = None
    media_type = None
    if sent_msg.audio:
        file_id = sent_msg.audio.file_id
        media_type = "audio"
    elif sent_msg.video:
        file_id = sent_msg.video.file_id
        media_type = "video"
    elif sent_msg.document:
        file_id = sent_msg.document.file_id
        media_type = "document"
    if file_id and media_type:
        save_media_cache(url, mode, quality, file_id, media_type, title, size_mb=size_mb)


def _save_disabled_groups_firestore_sync(snapshot: list[int]):
    if firestore_db is None:
        return
    try:
        firestore_db.collection("bot_meta").document("group_settings").set(
            {"disabled_groups": snapshot, "updated_at": datetime.now(timezone.utc).isoformat()},
            merge=True,
        )
    except Exception as e:
        print(f"[Firestore Group Settings Save Error]: {e}")


def make_reply_params(reply_to_msg_id: int | None) -> ReplyParameters | None:
    if not reply_to_msg_id:
        return None
    return ReplyParameters(message_id=reply_to_msg_id, allow_sending_without_reply=True)


async def find_cached_entry_for_key(cache_key: str, check_firestore: bool = True) -> dict | None:
    with cache_lock:
        entry = media_cache.get(cache_key)
    if entry:
        return entry
    if check_firestore and firestore_db is not None:
        entry = await asyncio.to_thread(_fetch_cache_firestore_sync, cache_key)
        if entry:
            with cache_lock:
                if len(media_cache) >= 1000:
                    media_cache.pop(next(iter(media_cache)), None)
                media_cache[cache_key] = entry
            return entry
    return None


async def try_send_cached_media(
    chat_id: int,
    user_id: int,
    msg_id: int,
    url: str,
    mode: str,
    quality: str,
    reply_to_msg_id: int | None = None,
) -> bool:
    global cache_hits

    cache_key = make_cache_key(url, mode, quality)
    with cache_lock:
        entry = media_cache.get(cache_key)

    if not entry and firestore_db is not None:
        entry = await asyncio.to_thread(_fetch_cache_firestore_sync, cache_key)
        if entry:
            with cache_lock:
                if len(media_cache) >= 1000:
                    media_cache.pop(next(iter(media_cache)), None)
                media_cache[cache_key] = entry

    if not entry or not entry.get("file_id"):
        return False

    file_id = entry["file_id"]
    media_type = entry.get("media_type", "audio" if mode == "mp3" else "video")
    title = (entry.get("title") or "Media")[:100]
    q_tag = format_quality_tag(mode, quality)
    caption = (
        f"🎵 {title} ({q_tag}){bot_signature()}"
        if mode == "mp3"
        else f"🎬 {title} ({q_tag}){bot_signature()}"
    )

    reply_params = make_reply_params(reply_to_msg_id)
    try:
        if media_type == "audio":
            sent_cached = await bot.send_audio(chat_id, audio=file_id, caption=caption, reply_parameters=reply_params)
        elif media_type == "video":
            sent_cached = await bot.send_video(
                chat_id,
                video=file_id,
                caption=caption,
                supports_streaming=True,
                reply_parameters=reply_params,
            )
        else:
            sent_cached = await bot.send_document(chat_id, document=file_id, caption=caption, reply_parameters=reply_params)
        remember_sent_file_meta(sent_cached, title)

        cache_hits += 1
        record_download_stat(user_id)
        _webapp_job_finish(user_id, True, "Chat ထဲသို့ ချက်ချင်းပို့ပြီးပါပြီ!")
        maybe_show_gramads(chat_id, user_id)
        if firestore_db is not None:
            asyncio.create_task(asyncio.to_thread(_increment_cache_hit_firestore_sync, cache_key))
        try:
            await bot.delete_message(chat_id, msg_id)
        except Exception:
            pass
        return True
    except Exception as e:
        print(f"[Cache Send Fallback key={cache_key}]: {e}")
        with cache_lock:
            media_cache.pop(cache_key, None)
        if firestore_db is not None:
            asyncio.create_task(asyncio.to_thread(_delete_cache_firestore_sync, cache_key))
        return False


# ================= Telethon (Lazy Import On-Demand 2GB Upload) =================
async def upload_via_telethon(
    chat_id: int,
    username: str | None,
    msg_id: int,
    file_path: str,
    mode: str,
    caption: str,
    info: dict | None,
    thumb_path: str | None = None,
) -> tuple[str | None, str]:
    global telethon_status_msg

    if not HAS_TELETHON or not API_ID or not API_HASH:
        raise RuntimeError("Telethon API_ID/API_HASH မထည့်ရသေးပါ")

    file_size_mb = os.path.getsize(file_path) / (1024 * 1024)
    last_edit = [0.0]

    def progress_cb(current: int, total: int):
        now = time.time()
        if total <= 0 or (now - last_edit[0] < 4.0 and current < total):
            return
        last_edit[0] = now
        pct = min(int(current * 100 / total), 100)
        done_mb = current / (1024 * 1024)
        text = f"📤 Telegram ပေါ် တင်နေပါတယ် (MTProto)... {pct}% ({done_mb:.1f} / {file_size_mb:.1f} MB)"
        asyncio.create_task(safe_edit_text(text, chat_id, msg_id))

    async with telethon_upload_lock:
        from telethon import TelegramClient
        from telethon.tl.types import DocumentAttributeAudio, DocumentAttributeFilename, DocumentAttributeVideo, InputPeerUser
        from telethon.utils import pack_bot_file_id

        telethon_status_msg = "📤 Uploading (2GB Mode)..."
        client = TelegramClient(
            TELETHON_SESSION_PATH,
            API_ID,
            API_HASH,
            receive_updates=False,
            flood_sleep_threshold=60,
        )
        packed_file_id = None
        media_type = "audio" if mode == "mp3" else "video"
        try:
            await client.connect()
            if not await client.is_user_authorized():
                await client.start(bot_token=BOT_TOKEN)

            entity = None
            if username:
                try:
                    entity = await client.get_input_entity(username)
                except Exception:
                    entity = None
            if entity is None:
                try:
                    entity = await client.get_input_entity(chat_id)
                except Exception:
                    if chat_id > 0:
                        entity = InputPeerUser(chat_id, 0)
                    else:
                        raise RuntimeError("Group/Channel တွင် 50MB+ Telethon Peer မတွေ့ပါ (Private မှ ဒေါင်းပါ)")

            duration = int((info or {}).get("duration") or 0)
            width = int((info or {}).get("width") or 0)
            height = int((info or {}).get("height") or 0)
            title = ((info or {}).get("title") or "Media")[:64]
            performer = ((info or {}).get("uploader") or "Unknown")[:64]

            file_ext = os.path.splitext(file_path)[1].lstrip(".") or ("mp3" if mode == "mp3" else "mp4")
            clean_fname = sanitize_filename(
                (info or {}).get("title") or title,
                file_ext,
                fallback="Audio" if mode == "mp3" else "Video",
            )
            attributes = [DocumentAttributeFilename(file_name=clean_fname)]
            if mode == "mp3":
                attributes.append(DocumentAttributeAudio(duration=duration, title=title, performer=performer))
            else:
                if width > 0 and height > 0:
                    attributes.append(
                        DocumentAttributeVideo(
                            duration=duration,
                            w=width,
                            h=height,
                            supports_streaming=True,
                        )
                    )

            sent_telethon_msg = await client.send_file(
                entity,
                file_path,
                caption=caption,
                thumb=thumb_path if (thumb_path and os.path.exists(thumb_path)) else None,
                supports_streaming=(mode != "mp3"),
                attributes=attributes or None,
                part_size_kb=512,
                progress_callback=progress_cb,
            )
            try:
                if sent_telethon_msg and getattr(sent_telethon_msg, "media", None):
                    packed_file_id = pack_bot_file_id(sent_telethon_msg.media)
            except Exception as e:
                print(f"[Telethon pack_bot_file_id skip]: {e}")

            telethon_status_msg = "💤 Standby (50MB+ မှသာ ဖွင့်မည်)"
            return packed_file_id, media_type
        except Exception as e:
            telethon_status_msg = f"❌ Error: {str(e)[:50]}"
            raise
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass
            free_memory()


# ================= Cloudflare WARP (wireproxy + Keepalive + Auto-Heal) =================
def wait_for_port(host: str, port: int, timeout: float = 6.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=1):
                return True
        except OSError:
            time.sleep(0.3)
    return False


def is_warp_alive(proxy_url: str, timeout: float = 5.0) -> bool:
    try:
        r = requests.get(
            "https://www.cloudflare.com/cdn-cgi/trace",
            proxies={"http": proxy_url, "https": proxy_url},
            timeout=timeout,
        )
        return r.status_code == 200 and "warp=on" in r.text
    except Exception:
        return False


def start_warp_proxy(force_restart: bool = False) -> bool:
    global warp_proc, warp_proxy_url, warp_last_ok, warp_status_msg

    with warp_lock:
        if not force_restart and warp_proc and warp_proc.poll() is None and warp_proxy_url:
            if time.time() - warp_last_ok < 90:
                return True
            if is_warp_alive(warp_proxy_url, timeout=4.0):
                warp_last_ok = time.time()
                return True
            print("⚠️ WARP လိုင်း ငြိမ်နေသဖြင့် wireproxy ကို ပြန်နှိုးနေပါသည်...")

        if not shutil.which("wireproxy") or not shutil.which("wgcf"):
            warp_status_msg = "❌ wgcf/wireproxy မရှိပါ"
            return False

        try:
            os.makedirs(WARP_DIR, exist_ok=True)
            wg_profile = os.path.join(WARP_DIR, "wgcf-profile.conf")
            wireproxy_conf = os.path.join(WARP_DIR, "wireproxy.conf")

            if os.path.exists("/etc/secrets/wgcf-profile.conf"):
                shutil.copy("/etc/secrets/wgcf-profile.conf", wg_profile)
            elif not os.path.exists(wg_profile):
                if not os.path.exists(os.path.join(WARP_DIR, "wgcf-account.toml")):
                    reg = subprocess.run(
                        ["wgcf", "register", "--accept-tos"],
                        cwd=WARP_DIR,
                        capture_output=True,
                        text=True,
                        timeout=25,
                    )
                    if reg.returncode != 0:
                        warp_status_msg = f"❌ WARP register failed: {(reg.stderr or reg.stdout).strip()[:80]}"
                        print(warp_status_msg)
                        return False

                gen = subprocess.run(
                    ["wgcf", "generate"],
                    cwd=WARP_DIR,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                if gen.returncode != 0 or not os.path.exists(wg_profile):
                    warp_status_msg = f"❌ WARP profile failed: {(gen.stderr or gen.stdout).strip()[:80]}"
                    print(warp_status_msg)
                    return False

            with open(wg_profile, "r", encoding="utf-8") as f:
                profile_text = f.read()
            profile_text = profile_text.replace("engage.cloudflareclient.com:2408", "162.159.192.1:2408")
            if "PersistentKeepalive" not in profile_text:
                profile_text = profile_text.rstrip() + "\nPersistentKeepalive = 25\n"
            with open(wg_profile, "w", encoding="utf-8") as f:
                f.write(profile_text)

            with open(wireproxy_conf, "w", encoding="utf-8") as f:
                f.write(
                    f"WGConfig = {wg_profile}\n\n"
                    "[Socks5]\n"
                    "BindAddress = 127.0.0.1:40000\n\n"
                    "[http]\n"
                    "BindAddress = 127.0.0.1:40001\n"
                )

            if warp_proc and warp_proc.poll() is None:
                warp_proc.terminate()
                try:
                    warp_proc.wait(timeout=3)
                except Exception:
                    warp_proc.kill()

            warp_proc = subprocess.Popen(
                ["wireproxy", "-c", wireproxy_conf],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            http_ok = wait_for_port("127.0.0.1", 40001, timeout=5.0)
            socks_ok = wait_for_port("127.0.0.1", 40000, timeout=3.0)

            candidates = []
            if http_ok:
                candidates.append("http://127.0.0.1:40001")
            if socks_ok:
                candidates.append("socks5h://127.0.0.1:40000")

            for candidate in candidates:
                try:
                    r = requests.get(
                        "https://www.cloudflare.com/cdn-cgi/trace",
                        proxies={"http": candidate, "https": candidate},
                        timeout=8,
                    )
                    if r.status_code == 200 and "warp=on" in r.text:
                        warp_proxy_url = candidate
                        warp_last_ok = time.time()
                        ip_match = re.search(r"ip=([^\n]+)", r.text)
                        warp_ip = ip_match.group(1) if ip_match else "OK"
                        warp_status_msg = f"✅ Active (warp=on, {warp_ip})"
                        print(f"✅ Cloudflare WARP Proxy ချိတ်ဆက်ပြီးပါပြီ: {candidate} ({warp_ip})")
                        return True
                except Exception as e:
                    print(f"[WARP test {candidate} error]: {e}")

            if candidates:
                warp_proxy_url = candidates[0]
                warp_status_msg = "⚠️ Running (trace timeout)"
                return True

            warp_status_msg = "❌ wireproxy port မပွင့်ပါ"
            return False

        except Exception as e:
            warp_status_msg = f"❌ WARP Error: {str(e)[:80]}"
            print(warp_status_msg)
            return False


def get_youtube_proxy(auto_start: bool = True) -> tuple[str | None, str]:
    if PROXY_URL:
        return PROXY_URL, "Custom PROXY_URL"
    if not auto_start:
        if warp_proc and warp_proc.poll() is None and warp_proxy_url:
            return warp_proxy_url, "Cloudflare WARP"
        return None, "None"

    start_warp_proxy(force_restart=False)
    if warp_proxy_url:
        return warp_proxy_url, "Cloudflare WARP"
    return None, "None"


# ================= URL Helpers & Cookies =================
def is_youtube_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
        return any(
            host == d or host.endswith("." + d)
            for d in ("youtube.com", "youtu.be", "youtube-nocookie.com")
        )
    except Exception:
        return False


def is_tiktok_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
        return host == "tiktok.com" or host.endswith(".tiktok.com")
    except Exception:
        return False


def is_direct_image_url(url: str) -> bool:
    try:
        path = (urlparse(url).path or "").lower()
        return path.endswith(IMAGE_EXTS)
    except Exception:
        return False


def is_youtube_shorts_url(url: str) -> bool:
    try:
        p = urlparse(url)
        host = (p.hostname or "").lower()
        path = (p.path or "").lower()
        return (host == "youtube.com" or host.endswith(".youtube.com")) and "/shorts/" in path
    except Exception:
        return False


def is_group_auto_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
        if any(host == d or host.endswith("." + d) for d in GROUP_AUTO_DOMAINS):
            return True
        return is_youtube_shorts_url(url)
    except Exception:
        return False


def extract_youtube_id(url: str) -> str | None:
    match = re.search(
        r"(?:youtu\.be/|youtube\.com/(?:watch\?.*v=|shorts/|embed/|live/))([A-Za-z0-9_-]{11})",
        url,
    )
    return match.group(1) if match else None


def extract_youtube_playlist_id(url: str) -> str | None:
    if not is_youtube_url(url):
        return None
    try:
        qs = dict(parse_qsl(urlparse(url).query))
        pl_id = (qs.get("list") or "").strip()
        if pl_id and len(pl_id) >= 10:
            return pl_id
    except Exception:
        pass
    return None


def is_youtube_playlist_only_url(url: str) -> bool:
    if not is_youtube_url(url):
        return False
    try:
        p = urlparse(url)
        return "/playlist" in (p.path or "").lower() and extract_youtube_playlist_id(url) is not None
    except Exception:
        return False


def is_spotify_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
        return any(
            host == d or host.endswith("." + d)
            for d in ("open.spotify.com", "spotify.com", "spotify.link", "spoti.fi")
        )
    except Exception:
        return False


def parse_timestamp_seconds(token: str) -> float | None:
    token = token.strip()
    if not token:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", token):
        return float(token)
    parts = token.split(":")
    if len(parts) == 2 and all(re.fullmatch(r"\d+(?:\.\d+)?", p) for p in parts):
        return int(float(parts[0])) * 60 + float(parts[1])
    if len(parts) == 3 and all(re.fullmatch(r"\d+(?:\.\d+)?", p) for p in parts):
        return int(float(parts[0])) * 3600 + int(float(parts[1])) * 60 + float(parts[2])
    return None


def parse_trim_range(text: str) -> tuple[float, float] | None:
    if not text:
        return None
    cleaned = text.strip().replace("–", "-").replace("—", "-").replace(" to ", "-")
    m = re.fullmatch(r"([\d:.]+)\s*-\s*([\d:.]+)", cleaned)
    if not m:
        return None
    start = parse_timestamp_seconds(m.group(1))
    end = parse_timestamp_seconds(m.group(2))
    if start is None or end is None or start < 0 or end <= start:
        return None
    return start, end


class YtdlpLogger:
    def __init__(self):
        self.warnings = []
        self.errors = []

    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        text = str(msg).strip()
        if text and text not in self.warnings:
            self.warnings.append(text)

    def error(self, msg):
        text = str(msg).strip()
        if text and text not in self.errors:
            self.errors.append(text)


def parse_valid_cookie_lines(raw_content: str) -> list[str]:
    if not raw_content or not raw_content.strip():
        return []
    return [
        line.strip()
        for line in raw_content.splitlines()
        if line.strip() and (line.startswith("#HttpOnly_") or not line.startswith("#")) and "\t" in line
    ]


def load_cookie_lines() -> tuple[list[str], str]:
    raw_content = ""
    source = "None"

    # Local cookies.txt ကို ဦးစားပေးဖတ်မည် (/setcookies နဲ့ ချက်ချင်းလဲလို့ရအောင်)
    for path in (COOKIES_LOCAL_FILE, "/etc/secrets/cookies.txt"):
        if os.path.exists(path) and os.path.getsize(path) > 0:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                raw_content = f.read()
            source = path
            break

    if not raw_content:
        env_val = os.getenv("COOKIES_TXT", "").strip()
        if env_val:
            if "\t" not in env_val and "\n" not in env_val:
                try:
                    decoded = base64.b64decode(env_val).decode("utf-8", errors="ignore")
                    if "\t" in decoded:
                        env_val = decoded
                except Exception:
                    pass
            raw_content = env_val.replace("\\n", "\n")
            source = "ENV:COOKIES_TXT"

    if not raw_content.strip():
        return [], "None"

    valid_lines = parse_valid_cookie_lines(raw_content)
    if not valid_lines:
        return [], f"{source} (Format ပျက်နေသည်)"

    return valid_lines, source


def write_temp_cookie_file(dest_path: str, valid_lines: list[str]) -> str | None:
    if not valid_lines:
        return None
    with open(dest_path, "w", encoding="utf-8", newline="\n") as out:
        out.write("# Netscape HTTP Cookie File\n")
        for line in valid_lines:
            out.write(line + "\n")
    return dest_path


# ================= YouTube Song / Video Search =================
def _search_youtube_sync(query: str, max_results: int = 5) -> list[dict]:
    yt_proxy, _ = get_youtube_proxy(auto_start=True)
    attempts = [yt_proxy, None] if yt_proxy else [None]

    for proxy in attempts:
        opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "extract_flat": "in_playlist",
            "noplaylist": True,
            "socket_timeout": 12,
        }
        if proxy:
            opts["proxy"] = proxy
        else:
            opts["source_address"] = "0.0.0.0"

        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"ytsearch{max_results}:{query}", download=False)
                entries = (info or {}).get("entries") or []
                results = []
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    vid_id = entry.get("id")
                    entry_url = entry.get("url") or ""
                    if vid_id and len(str(vid_id)) == 11:
                        url = f"https://www.youtube.com/watch?v={vid_id}"
                    elif entry_url.startswith(("http://", "https://")):
                        url = entry_url
                    else:
                        continue
                    title = (entry.get("title") or "Untitled").strip()
                    channel = (entry.get("channel") or entry.get("uploader") or "").strip()
                    dur_str = format_duration_str(entry.get("duration"))
                    results.append(
                        {
                            "url": url,
                            "title": title,
                            "channel": channel,
                            "duration": dur_str,
                        }
                    )
                if results:
                    return results
        except Exception as e:
            print(f"[YouTube Search Error proxy={bool(proxy)}]: {e}")
        finally:
            free_memory()
    return []


async def handle_youtube_search(message: Message, query: str):
    clean_query = query.strip()
    if len(clean_query) < 2:
        await message.reply("⚠️ ရှာချင်တဲ့ သီချင်းနာမည် (သို့) Video Link ကို အနည်းဆုံး စာလုံး ၂ လုံး ရိုက်ပို့ပေးပါ။")
        return
    if len(clean_query) > 150:
        await message.reply("⚠️ ရှာဖွေမည့် စာသား ရှည်လွန်းနေပါတယ်။ သီချင်းနာမည် တိုတိုလေး ရိုက်ပို့ပေးပါ။")
        return

    status_msg = await message.reply(
        f"🔍 <b>{html.escape(clean_query)}</b> ကို YouTube မှာ ရှာနေပါတယ်...",
        parse_mode=ParseMode.HTML,
    )

    async with extract_semaphore:
        results = await asyncio.to_thread(_search_youtube_sync, clean_query, 5)

    if not results:
        await safe_edit_text(
            "❌ ရှာမတွေ့ပါ။ သီချင်းနာမည် စာလုံးပေါင်း ပြန်စစ်ကြည့်ပါ (သို့) YouTube Link တိုက်ရိုက်ပို့ပေးပါ။",
            message.chat.id,
            status_msg.message_id,
        )
        return

    lines = [f"🔎 <b>YouTube ရှာဖွေမှု ရလဒ်များ:</b> {html.escape(clean_query)}\n"]
    buttons = []

    for idx, item in enumerate(results, start=1):
        link_id = store_user_link(item["url"], title=item["title"])
        dur_part = f" [{item['duration']}]" if item["duration"] else ""
        ch_part = f" • {html.escape(item['channel'][:28])}" if item["channel"] else ""
        lines.append(f"<b>{idx}.</b> {html.escape(item['title'][:75])}{dur_part}{ch_part}")

        btn_title = item["title"][:36] + ("…" if len(item["title"]) > 36 else "")
        btn_text = f"{idx}. {btn_title}{dur_part}"
        buttons.append([InlineKeyboardButton(text=btn_text, callback_data=f"pick|{link_id}")])

    if len(user_search_queries) >= 300:
        user_search_queries.pop(next(iter(user_search_queries)), None)
    q_key = uuid.uuid4().hex[:8]
    user_search_queries[q_key] = clean_query
    buttons.append([InlineKeyboardButton(text="🎤 အဆိုတော်ရဲ့ သီချင်းများ ကြည့်မယ်", callback_data=f"art_q|{q_key}")])
    buttons.append([InlineKeyboardButton(text="📝 သီချင်းစာသားနဲ့ ပြန်ရှာမယ်", callback_data=f"lyr_q|{q_key}")])
    buttons.append([InlineKeyboardButton(text="❌ ပိတ်မယ်", callback_data="close_msg")])
    lines.append("\n👇 ဒေါင်းချင်တဲ့ သီချင်း / ဗီဒီယိုကို နှိပ်ရွေးပါ:")

    await safe_edit_text(
        "\n".join(lines),
        message.chat.id,
        status_msg.message_id,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode=ParseMode.HTML,
    )


# ================= Lyrics & Lyric Card Photo Search (Gemini AI + Free Fallback) =================
def _mask_gemini_key(key: str) -> str:
    k = (key or "").strip()
    if len(k) <= 10:
        return "***"
    return f"{k[:6]}…{k[-4:]}"


def _gemini_key_fp(key: str) -> str:
    return hashlib.sha256((key or "").encode("utf-8")).hexdigest()[:12]


def get_gemini_key_kind(key: str | None = None) -> str:
    if key is not None:
        if not key:
            return "None"
        if key.startswith("AQ."):
            return "Vertex Express (AQ.)"
        if key.startswith("AIza"):
            return "AI Studio (AIza)"
        return "Custom Key"

    with gemini_key_lock:
        keys = list(GEMINI_API_KEYS)
    if not keys:
        return "None"
    if len(keys) == 1:
        return get_gemini_key_kind(keys[0])
    aiza_cnt = sum(1 for k in keys if k.startswith("AIza"))
    aq_cnt = sum(1 for k in keys if k.startswith("AQ."))
    parts_lbl = []
    if aiza_cnt:
        parts_lbl.append(f"{aiza_cnt} AIza")
    if aq_cnt:
        parts_lbl.append(f"{aq_cnt} AQ.")
    other_cnt = len(keys) - aiza_cnt - aq_cnt
    if other_cnt:
        parts_lbl.append(f"{other_cnt} Custom")
    return f"Multi-Key ({len(keys)}: {', '.join(parts_lbl)})"


def _get_active_gemini_models() -> list[str]:
    default_models = [
        "gemini-3-flash-preview",
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
        "gemini-3.6-flash",
    ]
    models: list[str] = []
    if GEMINI_MODEL:
        models.append(GEMINI_MODEL)
    for m in default_models:
        if m not in models:
            models.append(m)
    return models


def _get_key_cooldown_remaining(key: str, model_name: str | None = None) -> int:
    fp = _gemini_key_fp(key)
    now = time.time()
    with gemini_key_lock:
        dead_until = gemini_key_cooldowns.get((fp, "*"), 0.0)
        if dead_until > now:
            return int(dead_until - now) + 1
        if model_name:
            m_until = gemini_key_cooldowns.get((fp, model_name), 0.0)
            if m_until > now:
                return int(m_until - now) + 1
            return 0
        # If no specific model requested, return remaining cooldown for primary model
        primary_m = _get_active_gemini_models()[0]
        m_until = gemini_key_cooldowns.get((fp, primary_m), 0.0)
        return int(m_until - now) + 1 if m_until > now else 0


def _set_key_cooldown(key: str, model_name: str, seconds: float, reason: str = ""):
    fp = _gemini_key_fp(key)
    until = time.time() + max(5.0, float(seconds))
    with gemini_key_lock:
        prev = gemini_key_cooldowns.get((fp, model_name), 0.0)
        if until > prev:
            gemini_key_cooldowns[(fp, model_name)] = until
        if reason:
            gemini_key_last_errors[fp] = reason[:120]


def _clear_key_cooldown(key: str, model_name: str):
    fp = _gemini_key_fp(key)
    with gemini_key_lock:
        gemini_key_cooldowns.pop((fp, model_name), None)
        gemini_key_cooldowns.pop((fp, "*"), None)
        gemini_key_last_errors.pop(fp, None)


def _sync_gemini_key_globals_locked():
    global GEMINI_API_KEY
    GEMINI_API_KEY = GEMINI_API_KEYS[0] if GEMINI_API_KEYS else ""


def _persist_gemini_keys_sync(keys_snapshot: list[str]) -> bool:
    """Persists all keys into .env under GEMINI_API_KEY (comma-separated) and clears duplicate GEMINI_API_KEYS lines."""
    env_path = ".env"
    joined = ",".join(keys_snapshot)
    try:
        lines_out = []
        if os.path.exists(env_path):
            with open(env_path, "r", encoding="utf-8", errors="ignore") as f:
                for ln in f:
                    if not ln.startswith("GEMINI_API_KEY=") and not ln.startswith("GEMINI_API_KEYS="):
                        lines_out.append(ln.rstrip("\n"))
        if joined:
            lines_out.append(f"GEMINI_API_KEY={joined}")
        with open(env_path, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines_out).rstrip() + "\n")
        return True
    except Exception as e:
        print(f"[Env Gemini Keys Save Error]: {e}")
        return False


def get_gemini_status_label() -> str:
    with gemini_key_lock:
        keys = list(GEMINI_API_KEYS)
    if not keys:
        return "⚠️ Free Fallback Only (GEMINI_API_KEY မထည့်ရသေးပါ)"
    primary_m = _get_active_gemini_models()[0]
    ready_cnt = sum(1 for k in keys if _get_key_cooldown_remaining(k, primary_m) == 0)
    if len(keys) == 1:
        kind = get_gemini_key_kind(keys[0])
        if gemini_last_ok_model:
            return f"✅ {kind} ({gemini_last_ok_model})"
        return f"✅ {kind} ({'Ready' if ready_cnt else 'Cooldown'})"
    last_part = f" | {gemini_last_ok_model}" if gemini_last_ok_model else ""
    return f"✅ {len(keys)} Keys Rotation ({ready_cnt}/{len(keys)} Ready{last_part})"


def _build_gemini_endpoint_url(ep_label: str, model_name: str, api_key: str) -> str:
    if ep_label == "Vertex":
        ver_path = "v1beta1" if "preview" in model_name else "v1"
        return (
            f"https://aiplatform.googleapis.com/{ver_path}/publishers/google/models/"
            f"{model_name}:generateContent?key={quote(api_key)}"
        )
    return (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model_name}:generateContent?key={quote(api_key)}"
    )


def _parse_gemini_retry_cooldown(status_code: int, err_body: str) -> tuple[float, bool]:
    """Returns (cooldown_seconds, mark_key_dead_for_all_models)."""
    low = (err_body or "").lower()
    if status_code in (400, 401, 403) and any(
        k in low
        for k in (
            "api key not valid",
            "api_key_invalid",
            "api key expired",
            "api_key_expired",
            "invalid api key",
            "key is not valid",
        )
    ):
        return 1800.0, True

    if status_code == 429 or "resource_exhausted" in low or "quota" in low:
        if "limit: 0" in low or "per day" in low or "daily" in low or "rpd" in low:
            return 1800.0, False
        m_sec = re.search(r"retry(?:\s+in|delay[\"']?\s*:\s*[\"']?)\s*(\d+(?:\.\d+)?)s", low)
        if m_sec:
            try:
                return max(float(m_sec.group(1)) + 3.0, 65.0), False
            except Exception:
                pass
        return 75.0, False

    return 0.0, False


def _is_gemini_region_error(status_code: int, err_body: str) -> bool:
    low = (err_body or "").lower()
    return status_code in (400, 403) and any(
        k in low
        for k in (
            "location is not supported",
            "user location",
            "not available in your country",
            "region is not supported",
            "failed_precondition",
        )
    )


def _extract_gemini_text_from_response(resp_json: dict) -> str:
    cands = resp_json.get("candidates") or []
    if not cands:
        return ""
    c_parts = (cands[0].get("content") or {}).get("parts") or []
    texts = [str(p.get("text") or "") for p in c_parts if p.get("text") and not p.get("thought")]
    if not texts:
        texts = [str(p.get("text") or "") for p in c_parts if p.get("text")]
    return "\n".join(texts).strip()


def _extract_json_from_text(raw_text: str) -> dict | None:
    if not raw_text:
        return None
    txt = raw_text.strip()
    txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
    txt = re.sub(r"\s*```$", "", txt)
    try:
        obj = json.loads(txt)
        return obj if isinstance(obj, dict) else None
    except Exception:
        pass
    m = re.search(r"\{[\s\S]*\}", txt)
    if m:
        try:
            obj = json.loads(m.group(0))
            return obj if isinstance(obj, dict) else None
        except Exception:
            pass

    # Salvage fields from truncated JSON (e.g., when a thinking model hits token cap mid-JSON)
    salvaged: dict = {}
    for key in ("title", "artist", "heard_text", "hook_phrase", "lyrics_excerpt", "search_query", "input_type"):
        km = re.search(rf'"{key}"\s*:\s*"((?:[^"\\]|\\.)*)(?:"|$)', txt)
        if km:
            val = km.group(1).replace('\\"', '"').replace("\\n", " ").strip()
            if val:
                salvaged[key] = val
    for arr_key in ("search_queries", "heard_lines"):
        am = re.search(rf'"{arr_key}"\s*:\s*\[([^\]]*)', txt)
        if am:
            vals = [
                v.replace('\\"', '"').strip()
                for v in re.findall(r'"((?:[^"\\]|\\.)+)"', am.group(1))
                if v.strip()
            ]
            if vals:
                salvaged[arr_key] = vals
    if salvaged:
        salvaged["found"] = bool(salvaged.get("title") or salvaged.get("hook_phrase") or salvaged.get("heard_text"))
        return salvaged
    return None


def _select_rotated_gemini_keys() -> list[tuple[int, str]]:
    """Returns 1-based (slot_num, api_key) rotated via thread-safe round-robin so parallel batches spread across keys."""
    global gemini_rr_index
    with gemini_key_lock:
        if not GEMINI_API_KEYS:
            return []
        n = len(GEMINI_API_KEYS)
        start = gemini_rr_index % n
        gemini_rr_index = (gemini_rr_index + 1) % n
        ordered = [(idx + 1, GEMINI_API_KEYS[idx]) for idx in range(start, n)]
        ordered += [(idx + 1, GEMINI_API_KEYS[idx]) for idx in range(0, start)]
        return ordered


def _call_gemini_generate_sync(
    prompt: str,
    image_b64: str | None = None,
    images_b64: list[str] | None = None,
    mime_type: str = "image/jpeg",
    audio_b64: str | None = None,
    audio_mime_type: str = "audio/mp3",
    use_search: bool = False,
    as_json: bool = True,
    max_tokens: int = 2048,
    thinking_budget: int | None = None,
    timeout: int = 24,
    forced_keys: list[tuple[int, str]] | None = None,
    max_total_sec: float = 0.0,
) -> tuple[dict | None, str]:
    """Calls Gemini REST API with Multi-Key Round-Robin Rotation, per-(key,model) 429 cooldowns, model fallback, and automatic WARP bypass."""
    global gemini_last_ok_model, gemini_force_warp

    rotated_keys = forced_keys if forced_keys is not None else _select_rotated_gemini_keys()
    if not rotated_keys:
        return None, "GEMINI_API_KEY မထည့်ရသေးပါ"

    parts: list[dict] = [{"text": prompt}]
    if image_b64:
        parts.append({"inlineData": {"mimeType": mime_type, "data": image_b64}})
    if images_b64:
        for b64_item in images_b64:
            if b64_item:
                parts.append({"inlineData": {"mimeType": mime_type, "data": b64_item}})
    if audio_b64:
        parts.append({"inlineData": {"mimeType": audio_mime_type, "data": audio_b64}})

    def _build_payload(with_search: bool, use_thinking_cfg: bool = True, model_name_cur: str = "") -> dict:
        gen_cfg: dict = {
            "maxOutputTokens": max_tokens,
        }
        # Sampling parameters (temperature) are deprecated starting with Gemini 3.6 Flash & 3.5 Flash-Lite
        if not any(tag in model_name_cur for tag in ("3.8-", "3.7-", "3.6-", "3.5-flash-lite", "gemini-4")):
            gen_cfg["temperature"] = 0.1
        if as_json and not with_search:
            gen_cfg["responseMimeType"] = "application/json"
        if use_thinking_cfg and thinking_budget is not None:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": int(thinking_budget)}
        pl: dict = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": gen_cfg,
        }
        if with_search:
            pl["tools"] = [{"google_search": {}}]
        return pl

    models = _get_active_gemini_models()
    errors: list[str] = []
    budget_sec = float(max_total_sec) if max_total_sec > 0 else max(float(timeout) * 2.5, 45.0)
    deadline = time.time() + budget_sec

    use_warp_now = (GEMINI_USE_WARP in ("1", "true", "yes", "on")) or gemini_force_warp
    active_proxies = None
    via_warp = False
    if use_warp_now and GEMINI_USE_WARP not in ("0", "false", "no", "off"):
        yt_proxy, _ = get_youtube_proxy(auto_start=True)
        if yt_proxy:
            active_proxies = {"http": yt_proxy, "https": yt_proxy}
            via_warp = True

    def _try_enable_warp(permanent: bool = False) -> bool:
        nonlocal active_proxies, via_warp
        global gemini_force_warp
        if via_warp or GEMINI_USE_WARP in ("0", "false", "no", "off"):
            return False
        yt_proxy, _ = get_youtube_proxy(auto_start=True)
        if yt_proxy:
            active_proxies = {"http": yt_proxy, "https": yt_proxy}
            via_warp = True
            if permanent:
                gemini_force_warp = True
            return True
        return False

    # Model-first across all healthy keys: if Key #1 hits 429 on primary model, immediately rotate to Key #2..#N on the SAME primary model!
    for model_name in models:
        if time.time() >= deadline:
            errors.append("Total timeout reached")
            break

        healthy_keys = [
            (slot, k) for slot, k in rotated_keys
            if forced_keys is not None or _get_key_cooldown_remaining(k, model_name) == 0
        ]
        # If every key is currently cooling down on this model, try only the soonest-expiring non-dead key as last resort
        if not healthy_keys:
            non_dead = [
                (slot, k) for slot, k in rotated_keys
                if _get_key_cooldown_remaining(k, "*") == 0
            ]
            if non_dead:
                non_dead.sort(key=lambda item: _get_key_cooldown_remaining(item[1], model_name))
                healthy_keys = non_dead[:1]

        for slot_num, api_key in healthy_keys:
            if time.time() >= deadline:
                break

            fp = _gemini_key_fp(api_key)
            with gemini_key_lock:
                skip_search_for_key = fp in gemini_no_search_fps
                skip_vertex_global = (fp in gemini_vertex_disabled_fps) or (fp in gemini_aistudio_ok_fps)
            search_modes = [True, False] if (use_search and not skip_search_for_key) else [False]
            ep_list = ["AIStudio"] if (not api_key.startswith("AQ.") or skip_vertex_global) else ["AIStudio", "Vertex"]

            for ep_label in ep_list:
                if time.time() >= deadline:
                    break

                url = _build_gemini_endpoint_url(ep_label, model_name, api_key)
                key_quota_hit = False
                skip_vertex_after_aistudio = False
                search_failed_here = False

                for with_search in search_modes:
                    use_think_cfg = thinking_budget is not None
                    payload = _build_payload(with_search, use_thinking_cfg=use_think_cfg, model_name_cur=model_name)
                    should_try_without_search = False

                    for pass_idx in range(3):
                        rem_s = deadline - time.time()
                        if rem_s <= 2.0:
                            break
                        req_read_to = min(float(timeout), max(5.0, rem_s))
                        req_conn_to = min(8.0, req_read_to)

                        try:
                            resp = requests.post(
                                url,
                                json=payload,
                                timeout=(req_conn_to, req_read_to),
                                proxies=active_proxies,
                            )
                            if resp.status_code == 200:
                                out_text = _extract_gemini_text_from_response(resp.json())
                                if out_text:
                                    _clear_key_cooldown(api_key, model_name)
                                    with gemini_key_lock:
                                        if ep_label == "AIStudio":
                                            gemini_aistudio_ok_fps.add(fp)
                                        if search_failed_here and not with_search:
                                            gemini_no_search_fps.add(fp)
                                    suffix = ("+Search" if with_search else "") + ("+WARP" if via_warp else "")
                                    k_tag = f"#{slot_num} " if len(GEMINI_API_KEYS) > 1 else ""
                                    gemini_last_ok_model = f"{k_tag}{ep_label}:{model_name}{suffix}"
                                    if not as_json:
                                        return {"text": out_text}, f"OK-Plain ({k_tag}{ep_label}:{model_name}{suffix})"
                                    parsed = _extract_json_from_text(out_text)
                                    if parsed is not None:
                                        return parsed, f"OK ({k_tag}{ep_label}:{model_name}{suffix})"
                                    return {"raw_text": out_text}, f"OK-Text ({k_tag}{ep_label}:{model_name}{suffix})"
                                errors.append(f"[K#{slot_num}:{ep_label}:{model_name}] Empty candidate")
                                break

                            full_err_body = (resp.text or "").strip().replace("\n", " ")
                            err_body = full_err_body[:220]

                            if pass_idx == 0 and _is_gemini_region_error(resp.status_code, full_err_body) and _try_enable_warp(permanent=True):
                                continue

                            # Strip thinkingConfig if model/endpoint doesn't support it
                            if use_think_cfg and resp.status_code == 400 and ("thinking" in full_err_body.lower() or "invalid argument" in full_err_body.lower() or "invalid_argument" in full_err_body.lower()):
                                use_think_cfg = False
                                payload = _build_payload(with_search, use_thinking_cfg=False, model_name_cur=model_name)
                                continue

                            # Free Tier keys do NOT include Google Search Grounding (often returns 429/400/403).
                            # Always retry WITHOUT search on the same key before marking the key as rate-limited!
                            if with_search and resp.status_code in (400, 403, 429):
                                search_failed_here = True
                                should_try_without_search = True
                                break

                            # Check invalid key or 429 quota -> cooldown this key immediately & rotate!
                            cd_sec, is_dead = _parse_gemini_retry_cooldown(resp.status_code, full_err_body)
                            if is_dead:
                                _set_key_cooldown(api_key, "*", cd_sec, f"Invalid key (HTTP {resp.status_code})")
                                errors.append(f"[K#{slot_num}:{ep_label}:{model_name}] HTTP {resp.status_code}: {err_body}")
                                key_quota_hit = True
                                break

                            if resp.status_code == 429:
                                _set_key_cooldown(api_key, model_name, cd_sec or 75.0, f"429 Quota ({model_name})")
                                errors.append(f"[K#{slot_num}:{ep_label}:{model_name}] HTTP 429: {err_body}")
                                key_quota_hit = True
                                break

                            errors.append(f"[K#{slot_num}:{ep_label}:{model_name}] HTTP {resp.status_code}: {err_body}")

                            # If AIStudio accepted the AQ. key (e.g. returned 404 model not found), do not spam Vertex endpoint
                            if ep_label == "AIStudio" and resp.status_code == 404:
                                skip_vertex_after_aistudio = True

                            if ep_label == "Vertex" and resp.status_code == 403 and (
                                "has not been used in project" in full_err_body.lower() or "it is disabled" in full_err_body.lower()
                            ):
                                with gemini_key_lock:
                                    gemini_vertex_disabled_fps.add(fp)
                            break
                        except requests.exceptions.ReadTimeout:
                            # ReadTimeout means Google connected fine (not region blocked); do NOT lock WARP!
                            errors.append(f"[K#{slot_num}:{ep_label}:{model_name}] ReadTimeout ({int(req_read_to)}s)")
                            if ep_label == "AIStudio":
                                skip_vertex_after_aistudio = True
                            break
                        except Exception as e:
                            if pass_idx == 0 and _try_enable_warp(permanent=False):
                                continue
                            errors.append(f"[K#{slot_num}:{ep_label}:{model_name}] {str(e)[:120]}")
                            break

                    if key_quota_hit or not should_try_without_search:
                        break

                if key_quota_hit or skip_vertex_after_aistudio:
                    # Skip remaining endpoints for this key and move to next key/model!
                    break

    return None, " | ".join(errors[:3]) or "Gemini request failed"

def _search_lrclib_sync(lyrics_query: str) -> dict | None:
    try:
        r = requests.get(
            "https://lrclib.net/api/search",
            params={"q": lyrics_query[:180]},
            headers=BROWSER_HEADERS,
            timeout=8,
        )
        if r.status_code != 200:
            return None
        arr = r.json()
        if isinstance(arr, list) and arr:
            top = arr[0]
            if isinstance(top, dict) and top.get("trackName"):
                return {
                    "title": str(top.get("trackName") or "").strip(),
                    "artist": str(top.get("artistName") or "").strip(),
                }
    except Exception:
        pass
    return None


def looks_like_lyrics_text(text: str) -> bool:
    """Short song titles go straight to fast YouTube search; multi-line or long lyric lines auto-use Lyrics AI."""
    if not text:
        return False
    stripped = text.strip()
    if "\n" in stripped and len(stripped) >= 18:
        return True
    if len(stripped) >= 55:
        return True
    if len(stripped.split()) >= 8:
        return True
    return False


NON_MUSIC_JUNK_KEYWORDS = (
    "free funer",
    "funeral",
    "နာရေး",
    "နေရပ်လိပ်စာ",
    "အသက်-",
    "အသက် -",
    "အသက်(",
    "အသက် (",
    "walking tour",
    "4k walk",
    "street walk",
    "မြေဗလာလမ်း",
    "သတင်း",
    "news live",
)
MUSIC_POSITIVE_KEYWORDS = (
    "official",
    "lyrics",
    "lyric",
    "mv",
    "music",
    "audio",
    "song",
    "cover",
    "acoustic",
    "feat",
    "ft.",
    "ft ",
    "သီချင်း",
    "စာသား",
    "records",
    "entertainment",
    "vevo",
)


def _duration_str_to_seconds(dur_str: str) -> int:
    if not dur_str:
        return 0
    val = parse_timestamp_seconds(dur_str)
    return int(val) if val is not None else 0


def _score_music_youtube_item(item: dict, hint_tokens: list[str]) -> int:
    raw_title = (item.get("title") or "").lower()
    channel = (item.get("channel") or "").lower()
    title_no_tags = re.sub(r"#\S+", " ", raw_title)
    combined_raw = f"{raw_title} {channel}"
    combined_clean = f"{title_no_tags} {channel}"

    # Hard penalty for obituaries, walking tours, news, etc.
    for junk in NON_MUSIC_JUNK_KEYWORDS:
        if junk in combined_raw:
            return -100

    dur_s = _duration_str_to_seconds(item.get("duration") or "")
    score = 0
    if 60 <= dur_s <= 600:
        score += 15
    elif dur_s > 900:
        score -= 45
    elif 0 < dur_s < 30:
        score -= 10

    # Tiered official / lyric signal (prevents keyword-stuffed fan titles from double-counting "lyric"+"lyrics")
    has_official = bool(re.search(r"\bofficial\b", combined_clean))
    has_official_lyric = bool(re.search(r"\bofficial\s+lyrics?\b", title_no_tags))
    has_lyric = any(k in title_no_tags for k in ("lyric", "lyrics", "စာသား"))

    if has_official_lyric:
        score += 42
    elif has_official:
        score += 24
    if has_lyric:
        score += 14

    # Cap generic music keywords so spam titles ("lyrics song the new song #music") cannot outscore official uploads
    generic_kw_score = 0
    for kw in ("mv", "music", "audio", "song", "cover", "acoustic", "feat", "ft.", "ft ", "သီချင်း", "records", "entertainment", "vevo"):
        if kw in combined_clean:
            generic_kw_score += 5
    score += min(15, generic_kw_score)

    # Penalize hashtag-stuffed fan re-uploads and "new song" clickbait
    hashtag_cnt = raw_title.count("#")
    if hashtag_cnt >= 2:
        score -= min(36, hashtag_cnt * 10)
    elif hashtag_cnt == 1:
        score -= 6
    if "new song" in title_no_tags and not has_official:
        score -= 8

    # Match hint tokens against non-hashtag title + channel (so #tags cannot game relevance)
    for tok in hint_tokens:
        if tok and len(tok) >= 2 and tok in combined_clean:
            score += 22

    return score


def _verify_artist_against_yt(artist: str, yt_results: list[dict]) -> str:
    """Suppress hallucinated artist names that don't appear in any of the top YouTube matches."""
    if not artist or not yt_results:
        return artist
    a_tokens = [t.lower() for t in re.split(r"[\s\-&,/()]+", artist) if len(t.strip()) >= 2]
    if not a_tokens:
        return ""
    top_blob = " ".join(f"{it.get('title', '')} {it.get('channel', '')}" for it in yt_results[:4]).lower()
    if any(tok in top_blob for tok in a_tokens):
        return artist
    return ""


def _search_music_candidates_sync(queries: list[str], hint_text: str = "", max_results: int = 5) -> list[dict]:
    """Runs up to 3 diverse YouTube queries in parallel, filters out non-music junk, and ranks true songs on top."""
    dedup_queries: list[str] = []
    for q in queries:
        qn = re.sub(r"\s+", " ", (q or "").strip())
        if len(qn) >= 2 and qn.lower() not in [x.lower() for x in dedup_queries]:
            dedup_queries.append(qn[:120])

    top_queries = dedup_queries[:3]
    if not top_queries:
        return []

    hint_tokens = [
        t.lower()
        for t in re.split(r"[\s\-–—,|/()\[\]\"'“”]+", hint_text or "")
        if len(t.strip()) >= 2
    ][:12]

    query_batches: list[list[dict]] = []
    if len(top_queries) == 1:
        query_batches.append(_search_youtube_sync(top_queries[0], max_results=6))
    else:
        with ThreadPoolExecutor(max_workers=len(top_queries)) as pool:
            futs = [pool.submit(_search_youtube_sync, q, 6) for q in top_queries]
            for fut in futs:
                try:
                    query_batches.append(fut.result(timeout=16) or [])
                except Exception:
                    query_batches.append([])

    seen_urls: dict[str, tuple[int, dict]] = {}
    for idx_q, items in enumerate(query_batches):
        for rank_in_q, item in enumerate(items):
            u = item.get("url") or ""
            if not u:
                continue
            sc = _score_music_youtube_item(item, hint_tokens)
            sc += max(0, (2 - idx_q) * 4) + max(0, (4 - rank_in_q) * 3)
            if u in seen_urls:
                # Appearing across multiple independent queries is a strong signal it's the real song!
                prev_sc, prev_item = seen_urls[u]
                seen_urls[u] = (max(prev_sc, sc) + 25, prev_item)
            else:
                seen_urls[u] = (sc, item)

    if not seen_urls:
        return []

    scored_pool = sorted(seen_urls.values(), key=lambda x: x[0], reverse=True)
    clean_only = [it for sc, it in scored_pool if sc > -50]
    if clean_only:
        return clean_only[:max_results]
    return [it for _, it in scored_pool[:max_results]]


def _identify_song_from_lyrics_sync(lyrics_text: str) -> dict:
    clean_lyrics = re.sub(r"\s+", " ", lyrics_text.strip())[:500]
    ai_debug = ""
    title = ""
    artist = ""
    queries: list[str] = []
    source = "YouTube Lyrics"

    # 1) Gemini AI (with optional Google Search Grounding)
    if GEMINI_API_KEY:
        prompt = (
            "You are a Myanmar/Burmese and international music identification expert. "
            "Identify the song title and singer for the lyrics below. "
            "CRITICAL: Do NOT guess or invent an artist name if you are not 100% certain — set artist to \"\" if unsure. "
            "Return ONLY a JSON object:\n"
            '{"found": true/false, "title": "song title", "artist": "verified artist or empty string", '
            '"search_queries": ["song title + lyrics", "key lyric line + song"]}\n\n'
            f"Lyrics:\n{clean_lyrics}"
        )
        parsed, ai_debug = _call_gemini_generate_sync(prompt, use_search=True, timeout=22)
        if isinstance(parsed, dict):
            title = str(parsed.get("title") or "").strip()
            artist = str(parsed.get("artist") or "").strip()
            raw_qs = parsed.get("search_queries") or []
            if isinstance(raw_qs, list):
                for q in raw_qs:
                    if isinstance(q, str) and q.strip():
                        queries.append(q.strip())
            sq_single = str(parsed.get("search_query") or "").strip()
            if sq_single:
                queries.append(sq_single)
            if parsed.get("found") and (title or queries):
                source = "Gemini AI"

    # 2) Free Fallback: LRCLIB
    if not queries and not title:
        lrc = _search_lrclib_sync(clean_lyrics)
        if lrc and lrc.get("title"):
            title = lrc["title"]
            artist = lrc.get("artist") or ""
            queries.append(f"{artist} - {title}" if artist else f"{title} song")
            source = "LRCLIB"

    # Build balanced queries: raw lyrics + title-only (immune to hallucinated artist) + title+artist
    final_queries: list[str] = []
    final_queries.append(f"{clean_lyrics[:85]} lyrics")
    if title:
        final_queries.append(f"{title} official lyrics")
    if title and artist:
        final_queries.append(f"{artist} - {title}")
    final_queries.extend(queries)

    hint = f"{title} {clean_lyrics[:80]}"
    yt_results = _search_music_candidates_sync(final_queries, hint_text=hint, max_results=5)
    verified_artist = _verify_artist_against_yt(artist, yt_results)

    return {
        "title": title,
        "artist": verified_artist,
        "search_query": final_queries[0] if final_queries else "",
        "source": source,
        "ai_debug": ai_debug,
        "yt_results": yt_results,
    }


def _identify_song_from_image_sync(image_path: str) -> dict:
    with open(image_path, "rb") as f:
        img_b64 = base64.b64encode(f.read()).decode("ascii")

    prompt = (
        "Read the text in this image carefully (it may be a Burmese/Myanmar or English song lyric card, "
        "music player screenshot, or video screenshot with lyrics on screen). "
        "Extract the song title, artist/singer name, and a short key lyric line if visible. "
        "Never guess an artist name if not visible or not 100% certain (leave artist empty \"\"). "
        "Return ONLY a JSON object:\n"
        '{"found": true/false, "title": "song title", "artist": "artist/singer name or empty", '
        '"lyrics_excerpt": "1 short key line of lyrics read from image", '
        '"search_queries": ["artist + title official", "key lyric line lyrics"]}'
    )
    parsed, ai_debug = _call_gemini_generate_sync(
        prompt,
        image_b64=img_b64,
        mime_type="image/jpeg",
        use_search=True,
        timeout=26,
    )
    if not isinstance(parsed, dict):
        return {"found": False, "ai_debug": ai_debug, "yt_results": []}

    title = str(parsed.get("title") or "").strip()
    artist = str(parsed.get("artist") or "").strip()
    lyrics_excerpt = str(parsed.get("lyrics_excerpt") or "").strip()
    queries: list[str] = []

    if title and artist:
        queries.append(f"{artist} - {title}")
    if title:
        queries.append(f"{title} lyrics")
    if lyrics_excerpt:
        queries.append(f"{lyrics_excerpt[:80]} lyrics")

    raw_qs = parsed.get("search_queries") or []
    if isinstance(raw_qs, list):
        for q in raw_qs:
            if isinstance(q, str) and q.strip():
                queries.append(q.strip())
    sq_single = str(parsed.get("search_query") or "").strip()
    if sq_single:
        queries.append(sq_single)

    yt_results = _search_music_candidates_sync(queries, hint_text=f"{title} {artist} {lyrics_excerpt}", max_results=5) if queries else []
    verified_artist = _verify_artist_against_yt(artist, yt_results)

    return {
        "found": bool(parsed.get("found") or title or yt_results),
        "title": title,
        "artist": verified_artist,
        "lyrics_excerpt": lyrics_excerpt,
        "search_query": queries[0] if queries else "",
        "ai_debug": ai_debug,
        "yt_results": yt_results,
    }


def _identify_song_from_audio_sync(audio_path: str, mime_type: str = "audio/mp3") -> dict:
    with open(audio_path, "rb") as f:
        audio_b64 = base64.b64encode(f.read()).decode("ascii")

    prompt = (
        "Listen carefully to the ENTIRE audio clip from start to finish (do not stop at the first line). "
        "The user is searching for a Myanmar/Burmese or international song by singing, humming, reciting lyrics, or speaking.\n"
        "Tasks:\n"
        "1. Transcribe the clearest lyric lines you hear across the whole clip in accurate Burmese/English Unicode, "
        "especially any REPEATED chorus/hook phrase.\n"
        "2. Set 'hook_phrase' to the most repeated or distinctive chorus phrase heard.\n"
        "3. Identify 'title' and 'artist' ONLY if you are genuinely certain — NEVER guess random popular Burmese singers "
        "(like G-Fatt, G-Latt, Sai Sai, etc.) if unsure; leave 'artist' as \"\" when unsure.\n"
        "Return ONLY compact JSON:\n"
        '{"found": true, "input_type": "speech|singing|music", '
        '"hook_phrase": "repeated chorus or key phrase heard", '
        '"heard_lines": ["line 1", "line 2"], '
        '"title": "exact song title or empty", '
        '"artist": "certain artist or empty", '
        '"search_queries": ["chorus phrase lyrics", "song title official"]}'
    )
    parsed, ai_debug = _call_gemini_generate_sync(
        prompt,
        audio_b64=audio_b64,
        audio_mime_type=mime_type,
        use_search=True,
        timeout=35,
    )
    if not isinstance(parsed, dict):
        return {"found": False, "source": "Gemini AI Audio", "ai_debug": ai_debug, "yt_results": []}

    title = str(parsed.get("title") or "").strip()
    artist = str(parsed.get("artist") or "").strip()
    hook_phrase = str(parsed.get("hook_phrase") or "").strip()
    heard_text = str(parsed.get("heard_text") or "").strip() or hook_phrase

    heard_lines: list[str] = []
    raw_lines = parsed.get("heard_lines") or []
    if isinstance(raw_lines, list):
        for ln in raw_lines:
            if isinstance(ln, str) and ln.strip():
                heard_lines.append(ln.strip())

    # Fallback: if model returned plain text without JSON keys, rescue clean text as heard_text
    raw_fallback = str(parsed.get("raw_text") or "").strip()
    if not heard_text and heard_lines:
        heard_text = heard_lines[0]
    if not heard_text and not title and raw_fallback:
        clean_raw = re.sub(r'[`{}\[\]"]', " ", raw_fallback)
        clean_raw = re.sub(r"\s+", " ", clean_raw).strip()
        if len(clean_raw) >= 4:
            heard_text = clean_raw[:95]

    # Build 3 diverse, high-accuracy YouTube queries (chorus-first so wrong guessed artist can't derail!)
    queries: list[str] = []
    if hook_phrase:
        queries.append(f"{hook_phrase[:85]} lyrics")
    if title and artist:
        queries.append(f"{artist} - {title} song")
    elif title:
        queries.append(f"{title} song lyrics")
    if heard_lines:
        for ln in heard_lines:
            if ln.lower() != hook_phrase.lower():
                queries.append(f"{ln[:85]} lyrics")
                break

    raw_qs = parsed.get("search_queries") or []
    if isinstance(raw_qs, list):
        for q in raw_qs:
            if isinstance(q, str) and q.strip():
                queries.append(q.strip())
    sq_single = str(parsed.get("search_query") or "").strip()
    if sq_single:
        queries.append(sq_single)
    if heard_text:
        queries.append(f"{heard_text[:85]} song")

    hint = " ".join(filter(None, [hook_phrase, title, heard_text] + heard_lines[:2]))
    yt_results = _search_music_candidates_sync(queries, hint_text=hint, max_results=5) if queries else []

    # Suppress hallucinated artist if not supported by YouTube matches
    verified_artist = _verify_artist_against_yt(artist, yt_results)
    # Also suppress hallucinated title if it didn't match YouTube results while hook_phrase did
    verified_title = title
    if title and yt_results and hook_phrase and title.lower() != hook_phrase.lower():
        t_toks = [t.lower() for t in re.split(r"[\s\-–—]+", title) if len(t) >= 2]
        top_titles = " ".join(it.get("title", "") for it in yt_results[:3]).lower()
        if t_toks and not any(tok in top_titles for tok in t_toks):
            verified_title = ""

    debug_out = ai_debug
    if raw_fallback and not yt_results:
        debug_out = f"{ai_debug} | raw={raw_fallback[:120]}"

    return {
        "found": bool(parsed.get("found") or verified_title or yt_results),
        "title": verified_title,
        "artist": verified_artist,
        "heard_text": heard_text,
        "search_query": queries[0] if queries else "",
        "source": "Gemini AI Audio",
        "ai_debug": debug_out,
        "yt_results": yt_results,
    }


async def send_song_identification_results(
    chat_id: int,
    user_id: int,
    status_msg_id: int,
    res: dict,
    header_badge: str,
    extra_buttons: list[list[InlineKeyboardButton]] | None = None,
    not_found_msg: str | None = None,
):
    yt_results = res.get("yt_results") or []
    title = res.get("title") or ""
    artist = res.get("artist") or ""
    excerpt = res.get("lyrics_excerpt") or ""
    heard_text = res.get("heard_text") or ""
    source = res.get("source") or "Gemini AI"

    if not yt_results:
        msg = (
            not_found_msg
            or "❌ ဒီစာသား / ပုံနဲ့ ကိုက်ညီတဲ့ သီချင်းကို YouTube မှာ ရှာမတွေ့ပါ။ သီချင်းစာသား နည်းနည်းပိုရှင်းအောင် ရိုက်ပို့ကြည့်ပါ။"
        )
        if user_id in OWNER_IDS and res.get("ai_debug"):
            msg += f"\n\n🛠 Owner AI Debug:\n<code>{html.escape(str(res['ai_debug'])[:300])}</code>"
        nf_markup = InlineKeyboardMarkup(inline_keyboard=extra_buttons) if extra_buttons else None
        await safe_edit_text(msg, chat_id, status_msg_id, reply_markup=nf_markup, parse_mode=ParseMode.HTML)
        return

    lines = [f"{header_badge}\n"]
    if title:
        lines.append(f"🎵 သီချင်း: <b>{html.escape(title[:90])}</b>")
    if artist:
        lines.append(f"👤 အဆိုတော်: <b>{html.escape(artist[:80])}</b>")
    if excerpt:
        lines.append(f"📝 စာသား: <i>“{html.escape(excerpt[:90])}”</i>")
    elif heard_text:
        lines.append(f"🎙 ကြားရတဲ့အသံ: <i>“{html.escape(heard_text[:90])}”</i>")
    lines.append("")

    buttons = []
    top = yt_results[0]
    top_display = f"{artist} - {title}" if (title and artist) else (title or top["title"])
    top_lid = store_user_link(top["url"], title=top_display)

    # 1-Tap Instant Download buttons for top match
    buttons.append([InlineKeyboardButton(text="⚡ #1 ကို M4A တန်းဒေါင်းမယ်", callback_data=f"dl|mp3|m4a|{top_lid}")])
    buttons.append(
        [
            InlineKeyboardButton(text="🎧 #1 MP3 320", callback_data=f"dl|mp3|320|{top_lid}"),
            InlineKeyboardButton(text="🎬 #1 Video (MP4)", callback_data=f"menu|video|{top_lid}"),
        ]
    )
    buttons.append(
        [
            InlineKeyboardButton(text="📜 #1 သီချင်းစာသား", callback_data=f"dl|lyrics|full|{top_lid}"),
            InlineKeyboardButton(text="❤️ Save", callback_data=f"fav|add|{top_lid}"),
        ]
    )

    for idx, item in enumerate(yt_results[:5], start=1):
        lid = top_lid if idx == 1 else store_user_link(item["url"], title=item["title"])
        dur_p = f" [{item['duration']}]" if item.get("duration") else ""
        ch_p = f" • {html.escape(item['channel'][:24])}" if item.get("channel") else ""
        lines.append(f"<b>{idx}.</b> {html.escape(item['title'][:68])}{dur_p}{ch_p}")
        if idx > 1:
            btn_t = item["title"][:34] + ("…" if len(item["title"]) > 34 else "")
            buttons.append([InlineKeyboardButton(text=f"{idx}. {btn_t}{dur_p}", callback_data=f"pick|{lid}")])

    if artist and len(artist) >= 2:
        if len(user_search_queries) >= 300:
            user_search_queries.pop(next(iter(user_search_queries)), None)
        aq_key = uuid.uuid4().hex[:8]
        user_search_queries[aq_key] = artist[:80]
        btn_artist_lbl = f"🎤 {artist[:22]}{'…' if len(artist) > 22 else ''} ရဲ့ တခြားသီချင်းများ"
        buttons.append([InlineKeyboardButton(text=btn_artist_lbl, callback_data=f"art_q|{aq_key}")])

    if heard_text and len(heard_text) >= 4:
        if len(user_search_queries) >= 300:
            user_search_queries.pop(next(iter(user_search_queries)), None)
        hq_key = uuid.uuid4().hex[:8]
        user_search_queries[hq_key] = f"{heard_text[:90]} song"
        buttons.append(
            [InlineKeyboardButton(text="🔎 ကြားရတဲ့စာသားနဲ့ YouTube ပြန်ရှာမယ်", callback_data=f"yt_q|{hq_key}")]
        )

    if extra_buttons:
        buttons.extend(extra_buttons)
    buttons.append([InlineKeyboardButton(text="❌ ပိတ်မယ်", callback_data="close_msg")])
    lines.append("\n👇 တန်းဒေါင်းနိုင်သလို တခြားရလဒ်တွေကိုလည်း ရွေးနိုင်ပါတယ်:")

    await safe_edit_text(
        "\n".join(lines),
        chat_id,
        status_msg_id,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode=ParseMode.HTML,
    )


async def handle_lyrics_search(
    message: Message,
    lyrics_text: str,
    edit_msg_id: int | None = None,
    requester_id: int | None = None,
):
    global lyrics_search_hits
    clean_text = lyrics_text.strip()
    if len(clean_text) < 4:
        await message.reply("⚠️ ရှာချင်တဲ့ သီချင်းစာသားကို အနည်းဆုံး စာလုံး ၄ လုံး ရိုက်ပို့ပေးပါ။")
        return

    lyrics_search_hits += 1
    if edit_msg_id:
        status_msg_id = edit_msg_id
        await safe_edit_text("📝 သီချင်းစာသားကနေ သီချင်းနာမည် ရှာဖော်နေပါတယ်...", message.chat.id, status_msg_id)
    else:
        sm = await message.reply("📝 သီချင်းစာသားကနေ သီချင်းနာမည် ရှာဖော်နေပါတယ်...")
        status_msg_id = sm.message_id

    async with extract_semaphore:
        res = await asyncio.to_thread(_identify_song_from_lyrics_sync, clean_text)

    uid = requester_id if requester_id is not None else (message.from_user.id if message.from_user else 0)
    await send_song_identification_results(
        message.chat.id,
        uid,
        status_msg_id,
        res,
        "📝 <b>သီချင်းစာသားဖြင့် ရှာတွေ့ပါပြီ!</b>",
    )


async def handle_photo_lyrics_search(message: Message, photo_obj):
    global lyrics_search_hits
    chat_id = message.chat.id
    user_id = message.from_user.id

    if not GEMINI_API_KEY:
        hint = (
            "\n\n🛠 Owner Setup: VPS <code>.env</code> ထဲမှာ <code>GEMINI_API_KEY=...</code> ထည့်ပြီး Restart ချပါ။"
            if user_id in OWNER_IDS
            else ""
        )
        await message.reply(
            f"📷 ပုံထဲက သီချင်းစာသားဖတ်ရှာစနစ် ခဏပိတ်ထားပါတယ်။ သီချင်းစာသားကို ရိုက်ပို့ပြီး ရှာနိုင်ပါတယ်။{hint}",
            parse_mode=ParseMode.HTML,
        )
        return

    lyrics_search_hits += 1
    status_msg = await message.reply("🖼 ပုံထဲက သီချင်းစာသားကို ဖတ်ပြီး ရှာနေပါတယ်...")
    tmp_img = os.path.join(DOWNLOAD_DIR, f"lyr_img_{chat_id}_{uuid.uuid4().hex[:6]}.jpg")

    try:
        tg_file = await bot.get_file(photo_obj.file_id)
        await bot.download_file(tg_file.file_path, destination=tmp_img)

        async with extract_semaphore:
            res = await asyncio.to_thread(_identify_song_from_image_sync, tmp_img)

        if not res.get("yt_results"):
            msg = "❌ ပုံထဲမှာ သီချင်းစာသား (သို့) သီချင်းနာမည် ရှာမတွေ့ပါ။ စာသားကြည်လင်တဲ့ Lyric ပုံ (သို့) စာသားရိုက်ပို့ပြီး စမ်းကြည့်ပါ။"
            if user_id in OWNER_IDS and res.get("ai_debug"):
                msg += f"\n\n🛠 Owner AI Debug:\n<code>{html.escape(str(res['ai_debug'])[:300])}</code>"
            await safe_edit_text(msg, chat_id, status_msg.message_id, parse_mode=ParseMode.HTML)
            return

        await send_song_identification_results(
            chat_id,
            user_id,
            status_msg.message_id,
            res,
            "🖼 <b>ပုံထဲက သီချင်းကို ရှာတွေ့ပါပြီ!</b>",
        )
    except Exception as e:
        print(f"[Photo Lyrics Search Error]: {e}")
        err_msg = "❌ ပုံဖတ်ရာတွင် အမှားဖြစ်သွားပါတယ်။ ခဏနေမှ ပြန်စမ်းကြည့်ပါ။"
        if user_id in OWNER_IDS:
            err_msg += f"\n\n🛠 Owner Debug:\n<code>{html.escape(str(e)[:250])}</code>"
        await safe_edit_text(err_msg, chat_id, status_msg.message_id, parse_mode=ParseMode.HTML)
    finally:
        if os.path.exists(tmp_img):
            try:
                os.remove(tmp_img)
            except Exception:
                pass
        free_memory()


async def handle_voice_search(message: Message, media_id: str):
    """Auto Hybrid Voice Search: tries Shazam (for playing songs) -> seamlessly falls back to Gemini 3 Flash Audio (for speech, singing, humming, lyrics)."""
    global voice_search_hits
    item = user_media_items.get(media_id)
    if not item or not message.from_user:
        return

    chat_id = message.chat.id
    user_id = message.from_user.id
    voice_search_hits += 1

    extra_tools_btn = [
        [InlineKeyboardButton(text="🛠 Media Tools (Trim / Slowed / Bass)", callback_data=f"mt_menu|{media_id}")]
    ]

    if not HAS_SHAZAMIO and not GEMINI_API_KEY:
        await message.reply(
            "🛠 <b>Voice Note</b>\n\n👇 ဒီအသံဖိုင်ကို ဘာပြောင်းချင်ပါသလဲ?",
            reply_markup=build_media_tools_menu(media_id, "voice"),
            parse_mode=ParseMode.HTML,
        )
        return

    status_msg = await message.reply("🎙 အသံကို နားထောင်ပြီး သီချင်းရှာနေပါတယ်...")
    prefix = f"vs_{chat_id}_{uuid.uuid4().hex[:6]}_"
    in_path = os.path.join(DOWNLOAD_DIR, f"{prefix}in.ogg")
    has_ffmpeg = shutil.which("ffmpeg") is not None

    try:
        async with extract_semaphore:
            tg_file = await bot.get_file(item["file_id"])
            await bot.download_file(tg_file.file_path, destination=in_path)

            dur_hint = int(item.get("duration") or 0)
            shazam_res = None

            # Step 1: Quick Shazam check (great when user holds mic near playing music)
            if HAS_SHAZAMIO and has_ffmpeg and dur_hint >= 3:
                sh_clip = os.path.join(DOWNLOAD_DIR, f"{prefix}sh.mp3")
                ok_sh, _ = await asyncio.to_thread(
                    _run_ffmpeg_sync,
                    ["ffmpeg", "-y", "-i", in_path, "-t", "12", "-vn", "-ac", "1", "-ar", "44100", "-c:a", "libmp3lame", "-b:a", "128k", "-threads", "1", sh_clip],
                    30,
                )
                if ok_sh and os.path.exists(sh_clip):
                    try:
                        raw_sh = await asyncio.wait_for(_recognize_shazam_clip(sh_clip), timeout=14)
                        track = (raw_sh or {}).get("track") if isinstance(raw_sh, dict) else None
                        if track and track.get("title"):
                            s_title = (track.get("title") or "").strip()
                            s_artist = (track.get("subtitle") or "").strip()
                            sq = f"{s_artist} - {s_title}" if s_artist else s_title
                            yt_m = await asyncio.to_thread(_search_youtube_sync, sq, 5)
                            if yt_m:
                                shazam_res = {
                                    "found": True,
                                    "title": s_title,
                                    "artist": s_artist,
                                    "search_query": sq,
                                    "source": "Shazam",
                                    "yt_results": yt_m,
                                }
                    except Exception as se:
                        print(f"[Voice Shazam skip -> AI fallback]: {se}")

            if shazam_res:
                await send_song_identification_results(
                    chat_id,
                    user_id,
                    status_msg.message_id,
                    shazam_res,
                    "🎙 <b>အသံဖြင့် သီချင်းတွေ့ပါပြီ!</b>",
                    extra_buttons=extra_tools_btn,
                )
                return

            # Step 2: Gemini 3 Flash Audio (handles spoken requests, singing, humming, covers, Burmese & English)
            if GEMINI_API_KEY:
                await safe_edit_text("🎙 အသံနဲ့ သီချင်းစာသားကို အသေးစိတ် ရှာဖွေနေပါတယ်...", chat_id, status_msg.message_id)
                ai_path = in_path
                ai_mime = "audio/ogg"

                # 75 စက္ကန့်အထိ အပြည့်ယူပြီး မိုက်ခရိုဖုန်း ဆူညံသံလျှော့ + အသံကြည်အောင် (44.1kHz 96k) ရှင်းပေးမည်
                if has_ffmpeg:
                    ai_clip = os.path.join(DOWNLOAD_DIR, f"{prefix}ai.mp3")
                    ff_cmd = [
                        "ffmpeg",
                        "-y",
                        "-i",
                        in_path,
                        "-t",
                        "75",
                        "-vn",
                        "-af",
                        "highpass=f=80,dynaudnorm=f=150:g=15",
                        "-ac",
                        "1",
                        "-ar",
                        "44100",
                        "-c:a",
                        "libmp3lame",
                        "-b:a",
                        "96k",
                        "-threads",
                        "1",
                        ai_clip,
                    ]
                    ok_ai, _ = await asyncio.to_thread(_run_ffmpeg_sync, ff_cmd, 35)
                    if ok_ai and os.path.exists(ai_clip) and os.path.getsize(ai_clip) <= 3.5 * 1024 * 1024:
                        ai_path = ai_clip
                        ai_mime = "audio/mp3"

                ai_res = await asyncio.to_thread(_identify_song_from_audio_sync, ai_path, ai_mime)
                await send_song_identification_results(
                    chat_id,
                    user_id,
                    status_msg.message_id,
                    ai_res,
                    "🎙 <b>အသံဖြင့် သီချင်းတွေ့ပါပြီ!</b>",
                    extra_buttons=extra_tools_btn,
                    not_found_msg="❌ ဒီအသံထဲက သီချင်းကို ရှာမတွေ့ပါ။ သီချင်းနာမည် (သို့) စာသား ၁–၂ ကြောင်း ရှင်းရှင်းလင်းလင်း ထပ်ပြော/ဆိုပြကြည့်ပါ။",
                )
                return

            await safe_edit_text(
                "❌ ဒီအသံထဲက သီချင်းကို ရှာမတွေ့ပါ။ သီချင်းနာမည် ရိုက်ပို့ပြီး ရှာနိုင်ပါတယ်။",
                chat_id,
                status_msg.message_id,
                reply_markup=InlineKeyboardMarkup(inline_keyboard=extra_tools_btn),
            )
    except Exception as e:
        print(f"[Voice Search Error]: {e}")
        err_msg = "❌ အသံဖတ်ရာတွင် အမှားဖြစ်သွားပါတယ်။ ပြန်စမ်းကြည့်ပါ။"
        if user_id in OWNER_IDS:
            err_msg += f"\n\n🛠 Owner Debug:\n<code>{html.escape(str(e)[:250])}</code>"
        await safe_edit_text(
            err_msg,
            chat_id,
            status_msg.message_id,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=extra_tools_btn),
            parse_mode=ParseMode.HTML,
        )
    finally:
        cleanup_temp_files(prefix)
        free_memory()


# ================= Artist / Singer Song Search (Paginated Catalog) =================
ARTIST_COMPILATION_KEYWORDS = (
    "nonstop",
    "non-stop",
    "non stop",
    "full album",
    "compilation",
    "mashup",
    "megamix",
    "mixtape",
    "interview",
    "အင်တာဗျူး",
    "collection",
    "စုစည်းမှု",
    "လက်ရွေးစင်",
    "1 hour",
    "2 hour",
    "all songs",
    "best songs of",
    "top 10",
    "top 20",
    "playlist",
)


def extract_artist_intent(text: str) -> str | None:
    """Detects natural queries like 'Bunny Phyoe သီချင်းများ', 'လေးဖြူ ရဲ့သီချင်းတွေ', 'အဆိုတော် G-Fatt', 'Taylor Swift songs'."""
    if not text:
        return None
    s = text.strip()
    if "\n" in s or len(s) > 85:
        return None

    # Prefix forms: "အဆိုတော် Bunny Phyoe", "singer Bunny Phyoe", "artist: Bunny Phyoe"
    m_pre = re.match(r"^(?:အဆိုတော်|artist|singer)\s*[:：\-]?\s*(.+)$", s, flags=re.IGNORECASE)
    if m_pre:
        cand = m_pre.group(1).strip()
        cand = re.sub(r"\s*(?:ရဲ့\s*)?(?:သီချင်းများ|သီချင်းတွေ|သီချင်းစုစည်းမှု|songs?)\s*$", "", cand, flags=re.IGNORECASE).strip()
        if 2 <= len(cand) <= 60:
            return cand

    # Suffix forms: "Bunny Phyoe သီချင်းများ", "Bunny Phyoe ရဲ့ သီချင်းတွေ", "G-Fatt top songs"
    m_suf = re.match(
        r"^(.+?)\s*(?:(?:ရဲ့\s*)?(?:သီချင်းများ|သီချင်းတွေ|သီချင်းအားလုံး)|(?:top|best|all|hit)?\s*songs)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_suf:
        cand = m_suf.group(1).strip(" -–—:")
        if 2 <= len(cand) <= 60 and len(cand.split()) <= 5:
            return cand

    return None


def _normalize_track_dedupe_key(title: str, artist_tokens: list[str]) -> str:
    t = (title or "").lower()
    # Remove bracketed tags like (Official MV), [Lyrics Video], (Audio)
    t = re.sub(r"[\(\[\{][^)\]\}]*[\)\]\}]", " ", t)
    t = re.sub(
        r"\b(?:official|music|video|audio|lyrics?|mv|hd|4k|hq|visualizer|live|cover|version|full|song|myanmar|burmese|ft|feat)\b",
        " ",
        t,
    )
    for tok in artist_tokens:
        if len(tok) >= 2:
            t = t.replace(tok, " ")
    t = re.sub(r"[^0-9a-z\u1000-\u109f]+", "", t)
    return t[:45]


def _score_artist_song_item(item: dict, artist_tokens: list[str]) -> int:
    title = (item.get("title") or "").lower()
    channel = (item.get("channel") or "").lower()
    combined = f"{title} {channel}"

    for junk in NON_MUSIC_JUNK_KEYWORDS:
        if junk in combined:
            return -150

    dur_s = _duration_str_to_seconds(item.get("duration") or "")
    score = 0

    # Individual songs are typically 1m - 10m; strongly penalize long compilations / nonstop mixes & tiny shorts
    if 60 <= dur_s <= 540:
        score += 24
    elif 540 < dur_s <= 720:
        score += 6
    elif dur_s > 720:
        score -= 70
    elif 0 < dur_s < 40:
        score -= 35

    for comp_kw in ARTIST_COMPILATION_KEYWORDS:
        if comp_kw in combined:
            score -= 45

    matched_tokens = 0
    for tok in artist_tokens:
        if len(tok) >= 2 and tok in combined:
            matched_tokens += 1
            score += 28
            if tok in channel:
                score += 10

    if artist_tokens and matched_tokens == 0:
        score -= 25

    for kw in MUSIC_POSITIVE_KEYWORDS:
        if kw in combined:
            score += 10

    return score


def _search_artist_songs_sync(artist_name: str, max_items: int = 24) -> dict | None:
    clean_artist = re.sub(r"\s+", " ", artist_name.strip())[:70]
    if len(clean_artist) < 2:
        return None

    artist_tokens = [
        t.lower()
        for t in re.split(r"[\s\-–—,&/|()]+", clean_artist)
        if len(t.strip()) >= 2
    ]

    queries = [
        f"{clean_artist} official song",
        f"{clean_artist} lyrics audio",
    ]

    batches: list[list[dict]] = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(_search_youtube_sync, q, 14) for q in queries]
        for fut in futs:
            try:
                batches.append(fut.result(timeout=18) or [])
            except Exception:
                batches.append([])

    # Fallback plain query if parallel music queries came back sparse
    total_raw = sum(len(b) for b in batches)
    if total_raw < 5:
        batches.append(_search_youtube_sync(clean_artist, max_results=14))

    seen_urls: dict[str, tuple[int, dict]] = {}
    for idx_q, items in enumerate(batches):
        for rank_i, item in enumerate(items):
            u = item.get("url") or ""
            if not u:
                continue
            sc = _score_artist_song_item(item, artist_tokens)
            sc += max(0, (2 - idx_q) * 4) + max(0, (8 - rank_i))
            if u in seen_urls:
                prev_sc, prev_item = seen_urls[u]
                seen_urls[u] = (max(prev_sc, sc) + 18, prev_item)
            else:
                seen_urls[u] = (sc, item)

    if not seen_urls:
        return None

    ranked = sorted(seen_urls.values(), key=lambda x: x[0], reverse=True)
    # Deduplicate duplicate uploads of the exact same song while keeping the highest-scored version
    picked: list[dict] = []
    seen_song_keys: set[str] = set()

    for sc, item in ranked:
        if sc <= -50:
            continue
        dkey = _normalize_track_dedupe_key(item.get("title") or "", artist_tokens)
        if dkey and len(dkey) >= 3 and dkey in seen_song_keys:
            continue
        if dkey and len(dkey) >= 3:
            seen_song_keys.add(dkey)
        picked.append(item)
        if len(picked) >= max_items:
            break

    if not picked:
        picked = [it for _, it in ranked[:max_items]]

    return {
        "artist": clean_artist,
        "entries": picked,
    }


def render_artist_page(art_key: str, page: int = 0) -> tuple[str, InlineKeyboardMarkup] | tuple[None, None]:
    data = user_artist_lists.get(art_key)
    if not data:
        return None, None

    entries = data["entries"]
    per_page = 8
    total_pages = max(1, (len(entries) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    start = page * per_page
    chunk = entries[start : start + per_page]

    lines = [
        f"🎤 <b>အဆိုတော်:</b> {html.escape(data['artist'])}",
        f"📄 စာမျက်နှာ {page + 1}/{total_pages} (သီချင်း {len(entries)} ပုဒ်)\n",
    ]
    buttons = []
    for offset, item in enumerate(chunk):
        idx = start + offset
        dur_p = f" [{item['duration']}]" if item.get("duration") else ""
        ch_p = f" • {html.escape(item['channel'][:22])}" if item.get("channel") else ""
        lines.append(f"<b>{idx + 1}.</b> {html.escape(item['title'][:65])}{dur_p}{ch_p}")
        btn_lbl = f"{idx + 1}. {item['title'][:36]}{'…' if len(item['title']) > 36 else ''}{dur_p}"
        buttons.append([InlineKeyboardButton(text=btn_lbl, callback_data=f"art_pick|{art_key}|{idx}|{page}")])

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️ ရှေ့", callback_data=f"art_page|{art_key}|{page - 1}"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton(text="နောက် ▶️", callback_data=f"art_page|{art_key}|{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([InlineKeyboardButton(text="❌ ပိတ်မယ်", callback_data="close_msg")])
    lines.append("\n👇 ဒေါင်းချင်တဲ့ သီချင်းကို နှိပ်ရွေးပါ:")
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


async def handle_artist_search(message: Message, artist_name: str, edit_msg_id: int | None = None):
    global artist_search_hits
    clean_artist = artist_name.strip()
    if len(clean_artist) < 2:
        await message.reply("⚠️ ရှာချင်တဲ့ အဆိုတော်နာမည်ကို အနည်းဆုံး စာလုံး ၂ လုံး ရိုက်ပို့ပေးပါ။")
        return

    artist_search_hits += 1
    if edit_msg_id:
        status_msg_id = edit_msg_id
        await safe_edit_text(
            f"🎤 <b>{html.escape(clean_artist[:70])}</b> ရဲ့ သီချင်းများကို ရှာဖွေနေပါတယ်...",
            message.chat.id,
            status_msg_id,
            parse_mode=ParseMode.HTML,
        )
    else:
        sm = await message.reply(
            f"🎤 <b>{html.escape(clean_artist[:70])}</b> ရဲ့ သီချင်းများကို ရှာဖွေနေပါတယ်...",
            parse_mode=ParseMode.HTML,
        )
        status_msg_id = sm.message_id

    async with extract_semaphore:
        art_data = await asyncio.to_thread(_search_artist_songs_sync, clean_artist, 24)

    if not art_data or not art_data.get("entries"):
        await safe_edit_text(
            f"❌ <b>{html.escape(clean_artist[:70])}</b> ရဲ့ သီချင်းများ ရှာမတွေ့ပါ။ အဆိုတော်နာမည် စာလုံးပေါင်း ပြန်စစ်ကြည့်ပါ။",
            message.chat.id,
            status_msg_id,
            parse_mode=ParseMode.HTML,
        )
        return

    if len(user_artist_lists) >= 150:
        user_artist_lists.pop(next(iter(user_artist_lists)), None)
    art_key = uuid.uuid4().hex[:8]
    user_artist_lists[art_key] = art_data

    text_out, markup = render_artist_page(art_key, 0)
    await safe_edit_text(
        text_out,
        message.chat.id,
        status_msg_id,
        reply_markup=markup,
        parse_mode=ParseMode.HTML,
    )


# ================= Full Song Lyrics Extraction (LRCLIB + YT Subs/Desc + Audio) =================
DESCRIPTION_CREDIT_PATTERNS = (
    "http://",
    "https://",
    "www.",
    "youtu.be",
    "youtube.com",
    "facebook.com",
    "instagram.com",
    "tiktok.com",
    "spotify.com",
    "t.me/",
    "subscribe",
    "follow us",
    "copyright",
    "all rights reserved",
    "provided to youtube",
    "auto-generated by youtube",
    "released on:",
    "composer:",
    "lyricist:",
    "vocal:",
    "vocals:",
    "director:",
    "directed by",
    "edited by",
    "produced by",
    "mixing",
    "mastering",
    "music video by",
    "official music video",
    "stream / download",
    "listen on",
    "©",
    "℗",
)


def extract_full_lyrics_intent(text: str) -> str | None:
    """Detects natural queries asking FOR song lyrics: 'အစားထိုး စာသား', 'Just Call By Name lyrics', 'စာသား: အစားထိုး'."""
    if not text:
        return None
    s = text.strip()
    if "\n" in s or len(s) > 90:
        return None

    # Prefix forms: "သီချင်းစာသား: အစားထိုး", "စာသား အစားထိုး", "lyrics: Just Call By Name"
    m_pre = re.match(
        r"^(?:သီချင်းစာသား|စာသား|full\s+lyrics|song\s+lyrics|lyrics)\s*[:：\-]?\s+(.+)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_pre:
        cand = m_pre.group(1).strip(" -–—:?")
        if 2 <= len(cand) <= 75:
            return cand

    # Suffix forms: strip longest matching Burmese/English lyrics suffix cleanly
    suffix_patterns = (
        r"\s*(?:ရဲ့\s*)?သီချင်းစာသား(?:အပြည့်(?:အစုံ)?|များ|တွေ|ရှာပေး|ပေးပါ)?$",
        r"\s*(?:ရဲ့\s*)?စာသား(?:အပြည့်(?:အစုံ)?|ရှာပေး|ပေးပါ)?$",
        r"\s+(?:full\s+|song\s+)?lyrics$",
    )
    for pat in suffix_patterns:
        m = re.search(pat, s, flags=re.IGNORECASE)
        if m:
            cand = s[:m.start()].strip(" -–—:?")
            if 2 <= len(cand) <= 75 and len(cand.split()) <= 7:
                return cand

    return None


def _strip_lrc_timestamps(synced: str) -> str:
    if not synced:
        return ""
    out_lines = []
    for ln in synced.splitlines():
        clean_ln = re.sub(r"\[(?:\d{1,2}:)?\d{1,2}:\d{2}(?:[.,]\d{1,3})?\]", "", ln).strip()
        if clean_ln:
            out_lines.append(clean_ln)
    return "\n".join(out_lines).strip()


def _clean_lyrics_text_output(raw: str) -> str:
    if not raw:
        return ""
    txt = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    txt = re.sub(r"^```[a-zA-Z]*\s*", "", txt)
    txt = re.sub(r"\s*```$", "", txt)
    txt = re.sub(r"^(?:lyrics|သီချင်းစာသား)\s*[:：\-]*\s*\n+", "", txt, flags=re.IGNORECASE)
    lines = [ln.rstrip() for ln in txt.splitlines()]
    cleaned_lines: list[str] = []
    blank_streak = 0
    for raw_ln in lines:
        ln = raw_ln.strip()
        if not ln:
            blank_streak += 1
            if blank_streak <= 1 and cleaned_lines:
                cleaned_lines.append("")
            continue
        # Drop stray hashtag-only or watermark lines that might leak from fan videos
        if ln.startswith("#") and len(re.findall(r"#\S+", ln)) >= 1 and len(re.sub(r"#\S+", "", ln).strip()) < 4:
            continue
        # Remove decorative karaoke pause ellipses (.. / ... / …) mid-word or at edges
        ln = re.sub(r"(?:…|\.{2,})", "", ln)
        ln = re.sub(r"\s{2,}", " ", ln).strip(" \t•·~–—")
        if not ln:
            continue
        blank_streak = 0
        cleaned_lines.append(ln)
    while cleaned_lines and not cleaned_lines[-1]:
        cleaned_lines.pop()
    return "\n".join(cleaned_lines).strip()


def _normalize_allcaps_lyrics(text: str) -> str:
    """Converts screaming ALL-CAPS fan-video lyrics into clean natural sentence case while keeping I/I'm/I'll/I've/I'd capitalized."""
    if not text:
        return ""
    latin_letters = [ch for ch in text if "A" <= ch <= "Z" or "a" <= ch <= "z"]
    if len(latin_letters) < 40:
        return text
    upper_ratio = sum(1 for ch in latin_letters if "A" <= ch <= "Z") / len(latin_letters)
    if upper_ratio < 0.82:
        return text

    out_lines: list[str] = []
    for raw_ln in text.splitlines():
        ln = raw_ln.strip()
        if not ln:
            out_lines.append("")
            continue
        low = ln.lower()
        # Capitalize first alphabetical character in the line
        low = re.sub(r'^([^a-zA-Z]*)([a-z])', lambda m: m.group(1) + m.group(2).upper(), low)
        # Capitalize standalone pronoun I and contractions (I'm, I'll, I've, I'd)
        low = re.sub(r"\bi(?='(?:m|ll|ve|d)\b|\b)", "I", low)
        # Capitalize letter right after opening quote or sentence-ending punctuation
        low = re.sub(r'([.!?]\s+|["“]\s*)([a-z])', lambda m: m.group(1) + m.group(2).upper(), low)
        out_lines.append(low)
    return "\n".join(out_lines)


def _fetch_lrclib_full_lyrics_sync(query: str, title_hint: str = "") -> dict | None:
    raw_q = (query or "").strip()
    clean_q = re.sub(r"[\(\[\{][^)\]\}]*[\)\]\}]", " ", raw_q)
    clean_q = re.sub(
        r"\b(?:official|music|video|audio|lyrics?|mv|hd|4k|hq|visualizer|full|song|taylors?\s+version)\b",
        " ",
        clean_q,
        flags=re.IGNORECASE,
    )
    clean_q = re.sub(r"\s+", " ", clean_q).strip(" -–—|")[:120]
    if len(clean_q) < 2:
        return None

    # Build ordered LRCLIB queries: exact cleaned, space-joined (without dash), and split Artist + Track if "Artist - Title"
    param_attempts: list[dict] = []
    if " - " in clean_q:
        p_left, p_right = [x.strip() for x in clean_q.split(" - ", 1)]
        if len(p_left) >= 2 and len(p_right) >= 2:
            param_attempts.append({"track_name": p_right[:80], "artist_name": p_left[:80]})
            param_attempts.append({"track_name": p_left[:80], "artist_name": p_right[:80]})
        param_attempts.append({"q": f"{p_left} {p_right}"[:120]})
    else:
        param_attempts.append({"q": clean_q})

    ref_blob = re.sub(
        r"\b(?:official|music|video|audio|lyrics?|mv|hd|4k|hq|visualizer|full|song)\b",
        " ",
        (title_hint or clean_q),
        flags=re.IGNORECASE,
    )
    ref_tokens = [
        t.lower()
        for t in re.split(r"[\s\-–—,&/|()\[\]'\"]+", ref_blob)
        if len(t.strip()) >= 2
    ]

    yt_proxy, _ = get_youtube_proxy(auto_start=False)
    proxy_chain = [None, {"http": yt_proxy, "https": yt_proxy}] if yt_proxy else [None]

    best_item = None
    best_score = -1

    for params in param_attempts[:3]:
        arr = None
        for px in proxy_chain:
            try:
                r = requests.get(
                    "https://lrclib.net/api/search",
                    params=params,
                    headers=BROWSER_HEADERS,
                    proxies=px,
                    timeout=9,
                )
                if r.status_code == 200:
                    data = r.json()
                    if isinstance(data, list):
                        arr = data
                        break
            except Exception as e:
                print(f"[LRCLIB Full Lyrics Error px={bool(px)}]: {e}")
        if not arr:
            continue

        for item in arr[:10]:
            if not isinstance(item, dict):
                continue
            plain = (item.get("plainLyrics") or "").strip()
            synced = (item.get("syncedLyrics") or "").strip()
            lyr = plain or _strip_lrc_timestamps(synced)
            if len(lyr) < 100 or len([ln for ln in lyr.splitlines() if ln.strip()]) < 5:
                continue

            t_name = str(item.get("trackName") or "").strip()
            a_name = str(item.get("artistName") or "").strip()
            blob = f"{t_name} {a_name}".lower()

            matches = sum(1 for tok in ref_tokens if tok in blob)
            if ref_tokens and matches == 0:
                continue

            sc = matches * 25 + (12 if plain else 6)
            if t_name.lower() == clean_q.lower():
                sc += 35
            if "track_name" in params and t_name.lower() == params["track_name"].lower():
                sc += 40
            if "artist_name" in params and params["artist_name"].lower() in a_name.lower():
                sc += 35
            # Prefer properly stanza-formatted lyrics over wall-of-text
            if "\n\n" in lyr:
                sc += 8
            if sc > best_score:
                best_score = sc
                best_item = {
                    "title": t_name,
                    "artist": a_name,
                    "lyrics": _clean_lyrics_text_output(lyr),
                    "source": "database",
                }
        if best_item and best_score >= 60:
            break

    return best_item


def _extract_lyrics_from_description(desc: str) -> str | None:
    if not desc or len(desc.strip()) < 160:
        return None

    text = desc.replace("\r\n", "\n").replace("\r", "\n")

    m_start = re.search(r"(?:^|\n)[\s\[\(🎵🎶📜✨*_-]*(?:lyrics|song\s+lyrics|သီချင်းစာသား|စာသား)[\]\)\s:：\-—=*]*\n", text, flags=re.IGNORECASE)
    if m_start:
        text = text[m_start.end():]

    kept: list[str] = []
    skipped_credit_streak = 0
    for raw_ln in text.splitlines():
        ln = raw_ln.strip()
        if not ln:
            if kept and kept[-1] != "":
                kept.append("")
            continue

        low = ln.lower()
        is_hashtag_line = ln.startswith("#") or len(re.findall(r"#\S+", ln)) >= 2
        is_credit_line = any(p in low for p in DESCRIPTION_CREDIT_PATTERNS) or bool(
            re.match(r"^(?:[\w\s]{2,20})\s*[:：]\s*\S+", ln) and not re.search(r"[\u1000-\u109f]", ln.split(":")[0])
        )
        is_timestamp_toc = bool(re.match(r"^\d{1,2}:\d{2}(?::\d{2})?\s+\S+", ln))

        if is_hashtag_line or is_credit_line or is_timestamp_toc:
            skipped_credit_streak += 1
            non_empty_kept = [x for x in kept if x]
            if len(non_empty_kept) >= 10 and skipped_credit_streak >= 2:
                break
            continue

        skipped_credit_streak = 0
        if len(ln) > 130:
            continue
        kept.append(ln)

    cleaned = _clean_lyrics_text_output("\n".join(kept))
    non_empty = [x for x in cleaned.splitlines() if x.strip()]
    if len(non_empty) < 8 or len(cleaned) < 160:
        return None

    avg_len = sum(len(x) for x in non_empty) / len(non_empty)
    if avg_len > 95:
        return None
    return _normalize_allcaps_lyrics(cleaned)


def _parse_subtitle_payload(raw_text: str, ext: str) -> str | None:
    """Parses YouTube json3 / vtt / srv1 subtitles and STRICTLY sorts cues chronologically by timestamp so reversed caption files never output upside down."""
    if not raw_text:
        return None
    lines_out: list[str] = []

    if ext == "json3":
        try:
            obj = json.loads(raw_text)
            timed_rows: list[tuple[int, int, str]] = []
            for idx, ev in enumerate(obj.get("events") or []):
                if not isinstance(ev, dict):
                    continue
                segs = ev.get("segs") or []
                piece = "".join(str(s.get("utf8") or "") for s in segs).replace("\n", " ").strip()
                piece = re.sub(r"\s+", " ", piece).strip()
                if piece and piece != "[Music]" and not re.fullmatch(r"\[.*?\]", piece):
                    t_ms = int(ev.get("tStartMs") or 0)
                    timed_rows.append((t_ms, idx, piece))
            timed_rows.sort(key=lambda r: (r[0], r[1]))
            lines_out = [r[2] for r in timed_rows]
        except Exception:
            return None
    elif ext == "srv1" or "<text " in raw_text[:400]:
        try:
            timed_xml: list[tuple[float, int, str]] = []
            for idx, m in enumerate(re.finditer(r'<text\b[^>]*?start=["\']([\d.]+)["\'][^>]*>(.*?)</text>', raw_text, flags=re.IGNORECASE | re.DOTALL)):
                start_s = float(m.group(1))
                body = re.sub(r"<[^>]+>", "", m.group(2))
                body = html.unescape(body).replace("\n", " ").strip()
                body = re.sub(r"\s+", " ", body)
                if body and not re.fullmatch(r"\[.*?\]", body):
                    timed_xml.append((start_s, idx, body))
            timed_xml.sort(key=lambda r: (r[0], r[1]))
            lines_out = [r[2] for r in timed_xml]
        except Exception:
            lines_out = []
    else:
        # WebVTT / SRT cue parser with chronological timestamp sorting
        timed_cues: list[tuple[float, int, list[str]]] = []
        cur_start: float | None = None
        cur_lines: list[str] = []
        cue_idx = 0

        def _flush_cue():
            nonlocal cur_start, cur_lines, cue_idx
            if cur_lines:
                timed_cues.append((cur_start if cur_start is not None else float(cue_idx), cue_idx, list(cur_lines)))
                cue_idx += 1
            cur_lines = []
            cur_start = None

        for raw_ln in raw_text.splitlines():
            ln = raw_ln.strip()
            if not ln:
                _flush_cue()
                continue
            if ln.startswith(("WEBVTT", "Kind:", "Language:", "NOTE")):
                continue
            if "-->" in ln:
                _flush_cue()
                left_ts = ln.split("-->", 1)[0].strip().replace(",", ".")
                parsed_ts = parse_timestamp_seconds(left_ts)
                cur_start = parsed_ts if parsed_ts is not None else float(cue_idx)
                continue
            if ln.isdigit() and cur_start is None:
                continue
            ln = re.sub(r"<[^>]+>", "", ln)
            ln = html.unescape(ln).strip()
            if ln and not re.fullmatch(r"\[.*?\]", ln):
                cur_lines.append(ln)
        _flush_cue()

        timed_cues.sort(key=lambda c: (c[0], c[1]))
        for _, _, cue_lns in timed_cues:
            lines_out.extend(cue_lns)

    deduped: list[str] = []
    for ln in lines_out:
        if not deduped or deduped[-1].lower() != ln.lower():
            deduped.append(ln)

    cleaned = _clean_lyrics_text_output("\n".join(deduped))
    non_empty = [x for x in cleaned.splitlines() if x.strip()]
    if len(non_empty) < 6 or len(cleaned) < 120:
        return None
    return _normalize_allcaps_lyrics(cleaned)

def _fetch_youtube_info_and_lyrics_sync(url: str) -> tuple[dict | None, str | None, str]:
    """Extracts YT metadata + checks description & manual subtitles for full lyrics. Returns (info, lyrics_or_none, source_tag)."""
    yt_proxy, _ = get_youtube_proxy(auto_start=True)
    cookie_lines, _ = load_cookie_lines()
    tmp_cookie = os.path.join(DOWNLOAD_DIR, f"lyrmeta_{uuid.uuid4().hex[:6]}.txt")
    cookie_path = write_temp_cookie_file(tmp_cookie, cookie_lines) if cookie_lines else None
    js_rt = get_yt_js_runtimes()

    info = None
    try:
        attempts = [(yt_proxy, True), (yt_proxy, False), (None, False)] if yt_proxy else [(None, True), (None, False)]
        for proxy, use_ck in attempts:
            opts = {
                "quiet": True,
                "no_warnings": True,
                "skip_download": True,
                "noplaylist": True,
                "writesubtitles": False,
                "socket_timeout": 12,
            }
            if js_rt:
                opts["js_runtimes"] = js_rt
                opts["remote_components"] = {"ejs:github"}
            if proxy:
                opts["proxy"] = proxy
            else:
                opts["source_address"] = "0.0.0.0"
            if use_ck and cookie_path:
                opts["cookiefile"] = cookie_path
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                    if info:
                        break
            except Exception as e:
                print(f"[YT Lyrics Meta proxy={bool(proxy)} ck={use_ck}]: {e}")
    finally:
        if os.path.exists(tmp_cookie):
            try:
                os.remove(tmp_cookie)
            except Exception:
                pass
        free_memory()

    if not isinstance(info, dict):
        return None, None, ""

    # 1) Check manual subtitles first
    subs = info.get("subtitles") or {}
    if isinstance(subs, dict) and subs:
        preferred_langs = ["my", "my-MM", "en", "en-US", "en-GB"]
        ordered_langs = [lg for lg in preferred_langs if lg in subs] + [lg for lg in subs if lg not in preferred_langs]
        proxies_req = {"http": yt_proxy, "https": yt_proxy} if yt_proxy else None
        for lg in ordered_langs[:4]:
            tracks = subs.get(lg) or []
            picked_track = None
            for ext_pref in ("json3", "vtt", "srv1"):
                for tr in tracks:
                    if isinstance(tr, dict) and tr.get("ext") == ext_pref and tr.get("url"):
                        picked_track = tr
                        break
                if picked_track:
                    break
            if not picked_track:
                continue
            try:
                sr = requests.get(picked_track["url"], headers=BROWSER_HEADERS, proxies=proxies_req, timeout=10)
                if sr.status_code == 200 and sr.text:
                    parsed_sub = _parse_subtitle_payload(sr.text, picked_track.get("ext", "vtt"))
                    if parsed_sub:
                        return info, parsed_sub, "subtitles"
            except Exception:
                pass

    # 2) Check video description for embedded full lyrics
    desc = str(info.get("description") or "")
    desc_lyrics = _extract_lyrics_from_description(desc)
    if desc_lyrics:
        return info, desc_lyrics, "description"

    return info, None, ""


def _is_lyric_video_title(title: str) -> bool:
    low = (title or "").lower()
    return any(k in low for k in ("lyric", "lyrics", "စာသား", "karaoke", "စာတန်း"))


def _fetch_youtube_comment_lyrics_sync(url: str) -> str | None:
    """Checks top/pinned comments on a YouTube video for human-posted full song lyrics."""
    yt_proxy, _ = get_youtube_proxy(auto_start=True)
    js_rt = get_yt_js_runtimes()
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "getcomments": True,
        "socket_timeout": 10,
        "extractor_args": {
            "youtube": {
                "max_comments": ["8", "8", "0", "0"],
                "comment_sort": ["top"],
            }
        },
    }
    if js_rt:
        opts["js_runtimes"] = js_rt
    if yt_proxy:
        opts["proxy"] = yt_proxy
    else:
        opts["source_address"] = "0.0.0.0"

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            comments = (info or {}).get("comments") or []
            for cm in comments[:8]:
                if not isinstance(cm, dict):
                    continue
                body = str(cm.get("text") or "").strip()
                if len(body) < 160:
                    continue
                extracted = _extract_lyrics_from_description(body)
                if extracted:
                    return extracted
    except Exception as e:
        print(f"[YT Comment Lyrics Skip]: {e}")
    finally:
        free_memory()
    return None


_BAD_MY_COMBO_RE = re.compile(
    r"(?:ါံ|ံါ|့့|််|ုူ|ူု|ိီ|ီိ|ျြ|ြျ|းး|ံ့ံ|ေေ|ြြ|ျျ|ွွ|ှှ)"
)


def _burmese_norm_key(line: str) -> str:
    if not line:
        return ""
    s = re.sub(r"(?:…|\.{2,})", "", line.lower())
    return re.sub(r"[^0-9a-z\u1000-\u109f]+", "", s)


def _burmese_line_quality_score(line: str) -> float:
    if not line:
        return -10.0
    score = 0.0
    bad_combos = len(_BAD_MY_COMBO_RE.findall(line))
    score -= bad_combos * 6.0
    # Penalize stray ellipses or weird isolated combining marks
    score -= len(re.findall(r"(?:…|\.{2,})", line)) * 2.5
    if re.match(r"^[\u102b-\u103e]", line.strip()):
        score -= 4.0
    # Slight bonus for clean balanced Burmese word spacing
    spaces = line.count(" ")
    if 1 <= spaces <= 6:
        score += 1.0
    return score


def _fuzzy_line_match(a: str, b: str) -> float:
    na = _burmese_norm_key(a)
    nb = _burmese_norm_key(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    short_l = min(len(na), len(nb))
    long_l = max(len(na), len(nb))
    if short_l / long_l < 0.48:
        return 0.0
    import difflib
    return difflib.SequenceMatcher(None, na, nb).ratio()


def _trim_part_overlap_py(part_texts: list[str]) -> list[str]:
    """Deterministically trims fuzzy overlapping tail<->head windows across consecutive OCR batches (including 2-line vs 1-merged-line splits)."""
    if len(part_texts) <= 1:
        return part_texts

    merged_blocks: list[list[str]] = [part_texts[0].splitlines()]

    for nxt_txt in part_texts[1:]:
        prev_lines_raw = merged_blocks[-1]
        prev_ne_idx = [idx for idx, ln in enumerate(prev_lines_raw) if ln.strip()]
        prev_ne = [prev_lines_raw[idx].strip() for idx in prev_ne_idx]

        nxt_lines_raw = nxt_txt.splitlines()
        nxt_ne_idx = [idx for idx, ln in enumerate(nxt_lines_raw) if ln.strip()]
        nxt_ne = [nxt_lines_raw[idx].strip() for idx in nxt_ne_idx]

        if not prev_ne or not nxt_ne:
            merged_blocks.append(nxt_lines_raw)
            continue

        # Pass 1: Line-by-line k x k overlap (up to 10 lines), allowing 0 or 1 stray trailing fade line
        best_match = None  # (k, shift_prev, avg_ratio)
        max_k = min(10, len(prev_ne), len(nxt_ne))
        for k in range(max_k, 0, -1):
            for shift_prev in (0, 1):
                if k + shift_prev > len(prev_ne):
                    continue
                tail_slice = prev_ne[len(prev_ne) - k - shift_prev : len(prev_ne) - shift_prev]
                head_slice = nxt_ne[:k]
                ratios = [_fuzzy_line_match(a, b) for a, b in zip(tail_slice, head_slice)]
                avg_r = sum(ratios) / k
                min_r = min(ratios)
                if k == 1:
                    matched = avg_r >= 0.80
                elif k == 2:
                    matched = avg_r >= 0.72 and min_r >= 0.56
                else:
                    matched = avg_r >= 0.68 and min_r >= 0.48
                if matched:
                    best_match = (k, shift_prev, avg_r)
                    break
            if best_match:
                break

        if best_match:
            k, shift_prev, _ = best_match
            for offset in range(k):
                prev_raw_pos = prev_ne_idx[len(prev_ne) - k - shift_prev + offset]
                nxt_line = nxt_ne[offset]
                if (_burmese_line_quality_score(nxt_line) - _burmese_line_quality_score(prev_lines_raw[prev_raw_pos])) >= 1.5:
                    prev_lines_raw[prev_raw_pos] = nxt_line
            if shift_prev == 1:
                stray_pos = prev_ne_idx[-1]
                prev_lines_raw[stray_pos] = ""
            cut_raw_after = nxt_ne_idx[k - 1] + 1
            nxt_trimmed = nxt_lines_raw[cut_raw_after:]
            while nxt_trimmed and not nxt_trimmed[0].strip():
                nxt_trimmed.pop(0)
            if nxt_trimmed:
                merged_blocks.append(nxt_trimmed)
            continue

        # Pass 2: Split/merged line-count mismatch at boundary (e.g., 2 lines at end of Part N vs 1 merged line at start of Part N+1)
        joined_match = None  # (a_cnt, b_cnt, ratio)
        for a_cnt in (3, 2, 1):
            for b_cnt in (3, 2, 1):
                if a_cnt == b_cnt or a_cnt > len(prev_ne) or b_cnt > len(nxt_ne):
                    continue
                tail_joined = " ".join(prev_ne[-a_cnt:])
                head_joined = " ".join(nxt_ne[:b_cnt])
                r = _fuzzy_line_match(tail_joined, head_joined)
                if r >= 0.74:
                    if joined_match is None or (a_cnt + b_cnt, r) > (joined_match[0] + joined_match[1], joined_match[2]):
                        joined_match = (a_cnt, b_cnt, r)

        if joined_match:
            _, b_cnt, _ = joined_match
            cut_raw_after = nxt_ne_idx[b_cnt - 1] + 1
            nxt_trimmed = nxt_lines_raw[cut_raw_after:]
            while nxt_trimmed and not nxt_trimmed[0].strip():
                nxt_trimmed.pop(0)
            if nxt_trimmed:
                merged_blocks.append(nxt_trimmed)
        else:
            merged_blocks.append(nxt_lines_raw)

    return ["\n".join(blk).strip() for blk in merged_blocks if any(ln.strip() for ln in blk)]


def _dedupe_adjacent_ocr_ghosts_py(lyrics_text: str) -> str:
    """Removes stray adjacent 2-line vs 1-merged-line OCR boundary ghosts while keeping genuine repeated choruses."""
    if not lyrics_text:
        return ""
    raw_lines = lyrics_text.splitlines()
    ne_indices = [i for i, ln in enumerate(raw_lines) if ln.strip()]
    if len(ne_indices) < 3:
        return lyrics_text

    drop_raw_indices: set[int] = set()
    pos = 0
    while pos < len(ne_indices):
        idx0 = ne_indices[pos]
        if idx0 in drop_raw_indices:
            pos += 1
            continue

        # Case A: [line0, line1] followed immediately by merged [line2]
        if pos + 2 < len(ne_indices):
            idx1, idx2 = ne_indices[pos + 1], ne_indices[pos + 2]
            l0, l1, l2 = raw_lines[idx0].strip(), raw_lines[idx1].strip(), raw_lines[idx2].strip()
            if _fuzzy_line_match(f"{l0} {l1}", l2) >= 0.76:
                if _burmese_line_quality_score(f"{l0} {l1}") >= _burmese_line_quality_score(l2) - 2.0:
                    drop_raw_indices.add(idx2)
                else:
                    drop_raw_indices.add(idx0)
                    drop_raw_indices.add(idx1)
                pos += 3
                continue

            # Case B: merged [line0] followed immediately by split [line1, line2]
            if _fuzzy_line_match(l0, f"{l1} {l2}") >= 0.76:
                if _burmese_line_quality_score(f"{l1} {l2}") >= _burmese_line_quality_score(l0) - 2.0:
                    drop_raw_indices.add(idx0)
                else:
                    drop_raw_indices.add(idx1)
                    drop_raw_indices.add(idx2)
                pos += 3
                continue

        pos += 1

    if not drop_raw_indices:
        return lyrics_text

    kept = [ln for i, ln in enumerate(raw_lines) if i not in drop_raw_indices]
    return _clean_lyrics_text_output("\n".join(kept))


def _ocr_lyric_frame_batch_sync(
    batch_idx: int,
    total_batches: int,
    frames_b64: list[str],
    song_hint: str = "",
) -> tuple[str | None, str]:
    hint_line = f"Song title: {song_hint[:100]}\n" if song_hint else ""
    prompt = (
        f"{hint_line}"
        f"You are given {len(frames_b64)} sequential full-resolution frames from Part {batch_idx + 1} of {total_batches} of a Lyrics Video.\n"
        "Task: Transcribe EVERY SINGLE lyric line printed on screen in these frames, in exact chronological order from frame 1 to the last frame.\n"
        "Strict OCR rules:\n"
        "1. Read EVERY Myanmar (Burmese) and/or English character printed on screen with extreme precision — inspect stylized/curved Burmese fonts carefully (especially န vs ခ/ဆ, နုနု vs ခုန, ဒွိဟ vs ဒို့, ဟာ vs တာ, ခံ vs ပဲ, ကြိတ် vs ကြိုတ်, and vowels ိ/ီ, ု/ူ, ဲ, ံ, ့, း, ွ, ြ, ျ).\n"
        "2. Put ONE clean musical phrase per line (do NOT merge two separate clauses/lines onto a single long line even if they appear together on the same screen).\n"
        "3. Copy the exact words shown on screen — do NOT skip any line, do NOT paraphrase, and do NOT invent lines not shown on screen.\n"
        "4. When the exact same lyric line stays visible across consecutive frames, write it ONCE.\n"
        "5. If a line is partially faded in on one frame and complete on the next frame, output the complete line once.\n"
        "6. Ignore song title cards, singer/composer credits, channel watermarks, @handles, hashtags, links, subscribe text, and ALL ellipses (.. / ... / …).\n"
        "7. Do NOT put blank lines after every 1–2 lines; output continuous lines and use a blank line ONLY between major sections/stanzas.\n"
        "8. Output ONLY the raw lyric lines seen in this part — NO intro, NO commentary, NO markdown, NO frame numbers.\n"
        "9. If NONE of these frames show readable song lyrics (e.g. instrumental intro/outro or normal MV with no text), output ONLY: NO_ONSCREEN_LYRICS"
    )
    parsed, dbg = _call_gemini_generate_sync(
        prompt,
        images_b64=frames_b64,
        mime_type="image/jpeg",
        use_search=False,
        as_json=False,
        max_tokens=4096,
        thinking_budget=768,
        timeout=70,
    )
    if not isinstance(parsed, dict):
        return None, dbg
    txt = str(parsed.get("text") or parsed.get("raw_text") or "").strip()
    if not txt or "NO_ONSCREEN_LYRICS" in txt.upper():
        return None, f"{dbg} (empty part {batch_idx + 1})"
    cleaned = _clean_lyrics_text_output(txt)
    if len(cleaned) < 10:
        return None, f"{dbg} (short part {batch_idx + 1})"
    return cleaned, dbg


def _stitch_lyric_chunks_sync(part_texts: list[str], song_hint: str = "") -> tuple[str | None, str]:
    """Deterministically trims fuzzy boundary overlaps (incl. split/merged lines), stitches with majority-vote cross-chorus unification & clean stanza grouping."""
    if not part_texts:
        return None, "no parts"

    deduped_parts = _trim_part_overlap_py(part_texts)
    if not deduped_parts:
        deduped_parts = part_texts

    labeled_parts = "\n\n".join(
        f"=== PART {i + 1} ===\n{txt}" for i, txt in enumerate(deduped_parts)
    )
    hint_line = f"Song title: {song_hint[:100]}\n" if song_hint else ""
    prompt = (
        f"{hint_line}"
        "Below are chronological OCR transcripts of consecutive segments of a Lyrics Video from start to finish.\n"
        "Task: Merge ALL parts into ONE complete, publication-clean, 100% faithful full-song lyrics sheet.\n"
        "Strict rules:\n"
        "1. KEEP EVERY SINGLE SECTION (Verse 1, Pre-Chorus, Chorus 1, Verse 2, Chorus 2, Chorus 3, Bridge, Outro) from Part 1 through the very last part — NEVER omit, shorten, or summarize ANY section.\n"
        "2. BOUNDARY OVERLAP DEDUPE (INCLUDING SPLIT vs MERGED LINES): If ANY 1–8 lines at the end of Part N repeat at the start of Part N+1 — EVEN if line breaks differ (e.g., 2 separate lines vs 1 merged line) or 1–3 Burmese characters differ from OCR drift — keep ONLY ONE clean copy. DO keep genuine repeated choruses that appear again later in the song.\n"
        "3. STRICT CROSS-CHORUS MAJORITY-VOTE UNIFICATION: Compare ALL repeated occurrences of the Pre-Chorus and Chorus across the song:\n"
        "   - Use the MAJORITY / cleanest spelling consistently across EVERY repetition (for example, if 2 occurrences have a clearer Burmese word and 1 has an OCR slip, unify all occurrences to the clean majority wording).\n"
        "   - If ANY occurrence dropped a short phrase/line due to a frame gap while the other occurrences include it, RESTORE that missing line so every chorus repetition is complete and consistent.\n"
        "4. PROPER STANZA GROUPING (CRITICAL — NO CHOPPY 1–2 LINE GAPS): Do NOT put blank lines after every 1 or 2 lines! Group lines into clean, full musical stanzas of 4 to 8 lines each (e.g. Verse 1 as one 6-line block, Pre-Chorus + Chorus as clean 4–8 line blocks, Verse 2 as one block, Outro as one 6–8 line block), separated by ONE blank line between stanzas.\n"
        "5. CLEAN SHORT LINE BREAKS: Keep ONE natural sung phrase per line (never mash two separate clauses onto one long line).\n"
        "6. CONTEXTUAL BURMESE/ENGLISH OCR PROOFREADING: Fix obvious stylized-font visual OCR glitches where a Burmese word is nonsensical or ungrammatical in context (e.g., 'နုနု' misread as 'ခုန'/'ဆုပ်', 'ဒွိဟ' misread as 'ဒို့အ', 'ဟာ' misread as 'တာ', invalid combining marks like 'ါံ'), while keeping the song's true original wording intact.\n"
        "7. Remove any ellipses (.. / ... / …), hashtags, title/artist credits, watermarks, or links.\n"
        "8. Output ONLY the complete clean lyrics — NO intro, NO explanation, NO part headers, NO markdown.\n\n"
        f"{labeled_parts}"
    )
    parsed, dbg = _call_gemini_generate_sync(
        prompt,
        use_search=False,
        as_json=False,
        max_tokens=8192,
        thinking_budget=1024,
        timeout=65,
    )
    if isinstance(parsed, dict):
        merged_raw = str(parsed.get("text") or parsed.get("raw_text") or "").strip()
        merged_clean = _dedupe_adjacent_ocr_ghosts_py(_clean_lyrics_text_output(merged_raw))
        if len(merged_clean) >= 80:
            return merged_clean, dbg

    if len(deduped_parts) == 1:
        return _dedupe_adjacent_ocr_ghosts_py(_clean_lyrics_text_output(deduped_parts[0])), "single-part-raw"

    return _dedupe_adjacent_ocr_ghosts_py(_clean_lyrics_text_output("\n\n".join(deduped_parts))), "py-stitch"

def _extract_lyrics_from_video_frames_sync(
    url: str,
    file_prefix: str,
    song_hint: str = "",
    duration_hint: int = 0,
) -> tuple[str | None, str]:
    """Downloads video-only 720p Lyrics Video, extracts crisp untiled native-HD frames (up to 1280px), OCRs in fewer larger batches (overlap=1) with fuzzy Python overlap dedupe."""
    if not GEMINI_API_KEY or not shutil.which("ffmpeg"):
        return None, "No key/ffmpeg"

    outtmpl = os.path.join(DOWNLOAD_DIR, f"{file_prefix}lvid.%(ext)s")
    is_yt = is_youtube_url(url)
    yt_proxy = None
    cookie_lines = []
    strategies = []

    if is_yt:
        yt_proxy, _ = get_youtube_proxy(auto_start=True)
        cookie_lines, _ = load_cookie_lines()
        if cookie_lines:
            strategies.append(("def+ck", True, None, yt_proxy))
        strategies.append(("def", False, None, yt_proxy))
        if cookie_lines and yt_proxy:
            strategies.append(("dir+ck", True, None, None))
    else:
        strategies.append(("direct", False, None, None))

    vid_path = None
    vid_dur = int(duration_hint or 0)
    js_rt = get_yt_js_runtimes()

    for _, use_ck, clients, active_proxy in strategies:
        ck_path = None
        try:
            if use_ck and cookie_lines:
                ck_path = write_temp_cookie_file(os.path.join(DOWNLOAD_DIR, f"{file_prefix}vck.txt"), cookie_lines)
            opts = {
                "outtmpl": outtmpl,
                "format": (
                    "bestvideo[height<=720][height>=480][ext=mp4]/"
                    "bestvideo[height<=720][height>=360][ext=mp4]/"
                    "bestvideo[height<=720][height>=240]/"
                    "best[height<=720][ext=mp4]/"
                    "best[height<=720]"
                ),
                "noplaylist": True,
                "quiet": True,
                "no_warnings": True,
                "geo_bypass": True,
                "socket_timeout": 15,
                "retries": 2,
                "concurrent_fragment_downloads": 1,
                "max_filesize": 45 * 1024 * 1024,
            }
            if js_rt:
                opts["js_runtimes"] = js_rt
                opts["remote_components"] = {"ejs:github"}
            if ck_path:
                opts["cookiefile"] = ck_path
            if active_proxy:
                opts["proxy"] = active_proxy
            else:
                opts["source_address"] = "0.0.0.0"
            if clients:
                opts["extractor_args"] = {"youtube": {"player_client": clients}}

            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                if isinstance(info, dict) and info.get("duration"):
                    vid_dur = int(float(info.get("duration") or 0))
                dls = (info or {}).get("requested_downloads") or []
                if dls and dls[0].get("filepath"):
                    vid_path = dls[0]["filepath"]
                else:
                    vid_path = ydl.prepare_filename(info)

            if not vid_path or not os.path.exists(vid_path):
                for fn in os.listdir(DOWNLOAD_DIR):
                    if fn.startswith(file_prefix + "lvid") and not fn.endswith(".part"):
                        vid_path = os.path.join(DOWNLOAD_DIR, fn)
                        break
            if vid_path and os.path.exists(vid_path):
                break
        except Exception as e:
            print(f"[Lyric Video DL Skip]: {e}")
        finally:
            free_memory()

    if not vid_path or not os.path.exists(vid_path):
        return None, "Video download skipped"

    eff_dur = min(max(vid_dur or 220, 45), 420)
    # Extract up to 84 crisp native-HD (<=1280px) untiled frames (~1 frame every 2.2-5.0s)
    step_s = max(2.2, eff_dur / 84.0)
    frame_pattern = os.path.join(DOWNLOAD_DIR, f"{file_prefix}fr_%03d.jpg")
    vf_chain = (
        f"fps=1/{step_s:.2f},"
        "scale='min(1280,iw)':'-2',"
        "unsharp=3:3:0.5:3:3:0.0"
    )

    ok_ff, err_ff = _run_ffmpeg_sync(
        [
            "ffmpeg",
            "-y",
            "-i",
            vid_path,
            "-t",
            "420",
            "-an",
            "-vf",
            vf_chain,
            "-q:v",
            "3",
            "-threads",
            "1",
            frame_pattern,
        ],
        timeout=85,
    )
    if not ok_ff:
        return None, f"FFmpeg frame error: {err_ff[:120]}"

    frame_files = sorted(
        os.path.join(DOWNLOAD_DIR, fn)
        for fn in os.listdir(DOWNLOAD_DIR)
        if fn.startswith(file_prefix + "fr_") and fn.endswith(".jpg")
    )[:96]

    if not frame_files:
        return None, "No frames extracted"

    frames_b64: list[str] = []
    frame_sizes: list[int] = []
    for ff in frame_files:
        try:
            sz = os.path.getsize(ff)
            if 512 < sz <= 450 * 1024:
                with open(ff, "rb") as f:
                    frames_b64.append(base64.b64encode(f.read()).decode("ascii"))
                    frame_sizes.append(sz)
        except Exception:
            pass

    if len(frames_b64) < 3:
        return None, "Too few valid frames"

    # Dynamic batching: up to 28 frames & <=3.2MB raw per batch, overlap=1 frame (just ~2.5s, never an entire stanza!)
    max_batch_frames = 28
    max_batch_bytes = int(3.2 * 1024 * 1024)
    batches: list[list[str]] = []
    batch_byte_totals: list[int] = []
    idx_start = 0
    while idx_start < len(frames_b64):
        cur_b: list[str] = []
        cur_bytes = 0
        j = idx_start
        while j < len(frames_b64) and len(cur_b) < max_batch_frames:
            sz = frame_sizes[j]
            if cur_b and (cur_bytes + sz > max_batch_bytes):
                break
            cur_b.append(frames_b64[j])
            cur_bytes += sz
            j += 1
        batches.append(cur_b)
        batch_byte_totals.append(cur_bytes)
        if j >= len(frames_b64):
            break
        idx_start = max(idx_start + 1, j - 1)  # 1-frame overlap only

    # Merge tiny trailing leftover batch (<=5 frames) into the previous batch if size allows
    if (
        len(batches) >= 2
        and len(batches[-1]) <= 5
        and (len(batches[-2]) + len(batches[-1]) - 1) <= 34
        and (batch_byte_totals[-2] + batch_byte_totals[-1]) <= int(4.2 * 1024 * 1024)
    ):
        batches[-2].extend(batches[-1][1:])
        batches.pop()

    total_batches = len(batches)
    batch_outputs: list[tuple[str | None, str]] = [(None, "")] * total_batches

    with ThreadPoolExecutor(max_workers=min(3, total_batches)) as pool:
        fut_map = {
            pool.submit(_ocr_lyric_frame_batch_sync, i, total_batches, b, song_hint): i
            for i, b in enumerate(batches)
        }
        for fut, i in fut_map.items():
            try:
                batch_outputs[i] = fut.result(timeout=80)
            except Exception as e:
                batch_outputs[i] = (None, str(e)[:120])

    valid_parts = [txt for txt, _ in batch_outputs if txt]
    last_dbg = " | ".join(d for _, d in batch_outputs if d)[:240]
    if not valid_parts:
        return None, f"Video OCR empty: {last_dbg}"

    stitched, stitch_dbg = _stitch_lyric_chunks_sync(valid_parts, song_hint=song_hint)
    if not stitched:
        return None, f"Stitch failed: {stitch_dbg}"

    non_empty = [x for x in stitched.splitlines() if x.strip()]
    if len(stitched) < 80 or len(non_empty) < 5:
        return None, f"Video OCR too short ({len(non_empty)} lines)"

    print(f"[Lyrics Video OCR OK] parts={len(valid_parts)}/{total_batches}, frames={len(frames_b64)}, lines={len(non_empty)}")
    return stitched, f"VideoOCR ({len(valid_parts)}/{total_batches} parts, {stitch_dbg})"

def _download_audio_for_transcription_sync(url: str, file_prefix: str) -> str | None:
    """Downloads lightweight audio and converts to mono 22kHz 56k MP3 (max 7 min) for accurate lyric extraction."""
    if not shutil.which("ffmpeg"):
        return None
    outtmpl = os.path.join(DOWNLOAD_DIR, f"{file_prefix}raw.%(ext)s")
    is_yt = is_youtube_url(url)
    yt_proxy = None
    cookie_lines = []
    strategies = []

    if is_yt:
        yt_proxy, _ = get_youtube_proxy(auto_start=True)
        cookie_lines, _ = load_cookie_lines()
        if cookie_lines:
            strategies.append(("def+ck", True, None, yt_proxy))
        strategies.append(("def", False, None, yt_proxy))
        if cookie_lines and yt_proxy:
            strategies.append(("dir+ck", True, None, None))
    else:
        strategies.append(("direct", False, None, None))

    raw_path = None
    js_rt = get_yt_js_runtimes()

    for _, use_ck, clients, active_proxy in strategies:
        ck_path = None
        try:
            if use_ck and cookie_lines:
                ck_path = write_temp_cookie_file(os.path.join(DOWNLOAD_DIR, f"{file_prefix}ck.txt"), cookie_lines)
            opts = {
                "outtmpl": outtmpl,
                "format": "bestaudio[abr<=128]/bestaudio[ext=m4a]/bestaudio/best[height<=360]/best",
                "noplaylist": True,
                "quiet": True,
                "no_warnings": True,
                "geo_bypass": True,
                "socket_timeout": 15,
                "retries": 2,
                "concurrent_fragment_downloads": 1,
                "max_filesize": 25 * 1024 * 1024,
            }
            if js_rt:
                opts["js_runtimes"] = js_rt
                opts["remote_components"] = {"ejs:github"}
            if ck_path:
                opts["cookiefile"] = ck_path
            if active_proxy:
                opts["proxy"] = active_proxy
            else:
                opts["source_address"] = "0.0.0.0"
            if clients:
                opts["extractor_args"] = {"youtube": {"player_client": clients}}

            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                dls = (info or {}).get("requested_downloads") or []
                if dls and dls[0].get("filepath"):
                    raw_path = dls[0]["filepath"]
                else:
                    raw_path = ydl.prepare_filename(info)

            if not raw_path or not os.path.exists(raw_path):
                for fn in os.listdir(DOWNLOAD_DIR):
                    if fn.startswith(file_prefix + "raw") and not fn.endswith(".part"):
                        raw_path = os.path.join(DOWNLOAD_DIR, fn)
                        break
            if raw_path and os.path.exists(raw_path):
                break
        except Exception as e:
            print(f"[Lyrics Audio DL Error]: {e}")
        finally:
            free_memory()

    if not raw_path or not os.path.exists(raw_path):
        return None

    out_mp3 = os.path.join(DOWNLOAD_DIR, f"{file_prefix}tr.mp3")
    ok, _ = _run_ffmpeg_sync(
        [
            "ffmpeg",
            "-y",
            "-i",
            raw_path,
            "-t",
            "420",
            "-vn",
            "-af",
            "highpass=f=85,dynaudnorm=f=150:g=12",
            "-ac",
            "1",
            "-ar",
            "44100",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "96k",
            "-threads",
            "1",
            out_mp3,
        ],
        timeout=75,
    )
    if ok and os.path.exists(out_mp3) and os.path.getsize(out_mp3) <= 8 * 1024 * 1024:
        return out_mp3
    return None


def _transcribe_lyrics_from_audio_sync(audio_path: str, mime_type: str = "audio/mp3", song_hint: str = "") -> tuple[str | None, str]:
    if not GEMINI_API_KEY:
        return None, "No key"

    with open(audio_path, "rb") as f:
        audio_b64 = base64.b64encode(f.read()).decode("ascii")

    hint_part = f"Song reference title: {song_hint[:100]}\n" if song_hint else ""
    prompt = (
        f"{hint_part}"
        "Listen carefully to the ENTIRE song audio from 0:00 to the very last second and transcribe EVERY SINGLE LINE of sung lyrics completely.\n"
        "Strict rules:\n"
        "1. NEVER stop early, NEVER summarize, and NEVER omit repeated choruses or ending verses — include the complete song from start to finish.\n"
        "2. Write Burmese lyrics in accurate, natural Myanmar Unicode spelling with clean phrase spacing (for example: 'အရင်လူကို ပိုပြီးချစ်ပါကွယ်'), and keep English/other parts in their original language.\n"
        "3. Pay close attention to real Myanmar song vocabulary and poetic meaning so words make natural emotional/grammatical sense (avoid phonetic nonsense). NEVER hallucinate or substitute English lines when the singer is singing in Burmese, and keep repeated chorus lines consistent.\n"
        "4. Group lyrics neatly into verses and choruses separated by a single blank line.\n"
        "5. Output ONLY the clean song lyrics — NO intro sentence, NO commentary, NO timestamps, NO chords, NO markdown formatting.\n"
        "6. If the audio is purely instrumental with no vocals/singing, output exactly: NO_VOCALS"
    )
    parsed, dbg = _call_gemini_generate_sync(
        prompt,
        audio_b64=audio_b64,
        audio_mime_type=mime_type,
        use_search=bool(song_hint),
        as_json=False,
        max_tokens=8192,
        thinking_budget=1536,
        timeout=95,
    )
    if not isinstance(parsed, dict):
        return None, dbg

    raw_txt = str(parsed.get("text") or parsed.get("raw_text") or "").strip()
    if not raw_txt or "NO_VOCALS" in raw_txt.upper():
        return None, dbg

    cleaned = _clean_lyrics_text_output(raw_txt)
    if len(cleaned) < 40:
        return None, dbg
    return cleaned, dbg


def _split_lyrics_chunks(header_html: str, lyrics_text: str, footer_html: str = "", max_len: int = 3850) -> list[str]:
    escaped_lyrics = html.escape(lyrics_text)
    full_single = f"{header_html}\n\n{escaped_lyrics}{footer_html}"
    if len(full_single) <= max_len:
        return [full_single]

    chunks: list[str] = []
    cur = header_html + "\n\n"
    for ln in escaped_lyrics.splitlines():
        add = ln + "\n"
        if len(cur) + len(add) > max_len - 120:
            chunks.append(cur.rstrip())
            cur = add
        else:
            cur += add
    if cur.strip():
        chunks.append(cur.rstrip())

    if footer_html:
        if chunks and len(chunks[-1]) + len(footer_html) <= max_len:
            chunks[-1] += footer_html
        else:
            chunks.append(footer_html.strip())
    return chunks


# ================= 1-Tap 2-Column Lyric Card Generator =================
LYRIC_CARD_THEMES = (
    {"bg1": "#111827", "bg2": "#1e293b", "glow": "#38bdf8", "accent": "#7dd3fc", "text": "#f8fafc", "muted": "#94a3b8"},
    {"bg1": "#0b1f1c", "bg2": "#133a32", "glow": "#34d399", "accent": "#6ee7b7", "text": "#f0fdf4", "muted": "#99d5c9"},
    {"bg1": "#1f1419", "bg2": "#3a1d2a", "glow": "#f472b6", "accent": "#fbcfe8", "text": "#fdf2f8", "muted": "#d8a8be"},
    {"bg1": "#1c1510", "bg2": "#352418", "glow": "#f59e0b", "accent": "#fde68a", "text": "#fffbeb", "muted": "#d6be9c"},
    {"bg1": "#161326", "bg2": "#282048", "glow": "#a78bfa", "accent": "#ddd6fe", "text": "#f5f3ff", "muted": "#b8add9"},
)


def _wrap_lyric_line_for_card(line: str, max_units: int = 34) -> list[str]:
    txt = (line or "").strip()
    if not txt:
        return [""]

    def _visual_units(s: str) -> float:
        u = 0.0
        for ch in s:
            cp = ord(ch)
            if 0x102B <= cp <= 0x103E or 0x1056 <= cp <= 0x1059:
                u += 0.15
            elif 0x1000 <= cp <= 0x109F:
                u += 1.05
            else:
                u += 0.72
        return u

    if _visual_units(txt) <= max_units:
        return [txt]

    words = txt.split(" ")
    if len(words) >= 2:
        out: list[str] = []
        cur = ""
        for w in words:
            cand = f"{cur} {w}".strip() if cur else w
            if cur and _visual_units(cand) > max_units:
                out.append(cur)
                cur = w
            else:
                cur = cand
        if cur:
            out.append(cur)
        return out

    mid = len(txt) // 2
    split_pos = mid
    for delta in range(0, min(10, mid)):
        for cand_pos in (mid + delta, mid - delta):
            if 4 < cand_pos < len(txt) - 3:
                cp = ord(txt[cand_pos])
                if not (0x102B <= cp <= 0x103E or cp == 0x1039):
                    split_pos = cand_pos
                    break
        else:
            continue
        break
    return [txt[:split_pos].strip(), txt[split_pos:].strip()]


def _split_lyrics_two_columns(lyrics_text: str, max_units: int = 34) -> tuple[list[str], list[str]]:
    raw_stanzas = [s.strip() for s in re.split(r"\n\s*\n+", (lyrics_text or "").strip()) if s.strip()]
    wrapped_stanzas: list[list[str]] = []
    for st in raw_stanzas:
        st_lines: list[str] = []
        for raw_ln in st.splitlines():
            st_lines.extend(_wrap_lyric_line_for_card(raw_ln, max_units=max_units))
        if st_lines:
            wrapped_stanzas.append(st_lines)

    if not wrapped_stanzas:
        return [], []

    if len(wrapped_stanzas) == 1:
        all_l = wrapped_stanzas[0]
        if len(all_l) <= 14:
            return all_l, []
        mid = (len(all_l) + 1) // 2
        return all_l[:mid], all_l[mid:]

    st_weights = [len(st) + 1 for st in wrapped_stanzas]
    best_idx = 1
    best_score = 10**9
    for cut in range(1, len(wrapped_stanzas)):
        left_h = sum(st_weights[:cut]) - 1
        right_h = sum(st_weights[cut:]) - 1
        sc = max(left_h, right_h) * 10 + abs(left_h - right_h)
        if sc < best_score:
            best_score = sc
            best_idx = cut

    def _flatten(st_list: list[list[str]]) -> list[str]:
        res: list[str] = []
        for idx_s, st in enumerate(st_list):
            if idx_s > 0:
                res.append("")
            res.extend(st)
        return res

    return _flatten(wrapped_stanzas[:best_idx]), _flatten(wrapped_stanzas[best_idx:])


def _build_lyric_card_svg(title: str, artist: str, lyrics_text: str, footer_text: str = "") -> tuple[str, int, int]:
    """Builds a high-resolution, 2-column Lyric Card SVG with balanced typography and zero overflow."""
    clean_title = clean_media_title(title) or "Lyrics"
    clean_artist = (artist or "").strip()
    if not clean_artist and " - " in clean_title:
        p1, p2 = clean_title.split(" - ", 1)
        if len(p1.strip()) <= 36 and len(p2.strip()) >= 2:
            clean_artist = p1.strip()
            clean_title = p2.strip()

    theme_idx = int(hashlib.sha256(clean_title.encode("utf-8")).hexdigest()[:6], 16) % len(LYRIC_CARD_THEMES)
    th = LYRIC_CARD_THEMES[theme_idx]

    left_lines, right_lines = _split_lyrics_two_columns(lyrics_text, max_units=33)
    max_col_lines = max(len(left_lines), len(right_lines), 1)
    single_col = len(right_lines) == 0

    if max_col_lines <= 18:
        font_sz = 27
        line_h = 46
        stanza_gap = 24
    elif max_col_lines <= 28:
        font_sz = 24
        line_h = 40
        stanza_gap = 20
    elif max_col_lines <= 40:
        font_sz = 21
        line_h = 35
        stanza_gap = 16
    else:
        font_sz = 19
        line_h = 31
        stanza_gap = 14

    def _col_pixel_height(col_lines: list[str]) -> int:
        h = 0
        for ln in col_lines:
            h += stanza_gap if not ln else line_h
        return h

    body_h = max(_col_pixel_height(left_lines), _col_pixel_height(right_lines), 300)
    width = 1280
    header_h = 250 if clean_artist else 210
    footer_h = 150
    height = max(1440, header_h + body_h + footer_h + 70)
    height = min(height, 2600)

    font_stack = "'Pyidaungsu', 'Padauk', 'Noto Sans Myanmar', 'Myanmar Text', 'DejaVu Sans', sans-serif"
    title_font_sz = 50 if len(clean_title) <= 24 else (40 if len(clean_title) <= 40 else 32)
    footer_main = (footer_text or LYRIC_CARD_CHANNEL_TEXT or "t.me/MelodyScript").strip()
    footer_sub = f"@{BOT_USERNAME}" if BOT_USERNAME else "Lyric Card"

    svg_parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        "<defs>",
        f'  <linearGradient id="bgGrad" x1="0%" y1="0%" x2="100%" y2="100%">',
        f'    <stop offset="0%" stop-color="{th["bg1"]}"/>',
        f'    <stop offset="100%" stop-color="{th["bg2"]}"/>',
        "  </linearGradient>",
        '  <radialGradient id="glowTop" cx="20%" cy="12%" r="55%">',
        f'    <stop offset="0%" stop-color="{th["glow"]}" stop-opacity="0.24"/>',
        f'    <stop offset="100%" stop-color="{th["glow"]}" stop-opacity="0"/>',
        "  </radialGradient>",
        '  <radialGradient id="glowBot" cx="85%" cy="88%" r="50%">',
        f'    <stop offset="0%" stop-color="{th["glow"]}" stop-opacity="0.18"/>',
        f'    <stop offset="100%" stop-color="{th["glow"]}" stop-opacity="0"/>',
        "  </radialGradient>",
        "</defs>",
        f'<rect width="{width}" height="{height}" fill="url(#bgGrad)"/>',
        f'<rect width="{width}" height="{height}" fill="url(#glowTop)"/>',
        f'<rect width="{width}" height="{height}" fill="url(#glowBot)"/>',
        f'<rect x="44" y="44" width="{width - 88}" height="{height - 88}" rx="34" fill="#ffffff" fill-opacity="0.035" stroke="#ffffff" stroke-opacity="0.10" stroke-width="2"/>',
        f'<text x="{width // 2}" y="132" text-anchor="middle" fill="{th["text"]}" font-family="{font_stack}" font-size="{title_font_sz}" font-weight="700">{html.escape(clean_title[:60])}</text>',
    ]
    if clean_artist:
        svg_parts.append(
            f'<text x="{width // 2}" y="182" text-anchor="middle" fill="{th["accent"]}" font-family="{font_stack}" font-size="28" font-weight="500">{html.escape(clean_artist[:60])}</text>'
        )
    div_y = header_h - 24
    svg_parts.append(
        f'<line x1="120" y1="{div_y}" x2="{width - 120}" y2="{div_y}" stroke="{th["accent"]}" stroke-opacity="0.28" stroke-width="2"/>'
    )

    body_top = header_h + 24
    if single_col:
        y = body_top
        for ln in left_lines:
            if not ln:
                y += stanza_gap
                continue
            svg_parts.append(
                f'<text x="{width // 2}" y="{y}" text-anchor="middle" fill="{th["text"]}" fill-opacity="0.95" font-family="{font_stack}" font-size="{font_sz}">{html.escape(ln)}</text>'
            )
            y += line_h
    else:
        svg_parts.append(
            f'<line x1="{width // 2}" y1="{body_top - 10}" x2="{width // 2}" y2="{height - footer_h - 10}" stroke="#ffffff" stroke-opacity="0.09" stroke-width="1.5"/>'
        )
        left_x = 92
        right_x = (width // 2) + 46
        y = body_top
        for ln in left_lines:
            if not ln:
                y += stanza_gap
                continue
            svg_parts.append(
                f'<text x="{left_x}" y="{y}" text-anchor="start" fill="{th["text"]}" fill-opacity="0.95" font-family="{font_stack}" font-size="{font_sz}">{html.escape(ln)}</text>'
            )
            y += line_h
        y = body_top
        for ln in right_lines:
            if not ln:
                y += stanza_gap
                continue
            svg_parts.append(
                f'<text x="{right_x}" y="{y}" text-anchor="start" fill="{th["text"]}" fill-opacity="0.95" font-family="{font_stack}" font-size="{font_sz}">{html.escape(ln)}</text>'
            )
            y += line_h

    foot_line_y = height - footer_h + 18
    svg_parts.append(
        f'<line x1="220" y1="{foot_line_y}" x2="{width - 220}" y2="{foot_line_y}" stroke="{th["accent"]}" stroke-opacity="0.20" stroke-width="1.5"/>'
    )
    svg_parts.append(
        f'<text x="{width // 2}" y="{foot_line_y + 46}" text-anchor="middle" fill="{th["accent"]}" font-family="{font_stack}" font-size="25" font-weight="700">{html.escape(footer_main)}</text>'
    )
    svg_parts.append(
        f'<text x="{width // 2}" y="{foot_line_y + 80}" text-anchor="middle" fill="{th["muted"]}" font-family="{font_stack}" font-size="19">{html.escape(footer_sub)}</text>'
    )
    svg_parts.append("</svg>")
    return "\n".join(svg_parts), width, height


def _find_myanmar_font_path() -> str | None:
    candidates = [
        "fonts/myanmar.ttf",
        "fonts/Pyidaungsu.ttf",
        "fonts/Padauk-Regular.ttf",
        "fonts/NotoSansMyanmar-Regular.ttf",
        "/usr/share/fonts/truetype/noto/NotoSansMyanmar-Regular.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansMyanmar-Regular.ttf",
        "/usr/share/fonts/truetype/padauk/Padauk-Regular.ttf",
        "/usr/share/fonts/truetype/padauk/PadaukBook-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for p in candidates:
        if os.path.exists(p):
            return p
    return None


def _generate_lyric_card_png_sync(title: str, artist: str, lyrics_text: str, out_png_path: str) -> tuple[bool, str]:
    """Renders 2-column Lyric Card PNG with proper Burmese Unicode shaping (rsvg-convert -> chromium -> cairosvg -> weasyprint -> Pillow)."""
    svg_xml, width, height = _build_lyric_card_svg(title, artist, lyrics_text)
    svg_path = out_png_path + ".svg"
    try:
        with open(svg_path, "w", encoding="utf-8") as f:
            f.write(svg_xml)

        # 1) rsvg-convert (librsvg2-bin — uses Pango + HarfBuzz, 100% perfect Burmese shaping!)
        rsvg_bin = shutil.which("rsvg-convert")
        if rsvg_bin:
            res = subprocess.run(
                [rsvg_bin, "-w", str(width), "-h", str(height), "-f", "png", "-o", out_png_path, svg_path],
                capture_output=True,
                text=True,
                timeout=25,
            )
            if res.returncode == 0 and os.path.exists(out_png_path) and os.path.getsize(out_png_path) > 2048:
                return True, "rsvg-convert"

        # 2) Headless Chromium / Chrome (if installed)
        chrome_bin = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
        if chrome_bin:
            html_path = out_png_path + ".html"
            with open(html_path, "w", encoding="utf-8") as hf:
                hf.write(f"<!doctype html><html><body style='margin:0;overflow:hidden'>{svg_xml}</body></html>")
            try:
                res = subprocess.run(
                    [
                        chrome_bin,
                        "--headless",
                        "--no-sandbox",
                        "--disable-gpu",
                        f"--window-size={width},{height}",
                        f"--screenshot={out_png_path}",
                        f"file://{os.path.abspath(html_path)}",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                if res.returncode == 0 and os.path.exists(out_png_path) and os.path.getsize(out_png_path) > 2048:
                    return True, "chromium"
            finally:
                if os.path.exists(html_path):
                    try:
                        os.remove(html_path)
                    except Exception:
                        pass

        # 3) cairosvg (Python library if installed)
        try:
            import cairosvg

            cairosvg.svg2png(bytestring=svg_xml.encode("utf-8"), write_to=out_png_path, output_width=width, output_height=height)
            if os.path.exists(out_png_path) and os.path.getsize(out_png_path) > 2048:
                return True, "cairosvg"
        except Exception:
            pass

        # 4) weasyprint + pypdfium2 (uses Pango + HarfBuzz!)
        try:
            import weasyprint
            import pypdfium2 as pdfium

            pdf_path = out_png_path + ".pdf"
            html_doc = (
                f"<!doctype html><html><head><style>@page{{size:{width}px {height}px;margin:0;}}body{{margin:0;}}</style></head>"
                f"<body>{svg_xml}</body></html>"
            )
            weasyprint.HTML(string=html_doc).write_pdf(pdf_path)
            pdf = pdfium.PdfDocument(pdf_path)
            pil_img = pdf[0].render(scale=1.0).to_pil()
            pil_img.save(out_png_path, "PNG")
            pdf.close()
            try:
                os.remove(pdf_path)
            except Exception:
                pass
            if os.path.exists(out_png_path) and os.path.getsize(out_png_path) > 2048:
                return True, "weasyprint"
        except Exception:
            pass

        # 5) Pillow fallback
        try:
            from PIL import Image, ImageDraw, ImageFont

            img = Image.new("RGB", (width, height), (17, 24, 39))
            draw = ImageDraw.Draw(img)
            font_path = _find_myanmar_font_path()
            if font_path:
                f_title = ImageFont.truetype(font_path, 42)
                f_artist = ImageFont.truetype(font_path, 26)
                f_body = ImageFont.truetype(font_path, 22)
                f_foot = ImageFont.truetype(font_path, 22)
            else:
                f_title = f_artist = f_body = f_foot = ImageFont.load_default()

            draw.rounded_rectangle([44, 44, width - 44, height - 44], radius=32, outline=(70, 90, 120), width=2)
            draw.text((width // 2, 115), (clean_media_title(title) or "Lyrics")[:55], fill=(248, 250, 252), font=f_title, anchor="mm")
            if artist:
                draw.text((width // 2, 168), artist[:55], fill=(125, 211, 252), font=f_artist, anchor="mm")
            left_l, right_l = _split_lyrics_two_columns(lyrics_text, max_units=33)
            y = 240
            for ln in left_l:
                if not ln:
                    y += 18
                    continue
                draw.text((92, y), ln, fill=(241, 245, 249), font=f_body)
                y += 36
            y = 240
            for ln in right_l:
                if not ln:
                    y += 18
                    continue
                draw.text((width // 2 + 46, y), ln, fill=(241, 245, 249), font=f_body)
                y += 36
            draw.text((width // 2, height - 85), LYRIC_CARD_CHANNEL_TEXT, fill=(125, 211, 252), font=f_foot, anchor="mm")
            img.save(out_png_path, "PNG")
            if os.path.exists(out_png_path) and os.path.getsize(out_png_path) > 2048:
                return True, "pillow"
        except Exception as pe:
            return False, f"No renderer (install librsvg2-bin fonts-noto-core): {str(pe)[:100]}"

        return False, "No SVG/PNG renderer found (install librsvg2-bin fonts-noto-core)"
    finally:
        if os.path.exists(svg_path):
            try:
                os.remove(svg_path)
            except Exception:
                pass


def _store_lyric_card_entry(title: str, artist: str, lyrics_text: str) -> str:
    with cache_lock:
        if len(lyric_card_store) >= 150:
            lyric_card_store.pop(next(iter(lyric_card_store)), None)
        cid = uuid.uuid4().hex[:8]
        lyric_card_store[cid] = {
            "title": (title or "Lyrics")[:100],
            "artist": (artist or "")[:80],
            "lyrics": lyrics_text,
        }
    return cid


async def handle_generate_lyric_card(chat_id: int, user_id: int, title: str, artist: str, lyrics_text: str):
    global lyric_card_hits
    status_msg = await bot.send_message(chat_id, "🎨 2-Column Lyric Card ပုံ ဖန်တီးနေပါတယ်...")
    out_png = os.path.join(DOWNLOAD_DIR, f"lcard_{chat_id}_{uuid.uuid4().hex[:6]}.png")
    try:
        async with photo_semaphore:
            ok, info_str = await asyncio.to_thread(_generate_lyric_card_png_sync, title, artist, lyrics_text, out_png)
        if not ok or not os.path.exists(out_png):
            msg = "❌ Lyric Card ပုံထုတ်စနစ် Server မှာ မချိတ်ဆက်ရသေးပါ။"
            if user_id in OWNER_IDS:
                msg += (
                    f"\n\n🛠 Owner VPS Setup (1-Line):\n"
                    f"<code>apt-get update && apt-get install -y librsvg2-bin fonts-noto-core</code>\n"
                    f"Debug: <code>{html.escape(info_str[:180])}</code>"
                )
            await safe_edit_text(msg, chat_id, status_msg.message_id, parse_mode=ParseMode.HTML)
            return

        cap_title = f"{artist} - {title}" if artist else title
        await bot.send_photo(
            chat_id,
            photo=FSInputFile(out_png, filename=sanitize_filename(f"{cap_title} LyricCard", "png", "LyricCard")),
            caption=f"🎨 <b>{html.escape(cap_title[:100])}</b>\n📜 Lyric Card{bot_signature()}",
            parse_mode=ParseMode.HTML,
        )
        lyric_card_hits += 1
        record_download_stat(user_id)
        try:
            await bot.delete_message(chat_id, status_msg.message_id)
        except Exception:
            pass
    except Exception as e:
        print(f"[Lyric Card Error]: {e}")
        await safe_edit_text("❌ Lyric Card ပုံထုတ်ရာတွင် အမှားဖြစ်သွားပါတယ်။", chat_id, status_msg.message_id)
    finally:
        if os.path.exists(out_png):
            try:
                os.remove(out_png)
            except Exception:
                pass
        free_memory()


# ================= Firestore Persistent Lyrics & Summary Cache =================
def _fetch_lyrics_cache_firestore_sync(cache_key: str) -> dict | None:
    if firestore_db is None or not cache_key:
        return None
    try:
        doc = firestore_db.collection("lyrics_cache").document(cache_key).get()
        if doc.exists:
            data = doc.to_dict() or {}
            if data.get("lyrics"):
                return data
    except Exception as e:
        print(f"[Lyrics Firestore Read Error]: {e}")
    return None


def _save_lyrics_cache_firestore_sync(cache_key: str, entry: dict):
    if firestore_db is None or not cache_key:
        return
    try:
        payload = dict(entry)
        payload["updated_at"] = datetime.now(timezone.utc).isoformat()
        firestore_db.collection("lyrics_cache").document(cache_key).set(payload, merge=True)
    except Exception as e:
        print(f"[Lyrics Firestore Write Error]: {e}")


LYRICS_CACHE_VERSION = 2


def _is_valid_cached_lyrics_entry(entry: dict | None) -> bool:
    if not isinstance(entry, dict) or not entry.get("lyrics"):
        return False
    # Auto-expire v1 entries that were saved before subtitle timestamp sorting & LRCLIB-first priority
    if int(entry.get("v") or 1) < LYRICS_CACHE_VERSION:
        return False
    return True


def _store_lyrics_cache(cache_key: str, title: str, artist: str, lyrics: str, url: str = ""):
    if not cache_key or not lyrics:
        return
    entry = {"v": LYRICS_CACHE_VERSION, "title": title, "artist": artist, "lyrics": lyrics, "url": url}
    with cache_lock:
        if len(lyrics_text_cache) >= 200:
            lyrics_text_cache.pop(next(iter(lyrics_text_cache)), None)
        lyrics_text_cache[cache_key] = entry
    if firestore_db is not None:
        asyncio.create_task(asyncio.to_thread(_save_lyrics_cache_firestore_sync, cache_key, entry))


async def _get_cached_lyrics(cache_key: str) -> dict | None:
    if not cache_key:
        return None
    with cache_lock:
        cached = lyrics_text_cache.get(cache_key)
    if _is_valid_cached_lyrics_entry(cached):
        return cached
    if firestore_db is not None:
        fs_cached = await asyncio.to_thread(_fetch_lyrics_cache_firestore_sync, cache_key)
        if _is_valid_cached_lyrics_entry(fs_cached):
            with cache_lock:
                if len(lyrics_text_cache) >= 200:
                    lyrics_text_cache.pop(next(iter(lyrics_text_cache)), None)
                lyrics_text_cache[cache_key] = fs_cached
            return fs_cached
    return None


async def send_formatted_lyrics(
    chat_id: int,
    status_msg_id: int,
    title: str,
    artist: str,
    lyrics_text: str,
    link_id: str | None = None,
):
    header_lines = [f"📜 <b>{html.escape((title or 'သီချင်းစာသား')[:100])}</b>"]
    if artist:
        header_lines.append(f"👤 {html.escape(artist[:80])}")
    header_html = "\n".join(header_lines)
    sig = f"\n\n📥 via @{BOT_USERNAME}" if BOT_USERNAME else ""

    chunks = _split_lyrics_chunks(header_html, lyrics_text, footer_html=sig)
    card_id = _store_lyric_card_entry(title or "Lyrics", artist or "", lyrics_text)

    kb_rows = [
        [InlineKeyboardButton(text="🎨 Lyric Card ပုံထုတ်မယ်", callback_data=f"lcard|{card_id}")],
    ]
    if link_id and link_id in user_links:
        kb_rows.append(
            [
                InlineKeyboardButton(text="⚡ M4A ဒေါင်းမယ်", callback_data=f"dl|mp3|m4a|{link_id}"),
                InlineKeyboardButton(text="❤️ Save", callback_data=f"fav|add|{link_id}"),
            ]
        )
        kb_rows.append(
            [
                InlineKeyboardButton(text="🎧 MP3 320", callback_data=f"dl|mp3|320|{link_id}"),
                InlineKeyboardButton(text="🎬 Video (MP4)", callback_data=f"menu|video|{link_id}"),
            ]
        )
    kb_rows.append([InlineKeyboardButton(text="❌ ပိတ်မယ်", callback_data="close_msg")])
    markup = InlineKeyboardMarkup(inline_keyboard=kb_rows)

    if len(chunks) == 1:
        await safe_edit_text(chunks[0], chat_id, status_msg_id, reply_markup=markup, parse_mode=ParseMode.HTML)
    else:
        await safe_edit_text(chunks[0], chat_id, status_msg_id, parse_mode=ParseMode.HTML)
        for idx, ch in enumerate(chunks[1:], start=1):
            is_last = idx == len(chunks) - 1
            await bot.send_message(
                chat_id,
                ch,
                parse_mode=ParseMode.HTML,
                reply_markup=markup if is_last else None,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )


async def handle_get_lyrics_by_url(
    chat_id: int,
    user_id: int,
    status_msg_id: int,
    url: str,
    link_id: str | None = None,
    title_hint: str = "",
):
    global lyrics_fetch_hits
    lyrics_fetch_hits += 1

    cache_key = make_cache_key(url, "lyrics", "full")
    cached = await _get_cached_lyrics(cache_key)
    if cached and cached.get("lyrics"):
        await send_formatted_lyrics(
            chat_id,
            status_msg_id,
            cached.get("title") or title_hint or "သီချင်းစာသား",
            cached.get("artist") or "",
            cached["lyrics"],
            link_id=link_id,
        )
        return

    prefix = f"lyrurl_{chat_id}_{uuid.uuid4().hex[:6]}_"
    try:
        async with extract_semaphore:
            title = clean_media_title(title_hint)
            artist = ""
            lyrics_text = None
            debug_note = ""

            yt_lyrics_fallback = None
            if is_youtube_url(url):
                yt_info, yt_lyrics, _ = await asyncio.to_thread(_fetch_youtube_info_and_lyrics_sync, url)
                if isinstance(yt_info, dict):
                    if not title:
                        title = clean_media_title(yt_info.get("title"))
                    uploader = str(yt_info.get("uploader") or yt_info.get("channel") or "").strip()
                    if uploader and uploader.lower() != "unknown":
                        artist = uploader[:60]
                if yt_lyrics:
                    yt_lyrics_fallback = yt_lyrics

            # Prefer official LRCLIB database FIRST (studio-accurate order, casing & stanzas) over messy fan-channel YT captions/descriptions
            if title:
                lrc_res = await asyncio.to_thread(_fetch_lrclib_full_lyrics_sync, title, title)
                if lrc_res and lrc_res.get("lyrics"):
                    lyrics_text = lrc_res["lyrics"]
                    if lrc_res.get("title"):
                        title = lrc_res["title"]
                    if lrc_res.get("artist"):
                        artist = lrc_res["artist"]

            if not lyrics_text and yt_lyrics_fallback:
                lyrics_text = yt_lyrics_fallback

            if not lyrics_text and is_youtube_url(url):
                cm_lyrics = await asyncio.to_thread(_fetch_youtube_comment_lyrics_sync, url)
                if cm_lyrics:
                    lyrics_text = cm_lyrics

            if not lyrics_text and GEMINI_API_KEY and shutil.which("ffmpeg"):
                lyric_vid_url = url if _is_lyric_video_title(title) else ""
                if not lyric_vid_url and title:
                    lv_cands = await asyncio.to_thread(
                        _search_music_candidates_sync,
                        [f"{title} official lyrics video", f"{title} lyrics video"],
                        title,
                        3,
                    )
                    for cand in lv_cands:
                        if _is_lyric_video_title(cand.get("title") or ""):
                            lyric_vid_url = cand["url"]
                            break

                if lyric_vid_url:
                    await safe_edit_text(
                        "📜 Lyric Video ထဲက မူရင်းသီချင်းစာသားကို ဖတ်ယူနေပါတယ်... (၁၀–၂၀ စက္ကန့်ခန့် စောင့်ပါ)",
                        chat_id,
                        status_msg_id,
                    )
                    vid_lyrics, debug_note = await asyncio.to_thread(
                        _extract_lyrics_from_video_frames_sync,
                        lyric_vid_url,
                        prefix,
                        title,
                    )
                    if vid_lyrics:
                        lyrics_text = vid_lyrics

            if not lyrics_text and GEMINI_API_KEY and shutil.which("ffmpeg"):
                await safe_edit_text(
                    "🎧 သီချင်းအသံကနေ စာသားအပြည့်အစုံ ထုတ်ယူနေပါတယ်... (၁၀–၂၀ စက္ကန့်ခန့် စောင့်ပါ)",
                    chat_id,
                    status_msg_id,
                )
                mp3_path = await asyncio.to_thread(_download_audio_for_transcription_sync, url, prefix)
                if mp3_path:
                    tr_text, debug_note = await asyncio.to_thread(
                        _transcribe_lyrics_from_audio_sync,
                        mp3_path,
                        "audio/mp3",
                        title,
                    )
                    if tr_text:
                        lyrics_text = tr_text

            if not lyrics_text:
                msg = "❌ ဒီသီချင်းရဲ့ စာသားကို ရှာမတွေ့ပါ (အသံတီးလုံးသီးသန့် သို့မဟုတ် ဖိုင်ရှည်လွန်းနေတာ ဖြစ်နိုင်ပါတယ်)။"
                if user_id in OWNER_IDS and debug_note:
                    msg += f"\n\n🛠 Owner Debug:\n<code>{html.escape(debug_note[:250])}</code>"
                await safe_edit_text(msg, chat_id, status_msg_id, parse_mode=ParseMode.HTML)
                return

            final_title = title or "သီချင်းစာသား"
            _store_lyrics_cache(cache_key, final_title, artist, lyrics_text, url=url)
            record_download_stat(user_id)
            await send_formatted_lyrics(chat_id, status_msg_id, final_title, artist, lyrics_text, link_id=link_id)

    except Exception as e:
        print(f"[Get Lyrics By URL Error]: {e}")
        err_msg = "❌ သီချင်းစာသား ထုတ်ယူရာတွင် အမှားဖြစ်သွားပါတယ်။ ခဏနေမှ ပြန်စမ်းကြည့်ပါ။"
        if user_id in OWNER_IDS:
            err_msg += f"\n\n🛠 Owner Debug:\n<code>{html.escape(str(e)[:250])}</code>"
        await safe_edit_text(err_msg, chat_id, status_msg_id, parse_mode=ParseMode.HTML)
    finally:
        cleanup_temp_files(prefix)
        free_memory()


async def handle_get_lyrics_by_query(message: Message, query: str):
    global lyrics_fetch_hits
    clean_q = query.strip()
    if len(clean_q) < 2:
        await message.reply("⚠️ စာသားရှာချင်တဲ့ သီချင်းနာမည်ကို အနည်းဆုံး စာလုံး ၂ လုံး ရိုက်ပို့ပေးပါ။")
        return

    chat_id = message.chat.id
    user_id = message.from_user.id if message.from_user else 0
    lyrics_fetch_hits += 1

    status_msg = await message.reply(
        f"📜 <b>{html.escape(clean_q[:80])}</b> ရဲ့ သီချင်းစာသားကို ရှာဖွေနေပါတယ်...",
        parse_mode=ParseMode.HTML,
    )

    norm_q_key = f"q_{hashlib.sha256(clean_q.lower().encode('utf-8')).hexdigest()[:20]}"
    cached = await _get_cached_lyrics(norm_q_key)
    if cached and cached.get("lyrics"):
        lid = store_user_link(cached["url"], title=cached.get("title")) if cached.get("url") else None
        await send_formatted_lyrics(
            chat_id,
            status_msg.message_id,
            cached.get("title") or clean_q,
            cached.get("artist") or "",
            cached["lyrics"],
            link_id=lid,
        )
        return

    prefix = f"lyrq_{chat_id}_{uuid.uuid4().hex[:6]}_"
    try:
        async with extract_semaphore:
            yt_matches = await asyncio.to_thread(
                _search_music_candidates_sync,
                [f"{clean_q} official lyrics", f"{clean_q} lyrics", f"{clean_q} သီချင်းစာသား"],
                clean_q,
                4,
            )
            top_yt = yt_matches[0] if yt_matches else None
            top_url = top_yt["url"] if top_yt else ""
            top_lid = store_user_link(top_url, title=top_yt["title"]) if top_yt else None

            if top_url:
                url_cached = await _get_cached_lyrics(make_cache_key(top_url, "lyrics", "full"))
                if url_cached and url_cached.get("lyrics"):
                    _store_lyrics_cache(
                        norm_q_key,
                        url_cached.get("title") or clean_q,
                        url_cached.get("artist") or "",
                        url_cached["lyrics"],
                        url=top_url,
                    )
                    await send_formatted_lyrics(
                        chat_id,
                        status_msg.message_id,
                        url_cached.get("title") or clean_q,
                        url_cached.get("artist") or "",
                        url_cached["lyrics"],
                        link_id=top_lid,
                    )
                    return

            title = clean_media_title(top_yt["title"]) if top_yt else clean_q
            artist = ""
            lyrics_text = None
            debug_note = ""

            # Try LRCLIB with YouTube-enriched title first (e.g. "Taylor Swift - Love Story"), then raw query
            lrc_query_primary = title if (title and clean_q.lower() in title.lower()) else clean_q
            lrc_res = await asyncio.to_thread(_fetch_lrclib_full_lyrics_sync, lrc_query_primary, f"{clean_q} {title}")
            if not lrc_res and lrc_query_primary.lower() != clean_q.lower():
                lrc_res = await asyncio.to_thread(_fetch_lrclib_full_lyrics_sync, clean_q, f"{clean_q} {title}")
            if lrc_res and lrc_res.get("lyrics"):
                lyrics_text = lrc_res["lyrics"]
                title = lrc_res.get("title") or title
                artist = lrc_res.get("artist") or artist

            if not lyrics_text and yt_matches:
                def _scan_top_yt_lyrics_sync(urls: list[str]):
                    with ThreadPoolExecutor(max_workers=len(urls)) as pool:
                        futs = [pool.submit(_fetch_youtube_info_and_lyrics_sync, u) for u in urls]
                        res_list = []
                        for fut in futs:
                            try:
                                res_list.append(fut.result(timeout=18))
                            except Exception:
                                res_list.append((None, None, ""))
                        return res_list

                cand_urls = [it["url"] for it in yt_matches[:3] if it.get("url")]
                scanned = await asyncio.to_thread(_scan_top_yt_lyrics_sync, cand_urls)
                if scanned and isinstance(scanned[0][0], dict):
                    yt_info0 = scanned[0][0]
                    if yt_info0.get("title"):
                        title = clean_media_title(yt_info0.get("title")) or title
                    ch0 = str(yt_info0.get("uploader") or yt_info0.get("channel") or "").strip()
                    if ch0 and ch0.lower() != "unknown" and not artist:
                        artist = ch0[:60]

                # Retry LRCLIB once more with full YT metadata title before accepting fan-channel YT captions/descriptions
                if title and title.lower() != lrc_query_primary.lower():
                    lrc_res2 = await asyncio.to_thread(_fetch_lrclib_full_lyrics_sync, title, title)
                    if lrc_res2 and lrc_res2.get("lyrics"):
                        lyrics_text = lrc_res2["lyrics"]
                        title = lrc_res2.get("title") or title
                        artist = lrc_res2.get("artist") or artist

                if not lyrics_text:
                    best_sub = None
                    best_desc = None
                    for _, lyr_cand, src_tag in scanned:
                        if not lyr_cand:
                            continue
                        if src_tag == "subtitles" and not best_sub:
                            best_sub = lyr_cand
                        elif not best_desc:
                            best_desc = lyr_cand
                    if best_sub or best_desc:
                        lyrics_text = best_sub or best_desc

            if not lyrics_text and yt_matches:
                for cm_cand in yt_matches[:2]:
                    cm_u = cm_cand.get("url") or ""
                    if cm_u and is_youtube_url(cm_u):
                        cm_lyrics = await asyncio.to_thread(_fetch_youtube_comment_lyrics_sync, cm_u)
                        if cm_lyrics:
                            lyrics_text = cm_lyrics
                            break

            if not lyrics_text and yt_matches and GEMINI_API_KEY and shutil.which("ffmpeg"):
                def _lyric_vid_priority(cand: dict) -> tuple[int, int]:
                    t_low = (cand.get("title") or "").lower()
                    t_clean = re.sub(r"#\S+", " ", t_low)
                    is_off_lyr = 1 if re.search(r"\bofficial\s+lyrics?\b", t_clean) else 0
                    is_off = 1 if re.search(r"\bofficial\b", t_clean) else 0
                    tags = t_low.count("#")
                    return (is_off_lyr * 10 + is_off * 5 - tags * 3, -len(t_low))

                lyric_vid_cands = sorted(
                    [c for c in yt_matches if _is_lyric_video_title(c.get("title") or "") and c.get("url")],
                    key=_lyric_vid_priority,
                    reverse=True,
                )[:2]
                if lyric_vid_cands:
                    lv_title_clean = clean_media_title(lyric_vid_cands[0].get("title"))
                    if lv_title_clean and ("#" in title and "#" not in lv_title_clean):
                        title = lv_title_clean
                    await safe_edit_text(
                        f"📜 <b>{html.escape(title[:70])}</b> Lyric Video ထဲက မူရင်းစာသားကို ဖတ်ယူနေပါတယ်... (၁၅–၂၅ စက္ကန့်ခန့် စောင့်ပါ)",
                        chat_id,
                        status_msg.message_id,
                        parse_mode=ParseMode.HTML,
                    )
                    for lv_idx, lv_item in enumerate(lyric_vid_cands):
                        lv_prefix = f"{prefix}lv{lv_idx}_"
                        try:
                            dur_h = _duration_str_to_seconds(lv_item.get("duration") or "")
                            vid_lyrics, debug_note = await asyncio.to_thread(
                                _extract_lyrics_from_video_frames_sync,
                                lv_item["url"],
                                lv_prefix,
                                title,
                                dur_h,
                            )
                            if vid_lyrics:
                                lyrics_text = vid_lyrics
                                matched_t = clean_media_title(lv_item.get("title"))
                                if matched_t and ("#" in title or "official" in matched_t.lower()):
                                    title = matched_t
                                break
                        finally:
                            cleanup_temp_files(lv_prefix)

            if not lyrics_text and top_url and GEMINI_API_KEY and shutil.which("ffmpeg"):
                await safe_edit_text(
                    f"🎧 <b>{html.escape(title[:70])}</b> အသံကနေ စာသားအပြည့်အစုံ ထုတ်ယူနေပါတယ်... (၁၀–၂၀ စက္ကန့်ခန့် စောင့်ပါ)",
                    chat_id,
                    status_msg.message_id,
                    parse_mode=ParseMode.HTML,
                )
                mp3_path = await asyncio.to_thread(_download_audio_for_transcription_sync, top_url, prefix)
                if mp3_path:
                    tr_text, debug_note = await asyncio.to_thread(
                        _transcribe_lyrics_from_audio_sync,
                        mp3_path,
                        "audio/mp3",
                        title,
                    )
                    if tr_text:
                        lyrics_text = tr_text

            if not lyrics_text:
                msg = f"❌ <b>{html.escape(clean_q[:70])}</b> ရဲ့ သီချင်းစာသားကို ရှာမတွေ့ပါ။ သီချင်းနာမည် + အဆိုတော်နာမည် တွဲရိုက်ပြီး ပြန်စမ်းကြည့်ပါ။"
                if user_id in OWNER_IDS and debug_note:
                    msg += f"\n\n🛠 Owner Debug:\n<code>{html.escape(debug_note[:250])}</code>"
                await safe_edit_text(msg, chat_id, status_msg.message_id, parse_mode=ParseMode.HTML)
                return

            _store_lyrics_cache(norm_q_key, title, artist, lyrics_text, url=top_url)
            if top_url:
                _store_lyrics_cache(make_cache_key(top_url, "lyrics", "full"), title, artist, lyrics_text, url=top_url)

            record_download_stat(user_id)
            await send_formatted_lyrics(chat_id, status_msg.message_id, title, artist, lyrics_text, link_id=top_lid)

    except Exception as e:
        print(f"[Get Lyrics By Query Error]: {e}")
        err_msg = "❌ သီချင်းစာသား ရှာဖွေရာတွင် အမှားဖြစ်သွားပါတယ်။ ခဏနေမှ ပြန်စမ်းကြည့်ပါ။"
        if user_id in OWNER_IDS:
            err_msg += f"\n\n🛠 Owner Debug:\n<code>{html.escape(str(e)[:250])}</code>"
        await safe_edit_text(err_msg, chat_id, status_msg.message_id, parse_mode=ParseMode.HTML)
    finally:
        cleanup_temp_files(prefix)
        free_memory()


# ================= YouTube Video Burmese Summary =================
def _fetch_summary_cache_firestore_sync(cache_key: str) -> dict | None:
    if firestore_db is None or not cache_key:
        return None
    try:
        doc = firestore_db.collection("summary_cache").document(cache_key).get()
        if doc.exists:
            data = doc.to_dict() or {}
            if data.get("summary"):
                return data
    except Exception:
        pass
    return None


def _save_summary_cache_firestore_sync(cache_key: str, entry: dict):
    if firestore_db is None or not cache_key:
        return
    try:
        payload = dict(entry)
        payload["updated_at"] = datetime.now(timezone.utc).isoformat()
        firestore_db.collection("summary_cache").document(cache_key).set(payload, merge=True)
    except Exception:
        pass


def _fetch_youtube_transcript_for_summary_sync(url: str) -> dict | None:
    """Extracts YT metadata + manual OR auto-generated captions for accurate summarization."""
    yt_proxy, _ = get_youtube_proxy(auto_start=True)
    cookie_lines, _ = load_cookie_lines()
    tmp_cookie = os.path.join(DOWNLOAD_DIR, f"summeta_{uuid.uuid4().hex[:6]}.txt")
    cookie_path = write_temp_cookie_file(tmp_cookie, cookie_lines) if cookie_lines else None
    js_rt = get_yt_js_runtimes()

    info = None
    try:
        attempts = [(yt_proxy, True), (yt_proxy, False), (None, False)] if yt_proxy else [(None, True), (None, False)]
        for proxy, use_ck in attempts:
            opts = {
                "quiet": True,
                "no_warnings": True,
                "skip_download": True,
                "noplaylist": True,
                "socket_timeout": 12,
            }
            if js_rt:
                opts["js_runtimes"] = js_rt
                opts["remote_components"] = {"ejs:github"}
            if proxy:
                opts["proxy"] = proxy
            else:
                opts["source_address"] = "0.0.0.0"
            if use_ck and cookie_path:
                opts["cookiefile"] = cookie_path
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                    if info:
                        break
            except Exception:
                pass
    finally:
        if os.path.exists(tmp_cookie):
            try:
                os.remove(tmp_cookie)
            except Exception:
                pass
        free_memory()

    if not isinstance(info, dict):
        return None

    transcript = ""
    proxies_req = {"http": yt_proxy, "https": yt_proxy} if yt_proxy else None
    preferred_langs = ["my", "my-MM", "en", "en-US", "en-GB", "en-orig"]

    for cap_dict in (info.get("subtitles") or {}, info.get("automatic_captions") or {}):
        if transcript or not isinstance(cap_dict, dict) or not cap_dict:
            continue
        ordered_langs = [lg for lg in preferred_langs if lg in cap_dict] + [lg for lg in cap_dict if lg not in preferred_langs]
        for lg in ordered_langs[:4]:
            tracks = cap_dict.get(lg) or []
            picked_tr = None
            for ext_pref in ("json3", "vtt", "srv1"):
                for tr in tracks:
                    if isinstance(tr, dict) and tr.get("ext") == ext_pref and tr.get("url"):
                        picked_tr = tr
                        break
                if picked_tr:
                    break
            if not picked_tr:
                continue
            try:
                sr = requests.get(picked_tr["url"], headers=BROWSER_HEADERS, proxies=proxies_req, timeout=12)
                if sr.status_code == 200 and sr.text:
                    parsed = _parse_subtitle_payload(sr.text, picked_tr.get("ext", "vtt"))
                    if parsed and len(parsed) >= 120:
                        transcript = parsed[:24000]
                        break
            except Exception:
                pass

    return {
        "title": clean_media_title(info.get("title")) or "YouTube Video",
        "channel": str(info.get("uploader") or info.get("channel") or "").strip()[:60],
        "duration": int(float(info.get("duration") or 0)),
        "description": str(info.get("description") or "")[:3000],
        "transcript": transcript,
    }


def _summarize_video_content_sync(title: str, channel: str, transcript: str = "", description: str = "", audio_path: str | None = None) -> tuple[str | None, str]:
    prompt_header = (
        f"Video Title: {title}\n"
        f"Channel: {channel}\n\n"
        "Task: Summarize this video clearly and thoroughly in natural, easy-to-read Burmese (Myanmar Unicode).\n"
        "Output format rules:\n"
        "1. Start with a 1-2 sentence overview of what the video is about.\n"
        "2. Then list 4 to 7 concise key takeaways using bullet symbol '• '.\n"
        "3. End with 1 short concluding takeaway sentence.\n"
        "4. Use plain clean text (NO markdown bold ** or # headers, NO English preamble, NO mention of AI/transcript).\n"
    )
    if audio_path:
        with open(audio_path, "rb") as f:
            a_b64 = base64.b64encode(f.read()).decode("ascii")
        parsed, dbg = _call_gemini_generate_sync(
            prompt_header + "\nListen carefully to the audio and produce the Burmese summary.",
            audio_b64=a_b64,
            audio_mime_type="audio/mp3",
            use_search=False,
            as_json=False,
            max_tokens=2048,
            thinking_budget=512,
            timeout=80,
        )
    else:
        body = f"Transcript:\n{transcript[:22000]}" if transcript else f"Description:\n{description[:3000]}"
        parsed, dbg = _call_gemini_generate_sync(
            prompt_header + "\n" + body,
            use_search=False,
            as_json=False,
            max_tokens=2048,
            thinking_budget=512,
            timeout=45,
        )

    if not isinstance(parsed, dict):
        return None, dbg
    out = str(parsed.get("text") or parsed.get("raw_text") or "").strip()
    out = re.sub(r"\*\*(.*?)\*\*", r"\1", out)
    out = re.sub(r"^#+\s*", "", out, flags=re.MULTILINE).strip()
    if len(out) < 40:
        return None, dbg
    return out[:3400], dbg


async def handle_youtube_summary(chat_id: int, user_id: int, status_msg_id: int, url: str, link_id: str | None = None):
    global yt_summary_hits
    yt_summary_hits += 1

    if not GEMINI_API_KEY:
        await safe_edit_text("❌ ဗီဒီယို အနှစ်ချုပ်စနစ် လက်ရှိမဖွင့်ရသေးပါ။", chat_id, status_msg_id)
        return

    cache_key = make_cache_key(url, "summary", "mm")
    with cache_lock:
        cached = summary_text_cache.get(cache_key)
    if not cached and firestore_db is not None:
        cached = await asyncio.to_thread(_fetch_summary_cache_firestore_sync, cache_key)
        if cached:
            with cache_lock:
                if len(summary_text_cache) >= 150:
                    summary_text_cache.pop(next(iter(summary_text_cache)), None)
                summary_text_cache[cache_key] = cached

    def _build_sum_kb(lid: str | None) -> InlineKeyboardMarkup:
        rows = []
        if lid and lid in user_links:
            rows.append(
                [
                    InlineKeyboardButton(text="🎬 Video (MP4)", callback_data=f"menu|video|{lid}"),
                    InlineKeyboardButton(text="⚡ M4A Audio", callback_data=f"dl|mp3|m4a|{lid}"),
                ]
            )
            rows.append([InlineKeyboardButton(text="❤️ Save", callback_data=f"fav|add|{lid}")])
        rows.append([InlineKeyboardButton(text="❌ ပိတ်မယ်", callback_data="close_msg")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    if cached and cached.get("summary"):
        c_title = cached.get("title") or "YouTube Video"
        c_ch = cached.get("channel") or ""
        ch_line = f"\n👤 {html.escape(c_ch)}" if c_ch else ""
        sig = f"\n\n📥 via @{BOT_USERNAME}" if BOT_USERNAME else ""
        await safe_edit_text(
            f"🧠 <b>ဗီဒီယို အနှစ်ချုပ်</b>\n🎬 <b>{html.escape(c_title[:100])}</b>{ch_line}\n\n"
            f"{html.escape(cached['summary'])}{sig}",
            chat_id,
            status_msg_id,
            reply_markup=_build_sum_kb(link_id),
            parse_mode=ParseMode.HTML,
        )
        return

    prefix = f"sum_{chat_id}_{uuid.uuid4().hex[:6]}_"
    try:
        async with extract_semaphore:
            meta = await asyncio.to_thread(_fetch_youtube_transcript_for_summary_sync, url)
            if not meta:
                await safe_edit_text("❌ ဒီ YouTube ဗီဒီယို အချက်အလက်ကို ဖတ်မရပါ (Private ဖြစ်နေနိုင်ပါတယ်)။", chat_id, status_msg_id)
                return

            title = meta["title"]
            channel = meta["channel"]
            dur = meta["duration"]
            transcript = meta["transcript"]
            desc = meta["description"]
            summary_out = None
            dbg_note = ""

            if transcript:
                await safe_edit_text(
                    f"🧠 <b>{html.escape(title[:70])}</b> ကို မြန်မာလို အနှစ်ချုပ်နေပါတယ်...",
                    chat_id,
                    status_msg_id,
                    parse_mode=ParseMode.HTML,
                )
                summary_out, dbg_note = await asyncio.to_thread(_summarize_video_content_sync, title, channel, transcript, desc, None)
            elif dur <= 900 and shutil.which("ffmpeg"):
                await safe_edit_text(
                    f"🎧 <b>{html.escape(title[:70])}</b> အသံကို နားထောင်ပြီး မြန်မာလို အနှစ်ချုပ်နေပါတယ်... (၁၀–၂၀ စက္ကန့်ခန့် စောင့်ပါ)",
                    chat_id,
                    status_msg_id,
                    parse_mode=ParseMode.HTML,
                )
                mp3_p = await asyncio.to_thread(_download_audio_for_transcription_sync, url, prefix)
                if mp3_p:
                    summary_out, dbg_note = await asyncio.to_thread(_summarize_video_content_sync, title, channel, "", desc, mp3_p)
            elif len(desc.strip()) >= 120:
                summary_out, dbg_note = await asyncio.to_thread(_summarize_video_content_sync, title, channel, "", desc, None)

            if not summary_out:
                err_m = "❌ ဒီဗီဒီယိုမှာ စာတန်းထိုး (Captions) မပါတဲ့အပြင် အရှည်လွန်နေလို့ အနှစ်ချုပ်မရပါ။"
                if user_id in OWNER_IDS and dbg_note:
                    err_m += f"\n\n🛠 Owner Debug:\n<code>{html.escape(dbg_note[:240])}</code>"
                await safe_edit_text(err_m, chat_id, status_msg_id, parse_mode=ParseMode.HTML)
                return

            entry = {"title": title, "channel": channel, "summary": summary_out, "url": url}
            with cache_lock:
                if len(summary_text_cache) >= 150:
                    summary_text_cache.pop(next(iter(summary_text_cache)), None)
                summary_text_cache[cache_key] = entry
            if firestore_db is not None:
                asyncio.create_task(asyncio.to_thread(_save_summary_cache_firestore_sync, cache_key, entry))

            record_download_stat(user_id)
            ch_line = f"\n👤 {html.escape(channel)}" if channel else ""
            dur_line = f" [{format_duration_str(dur)}]" if dur else ""
            sig = f"\n\n📥 via @{BOT_USERNAME}" if BOT_USERNAME else ""
            await safe_edit_text(
                f"🧠 <b>ဗီဒီယို အနှစ်ချုပ်</b>\n🎬 <b>{html.escape(title[:100])}</b>{dur_line}{ch_line}\n\n"
                f"{html.escape(summary_out)}{sig}",
                chat_id,
                status_msg_id,
                reply_markup=_build_sum_kb(link_id),
                parse_mode=ParseMode.HTML,
            )
    except Exception as e:
        print(f"[YouTube Summary Error]: {e}")
        await safe_edit_text("❌ ဗီဒီယို အနှစ်ချုပ်ရာတွင် အမှားဖြစ်သွားပါတယ်။ ပြန်စမ်းကြည့်ပါ။", chat_id, status_msg_id)
    finally:
        cleanup_temp_files(prefix)
        free_memory()

# ================= Spotify Link -> YouTube Audio/Video Resolver =================
def _resolve_spotify_sync(url: str) -> dict | None:
    final_url = url.strip()
    try:
        r_head = requests.get(final_url, headers=BROWSER_HEADERS, timeout=12, allow_redirects=True)
        if r_head.url:
            final_url = r_head.url
        page_html = r_head.text[:400000] if r_head.status_code == 200 else ""
    except Exception as e:
        print(f"[Spotify Fetch Error]: {e}")
        page_html = ""

    m_kind = re.search(r"open\.spotify\.com/(?:intl-[a-z-]+/)?(track|playlist|album)/([A-Za-z0-9]+)", final_url)
    kind = m_kind.group(1) if m_kind else "track"
    sp_id = m_kind.group(2) if m_kind else ""

    # Playlist or Album via Spotify Embed __NEXT_DATA__ (No API Key Required)
    if kind in ("playlist", "album") and sp_id:
        try:
            emb_url = f"https://open.spotify.com/embed/{kind}/{sp_id}"
            r_emb = requests.get(emb_url, headers=BROWSER_HEADERS, timeout=12)
            if r_emb.status_code == 200:
                m_nd = re.search(
                    r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
                    r_emb.text,
                    re.DOTALL | re.IGNORECASE,
                )
                if m_nd:
                    nd = json.loads(m_nd.group(1))
                    entity = (
                        nd.get("props", {})
                        .get("pageProps", {})
                        .get("state", {})
                        .get("data", {})
                        .get("entity", {})
                    )
                    col_title = (entity.get("name") or entity.get("title") or f"Spotify {kind.title()}").strip()
                    track_list = entity.get("trackList") or []
                    tracks = []
                    for tr in track_list[:25]:
                        if not isinstance(tr, dict):
                            continue
                        t_name = (tr.get("title") or "").strip()
                        t_artist = (tr.get("subtitle") or "").strip()
                        dur_ms = int(tr.get("duration") or 0)
                        if t_name:
                            tracks.append(
                                {
                                    "title": t_name,
                                    "artist": t_artist,
                                    "duration": format_duration_str(dur_ms // 1000) if dur_ms > 0 else "",
                                }
                            )
                    if tracks:
                        return {"type": "collection", "kind": kind, "title": col_title, "tracks": tracks}
        except Exception as e:
            print(f"[Spotify Embed Parse Error]: {e}")

    # Single Track (oEmbed + OpenGraph Metadata)
    title = ""
    artist = ""
    thumb = ""
    try:
        r_oe = requests.get("https://open.spotify.com/oembed", params={"url": final_url}, headers=BROWSER_HEADERS, timeout=8)
        if r_oe.status_code == 200:
            oe = r_oe.json()
            title = (oe.get("title") or "").strip()
            thumb = (oe.get("thumbnail_url") or "").strip()
    except Exception:
        pass

    if page_html:
        if not title:
            m_t = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', page_html, re.IGNORECASE)
            if m_t:
                title = html.unescape(m_t.group(1)).strip()
        m_mus = re.search(r'<meta[^>]+name=["\']music:musician_description["\'][^>]+content=["\']([^"\']+)["\']', page_html, re.IGNORECASE)
        if m_mus:
            artist = html.unescape(m_mus.group(1)).strip()
        if not artist:
            m_desc = re.search(r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)["\']', page_html, re.IGNORECASE)
            if m_desc:
                desc = html.unescape(m_desc.group(1)).strip()
                # e.g. "Listen to Song on Spotify. Artist · Song · 2024." or "Artist · Song · 2024"
                desc_clean = re.sub(r"^Listen to .*? on Spotify\.\s*", "", desc, flags=re.IGNORECASE)
                parts_d = [p.strip() for p in re.split(r"[·•|]", desc_clean) if p.strip()]
                if parts_d:
                    artist = parts_d[0]
        if not title:
            m_ht = re.search(r"<title>(.*?)</title>", page_html, re.IGNORECASE | re.DOTALL)
            if m_ht:
                raw_t = html.unescape(m_ht.group(1)).strip()
                raw_t = re.sub(r"\s*\|\s*Spotify\s*$", "", raw_t, flags=re.IGNORECASE)
                m_by = re.match(r"^(.*?)\s*-\s*song(?: and lyrics)? by\s+(.*)$", raw_t, flags=re.IGNORECASE)
                if m_by:
                    title = m_by.group(1).strip()
                    if not artist:
                        artist = m_by.group(2).strip()
                else:
                    title = raw_t

    if not title:
        return None

    search_q = f"{artist} - {title}" if artist and artist.lower() not in title.lower() else title
    yt_items = _search_youtube_sync(search_q, max_results=3)
    return {
        "type": "track",
        "title": title,
        "artist": artist,
        "query": search_q,
        "thumb": thumb,
        "yt_results": yt_items,
    }


def render_spotify_collection_page(col_id: str, page: int = 0) -> tuple[str, InlineKeyboardMarkup] | tuple[None, None]:
    col = spotify_collections.get(col_id)
    if not col:
        return None, None
    tracks = col["tracks"]
    per_page = 8
    total_pages = max(1, (len(tracks) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    start = page * per_page
    chunk = tracks[start : start + per_page]

    lines = [
        f"🎧 <b>Spotify {col['kind'].title()}:</b> {html.escape(col['title'][:80])}",
        f"📄 စာမျက်နှာ {page + 1}/{total_pages} (စုစုပေါင်း {len(tracks)} ပုဒ်)\n",
    ]
    buttons = []
    for offset, tr in enumerate(chunk):
        idx = start + offset
        dur_p = f" [{tr['duration']}]" if tr["duration"] else ""
        art_p = f" • {html.escape(tr['artist'][:25])}" if tr["artist"] else ""
        lines.append(f"<b>{idx + 1}.</b> {html.escape(tr['title'][:60])}{dur_p}{art_p}")
        btn_lbl = f"{idx + 1}. {tr['title'][:36]}{'…' if len(tr['title']) > 36 else ''}{dur_p}"
        buttons.append([InlineKeyboardButton(text=btn_lbl, callback_data=f"sp_pick|{col_id}|{idx}")])

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️ ရှေ့", callback_data=f"sp_page|{col_id}|{page - 1}"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton(text="နောက် ▶️", callback_data=f"sp_page|{col_id}|{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([InlineKeyboardButton(text="❌ ပိတ်မယ်", callback_data="close_msg")])
    lines.append("\n👇 ဒေါင်းချင်တဲ့ သီချင်းကို နှိပ်ရွေးပါ:")
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


async def handle_spotify_url(message: Message, url: str):
    global spotify_hits
    spotify_hits += 1
    status_msg = await message.reply("🎧 Spotify Link ကို ဖတ်ပြီး သီချင်းရှာနေပါတယ်...")

    async with extract_semaphore:
        sp_data = await asyncio.to_thread(_resolve_spotify_sync, url)

    if not sp_data:
        await safe_edit_text(
            "❌ Spotify Link မှ သီချင်းအချက်အလက် ဖတ်မရပါ။ သီချင်းနာမည်ကို တိုက်ရိုက်ရိုက်ရှာပေးပါ။",
            message.chat.id,
            status_msg.message_id,
        )
        return

    if sp_data["type"] == "collection":
        if len(spotify_collections) >= 150:
            spotify_collections.pop(next(iter(spotify_collections)), None)
        col_id = uuid.uuid4().hex[:8]
        spotify_collections[col_id] = sp_data
        text_out, markup = render_spotify_collection_page(col_id, 0)
        await safe_edit_text(
            text_out,
            message.chat.id,
            status_msg.message_id,
            reply_markup=markup,
            parse_mode=ParseMode.HTML,
        )
        return

    yt_results = sp_data.get("yt_results") or []
    if not yt_results:
        await safe_edit_text(
            f"❌ <b>{html.escape(sp_data['query'][:80])}</b> ကို YouTube မှာ ရှာမတွေ့ပါ။",
            message.chat.id,
            status_msg.message_id,
            parse_mode=ParseMode.HTML,
        )
        return

    top = yt_results[0]
    display_title = f"{sp_data['artist']} - {sp_data['title']}" if sp_data["artist"] else sp_data["title"]
    link_id = store_user_link(top["url"], title=display_title)
    dur_part = f" [{top['duration']}]" if top.get("duration") else ""
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⚡ M4A (အမြန်ဆုံး • မူရင်းအသံ)", callback_data=f"dl|mp3|m4a|{link_id}")],
            [
                InlineKeyboardButton(text="🎧 MP3 320 kbps", callback_data=f"dl|mp3|320|{link_id}"),
                InlineKeyboardButton(text="🎵 MP3 192 kbps", callback_data=f"dl|mp3|192|{link_id}"),
            ],
            [
                InlineKeyboardButton(text="🎬 Video (MP4)", callback_data=f"menu|video|{link_id}"),
                InlineKeyboardButton(text="🖼 Thumbnail", callback_data=f"dl|photo|best|{link_id}"),
            ],
            [InlineKeyboardButton(text="📜 သီချင်းစာသား (Lyrics)", callback_data=f"dl|lyrics|full|{link_id}")],
        ]
    )
    await safe_edit_text(
        f"🎧 <b>Spotify Track တွေ့ပါပြီ!</b>\n\n"
        f"🎵 <b>{html.escape(display_title[:100])}</b>{dur_part}\n"
        f"👇 ဒေါင်းချင်တဲ့ Format ကို နှိပ်ရွေးပါ:",
        message.chat.id,
        status_msg.message_id,
        reply_markup=kb,
        parse_mode=ParseMode.HTML,
    )


# ================= YouTube Playlist Selector =================
def _extract_youtube_playlist_sync(url: str, max_items: int = 25) -> dict | None:
    pl_id = extract_youtube_playlist_id(url)
    target_url = f"https://www.youtube.com/playlist?list={pl_id}" if pl_id else url
    yt_proxy, _ = get_youtube_proxy(auto_start=True)
    attempts = [yt_proxy, None] if yt_proxy else [None]

    for proxy in attempts:
        opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "extract_flat": "in_playlist",
            "noplaylist": False,
            "playlistend": max_items,
            "socket_timeout": 15,
        }
        if proxy:
            opts["proxy"] = proxy
        else:
            opts["source_address"] = "0.0.0.0"

        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(target_url, download=False)
                if not info:
                    continue
                entries = (info or {}).get("entries") or []
                items = []
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    vid_id = entry.get("id")
                    e_url = entry.get("url") or ""
                    if vid_id and len(str(vid_id)) == 11:
                        item_url = f"https://www.youtube.com/watch?v={vid_id}"
                    elif e_url.startswith(("http://", "https://")):
                        item_url = e_url
                    else:
                        continue
                    t = (entry.get("title") or "Untitled").strip()
                    if t in ("[Deleted video]", "[Private video]"):
                        continue
                    items.append(
                        {
                            "url": item_url,
                            "title": t,
                            "duration": format_duration_str(entry.get("duration")),
                        }
                    )
                if items:
                    return {
                        "title": (info.get("title") or "YouTube Playlist").strip()[:90],
                        "entries": items,
                    }
        except Exception as e:
            print(f"[YT Playlist Extract Error proxy={bool(proxy)}]: {e}")
        finally:
            free_memory()
    return None


def render_playlist_page(pl_key: str, page: int = 0) -> tuple[str, InlineKeyboardMarkup] | tuple[None, None]:
    pl = user_playlists.get(pl_key)
    if not pl:
        return None, None
    entries = pl["entries"]
    per_page = 8
    total_pages = max(1, (len(entries) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    start = page * per_page
    chunk = entries[start : start + per_page]

    lines = [
        f"📋 <b>YouTube Playlist:</b> {html.escape(pl['title'])}",
        f"📄 စာမျက်နှာ {page + 1}/{total_pages} (ထိပ်ဆုံး {len(entries)} ပုဒ်)\n",
    ]
    buttons = []
    for offset, item in enumerate(chunk):
        idx = start + offset
        dur_p = f" [{item['duration']}]" if item["duration"] else ""
        lines.append(f"<b>{idx + 1}.</b> {html.escape(item['title'][:65])}{dur_p}")
        btn_lbl = f"{idx + 1}. {item['title'][:36]}{'…' if len(item['title']) > 36 else ''}{dur_p}"
        buttons.append([InlineKeyboardButton(text=btn_lbl, callback_data=f"pl_pick|{pl_key}|{idx}")])

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️ ရှေ့", callback_data=f"pl_page|{pl_key}|{page - 1}"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton(text="နောက် ▶️", callback_data=f"pl_page|{pl_key}|{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([InlineKeyboardButton(text="❌ ပိတ်မယ်", callback_data="close_msg")])
    lines.append("\n👇 ဒေါင်းချင်တဲ့ အပုဒ်ကို နှိပ်ရွေးပါ:")
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


async def open_youtube_playlist_view(chat_id: int, msg_id: int, url: str):
    await safe_edit_text("📋 YouTube Playlist ထဲက သီချင်းစာရင်း ဆွဲယူနေပါတယ်...", chat_id, msg_id)
    async with extract_semaphore:
        pl_data = await asyncio.to_thread(_extract_youtube_playlist_sync, url, 25)

    if not pl_data or not pl_data.get("entries"):
        await safe_edit_text(
            "❌ Playlist ဖတ်မရပါ (Private Playlist ဖြစ်နေနိုင်ပါတယ်)။",
            chat_id,
            msg_id,
        )
        return

    if len(user_playlists) >= 150:
        user_playlists.pop(next(iter(user_playlists)), None)
    pl_key = uuid.uuid4().hex[:8]
    user_playlists[pl_key] = pl_data
    text_out, markup = render_playlist_page(pl_key, 0)
    await safe_edit_text(text_out, chat_id, msg_id, reply_markup=markup, parse_mode=ParseMode.HTML)


# ================= Media Tools (FFmpeg Converter / Effects / Trim / Shazam) =================
def build_media_tools_menu(media_id: str, kind: str) -> InlineKeyboardMarkup:
    rows = []
    if kind in ("video", "video_note"):
        top_row = [InlineKeyboardButton(text="🎵 MP3 ထုတ်မယ်", callback_data=f"mt|mp3|{media_id}")]
        if kind == "video":
            top_row.append(InlineKeyboardButton(text="⭕ Video Note (အဝိုင်း)", callback_data=f"mt|vnote|{media_id}"))
        rows.append(top_row)
        rows.append(
            [
                InlineKeyboardButton(text="🎭 Video Sticker", callback_data=f"mt|vsticker|{media_id}"),
                InlineKeyboardButton(text="🎞 GIF ပြောင်းမယ်", callback_data=f"mt|gif|{media_id}"),
                InlineKeyboardButton(text="📦 ချုံ့မယ်", callback_data=f"mt|compress|{media_id}"),
            ]
        )
    rows.append([InlineKeyboardButton(text="✂️ အပိုင်းဖြတ်မယ် (Trim / Ringtone)", callback_data=f"mt|trim|{media_id}")])
    rows.append(
        [
            InlineKeyboardButton(text="🌙 Slowed + Reverb", callback_data=f"mt|slowed|{media_id}"),
            InlineKeyboardButton(text="🔊 Bass Boost", callback_data=f"mt|bass|{media_id}"),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(text="🎤 Karaoke (Vocal Cut)", callback_data=f"mt|karaoke|{media_id}"),
            InlineKeyboardButton(text="🎧 8D Audio", callback_data=f"mt|8d|{media_id}"),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(text="⚡ Nightcore", callback_data=f"mt|nightcore|{media_id}"),
            InlineKeyboardButton(text="🏷 Tag / Cover ပြင်မယ်", callback_data=f"mt|tagedit|{media_id}"),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(text="🎧 ဘာသီချင်းလဲ?", callback_data=f"mt|shazam|{media_id}"),
            InlineKeyboardButton(text="📜 စာသားထုတ်မယ်", callback_data=f"mt|lyrics|{media_id}"),
        ]
    )
    rows.append([InlineKeyboardButton(text="❌ ပိတ်မယ်", callback_data="close_msg")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _run_ffmpeg_sync(cmd: list[str], timeout: int = 120) -> tuple[bool, str]:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if res.returncode == 0:
            return True, ""
        return False, (res.stderr or res.stdout or "FFmpeg error").strip()[-300:]
    except Exception as e:
        return False, str(e)[:250]


async def _recognize_shazam_clip(clip_path: str) -> dict | None:
    if not HAS_SHAZAMIO:
        return None
    from shazamio import Shazam

    shazam = Shazam()
    if hasattr(shazam, "recognize"):
        return await shazam.recognize(clip_path)
    return await shazam.recognize_song(clip_path)


async def run_media_tool_job(
    chat_id: int,
    user_id: int,
    msg_id: int,
    media_id: str,
    action: str,
    trim_range: tuple[float, float] | None = None,
    tag_info: dict | None = None,
):
    global media_tools_hits
    item = user_media_items.get(media_id)
    if not item:
        await safe_edit_text("⚠️ ဖိုင်သက်တမ်းကုန်သွားပါပြီ။ ဖိုင်ကို ပြန်ပို့ပေးပါ။", chat_id, msg_id)
        return

    if not shutil.which("ffmpeg"):
        await safe_edit_text("❌ Server မှာ FFmpeg မရှိလို့ Media Tool သုံးမရပါ။", chat_id, msg_id)
        return

    if action == "shazam" and not HAS_SHAZAMIO and not GEMINI_API_KEY:
        hint = (
            "\n\n🛠 Owner Fix:\n<code>/opt/mm-video-saver/venv/bin/pip install shazamio && systemctl restart mmbot</code>"
            if user_id in OWNER_IDS
            else ""
        )
        await safe_edit_text(
            f"❌ သီချင်းဖော်ထုတ်စနစ် ခဏအသုံးပြုမရသေးပါ။{hint}",
            chat_id,
            msg_id,
            parse_mode=ParseMode.HTML,
        )
        return

    allowed, used_today, limit_val = check_daily_limit(user_id)
    if not allowed:
        await safe_edit_text(
            f"⚠️ ယနေ့အတွက် အသုံးပြုခွင့် ({used_today}/{limit_val}) ပြည့်သွားပါပြီ။ မနက်ဖြန်မှ ပြန်သုံးပေးပါ။",
            chat_id,
            msg_id,
        )
        return

    prefix = f"mt_{chat_id}_{uuid.uuid4().hex[:6]}_"
    in_path = os.path.join(DOWNLOAD_DIR, f"{prefix}in.bin")
    out_path = ""

    async with media_tools_semaphore:
        try:
            await safe_edit_text("⏳ ဖိုင်ကို Server မှ ဆွဲယူနေပါတယ်...", chat_id, msg_id)
            tg_file = await bot.get_file(item["file_id"])
            await bot.download_file(tg_file.file_path, destination=in_path)

            base_title = clean_media_title(item.get("title")) or "Media"
            performer = (item.get("performer") or "").strip()[:64]
            kind = item.get("kind", "audio")

            # Generic title ဖြစ်နေရင် ဖိုင်အတွင်း embedded metadata (ffprobe) ထဲက မူရင်းနာမည် ထပ်ရှာမည်
            if base_title in ("Video", "Audio", "Media", "Voice Note", "Video Note"):
                probed_t, probed_a = await asyncio.to_thread(probe_file_metadata_sync, in_path)
                if probed_t:
                    base_title = probed_t
                if probed_a and not performer:
                    performer = probed_a
            base_title = base_title[:64]

            if action == "mp3":
                await safe_edit_text("🎵 MP3 အသံသီးသန့် ခွဲထုတ်နေပါတယ်...", chat_id, msg_id)
                out_path = os.path.join(DOWNLOAD_DIR, f"{prefix}out.mp3")
                cmd = ["ffmpeg", "-y", "-i", in_path, "-vn", "-c:a", "libmp3lame", "-b:a", "192k", "-metadata", f"title={base_title}"]
                if performer:
                    cmd += ["-metadata", f"artist={performer}"]
                cmd += ["-threads", "1", out_path]
                ok, err = await asyncio.to_thread(_run_ffmpeg_sync, cmd)
                if not ok or not os.path.exists(out_path):
                    raise RuntimeError(err or "MP3 conversion failed")
                sent_mt = await bot.send_audio(
                    chat_id,
                    audio=FSInputFile(out_path, filename=sanitize_filename(base_title, "mp3", "Audio")),
                    title=base_title,
                    performer=performer or None,
                    caption=f"🎵 {base_title} (MP3 Extracted){bot_signature()}",
                )
                remember_sent_file_meta(sent_mt, base_title, performer)

            elif action == "vnote":
                await safe_edit_text("⭕ Video Note (အဝိုင်းဗီဒီယို) ပြောင်းနေပါတယ်...", chat_id, msg_id)
                out_path = os.path.join(DOWNLOAD_DIR, f"{prefix}vnote.mp4")
                cmd = [
                    "ffmpeg",
                    "-y",
                    "-i",
                    in_path,
                    "-t",
                    "60",
                    "-vf",
                    "crop='min(iw,ih)':'min(iw,ih)',scale=384:384",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-crf",
                    "26",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "96k",
                    "-movflags",
                    "+faststart",
                    "-threads",
                    "1",
                    out_path,
                ]
                ok, err = await asyncio.to_thread(_run_ffmpeg_sync, cmd, 150)
                if not ok or not os.path.exists(out_path):
                    raise RuntimeError(err or "Video Note conversion failed")
                dur_val = min(int(item.get("duration") or 0), 60) or None
                await bot.send_video_note(chat_id, video_note=FSInputFile(out_path), duration=dur_val, length=384)

            elif action == "slowed":
                await safe_edit_text("🌙 Slowed + Reverb Effect ထည့်နေပါတယ်...", chat_id, msg_id)
                out_path = os.path.join(DOWNLOAD_DIR, f"{prefix}slowed.mp3")
                out_title = f"{base_title} (Slowed + Reverb)"[:64]
                cmd = [
                    "ffmpeg",
                    "-y",
                    "-i",
                    in_path,
                    "-vn",
                    "-af",
                    "asetrate=44100*0.86,aresample=44100,aecho=0.8:0.88:60:0.4",
                    "-c:a",
                    "libmp3lame",
                    "-b:a",
                    "192k",
                    "-metadata",
                    f"title={out_title}",
                ]
                if performer:
                    cmd += ["-metadata", f"artist={performer}"]
                cmd += ["-threads", "1", out_path]
                ok, err = await asyncio.to_thread(_run_ffmpeg_sync, cmd)
                if not ok or not os.path.exists(out_path):
                    raise RuntimeError(err or "Slowed + Reverb failed")
                sent_mt = await bot.send_audio(
                    chat_id,
                    audio=FSInputFile(out_path, filename=sanitize_filename(out_title, "mp3", "Slowed")),
                    title=out_title,
                    performer=performer or None,
                    caption=f"🌙 {base_title} (Slowed + Reverb){bot_signature()}",
                )
                remember_sent_file_meta(sent_mt, base_title, performer)

            elif action == "bass":
                await safe_edit_text("🔊 Bass Boost Effect ထည့်နေပါတယ်...", chat_id, msg_id)
                out_path = os.path.join(DOWNLOAD_DIR, f"{prefix}bass.mp3")
                out_title = f"{base_title} (Bass Boosted)"[:64]
                cmd = [
                    "ffmpeg",
                    "-y",
                    "-i",
                    in_path,
                    "-vn",
                    "-af",
                    "bass=g=8:f=110:w=0.6,dynaudnorm=f=150:g=15",
                    "-c:a",
                    "libmp3lame",
                    "-b:a",
                    "192k",
                    "-metadata",
                    f"title={out_title}",
                ]
                if performer:
                    cmd += ["-metadata", f"artist={performer}"]
                cmd += ["-threads", "1", out_path]
                ok, err = await asyncio.to_thread(_run_ffmpeg_sync, cmd)
                if not ok or not os.path.exists(out_path):
                    raise RuntimeError(err or "Bass Boost failed")
                sent_mt = await bot.send_audio(
                    chat_id,
                    audio=FSInputFile(out_path, filename=sanitize_filename(out_title, "mp3", "BassBoost")),
                    title=out_title,
                    performer=performer or None,
                    caption=f"🔊 {base_title} (Bass Boosted){bot_signature()}",
                )
                remember_sent_file_meta(sent_mt, base_title, performer)

            elif action == "karaoke":
                await safe_edit_text("🎤 အဆိုတော်အသံလျှော့ပြီး Karaoke Backing Track ထုတ်နေပါတယ်...", chat_id, msg_id)
                out_path = os.path.join(DOWNLOAD_DIR, f"{prefix}karaoke.mp3")
                out_title = f"{base_title} (Karaoke)"[:64]
                cmd = [
                    "ffmpeg",
                    "-y",
                    "-i",
                    in_path,
                    "-vn",
                    "-af",
                    "aformat=channel_layouts=stereo,stereotools=mlev=0.02:slev=1.35,dynaudnorm=f=150:g=12",
                    "-c:a",
                    "libmp3lame",
                    "-b:a",
                    "192k",
                    "-metadata",
                    f"title={out_title}",
                ]
                if performer:
                    cmd += ["-metadata", f"artist={performer}"]
                cmd += ["-threads", "1", out_path]
                ok, err = await asyncio.to_thread(_run_ffmpeg_sync, cmd)
                if not ok or not os.path.exists(out_path):
                    raise RuntimeError(err or "Karaoke vocal reduction failed")
                sent_mt = await bot.send_audio(
                    chat_id,
                    audio=FSInputFile(out_path, filename=sanitize_filename(out_title, "mp3", "Karaoke")),
                    title=out_title,
                    performer=performer or None,
                    caption=f"🎤 {base_title} (Karaoke Backing Track){bot_signature()}",
                )
                remember_sent_file_meta(sent_mt, base_title, performer)

            elif action == "8d":
                await safe_edit_text("🎧 8D Surround Audio Effect ထည့်နေပါတယ်... (နားကြပ်နဲ့ နားထောင်ပါ)", chat_id, msg_id)
                out_path = os.path.join(DOWNLOAD_DIR, f"{prefix}8d.mp3")
                out_title = f"{base_title} (8D Audio)"[:64]
                cmd = [
                    "ffmpeg",
                    "-y",
                    "-i",
                    in_path,
                    "-vn",
                    "-af",
                    "aformat=channel_layouts=stereo,apulsator=hz=0.125:amount=0.85,aecho=0.8:0.88:45:0.35",
                    "-c:a",
                    "libmp3lame",
                    "-b:a",
                    "192k",
                    "-metadata",
                    f"title={out_title}",
                ]
                if performer:
                    cmd += ["-metadata", f"artist={performer}"]
                cmd += ["-threads", "1", out_path]
                ok, err = await asyncio.to_thread(_run_ffmpeg_sync, cmd)
                if not ok or not os.path.exists(out_path):
                    raise RuntimeError(err or "8D Audio failed")
                sent_mt = await bot.send_audio(
                    chat_id,
                    audio=FSInputFile(out_path, filename=sanitize_filename(out_title, "mp3", "8DAudio")),
                    title=out_title,
                    performer=performer or None,
                    caption=f"🎧 {base_title} (8D Audio • Use Headphones){bot_signature()}",
                )
                remember_sent_file_meta(sent_mt, base_title, performer)

            elif action == "nightcore":
                await safe_edit_text("⚡ Nightcore (Speed + Pitch) Effect ထည့်နေပါတယ်...", chat_id, msg_id)
                out_path = os.path.join(DOWNLOAD_DIR, f"{prefix}nightcore.mp3")
                out_title = f"{base_title} (Nightcore)"[:64]
                cmd = [
                    "ffmpeg",
                    "-y",
                    "-i",
                    in_path,
                    "-vn",
                    "-af",
                    "asetrate=44100*1.22,aresample=44100,bass=g=3:f=100",
                    "-c:a",
                    "libmp3lame",
                    "-b:a",
                    "192k",
                    "-metadata",
                    f"title={out_title}",
                ]
                if performer:
                    cmd += ["-metadata", f"artist={performer}"]
                cmd += ["-threads", "1", out_path]
                ok, err = await asyncio.to_thread(_run_ffmpeg_sync, cmd)
                if not ok or not os.path.exists(out_path):
                    raise RuntimeError(err or "Nightcore failed")
                sent_mt = await bot.send_audio(
                    chat_id,
                    audio=FSInputFile(out_path, filename=sanitize_filename(out_title, "mp3", "Nightcore")),
                    title=out_title,
                    performer=performer or None,
                    caption=f"⚡ {base_title} (Nightcore){bot_signature()}",
                )
                remember_sent_file_meta(sent_mt, base_title, performer)

            elif action == "vsticker":
                await safe_edit_text("🎭 Telegram Video Sticker (.webm • 512px) ပြောင်းနေပါတယ်...", chat_id, msg_id)
                out_path = os.path.join(DOWNLOAD_DIR, f"{prefix}sticker.webm")
                vf_stk = "scale='if(gt(iw,ih),512,-2)':'if(gt(iw,ih),-2,512)',fps=30"
                cmd = [
                    "ffmpeg",
                    "-y",
                    "-i",
                    in_path,
                    "-t",
                    "2.95",
                    "-an",
                    "-vf",
                    vf_stk,
                    "-c:v",
                    "libvpx-vp9",
                    "-b:v",
                    "420k",
                    "-pix_fmt",
                    "yuva420p",
                    "-deadline",
                    "realtime",
                    "-cpu-used",
                    "4",
                    "-threads",
                    "1",
                    out_path,
                ]
                ok, err = await asyncio.to_thread(_run_ffmpeg_sync, cmd, 120)
                if ok and os.path.exists(out_path) and os.path.getsize(out_path) > 250 * 1024:
                    cmd_low = [
                        "ffmpeg",
                        "-y",
                        "-i",
                        in_path,
                        "-t",
                        "2.90",
                        "-an",
                        "-vf",
                        "scale='if(gt(iw,ih),512,-2)':'if(gt(iw,ih),-2,512)',fps=20",
                        "-c:v",
                        "libvpx-vp9",
                        "-b:v",
                        "200k",
                        "-pix_fmt",
                        "yuva420p",
                        "-deadline",
                        "realtime",
                        "-cpu-used",
                        "4",
                        "-threads",
                        "1",
                        out_path,
                    ]
                    ok, err = await asyncio.to_thread(_run_ffmpeg_sync, cmd_low, 120)
                if not ok or not os.path.exists(out_path):
                    raise RuntimeError(err or "Video Sticker conversion failed")
                try:
                    await bot.send_sticker(chat_id, sticker=FSInputFile(out_path))
                except Exception:
                    await bot.send_document(
                        chat_id,
                        document=FSInputFile(out_path, filename=sanitize_filename(base_title, "webm", "Sticker")),
                        caption=f"🎭 Video Sticker ဖိုင် (.webm — @Stickers မှာ တန်းထည့်သုံးနိုင်ပါတယ်){bot_signature()}",
                    )

            elif action == "gif":
                await safe_edit_text("🎞 Looping GIF ပြောင်းနေပါတယ်...", chat_id, msg_id)
                out_path = os.path.join(DOWNLOAD_DIR, f"{prefix}anim.mp4")
                cmd = [
                    "ffmpeg",
                    "-y",
                    "-i",
                    in_path,
                    "-t",
                    "20",
                    "-an",
                    "-vf",
                    "fps=15,scale='min(480,iw)':-2",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-crf",
                    "26",
                    "-pix_fmt",
                    "yuv420p",
                    "-movflags",
                    "+faststart",
                    "-threads",
                    "1",
                    out_path,
                ]
                ok, err = await asyncio.to_thread(_run_ffmpeg_sync, cmd, 120)
                if not ok or not os.path.exists(out_path):
                    raise RuntimeError(err or "GIF conversion failed")
                await bot.send_animation(
                    chat_id,
                    animation=FSInputFile(out_path, filename=sanitize_filename(base_title, "mp4", "Animation")),
                    caption=f"🎞 {base_title} (GIF){bot_signature()}",
                )

            elif action == "compress":
                orig_mb = os.path.getsize(in_path) / (1024 * 1024)
                await safe_edit_text(f"📦 ဗီဒီယိုဖိုင်ဆိုဒ် ({orig_mb:.1f} MB) ကို ချုံ့နေပါတယ်...", chat_id, msg_id)
                out_path = os.path.join(DOWNLOAD_DIR, f"{prefix}comp.mp4")
                cmd = [
                    "ffmpeg",
                    "-y",
                    "-i",
                    in_path,
                    "-vf",
                    "scale='min(640,iw)':-2",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-crf",
                    "30",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "96k",
                    "-movflags",
                    "+faststart",
                    "-threads",
                    "1",
                    out_path,
                ]
                ok, err = await asyncio.to_thread(_run_ffmpeg_sync, cmd, 180)
                if not ok or not os.path.exists(out_path):
                    raise RuntimeError(err or "Video compression failed")
                new_mb = os.path.getsize(out_path) / (1024 * 1024)
                saved_pct = max(0, int((orig_mb - new_mb) * 100 / orig_mb)) if orig_mb > 0 else 0
                sent_mt = await bot.send_video(
                    chat_id,
                    video=FSInputFile(out_path, filename=sanitize_filename(f"{base_title} (Compressed)", "mp4", "Compressed")),
                    caption=f"📦 {base_title} ({orig_mb:.1f} MB → {new_mb:.1f} MB, -{saved_pct}%){bot_signature()}",
                    supports_streaming=True,
                )
                remember_sent_file_meta(sent_mt, base_title, performer)

            elif action == "tagedit" and isinstance(tag_info, dict):
                await safe_edit_text("🏷 MP3 Tag / Album Cover ပြင်ဆင်ထည့်သွင်းနေပါတယ်...", chat_id, msg_id)
                new_t = (tag_info.get("title") or base_title or "Audio").strip()[:64]
                new_a = (tag_info.get("artist") or performer or "").strip()[:64]
                cover_fid = tag_info.get("cover_file_id") or ""
                out_path = os.path.join(DOWNLOAD_DIR, f"{prefix}tagged.mp3")
                thumb_jpg = None

                if cover_fid:
                    raw_cov = os.path.join(DOWNLOAD_DIR, f"{prefix}cov_raw.jpg")
                    sq_cov = os.path.join(DOWNLOAD_DIR, f"{prefix}cov_sq.jpg")
                    cov_tg = await bot.get_file(cover_fid)
                    await bot.download_file(cov_tg.file_path, destination=raw_cov)
                    ok_sq, _ = await asyncio.to_thread(
                        _run_ffmpeg_sync,
                        ["ffmpeg", "-y", "-i", raw_cov, "-vf", "crop='min(iw,ih)':'min(iw,ih)',scale=320:320", "-q:v", "4", sq_cov],
                        20,
                    )
                    if ok_sq and os.path.exists(sq_cov):
                        thumb_jpg = sq_cov

                if thumb_jpg:
                    cmd = [
                        "ffmpeg",
                        "-y",
                        "-i",
                        in_path,
                        "-i",
                        thumb_jpg,
                        "-map",
                        "0:a",
                        "-map",
                        "1:v",
                        "-c:a",
                        "libmp3lame",
                        "-b:a",
                        "192k",
                        "-c:v",
                        "mjpeg",
                        "-id3v2_version",
                        "3",
                        "-disposition:v",
                        "attached_pic",
                        "-metadata",
                        f"title={new_t}",
                    ]
                else:
                    cmd = [
                        "ffmpeg",
                        "-y",
                        "-i",
                        in_path,
                        "-vn",
                        "-c:a",
                        "libmp3lame",
                        "-b:a",
                        "192k",
                        "-id3v2_version",
                        "3",
                        "-metadata",
                        f"title={new_t}",
                    ]
                if new_a:
                    cmd += ["-metadata", f"artist={new_a}"]
                cmd += ["-threads", "1", out_path]
                ok, err = await asyncio.to_thread(_run_ffmpeg_sync, cmd, 90)
                if not ok or not os.path.exists(out_path):
                    raise RuntimeError(err or "MP3 Tag/Cover edit failed")
                cap_lbl = f"{new_a} - {new_t}" if new_a else new_t
                sent_mt = await bot.send_audio(
                    chat_id,
                    audio=FSInputFile(out_path, filename=sanitize_filename(cap_lbl, "mp3", "Audio")),
                    thumbnail=FSInputFile(thumb_jpg) if thumb_jpg else None,
                    title=new_t,
                    performer=new_a or None,
                    caption=f"🏷 {cap_lbl}{bot_signature()}",
                )
                remember_sent_file_meta(sent_mt, new_t, new_a)

            elif action == "trim" and trim_range:
                start_s, end_s = trim_range
                clip_len = end_s - start_s
                if clip_len > 600:
                    await safe_edit_text("⚠️ တစ်ကြိမ်လျှင် ၁၀ မိနစ် (600s) အတွင်းသာ ဖြတ်နိုင်ပါတယ်။", chat_id, msg_id)
                    return
                tag = f"{format_duration_str(start_s) or '00:00'}-{format_duration_str(end_s) or '00:00'}"
                await safe_edit_text(f"✂️ {tag} အပိုင်းကို ဖြတ်ထုတ်နေပါတယ်...", chat_id, msg_id)

                if kind in ("video", "video_note"):
                    out_path = os.path.join(DOWNLOAD_DIR, f"{prefix}trim.mp4")
                    cmd = [
                        "ffmpeg",
                        "-y",
                        "-ss",
                        f"{start_s:.2f}",
                        "-i",
                        in_path,
                        "-t",
                        f"{clip_len:.2f}",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "veryfast",
                        "-crf",
                        "24",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "128k",
                        "-metadata",
                        f"title={base_title}",
                        "-movflags",
                        "+faststart",
                        "-threads",
                        "1",
                        out_path,
                    ]
                    ok, err = await asyncio.to_thread(_run_ffmpeg_sync, cmd, 150)
                    if not ok or not os.path.exists(out_path):
                        raise RuntimeError(err or "Video trim failed")
                    sent_mt = await bot.send_video(
                        chat_id,
                        video=FSInputFile(out_path, filename=sanitize_filename(f"{base_title} ({tag})", "mp4", "Trimmed")),
                        caption=f"✂️ {base_title} ({tag}){bot_signature()}",
                        supports_streaming=True,
                    )
                    remember_sent_file_meta(sent_mt, base_title, performer)
                else:
                    out_path = os.path.join(DOWNLOAD_DIR, f"{prefix}trim.mp3")
                    out_title = f"{base_title} ({tag})"[:64]
                    cmd = [
                        "ffmpeg",
                        "-y",
                        "-ss",
                        f"{start_s:.2f}",
                        "-i",
                        in_path,
                        "-t",
                        f"{clip_len:.2f}",
                        "-vn",
                        "-c:a",
                        "libmp3lame",
                        "-b:a",
                        "192k",
                        "-metadata",
                        f"title={out_title}",
                    ]
                    if performer:
                        cmd += ["-metadata", f"artist={performer}"]
                    cmd += ["-threads", "1", out_path]
                    ok, err = await asyncio.to_thread(_run_ffmpeg_sync, cmd)
                    if not ok or not os.path.exists(out_path):
                        raise RuntimeError(err or "Audio trim failed")
                    sent_mt = await bot.send_audio(
                        chat_id,
                        audio=FSInputFile(out_path, filename=sanitize_filename(out_title, "mp3", "Trimmed")),
                        title=out_title,
                        performer=performer or None,
                        caption=f"✂️ {base_title} ({tag}){bot_signature()}",
                    )
                    remember_sent_file_meta(sent_mt, base_title, performer)

            elif action == "shazam":
                dur_hint = int(item.get("duration") or 0)
                ss_offset = "5" if dur_hint >= 25 else "0"
                track = None

                if HAS_SHAZAMIO:
                    await safe_edit_text("🎧 သီချင်းအသံကို Shazam နဲ့ စစ်ဆေးဖော်ထုတ်နေပါတယ်...", chat_id, msg_id)
                    clip_path = os.path.join(DOWNLOAD_DIR, f"{prefix}clip.mp3")
                    ok, err = await asyncio.to_thread(
                        _run_ffmpeg_sync,
                        ["ffmpeg", "-y", "-ss", ss_offset, "-i", in_path, "-t", "12", "-vn", "-ac", "1", "-ar", "44100", "-c:a", "libmp3lame", "-b:a", "128k", "-threads", "1", clip_path],
                        40,
                    )
                    if ok and os.path.exists(clip_path):
                        try:
                            res_sh = await asyncio.wait_for(_recognize_shazam_clip(clip_path), timeout=20)
                            t_obj = (res_sh or {}).get("track") if isinstance(res_sh, dict) else None
                            if t_obj and t_obj.get("title"):
                                track = t_obj
                        except Exception as se:
                            print(f"[Shazam tool fallback]: {se}")

                if track:
                    s_title = (track.get("title") or "Unknown").strip()
                    s_artist = (track.get("subtitle") or "Unknown").strip()
                    s_genre = ((track.get("genres") or {}).get("primary") or "").strip()
                    search_q = f"{s_artist} - {s_title}"

                    yt_matches = await asyncio.to_thread(_search_youtube_sync, search_q, 2)
                    kb = None
                    if yt_matches:
                        lid = store_user_link(yt_matches[0]["url"], title=search_q)
                        kb = InlineKeyboardMarkup(
                            inline_keyboard=[
                                [InlineKeyboardButton(text="⚡ M4A တန်းဒေါင်းမယ်", callback_data=f"dl|mp3|m4a|{lid}")],
                                [
                                    InlineKeyboardButton(text="🎧 MP3 320 kbps", callback_data=f"dl|mp3|320|{lid}"),
                                    InlineKeyboardButton(text="🎬 Video (MP4)", callback_data=f"menu|video|{lid}"),
                                ],
                            ]
                        )

                    genre_line = f"\n🎼 Genre: {html.escape(s_genre)}" if s_genre else ""
                    result_txt = (
                        f"🎧 <b>Shazam သီချင်းတွေ့ပါပြီ!</b>\n\n"
                        f"🎵 သီချင်း: <b>{html.escape(s_title)}</b>\n"
                        f"👤 အဆိုတော်: <b>{html.escape(s_artist)}</b>{genre_line}\n\n"
                        f"👇 အောက်ကခလုတ်နှိပ်ပြီး သီချင်းအပြည့် တန်းဒေါင်းနိုင်ပါတယ်:"
                    )
                    media_tools_hits += 1
                    record_download_stat(user_id)
                    await safe_edit_text(result_txt, chat_id, msg_id, reply_markup=kb, parse_mode=ParseMode.HTML)
                    return

                # Shazam မမိရင် (Cover / Slowed / ကိုယ်တိုင်ဆိုပြ / စကားပြောသံ) Gemini 3 Flash Audio နဲ့ Auto ထပ်ရှာမည်
                if GEMINI_API_KEY:
                    await safe_edit_text("🎧 အသံကို အသေးစိတ် ထပ်မံစစ်ဆေးနေပါတယ်...", chat_id, msg_id)
                    ai_clip = os.path.join(DOWNLOAD_DIR, f"{prefix}ai_clip.mp3")
                    ok_ai, err_ai = await asyncio.to_thread(
                        _run_ffmpeg_sync,
                        ["ffmpeg", "-y", "-ss", ss_offset, "-i", in_path, "-t", "25", "-vn", "-ac", "1", "-ar", "22050", "-c:a", "libmp3lame", "-b:a", "64k", "-threads", "1", ai_clip],
                        40,
                    )
                    if not ok_ai or not os.path.exists(ai_clip):
                        raise RuntimeError(err_ai or "AI audio clip extract failed")
                    ai_res = await asyncio.to_thread(_identify_song_from_audio_sync, ai_clip, "audio/mp3")
                    media_tools_hits += 1
                    if ai_res.get("yt_results"):
                        record_download_stat(user_id)
                    await send_song_identification_results(
                        chat_id,
                        user_id,
                        msg_id,
                        ai_res,
                        "🎧 <b>အသံဖြင့် သီချင်းတွေ့ပါပြီ!</b>",
                        not_found_msg="❌ ဒီအသံထဲက သီချင်းကို ရှာမတွေ့ပါ။",
                    )
                    return

                await safe_edit_text(
                    "❌ ဒီအသံထဲက သီချင်းကို Shazam မှာ ရှာမတွေ့ပါ (အသံတိုးလွန်းတာ သို့မဟုတ် စကားပြောသံရောနေတာ ဖြစ်နိုင်ပါတယ်)။",
                    chat_id,
                    msg_id,
                )
                return

            elif action == "lyrics":
                await safe_edit_text(
                    "📜 အသံဖိုင်ထဲက သီချင်းစာသား အပြည့်အစုံကို ထုတ်ယူနေပါတယ်... (၁၀–၂၀ စက္ကန့်ခန့် စောင့်ပါ)",
                    chat_id,
                    msg_id,
                )
                lyrics_out = None
                dbg_note = ""

                tr_mp3 = os.path.join(DOWNLOAD_DIR, f"{prefix}lyr.mp3")
                ok_tr, err_tr = await asyncio.to_thread(
                    _run_ffmpeg_sync,
                    [
                        "ffmpeg",
                        "-y",
                        "-i",
                        in_path,
                        "-t",
                        "420",
                        "-vn",
                        "-af",
                        "highpass=f=85,dynaudnorm=f=150:g=12",
                        "-ac",
                        "1",
                        "-ar",
                        "44100",
                        "-c:a",
                        "libmp3lame",
                        "-b:a",
                        "96k",
                        "-threads",
                        "1",
                        tr_mp3,
                    ],
                    65,
                )
                if ok_tr and os.path.exists(tr_mp3) and GEMINI_API_KEY:
                    hint_for_tr = "" if base_title in ("Video", "Audio", "Media", "Voice Note", "Video Note") else base_title
                    lyrics_out, dbg_note = await asyncio.to_thread(
                        _transcribe_lyrics_from_audio_sync,
                        tr_mp3,
                        "audio/mp3",
                        hint_for_tr,
                    )

                if not lyrics_out and base_title not in ("Video", "Audio", "Media", "Voice Note", "Video Note"):
                    lrc_fb = await asyncio.to_thread(_fetch_lrclib_full_lyrics_sync, base_title, base_title)
                    if lrc_fb and lrc_fb.get("lyrics"):
                        lyrics_out = lrc_fb["lyrics"]
                        if lrc_fb.get("artist") and not performer:
                            performer = lrc_fb["artist"]

                if not lyrics_out:
                    nf = "❌ ဒီဖိုင်ထဲက သီချင်းစာသားကို ထုတ်မရပါ (တီးလုံးသီးသန့် သို့မဟုတ် အသံမကြည်လင်တာ ဖြစ်နိုင်ပါတယ်)။"
                    if user_id in OWNER_IDS and dbg_note:
                        nf += f"\n\n🛠 Owner Debug:\n<code>{html.escape(dbg_note[:250])}</code>"
                    await safe_edit_text(nf, chat_id, msg_id, parse_mode=ParseMode.HTML)
                    return

                media_tools_hits += 1
                record_download_stat(user_id)
                disp_title = base_title if base_title not in ("Video", "Audio", "Media", "Voice Note", "Video Note") else "သီချင်းစာသား"
                await send_formatted_lyrics(chat_id, msg_id, disp_title, performer, lyrics_out)
                return

            media_tools_hits += 1
            record_download_stat(user_id)
            try:
                await bot.delete_message(chat_id, msg_id)
            except Exception:
                pass

        except Exception as e:
            print(f"[Media Tool {action} Error]: {e}")
            err_txt = "❌ ဖိုင်ပြောင်းရာတွင် အမှားဖြစ်သွားပါတယ်။ ဖိုင်ပြန်ပို့ပြီး စမ်းကြည့်ပါ။"
            if user_id in OWNER_IDS:
                err_txt += f"\n\n🛠 Owner Debug:\n{str(e)[:250]}"
            await safe_edit_text(err_txt, chat_id, msg_id)
        finally:
            cleanup_temp_files(prefix)
            free_memory()


# ================= Force Sub & Keyboards =================
async def is_user_allowed(user, force_refresh: bool = False) -> bool:
    user_id = user.id
    if user_id in OWNER_IDS:
        save_user_record(user, verified=True)
        return True

    now = time.time()
    if not force_refresh and SUB_CHECK_TTL > 0:
        last_ok = sub_check_cache.get(user_id, 0.0)
        if last_ok > 0.0 and (now - last_ok) < SUB_CHECK_TTL:
            if user_id in blocked_users:
                save_user_record(user, verified=True)
            return True

    try:
        member = await bot.get_chat_member(CHANNEL_ID, user_id)
        is_member = member.status in ("member", "administrator", "creator") or (
            member.status == "restricted" and bool(getattr(member, "is_member", False))
        )
        if is_member:
            if len(sub_check_cache) >= 5000:
                cutoff = now - max(SUB_CHECK_TTL, 60)
                for k in [k for k, ts in sub_check_cache.items() if ts < cutoff]:
                    sub_check_cache.pop(k, None)
            sub_check_cache[user_id] = now
            save_user_record(user, verified=True)
            return True

        sub_check_cache.pop(user_id, None)
        save_user_record(user, verified=False)
        return False
    except Exception as e:
        print(f"[Channel Check Error]: {e}")
        return False


async def send_force_sub_prompt(chat_id: int):
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📢 Channel Join ရန်", url=CHANNEL_URL)],
            [InlineKeyboardButton(text="✅ Join ပြီးပါပြီ (ပြန်စစ်ရန်)", callback_data="check_sub")],
        ]
    )
    await bot.send_message(
        chat_id,
        "⚠️ ဒီ Bot ကို အသုံးပြုဖို့ ကျွန်တော်တို့ရဲ့ Channel ကို Join ထားပေးဖို့ လိုအပ်ပါတယ်။\n"
        "<i>(Channel မှ ပြန်ထွက်သွားရင် Bot ဆက်သုံးလို့ မရတော့ပါဘူး)</i>\n\n"
        "Join ပြီးရင် အောက်က <b>Join ပြီးပါပြီ</b> ခလုတ်ကို နှိပ်ပါ။",
        reply_markup=markup,
        parse_mode=ParseMode.HTML,
    )


def build_share_markup() -> InlineKeyboardMarkup | None:
    rows = []
    if WEBAPP_URL.startswith("https://"):
        rows.append([InlineKeyboardButton(text="Open App · MM Video Saver", web_app=WebAppInfo(url=WEBAPP_URL))])
    if BOT_USERNAME:
        share_text = quote("TikTok, YouTube, FB, IG, Pinterest ဗီဒီယိုနဲ့ သီချင်းတွေကို 2GB အထိ Free ဒေါင်းလို့ရတဲ့ Bot လေး 🔥")
        share_url = f"https://t.me/share/url?url=https://t.me/{BOT_USERNAME}&text={share_text}"
        rows.append([InlineKeyboardButton(text="📤 သူငယ်ချင်းများကို မျှဝေရန်", url=share_url)])
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


def build_main_menu(link_id: str, has_playlist: bool = False) -> InlineKeyboardMarkup:
    url = user_links.get(link_id, "")
    is_yt = is_youtube_url(url) if url else False
    rows = [
        [
            InlineKeyboardButton(text="🎬 Video (MP4)", callback_data=f"menu|video|{link_id}"),
            InlineKeyboardButton(text="🎵 Music (Audio)", callback_data=f"menu|mp3|{link_id}"),
        ],
        [
            InlineKeyboardButton(text="🖼 Photo / Thumbnail", callback_data=f"dl|photo|best|{link_id}"),
            InlineKeyboardButton(text="📜 သီချင်းစာသား", callback_data=f"dl|lyrics|full|{link_id}"),
        ],
    ]
    if is_yt:
        rows.append(
            [
                InlineKeyboardButton(text="🧠 မြန်မာလို အနှစ်ချုပ်", callback_data=f"dl|summary|mm|{link_id}"),
                InlineKeyboardButton(text="❤️ Save", callback_data=f"fav|add|{link_id}"),
            ]
        )
    else:
        rows.append([InlineKeyboardButton(text="❤️ Playlist ထဲ သိမ်းမယ်", callback_data=f"fav|add|{link_id}")])
    if has_playlist:
        rows.append([InlineKeyboardButton(text="📋 Playlist အားလုံးကြည့်မယ်", callback_data=f"pl_open|{link_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_video_quality_menu(link_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔥 1080p (Full HD)", callback_data=f"dl|video|1080|{link_id}"),
                InlineKeyboardButton(text="✨ 720p (HD)", callback_data=f"dl|video|720|{link_id}"),
            ],
            [
                InlineKeyboardButton(text="📱 480p (SD)", callback_data=f"dl|video|480|{link_id}"),
                InlineKeyboardButton(text="⚡ 360p (Low Data)", callback_data=f"dl|video|360|{link_id}"),
            ],
            [InlineKeyboardButton(text="🔙 နောက်သို့", callback_data=f"menu|back|{link_id}")],
        ]
    )


def build_audio_quality_menu(link_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⚡ M4A (အမြန်ဆုံး • မူရင်းအသံ)", callback_data=f"dl|mp3|m4a|{link_id}")],
            [InlineKeyboardButton(text="🎧 MP3 320 kbps (High Quality)", callback_data=f"dl|mp3|320|{link_id}")],
            [InlineKeyboardButton(text="🎵 MP3 192 kbps (Standard)", callback_data=f"dl|mp3|192|{link_id}")],
            [InlineKeyboardButton(text="📦 MP3 128 kbps (Small Size)", callback_data=f"dl|mp3|128|{link_id}")],
            [InlineKeyboardButton(text="🔙 နောက်သို့", callback_data=f"menu|back|{link_id}")],
        ]
    )


# ================= Direct CDN Fast-Path (0 MB Server RAM & Bandwidth) =================
def _normalize_tikwm_url(u: str | None) -> str | None:
    if not u:
        return None
    if u.startswith("/"):
        return "https://www.tikwm.com" + u
    return u if u.startswith(("http://", "https://")) else None


async def fetch_tikwm_data(url: str) -> dict | None:
    try:
        timeout = aiohttp.ClientTimeout(total=12)
        async with aiohttp.ClientSession(headers=BROWSER_HEADERS, timeout=timeout) as session:
            async with session.get("https://www.tikwm.com/api/", params={"url": url, "hd": "1"}) as resp:
                if resp.status != 200:
                    return None
                payload = await resp.json(content_type=None)
                data = payload.get("data")
                return data if isinstance(data, dict) else None
    except Exception:
        return None


async def check_remote_file_size(url: str) -> int | None:
    try:
        timeout = aiohttp.ClientTimeout(total=6)
        async with aiohttp.ClientSession(headers=BROWSER_HEADERS, timeout=timeout) as session:
            async with session.head(url, allow_redirects=True) as resp:
                if resp.status >= 400:
                    return None
                cl = resp.headers.get("Content-Length")
                return int(cl) if cl and cl.isdigit() else 0
    except Exception:
        return None


def _extract_direct_mp4_sync(url: str, max_height: int) -> tuple[str | None, dict | None]:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 12,
        "geo_bypass": True,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if not info:
                return None, None
            if "entries" in info and info["entries"]:
                info = info["entries"][0]

            formats = info.get("formats") or []
            candidates = []
            for f in formats:
                f_url = f.get("url")
                proto = (f.get("protocol") or "").lower()
                ext = (f.get("ext") or "").lower()
                vcodec = f.get("vcodec") or "none"
                acodec = f.get("acodec") or "none"
                if (
                    not f_url
                    or not f_url.startswith(("http://", "https://"))
                    or proto not in ("http", "https", "")
                    or ext != "mp4"
                    or vcodec == "none"
                    or acodec == "none"
                ):
                    continue
                h = int(f.get("height") or 0)
                if h > max_height and h > 0:
                    continue
                fsize = int(f.get("filesize") or f.get("filesize_approx") or 0)
                if fsize > DIRECT_CDN_MAX_BYTES:
                    continue
                candidates.append((h, fsize, f_url))

            if candidates:
                candidates.sort(key=lambda x: x[0], reverse=True)
                return candidates[0][2], info

            top_url = info.get("url")
            if (
                top_url
                and top_url.startswith(("http://", "https://"))
                and (info.get("ext") or "").lower() == "mp4"
                and (info.get("vcodec") or "none") != "none"
                and (info.get("acodec") or "none") != "none"
            ):
                fsize = int(info.get("filesize") or info.get("filesize_approx") or 0)
                if fsize <= DIRECT_CDN_MAX_BYTES:
                    return top_url, info
    except Exception:
        pass
    finally:
        free_memory()
    return None, None


async def try_direct_cdn_send(
    chat_id: int,
    user_id: int,
    msg_id: int,
    url: str,
    mode: str,
    quality: str,
    reply_to_msg_id: int | None = None,
) -> bool:
    global direct_cdn_hits
    reply_params = make_reply_params(reply_to_msg_id)

    if is_youtube_url(url):
        return False

    if is_tiktok_url(url):
        data = await fetch_tikwm_data(url)
        if not data:
            return False

        title = (data.get("title") or "TikTok Media").strip()[:100]
        author = ((data.get("author") or {}).get("nickname") or "TikTok").strip()[:64]

        if mode == "mp3":
            music_url = _normalize_tikwm_url(data.get("music"))
            if not music_url:
                return False
            size_b = await check_remote_file_size(music_url)
            if size_b is not None and size_b > DIRECT_CDN_MAX_BYTES:
                return False
            caption = f"🎵 {title} (TikTok Audio){bot_signature()}"
            try:
                await safe_edit_text("⚡ Direct CDN နဲ့ အမြန်ပို့နေပါတယ်...", chat_id, msg_id)
                sent_msg = await bot.send_audio(
                    chat_id,
                    audio=music_url,
                    title=title[:64],
                    performer=author,
                    caption=caption,
                    reply_parameters=reply_params,
                )
                save_sent_message_cache(url, mode, quality, sent_msg, title, size_mb=(size_b or 0) / (1024 * 1024))
                direct_cdn_hits += 1
                record_download_stat(user_id)
                _webapp_job_finish(user_id, True, "Chat ထဲသို့ ပို့ပြီးပါပြီ!")
                maybe_show_gramads(chat_id, user_id)
                try:
                    await bot.delete_message(chat_id, msg_id)
                except Exception:
                    pass
                return True
            except Exception as e:
                print(f"[Direct CDN TikTok MP3 fallback]: {e}")
                return False

        if mode == "video":
            want_hd = quality in ("1080", "720")
            hd_url = _normalize_tikwm_url(data.get("hdplay"))
            sd_url = _normalize_tikwm_url(data.get("play"))
            hd_size = int(data.get("hd_size") or 0)
            sd_size = int(data.get("size") or 0)

            candidates = []
            if want_hd and hd_url and (hd_size == 0 or hd_size <= DIRECT_CDN_MAX_BYTES):
                candidates.append((hd_url, "HD"))
            if sd_url and (sd_size == 0 or sd_size <= DIRECT_CDN_MAX_BYTES):
                candidates.append((sd_url, f"{quality}p"))

            for vid_url, q_tag in candidates:
                size_b = await check_remote_file_size(vid_url)
                if size_b is not None and size_b > DIRECT_CDN_MAX_BYTES:
                    continue
                caption = f"🎬 {title} ({q_tag}){bot_signature()}"
                try:
                    await safe_edit_text("⚡ Direct CDN နဲ့ အမြန်ပို့နေပါတယ်...", chat_id, msg_id)
                    sent_msg = await bot.send_video(
                        chat_id,
                        video=vid_url,
                        caption=caption,
                        supports_streaming=True,
                        reply_parameters=reply_params,
                    )
                    save_sent_message_cache(url, mode, quality, sent_msg, title, size_mb=(size_b or 0) / (1024 * 1024))
                    direct_cdn_hits += 1
                    record_download_stat(user_id)
                    _webapp_job_finish(user_id, True, "Chat ထဲသို့ ပို့ပြီးပါပြီ!")
                    maybe_show_gramads(chat_id, user_id)
                    try:
                        await bot.delete_message(chat_id, msg_id)
                    except Exception:
                        pass
                    return True
                except Exception as e:
                    print(f"[Direct CDN TikTok Video fallback]: {e}")
                    continue
        return False

    if mode == "video":
        try:
            max_h = int(quality) if quality.isdigit() else 1080
        except Exception:
            max_h = 1080

        async with extract_semaphore:
            direct_url, info = await asyncio.to_thread(_extract_direct_mp4_sync, url, max_h)

        if not direct_url:
            return False

        size_b = await check_remote_file_size(direct_url)
        if size_b is None or size_b > DIRECT_CDN_MAX_BYTES:
            return False

        title = ((info or {}).get("title") or "Video").strip()[:100]
        caption = f"🎬 {title} ({quality}p){bot_signature()}"
        try:
            await safe_edit_text("⚡ Direct CDN နဲ့ အမြန်ပို့နေပါတယ်...", chat_id, msg_id)
            sent_msg = await bot.send_video(
                chat_id,
                video=direct_url,
                caption=caption,
                supports_streaming=True,
                reply_parameters=reply_params,
            )
            save_sent_message_cache(url, mode, quality, sent_msg, title, size_mb=(size_b or 0) / (1024 * 1024))
            direct_cdn_hits += 1
            record_download_stat(user_id)
            _webapp_job_finish(user_id, True, "Chat ထဲသို့ ပို့ပြီးပါပြီ!")
            maybe_show_gramads(chat_id, user_id)
            try:
                await bot.delete_message(chat_id, msg_id)
            except Exception:
                pass
            return True
        except Exception as e:
            print(f"[Direct CDN Generic fallback]: {e}")
            return False

    return False


# ================= Owner Remote Management (/setcookies & /update) =================
async def _apply_cookies_from_document(message: Message, doc):
    if not doc:
        await message.reply("❌ Document ဖိုင် မတွေ့ပါ။ `cookies.txt` ဖိုင်ကို ပို့ပြီး `/setcookies` လို့ Reply ပြန်ပါ။")
        return

    file_size = doc.file_size or 0
    if file_size <= 0 or file_size > 5 * 1024 * 1024:
        await message.reply("❌ ဖိုင်ဆိုဒ် မမှန်ပါ (5MB အောက် `.txt` ဖိုင်ပဲ လက်ခံပါတယ်)။")
        return

    status_msg = await message.reply("🍪 Cookies ဖိုင်အသစ်ကို စစ်ဆေးနေပါတယ်...")
    tmp_path = os.path.join(DOWNLOAD_DIR, f"upload_cookies_{uuid.uuid4().hex[:6]}.txt")
    try:
        await bot.download(doc, destination=tmp_path)
        with open(tmp_path, "r", encoding="utf-8", errors="ignore") as f:
            raw_text = f.read()

        valid_lines = parse_valid_cookie_lines(raw_text)
        if not valid_lines:
            await safe_edit_text(
                "❌ Netscape Cookie Format မမှန်ပါ (Valid cookie line တစ်ကြောင်းမှ မတွေ့ပါ)။\n"
                "မူလ `cookies.txt` ကို မပြောင်းဘဲ ဒီအတိုင်း ထားပေးထားပါတယ်။",
                message.chat.id,
                status_msg.message_id,
            )
            return

        staged_file = f"{COOKIES_LOCAL_FILE}.tmp"
        with open(staged_file, "w", encoding="utf-8", newline="\n") as out:
            out.write("# Netscape HTTP Cookie File\n")
            for line in valid_lines:
                out.write(line + "\n")
        os.replace(staged_file, COOKIES_LOCAL_FILE)

        await safe_edit_text(
            f"✅ <b>Cookies အသစ် အစားထိုးပြီးပါပြီ!</b>\n\n"
            f"• ဖိုင်: <code>{COOKIES_LOCAL_FILE}</code>\n"
            f"• Valid Lines: <b>{len(valid_lines)}</b> ကြောင်း\n\n"
            f"👉 ချက်ချင်း အသက်ဝင်သွားပြီမို့ <code>/ytcheck</code> နဲ့ စမ်းစစ်ကြည့်နိုင်ပါတယ်။",
            message.chat.id,
            status_msg.message_id,
            parse_mode=ParseMode.HTML,
        )
    except Exception as e:
        await safe_edit_text(
            f"❌ Cookies သိမ်းရာတွင် Error ဖြစ်သွားပါတယ်:\n<code>{html.escape(str(e)[:250])}</code>",
            message.chat.id,
            status_msg.message_id,
            parse_mode=ParseMode.HTML,
        )
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


@dp.message(F.document, F.caption, F.caption.startswith("/setcookies"))
async def handle_setcookies_caption(message: Message):
    if not message.from_user or message.from_user.id not in OWNER_IDS:
        return
    await _apply_cookies_from_document(message, message.document)


@dp.message(Command("setcookies"))
async def handle_setcookies_cmd(message: Message):
    if not message.from_user or message.from_user.id not in OWNER_IDS:
        return

    if message.reply_to_message and message.reply_to_message.document:
        await _apply_cookies_from_document(message, message.reply_to_message.document)
        return

    await message.reply(
        "🍪 <b>Telegram ကနေ Cookies အသစ်လဲနည်း</b>\n\n"
        "<b>နည်းလမ်း ၁:</b> <code>cookies.txt</code> ဖိုင်ကို Bot ဆီ ပို့တဲ့အခါ Caption မှာ <code>/setcookies</code> လို့ ထည့်ပို့ပါ။\n\n"
        "<b>နည်းလမ်း ၂:</b> <code>cookies.txt</code> ဖိုင်ကို အရင်ပို့ပြီး အဲ့ဒီဖိုင်ကို <b>Reply</b> ပြန်ကာ <code>/setcookies</code> လို့ ရေးပို့ပါ။",
        parse_mode=ParseMode.HTML,
    )


def _run_ytdlp_update_sync() -> tuple[bool, str, str]:
    try:
        res = subprocess.run(
            [sys.executable, "-m", "pip", "install", "-U", "yt-dlp[default]"],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if res.returncode != 0:
            err_tail = (res.stderr or res.stdout or "Unknown pip error").strip()[-400:]
            return False, "", err_tail

        ver_res = subprocess.run(
            [sys.executable, "-c", "import yt_dlp; print(getattr(yt_dlp.version, '__version__', 'unknown'))"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        new_ver = (ver_res.stdout or "").strip() or "unknown"
        return True, new_ver, ""
    except Exception as e:
        return False, "", str(e)[:300]


@dp.message(Command("update"))
async def handle_update_cmd(message: Message):
    if not message.from_user or message.from_user.id not in OWNER_IDS:
        return

    parts = (message.text or "").split()
    force_restart = len(parts) > 1 and parts[1].lower() in ("force", "restart", "-f")

    if update_lock.locked():
        await message.reply("⚠️ လက်ရှိ Update လုပ်နေဆဲဖြစ်ပါတယ်။ ခဏစောင့်ပါ။")
        return

    async with update_lock:
        old_ver = getattr(yt_dlp.version, "__version__", "unknown")
        status_msg = await message.reply(
            f"🔄 <code>yt-dlp[default]</code> ဗားရှင်းအသစ် စစ်ဆေးပြီး Update တင်နေပါတယ်...\n"
            f"• လက်ရှိဗားရှင်း: <code>{html.escape(old_ver)}</code>",
            parse_mode=ParseMode.HTML,
        )

        ok, new_ver, err_msg = await asyncio.to_thread(_run_ytdlp_update_sync)
        if not ok:
            await safe_edit_text(
                f"❌ <b>yt-dlp Update မအောင်မြင်ပါ</b>\n\n<code>{html.escape(err_msg)}</code>",
                message.chat.id,
                status_msg.message_id,
                parse_mode=ParseMode.HTML,
            )
            return

        if new_ver == old_ver and not force_restart:
            await safe_edit_text(
                f"✅ <code>yt-dlp</code> က နောက်ဆုံးဗားရှင်း (<code>{html.escape(new_ver)}</code>) ဖြစ်နေပြီးသားပါ!\n\n"
                f"👉 Bot ကို Restart ချချင်ရင် <code>/update force</code> လို့ ပို့နိုင်ပါတယ်။",
                message.chat.id,
                status_msg.message_id,
                parse_mode=ParseMode.HTML,
            )
            return

        await safe_edit_text(
            f"✅ <b>yt-dlp Update ပြီးပါပြီ!</b>\n\n"
            f"• အဟောင်း: <code>{html.escape(old_ver)}</code>\n"
            f"• အသစ်: <code>{html.escape(new_ver)}</code>\n\n"
            f"🔄 ဗားရှင်းအသစ် အသက်ဝင်အောင် Bot ကို Auto-Restart ချနေပါတယ် (၁၅ စက္ကန့်နေရင် <code>/stats</code> ပြန်စစ်ပါ)...",
            message.chat.id,
            status_msg.message_id,
            parse_mode=ParseMode.HTML,
        )

        async def _graceful_restart():
            await asyncio.sleep(1.5)
            try:
                if warp_proc and warp_proc.poll() is None:
                    warp_proc.terminate()
            except Exception:
                pass
            try:
                await bot.session.close()
            except Exception:
                pass
            os._exit(0)

        asyncio.create_task(_graceful_restart())


# ================= Broadcast System (Owner Only) =================
async def run_broadcast_job(owner_chat_id: int, status_msg_id: int, job: dict):
    global broadcast_running

    async with broadcast_lock:
        if broadcast_running:
            await safe_edit_text("⚠️ အခြား Broadcast တစ်ခု ပို့နေဆဲဖြစ်ပါတယ်။ ပြီးမှ ထပ်စမ်းပါ။", owner_chat_id, status_msg_id)
            return
        broadcast_running = True

    start_ts = time.time()
    sent_count = 0
    blocked_count = 0
    failed_count = 0

    try:
        if firestore_db is not None:
            try:
                await asyncio.to_thread(sync_users_from_firestore, firestore_db)
            except Exception as e:
                print(f"[Broadcast Sync Error]: {e}")

        with users_lock:
            targets = sorted(uid for uid in all_users if uid not in blocked_users)

        total_targets = len(targets)
        if total_targets == 0:
            await safe_edit_text("⚠️ ပို့စရာ Active User မရှိသေးပါ။", owner_chat_id, status_msg_id)
            return

        await safe_edit_text(
            f"📣 Broadcast စတင်ပို့နေပါပြီ...\n• စုစုပေါင်း Target: {total_targets} ဦး",
            owner_chat_id,
            status_msg_id,
        )

        last_update = time.time()

        for idx, uid in enumerate(targets, start=1):
            for attempt in range(2):
                try:
                    if job["type"] == "copy":
                        await bot.copy_message(
                            chat_id=uid,
                            from_chat_id=job["from_chat_id"],
                            message_id=job["message_id"],
                        )
                    else:
                        await bot.send_message(uid, job["text"])
                    sent_count += 1
                    break
                except TelegramRetryAfter as e:
                    if attempt == 0:
                        await asyncio.sleep(min(int(e.retry_after), 60) + 1)
                        continue
                    failed_count += 1
                    break
                except TelegramForbiddenError:
                    blocked_count += 1
                    mark_user_blocked(uid)
                    break
                except TelegramBadRequest as e:
                    err_str = str(e).lower()
                    if "chat not found" in err_str or "deactivated" in err_str or "blocked" in err_str:
                        blocked_count += 1
                        mark_user_blocked(uid)
                    else:
                        failed_count += 1
                        print(f"[Broadcast BadRequest uid={uid}]: {e}")
                    break
                except Exception as e:
                    failed_count += 1
                    print(f"[Broadcast Unexpected uid={uid}]: {e}")
                    break

            await asyncio.sleep(0.05)

            now = time.time()
            if idx % 25 == 0 or (now - last_update >= 4.0 and idx < total_targets):
                last_update = now
                pct = int(idx * 100 / total_targets)
                await safe_edit_text(
                    f"📣 Broadcast ပို့နေပါတယ်... ({pct}%)\n"
                    f"• တိုးတက်မှု: {idx} / {total_targets}\n"
                    f"• ✅ ပို့ပြီး: {sent_count} | 🚫 Block: {blocked_count} | ❌ Error: {failed_count}",
                    owner_chat_id,
                    status_msg_id,
                )

        elapsed = int(time.time() - start_ts)
        await safe_edit_text(
            f"✅ Broadcast ပို့ခြင်း ပြီးဆုံးပါပြီ!\n\n"
            f"• စုစုပေါင်း Target: {total_targets} ဦး\n"
            f"• ✅ အောင်မြင်: {sent_count} ဦး\n"
            f"• 🚫 Block / Deactivated: {blocked_count} ဦး\n"
            f"• ❌ မအောင်မြင်: {failed_count} ဦး\n"
            f"• ⏱ ကြာချိန်: {elapsed} စက္ကန့်",
            owner_chat_id,
            status_msg_id,
        )
    finally:
        broadcast_running = False


@dp.message(Command("broadcast"))
async def handle_broadcast_cmd(message: Message):
    if not message.from_user or message.from_user.id not in OWNER_IDS:
        return

    if broadcast_running:
        await message.reply("⚠️ လက်ရှိ Broadcast တစ်ခု ပို့နေဆဲဖြစ်ပါတယ်။ ပြီးမှ ထပ်လုပ်ပါ။")
        return

    job = None
    preview_label = ""

    if message.reply_to_message:
        job = {
            "type": "copy",
            "from_chat_id": message.chat.id,
            "message_id": message.reply_to_message.message_id,
        }
        preview_label = "Reply ပြန်ထားသော Message (ပုံ/ဗီဒီယို/စာ/ခလုတ် အတိုင်း)"
    else:
        parts = (message.text or "").split(None, 1)
        if len(parts) > 1 and parts[1].strip():
            text_to_send = parts[1].strip()
            job = {"type": "text", "text": text_to_send}
            preview_label = f"စာသား: {html.escape(text_to_send[:120])}"

    if not job:
        await message.reply(
            "📣 <b>Broadcast အသုံးပြုနည်း</b>\n\n"
            "၁။ <b>စာသားပို့ရန်:</b>\n"
            "<code>/broadcast မင်္ဂလာပါ ကြော်ငြာစာသား...</code>\n\n"
            "၂။ <b>ပုံ / ဗီဒီယို / Channel Post ပို့ရန် (အကောင်းဆုံး):</b>\n"
            "အရင်ဆုံး Bot ဆီ ပုံ (သို့) ကြော်ငြာ Post ကို ပို့လိုက်ပါ။ ပြီးရင် အဲ့ဒီ Post ကို <b>Reply</b> ပြန်ပြီး <code>/broadcast</code> လို့ ရေးပို့ပါ။",
            parse_mode=ParseMode.HTML,
        )
        return

    if firestore_db is not None:
        try:
            await asyncio.to_thread(sync_users_from_firestore, firestore_db)
        except Exception:
            pass

    with users_lock:
        active_count = len([uid for uid in all_users if uid not in blocked_users])

    bc_id = uuid.uuid4().hex[:8]
    pending_broadcasts[bc_id] = job
    if len(pending_broadcasts) > 20:
        pending_broadcasts.pop(next(iter(pending_broadcasts)))

    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=f"✅ ပို့မယ် ({active_count} ဦး)", callback_data=f"bc|confirm|{bc_id}"),
                InlineKeyboardButton(text="❌ ဖျက်သိမ်းမယ်", callback_data=f"bc|cancel|{bc_id}"),
            ]
        ]
    )

    await message.reply(
        f"📣 <b>Broadcast အတည်ပြုရန်</b>\n\n"
        f"• ပို့မည့်အကြောင်းအရာ: {preview_label}\n"
        f"• Active Users: {active_count} ဦး\n\n"
        f"အားလုံးဆီ ပို့မှာ သေချာပါသလား?",
        reply_markup=markup,
        parse_mode=ParseMode.HTML,
    )


# ================= Owner & Basic Commands =================
@dp.message(Command("myid"))
async def send_my_id(message: Message):
    if not message.from_user:
        return
    notify_if_watched(message.from_user, "/myid နှိပ်သည်")
    await message.reply(
        f"🆔 သင့် Telegram User ID: <code>{message.from_user.id}</code>",
        parse_mode=ParseMode.HTML,
    )


@dp.message(Command("cancel"))
async def handle_cancel_cmd(message: Message):
    if not message.from_user:
        return
    c1 = pending_trim_sessions.pop(message.from_user.id, None) is not None
    c2 = pending_tag_sessions.pop(message.from_user.id, None) is not None
    if c1 or c2:
        await message.reply("✅ လက်ရှိ Session (Trim / Tag Editor) ကို ဖျက်သိမ်းလိုက်ပါပြီ။")
    else:
        await message.reply("ℹ️ လက်ရှိ လုပ်ဆောင်နေတဲ့ Session မရှိပါ။")


@dp.message(Command("fav", "favorites"))
async def handle_fav_cmd(message: Message):
    if not message.from_user:
        return
    if is_user_banned(message.from_user.id):
        return
    if message.chat.type == "private" and not await is_user_allowed(message.from_user):
        await send_force_sub_prompt(message.chat.id)
        return

    parts = (message.text or "").split()
    if len(parts) >= 2:
        sub = parts[1].lower()
        if sub in ("del", "delete", "rm", "remove") and len(parts) >= 3 and parts[2].isdigit():
            ok, title_rm = remove_user_favorite_by_index(message.from_user.id, int(parts[2]))
            if ok:
                await message.reply(
                    f"🗑 <b>{html.escape(title_rm[:70])}</b> ကို Playlist ထဲက ဖျက်လိုက်ပါပြီ!",
                    parse_mode=ParseMode.HTML,
                )
            else:
                await message.reply("⚠️ ဖျက်မယ့် နံပါတ် မမှန်ပါ။ <code>/fav</code> မှာ နံပါတ်ပြန်ကြည့်ပါ။", parse_mode=ParseMode.HTML)
            return
        if sub in ("clear", "reset", "all"):
            with users_lock:
                cnt = len(user_favorites.get(message.from_user.id) or [])
            if cnt == 0:
                await message.reply("ℹ️ Playlist ထဲမှာ သိမ်းထားတဲ့ သီချင်း မရှိပါဘူး။")
                return
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(text=f"✅ အားလုံးဖျက်မယ် ({cnt} ပုဒ်)", callback_data="fav|clear|yes|0"),
                        InlineKeyboardButton(text="❌ မဖျက်တော့ပါ", callback_data="fav|page|0"),
                    ]
                ]
            )
            await message.reply(
                f"⚠️ ကိုယ်ပိုင် Playlist ထဲက သီချင်း <b>{cnt} ပုဒ်</b> လုံးကို ဖျက်မှာ သေချာပါသလား?",
                reply_markup=kb,
                parse_mode=ParseMode.HTML,
            )
            return

    text_out, markup = render_favorites_page(message.from_user.id, 0)
    await message.reply(text_out, reply_markup=markup, parse_mode=ParseMode.HTML)


@dp.message(Command("summary", "sum"))
async def handle_summary_cmd(message: Message):
    if not message.from_user:
        return
    if is_user_banned(message.from_user.id):
        if message.chat.type == "private":
            await message.reply("🚫 သင့်အကောင့်ကို Bot အသုံးပြုခွင့် ပိတ်ထားပါတယ်။")
        return
    if message.chat.type == "private" and not await is_user_allowed(message.from_user):
        await send_force_sub_prompt(message.chat.id)
        return

    parts = (message.text or "").split(None, 1)
    url = extract_first_url(parts[1]) if len(parts) > 1 else None
    if not url and message.reply_to_message:
        url = extract_first_url(message.reply_to_message.text or message.reply_to_message.caption or "")

    if not url or not is_youtube_url(url):
        await message.reply(
            "🧠 <b>YouTube ဗီဒီယို မြန်မာလို အနှစ်ချုပ်နည်း</b>\n\n"
            "• <code>/summary &lt;YouTube Link&gt;</code> လို့ ပို့နိုင်သလို\n"
            "• YouTube Link ပို့ပြီး Menu ထဲက <b>🧠 မြန်မာလို အနှစ်ချုပ်</b> ခလုတ်ကို နှိပ်ရုံနဲ့လည်း အနှစ်ချုပ်ပေးပါတယ်!",
            parse_mode=ParseMode.HTML,
        )
        return

    allowed_dl, used_today, lim_val = check_daily_limit(message.from_user.id)
    if not allowed_dl:
        await message.reply(f"⚠️ ယနေ့အတွက် အသုံးပြုခွင့် ({used_today}/{lim_val}) ပြည့်သွားပါပြီ။")
        return

    lid = store_user_link(url)
    sm = await message.reply("🧠 YouTube ဗီဒီယိုကို ဖတ်ပြီး မြန်မာလို အနှစ်ချုပ်နေပါတယ်...")
    asyncio.create_task(handle_youtube_summary(message.chat.id, message.from_user.id, sm.message_id, url, link_id=lid))


@dp.message(Command("card"))
async def handle_lyric_card_cmd(message: Message):
    if not message.from_user:
        return
    if is_user_banned(message.from_user.id):
        return
    if message.chat.type == "private" and not await is_user_allowed(message.from_user):
        await send_force_sub_prompt(message.chat.id)
        return

    raw_src = ""
    if message.reply_to_message:
        raw_src = (message.reply_to_message.text or message.reply_to_message.caption or "").strip()
    else:
        parts = (message.text or "").split(None, 1)
        if len(parts) > 1:
            raw_src = parts[1].strip()

    if len(raw_src) < 25:
        await message.reply(
            "🎨 <b>Lyric Card ပုံထုတ်နည်း</b>\n\n"
            "၁။ <code>/text သီချင်းနာမည်</code> နဲ့ စာသားထုတ်ပြီး အောက်က <b>🎨 Lyric Card ပုံထုတ်မယ်</b> ခလုတ်ကို တန်းနှိပ်ပါ။\n"
            "၂။ သို့မဟုတ် မည်သည့် သီချင်းစာသား Message ကိုမဆို <b>Reply</b> ပြန်ပြီး <code>/card</code> လို့ ပို့နိုင်ပါတယ်။",
            parse_mode=ParseMode.HTML,
        )
        return

    lines = [ln.strip() for ln in raw_src.splitlines()]
    lines = [ln for ln in lines if "via @" not in ln.lower()]
    title = "Lyrics"
    artist = ""
    body_start = 0
    if lines and lines[0].startswith("📜"):
        title = clean_media_title(lines[0].lstrip("📜 ")) or "Lyrics"
        body_start = 1
        if len(lines) > 1 and lines[1].startswith("👤"):
            artist = lines[1].lstrip("👤 ").strip()
            body_start = 2
    lyrics_body = "\n".join(lines[body_start:]).strip()
    if len(lyrics_body) < 15:
        lyrics_body = raw_src
    asyncio.create_task(handle_generate_lyric_card(message.chat.id, message.from_user.id, title, artist, lyrics_body))


@dp.message(Command("setads"))
async def handle_setads_cmd(message: Message):
    global GRAMADS_TOKEN, GRAMADS_ENABLED, GRAMADS_FREQ
    if not message.from_user or message.from_user.id not in OWNER_IDS:
        return

    parts = (message.text or "").split(None, 2)
    sub = parts[1].strip().lower() if len(parts) > 1 else ""
    arg = parts[2].strip() if len(parts) > 2 else ""

    if not sub:
        tok_disp = _mask_gemini_key(GRAMADS_TOKEN) if GRAMADS_TOKEN else "❌ မထည့်ရသေးပါ"
        st_disp = "✅ ON" if (GRAMADS_ENABLED and GRAMADS_TOKEN) else ("⚠️ Token မရှိ" if GRAMADS_ENABLED else "🔕 OFF")
        await message.reply(
            f"💰 <b>GramADS Monetization Setting</b>\n\n"
            f"• Status: <b>{st_disp}</b>\n"
            f"• Token: <code>{html.escape(tok_disp)}</code>\n"
            f"• Frequency: <b>{GRAMADS_FREQ} ကြိမ်</b> ဒေါင်းတိုင်း ၁ ခါပြမည် (Owner မပါ)\n"
            f"• Sent Impressions (Session): <b>{gramads_sent_hits}</b>\n\n"
            f"<b>အသုံးပြုနည်း:</b>\n"
            f"• Token ထည့်ရန်: <code>/setads token YOUR_GRAMADS_TOKEN</code>\n"
            f"• ဖွင့် / ပိတ်ရန်: <code>/setads on</code> | <code>/setads off</code>\n"
            f"• အကြိမ်ရေချိန်ရန်: <code>/setads freq 3</code>\n"
            f"• စမ်းပို့ကြည့်ရန်: <code>/setads test</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    if sub == "token" and arg:
        GRAMADS_TOKEN = arg
        GRAMADS_ENABLED = True
        saved_env = await asyncio.to_thread(_update_env_file_sync, "GRAMADS_TOKEN", arg)
        await asyncio.to_thread(_update_env_file_sync, "GRAMADS_ENABLED", "1")
        if firestore_db is not None:
            asyncio.create_task(asyncio.to_thread(_save_ads_firestore_sync, GRAMADS_TOKEN, GRAMADS_ENABLED, GRAMADS_FREQ))
        try:
            await bot.delete_message(message.chat.id, message.message_id)
        except Exception:
            pass
        await bot.send_message(
            message.chat.id,
            f"✅ <b>GramADS Token ချိတ်ဆက်ပြီးပါပြီ!</b>\n"
            f"• Token: <code>{html.escape(_mask_gemini_key(GRAMADS_TOKEN))}</code>\n"
            f"• Frequency: <b>{GRAMADS_FREQ} ကြိမ်တိုင်း ၁ ခါ</b> | .env: {'✅ Saved' if saved_env else '⚠️ RAM Only'}\n\n"
            f"👉 <code>/setads test</code> နဲ့ ကြော်ငြာစမ်းပို့ကြည့်နိုင်ပါတယ်။",
            parse_mode=ParseMode.HTML,
        )
        return

    if sub in ("on", "enable", "1"):
        GRAMADS_ENABLED = True
        await asyncio.to_thread(_update_env_file_sync, "GRAMADS_ENABLED", "1")
        if firestore_db is not None:
            asyncio.create_task(asyncio.to_thread(_save_ads_firestore_sync, GRAMADS_TOKEN, GRAMADS_ENABLED, GRAMADS_FREQ))
        await message.reply("✅ GramADS ကို <b>ဖွင့်လိုက်ပါပြီ!</b>", parse_mode=ParseMode.HTML)
        return

    if sub in ("off", "disable", "0"):
        GRAMADS_ENABLED = False
        await asyncio.to_thread(_update_env_file_sync, "GRAMADS_ENABLED", "0")
        if firestore_db is not None:
            asyncio.create_task(asyncio.to_thread(_save_ads_firestore_sync, GRAMADS_TOKEN, GRAMADS_ENABLED, GRAMADS_FREQ))
        await message.reply("🔕 GramADS ကို <b>ပိတ်လိုက်ပါပြီ!</b>", parse_mode=ParseMode.HTML)
        return

    if sub == "freq" and arg.isdigit() and int(arg) >= 1:
        GRAMADS_FREQ = int(arg)
        await asyncio.to_thread(_update_env_file_sync, "GRAMADS_FREQ", str(GRAMADS_FREQ))
        if firestore_db is not None:
            asyncio.create_task(asyncio.to_thread(_save_ads_firestore_sync, GRAMADS_TOKEN, GRAMADS_ENABLED, GRAMADS_FREQ))
        await message.reply(f"✅ GramADS ကို <b>{GRAMADS_FREQ} ကြိမ်</b> ဒေါင်းတိုင်း ၁ ခါပြအောင် ပြောင်းလိုက်ပါပြီ!", parse_mode=ParseMode.HTML)
        return

    if sub == "test":
        if not GRAMADS_TOKEN:
            await message.reply("⚠️ GramADS Token မထည့်ရသေးပါ။ <code>/setads token YOUR_TOKEN</code> အရင်ပို့ပါ။", parse_mode=ParseMode.HTML)
            return
        sm = await message.reply("🧪 GramADS Test Ad ပို့စမ်းနေပါတယ်...")
        ok, st_code, body = await _send_gramads_post_async(message.chat.id, GRAMADS_TOKEN)
        if ok:
            await safe_edit_text(
                f"✅ <b>GramADS API ချိတ်ဆက်မှု အောင်မြင်ပါတယ်!</b> (HTTP {st_code})\n<code>{html.escape(body[:200] or 'OK')}</code>",
                message.chat.id,
                sm.message_id,
                parse_mode=ParseMode.HTML,
            )
        else:
            await safe_edit_text(
                f"❌ <b>GramADS API Test မအောင်မြင်ပါ</b> (HTTP {st_code})\n<code>{html.escape(body[:250])}</code>",
                message.chat.id,
                sm.message_id,
                parse_mode=ParseMode.HTML,
            )
        return

    await message.reply("⚠️ <code>/setads</code> လို့ ရိုက်ပြီး အသုံးပြုနည်း ပြန်ကြည့်ပါ။", parse_mode=ParseMode.HTML)


@dp.message(Command("invite"))
async def handle_invite_cmd(message: Message):
    if not message.from_user:
        return
    if is_user_banned(message.from_user.id):
        return
    if message.chat.type == "private" and not await is_user_allowed(message.from_user):
        await send_force_sub_prompt(message.chat.id)
        return

    uid = message.from_user.id
    bot_uname = BOT_USERNAME
    if not bot_uname:
        try:
            bot_uname = (await bot.get_me()).username or ""
        except Exception:
            bot_uname = ""

    with users_lock:
        prof = user_profiles.get(uid) or {}
        ref_count = int(prof.get("referrals") or 0)
        dl_cnt = int(prof.get("downloads") or 0)

    ref_link = f"https://t.me/{bot_uname}?start=ref_{uid}" if bot_uname else ""
    share_txt = quote("TikTok, YouTube, Spotify, FB, IG ဗီဒီယိုနဲ့ သီချင်းတွေကို 2GB အထိ Free ဒေါင်းလို့ရတဲ့ Bot လေး 🔥")
    share_url = f"https://t.me/share/url?url={quote(ref_link)}&text={share_txt}" if ref_link else ""

    kb = (
        InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="📤 သူငယ်ချင်းများကို ဖိတ်ခေါ်ရန်", url=share_url)],
            ]
        )
        if share_url
        else None
    )

    await message.reply(
        f"🎁 <b>သူငယ်ချင်း ဖိတ်ခေါ်ရန် (Referral System)</b>\n\n"
        f"• သင့်ဖိတ်ခေါ်ပြီး အရေအတွက်: <b>{ref_count} ဦး</b>\n"
        f"• သင့်စုစုပေါင်း ဒေါင်းလုဒ်: <b>{dl_cnt} ကြိမ်</b>\n\n"
        f"🔗 <b>သင့်ကိုယ်ပိုင် Invite Link:</b>\n<code>{ref_link}</code>\n\n"
        f"👉 သူငယ်ချင်းတစ်ယောက် ဒီ Link ကနေ Bot ဝင်သုံးတိုင်း သင့်အမှတ် ၁ မှတ် တိုးပြီး <code>/top</code> စာရင်းမှာ တက်လာပါမယ်!",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


@dp.message(Command("top"))
async def handle_top_cmd(message: Message):
    if not message.from_user:
        return
    if is_user_banned(message.from_user.id):
        return

    with users_lock:
        snap = list(user_profiles.items())
        my_prof = user_profiles.get(message.from_user.id) or {}

    top_refs = sorted(
        [(uid, p) for uid, p in snap if int(p.get("referrals") or 0) > 0],
        key=lambda x: (-int(x[1].get("referrals") or 0), -int(x[1].get("downloads") or 0)),
    )[:10]
    top_dls = sorted(
        [(uid, p) for uid, p in snap if int(p.get("downloads") or 0) > 0],
        key=lambda x: -int(x[1].get("downloads") or 0),
    )[:5]

    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    lines = ["🏆 <b>Top Leaderboard</b>\n"]

    lines.append("👥 <b>အဖိတ်ခေါ်အများဆုံး (Top Inviters):</b>")
    if top_refs:
        for i, (uid, p) in enumerate(top_refs, start=1):
            badge = medals.get(i, f"{i}.")
            name = html.escape((p.get("first_name") or "User")[:24])
            lines.append(f"{badge} <b>{name}</b> — {int(p.get('referrals') or 0)} ဦး")
    else:
        lines.append("• ဖိတ်ခေါ်သူ မရှိသေးပါ (<code>/invite</code> နဲ့ ပထမဆုံး ဖြစ်အောင် စဖိတ်လိုက်ပါ!)")

    lines.append("\n⚡ <b>အသုံးအများဆုံး (Top Downloaders):</b>")
    if top_dls:
        for i, (uid, p) in enumerate(top_dls, start=1):
            badge = medals.get(i, f"{i}.")
            name = html.escape((p.get("first_name") or "User")[:24])
            lines.append(f"{badge} <b>{name}</b> — {int(p.get('downloads') or 0)} ကြိမ်")
    else:
        lines.append("• ဒေါင်းလုဒ်မှတ်တမ်း မရှိသေးပါ")

    lines.append(
        f"\n👤 <b>သင့်မှတ်တမ်း:</b> ဖိတ်ပြီး {int(my_prof.get('referrals') or 0)} ဦး | ဒေါင်းပြီး {int(my_prof.get('downloads') or 0)} ကြိမ်"
    )
    await message.reply("\n".join(lines), parse_mode=ParseMode.HTML)


@dp.message(Command("ban"))
async def handle_ban_cmd(message: Message):
    if not message.from_user or message.from_user.id not in OWNER_IDS:
        return

    parts = (message.text or "").split(None, 2)
    if len(parts) < 2 or not parts[1].strip().isdigit():
        await message.reply(
            "🚫 <b>User ပိတ်ရန် (/ban)</b>\n\n"
            "• အသုံးပြုနည်း: <code>/ban USER_ID [အကြောင်းရင်း]</code>\n"
            "• ပိတ်ထားသူစာရင်းကြည့်ရန်: <code>/banned</code>\n"
            "• ပြန်ဖွင့်ရန်: <code>/unban USER_ID</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    target_id = int(parts[1].strip())
    if target_id in OWNER_IDS:
        await message.reply("⚠️ Owner အကောင့်ကို Ban လုပ်လို့ မရပါ။")
        return

    reason = parts[2].strip()[:120] if len(parts) > 2 else "Spam / Abuse"
    with users_lock:
        banned_users[target_id] = reason
        snap = {str(k): v for k, v in banned_users.items()}
        lim = daily_download_limit
    asyncio.create_task(asyncio.to_thread(_save_security_firestore_sync, snap, lim))

    await message.reply(
        f"🚫 User <code>{target_id}</code> ကို Ban လိုက်ပါပြီ!\n• အကြောင်းရင်း: {html.escape(reason)}",
        parse_mode=ParseMode.HTML,
    )


@dp.message(Command("unban"))
async def handle_unban_cmd(message: Message):
    if not message.from_user or message.from_user.id not in OWNER_IDS:
        return

    parts = (message.text or "").split(None, 1)
    if len(parts) < 2 or not parts[1].strip().isdigit():
        await message.reply("🔓 ပြန်ဖွင့်နည်း: <code>/unban USER_ID</code>", parse_mode=ParseMode.HTML)
        return

    target_id = int(parts[1].strip())
    with users_lock:
        existed = banned_users.pop(target_id, None) is not None
        snap = {str(k): v for k, v in banned_users.items()}
        lim = daily_download_limit
    if not existed:
        await message.reply(f"ℹ️ User <code>{target_id}</code> က Ban စာရင်းထဲမှာ မရှိပါ။", parse_mode=ParseMode.HTML)
        return

    asyncio.create_task(asyncio.to_thread(_save_security_firestore_sync, snap, lim))
    await message.reply(f"✅ User <code>{target_id}</code> ကို Ban ပြန်ဖြုတ်ပေးလိုက်ပါပြီ!", parse_mode=ParseMode.HTML)


@dp.message(Command("banned"))
async def handle_banned_list_cmd(message: Message):
    if not message.from_user or message.from_user.id not in OWNER_IDS:
        return
    with users_lock:
        items = list(banned_users.items())
    if not items:
        await message.reply("✅ လက်ရှိ Ban ထားတဲ့ User မရှိပါ။")
        return
    lines = [f"🚫 <b>Ban ထားသူများ ({len(items)} ဦး):</b>\n"]
    for uid, reason in items[:50]:
        lines.append(f"• <code>{uid}</code> — {html.escape(reason)}")
    await message.reply("\n".join(lines), parse_mode=ParseMode.HTML)


@dp.message(Command("setlimit"))
async def handle_setlimit_cmd(message: Message):
    global daily_download_limit
    if not message.from_user or message.from_user.id not in OWNER_IDS:
        return

    parts = (message.text or "").split(None, 1)
    if len(parts) < 2 or not parts[1].strip().isdigit():
        cur_txt = "Unlimited (ကန့်သတ်ချက်မရှိ)" if daily_download_limit == 0 else f"{daily_download_limit} ကြိမ်/နေ့"
        await message.reply(
            f"🛡 <b>Daily Download Limit:</b> {cur_txt}\n\n"
            f"• ကန့်သတ်ရန်: <code>/setlimit 30</code> (တစ်နေ့ ၃၀ ကြိမ်)\n"
            f"• ပြန်ဖြုတ်ရန်: <code>/setlimit 0</code> (Unlimited)",
            parse_mode=ParseMode.HTML,
        )
        return

    new_lim = int(parts[1].strip())
    with users_lock:
        daily_download_limit = new_lim
        snap = {str(k): v for k, v in banned_users.items()}
    asyncio.create_task(asyncio.to_thread(_save_security_firestore_sync, snap, new_lim))

    if new_lim == 0:
        await message.reply("✅ Daily Download Limit ကို <b>Unlimited</b> ပြောင်းလိုက်ပါပြီ!", parse_mode=ParseMode.HTML)
    else:
        await message.reply(
            f"✅ User တစ်ဦးလျှင် တစ်နေ့ <b>{new_lim} ကြိမ်</b> (Owner မပါ) ကန့်သတ်လိုက်ပါပြီ!",
            parse_mode=ParseMode.HTML,
        )


@dp.message(Command("autogroup"))
async def handle_autogroup_cmd(message: Message):
    if not message.from_user:
        return

    if message.chat.type not in ("group", "supergroup"):
        await message.reply(
            "👥 <b>Group Auto-Downloader အသုံးပြုနည်း</b>\n\n"
            "ဒီ Bot ကို Telegram Group ထဲ ထည့်ထားပြီး <b>Admin</b> ပေးထားရင် (သို့ @BotFather မှာ Group Privacy ပိတ်ထားရင်) "
            "Group ထဲ ဘယ်သူမဆို <b>TikTok, Instagram, Facebook, X, Pinterest, YouTube Shorts</b> Link ချလိုက်တာနဲ့ Bot က အလိုအလျောက် ဒေါင်းပေးပါတယ်။\n\n"
            "Group ထဲမှာ အဖွင့်/အပိတ် လုပ်ချင်ရင် <code>/autogroup on</code> သို့ <code>/autogroup off</code> ကို Group ထဲမှာ ရိုက်ပို့ပါ။",
            parse_mode=ParseMode.HTML,
        )
        return

    is_allowed_toggle = message.from_user.id in OWNER_IDS
    if not is_allowed_toggle:
        try:
            member = await bot.get_chat_member(message.chat.id, message.from_user.id)
            is_allowed_toggle = member.status in ("administrator", "creator")
        except Exception:
            is_allowed_toggle = False

    if not is_allowed_toggle:
        await message.reply("⛔ Group Admin သို့မဟုတ် Bot Owner သာ <code>/autogroup</code> ကို ပြောင်းနိုင်ပါတယ်။", parse_mode=ParseMode.HTML)
        return

    parts = (message.text or "").split()
    arg = parts[1].lower() if len(parts) > 1 else ""

    if arg in ("off", "disable", "0"):
        with users_lock:
            disabled_auto_groups.add(message.chat.id)
            snapshot = sorted(disabled_auto_groups)
        asyncio.create_task(asyncio.to_thread(_save_disabled_groups_firestore_sync, snapshot))
        await message.reply("🔕 ဒီ Group မှာ Auto-Downloader ကို <b>ပိတ်လိုက်ပါပြီ</b>။ ပြန်ဖွင့်ချင်ရင် <code>/autogroup on</code> ရိုက်ပါ။", parse_mode=ParseMode.HTML)
    elif arg in ("on", "enable", "1"):
        with users_lock:
            disabled_auto_groups.discard(message.chat.id)
            snapshot = sorted(disabled_auto_groups)
        asyncio.create_task(asyncio.to_thread(_save_disabled_groups_firestore_sync, snapshot))
        await message.reply("🔔 ဒီ Group မှာ Auto-Downloader ကို <b>ဖွင့်လိုက်ပါပြီ</b>! TikTok / IG / FB / X / Shorts Link တွေ ချလိုက်ရင် အလိုအလျောက် ဒေါင်းပေးပါမယ်။", parse_mode=ParseMode.HTML)
    else:
        status_txt = "❌ OFF (ပိတ်ထားသည်)" if message.chat.id in disabled_auto_groups else "✅ ON (ဖွင့်ထားသည်)"
        await message.reply(
            f"👥 <b>Group Auto-Downloader Status:</b> {status_txt}\n\n"
            f"• ဖွင့်ရန်: <code>/autogroup on</code>\n"
            f"• ပိတ်ရန်: <code>/autogroup off</code>",
            parse_mode=ParseMode.HTML,
        )


@dp.message(Command("search"))
async def handle_search_cmd(message: Message):
    if not message.from_user:
        return
    if message.chat.type == "private" and not await is_user_allowed(message.from_user):
        await send_force_sub_prompt(message.chat.id)
        return

    parts = (message.text or "").split(None, 1)
    if len(parts) < 2 or not parts[1].strip():
        await message.reply(
            "🔎 <b>သီချင်းရှာနည်း</b>\n\n"
            "<code>/search လေပြေလေညင်း Richal</code> လို့ ရိုက်ပို့နိုင်သလို <code>/search</code> မထည့်ဘဲ သီချင်းနာမည် တိုက်ရိုက်ရိုက်ပို့လည်း ရပါတယ်။",
            parse_mode=ParseMode.HTML,
        )
        return

    query = parts[1].strip()
    notify_if_watched(message.from_user, f"YouTube ရှာသည် (/search): {query[:120]}")
    await handle_youtube_search(message, query)


@dp.message(Command("artist", "singer"))
async def handle_artist_cmd(message: Message):
    if not message.from_user:
        return
    if is_user_banned(message.from_user.id):
        if message.chat.type == "private":
            await message.reply("🚫 သင့်အကောင့်ကို Bot အသုံးပြုခွင့် ပိတ်ထားပါတယ်။")
        return
    if message.chat.type == "private" and not await is_user_allowed(message.from_user):
        await send_force_sub_prompt(message.chat.id)
        return

    parts = (message.text or "").split(None, 1)
    if len(parts) < 2 or not parts[1].strip():
        await message.reply(
            "🎤 <b>အဆိုတော်နာမည်နဲ့ သီချင်းများ ရှာနည်း</b>\n\n"
            "• <code>/artist Bunny Phyoe</code>\n"
            "• <code>/artist လေးဖြူ</code>\n"
            "• <code>/artist G-Fatt</code>\n"
            "• <code>/artist Taylor Swift</code>\n\n"
            "💡 <code>/artist</code> မထည့်ဘဲ <code>Bunny Phyoe သီချင်းများ</code> (သို့) <code>G-Fatt songs</code> လို့ ရိုက်ပို့လည်း တန်းရှာပေးပါတယ်။",
            parse_mode=ParseMode.HTML,
        )
        return

    artist_q = parts[1].strip()
    notify_if_watched(message.from_user, f"အဆိုတော်သီချင်းရှာသည် (/artist): {artist_q[:120]}")
    await handle_artist_search(message, artist_q)


@dp.message(Command("text", "getlyrics"))
async def handle_get_lyrics_cmd(message: Message):
    if not message.from_user:
        return
    if is_user_banned(message.from_user.id):
        if message.chat.type == "private":
            await message.reply("🚫 သင့်အကောင့်ကို Bot အသုံးပြုခွင့် ပိတ်ထားပါတယ်။")
        return
    if message.chat.type == "private" and not await is_user_allowed(message.from_user):
        await send_force_sub_prompt(message.chat.id)
        return

    parts = (message.text or "").split(None, 1)
    if len(parts) > 1 and parts[1].strip():
        q = parts[1].strip()
        q_url = extract_first_url(q)
        if q_url:
            lid = store_user_link(q_url)
            notify_if_watched(message.from_user, f"Link မှ သီချင်းစာသားထုတ်သည် (/text): {q_url[:140]}")
            sm = await message.reply("📜 သီချင်းစာသားကို ရှာဖွေထုတ်ယူနေပါတယ်...")
            asyncio.create_task(handle_get_lyrics_by_url(message.chat.id, message.from_user.id, sm.message_id, q_url, link_id=lid))
            return
        notify_if_watched(message.from_user, f"သီချင်းစာသားရှာသည် (/text): {q[:120]}")
        await handle_get_lyrics_by_query(message, q)
        return

    if message.reply_to_message:
        rep = message.reply_to_message
        rep_txt = (rep.text or rep.caption or "").strip()
        rep_url = extract_first_url(rep_txt)
        if rep_url:
            lid = store_user_link(rep_url)
            sm = await message.reply("📜 သီချင်းစာသားကို ရှာဖွေထုတ်ယူနေပါတယ်...")
            asyncio.create_task(handle_get_lyrics_by_url(message.chat.id, message.from_user.id, sm.message_id, rep_url, link_id=lid))
            return
        rep_media = rep.audio or rep.video or rep.voice or rep.video_note
        if rep_media and int(rep_media.file_size or 0) <= 20 * 1024 * 1024:
            if len(user_media_items) >= 300:
                user_media_items.pop(next(iter(user_media_items)), None)
            mid = uuid.uuid4().hex[:8]
            m_kind = "audio" if rep.audio else ("video" if rep.video else ("voice" if rep.voice else "video_note"))
            m_title = clean_media_title(getattr(rep_media, "title", None) or rep.caption or "") or "Media"
            user_media_items[mid] = {
                "file_id": rep_media.file_id,
                "kind": m_kind,
                "title": m_title[:75],
                "performer": (getattr(rep_media, "performer", None) or "")[:64],
                "duration": int(getattr(rep_media, "duration", 0) or 0),
                "file_size": int(rep_media.file_size or 0),
            }
            sm = await message.reply("📜 အသံဖိုင်ထဲက သီချင်းစာသား ထုတ်ယူနေပါတယ်...")
            asyncio.create_task(run_media_tool_job(message.chat.id, message.from_user.id, sm.message_id, mid, "lyrics"))
            return
        if rep_txt:
            await handle_get_lyrics_by_query(message, rep_txt[:120])
            return

    await message.reply(
        "📜 <b>သီချင်းစာသား အပြည့်အစုံ ရှာနည်း</b>\n\n"
        "• <code>/text အစားထိုး Bunny Phyoe</code>\n"
        "• <code>/text Just Call By Name</code>\n"
        "• <code>/text &lt;YouTube Link&gt;</code>\n\n"
        "💡 <code>/text</code> မထည့်ဘဲ <code>အစားထိုး စာသား</code> (သို့) <code>Just Call By Name lyrics</code> လို့ ရိုက်ပို့လည်း တန်းထုတ်ပေးပါတယ်!",
        parse_mode=ParseMode.HTML,
    )


@dp.message(Command("lyrics"))
async def handle_lyrics_cmd(message: Message):
    if not message.from_user:
        return
    if is_user_banned(message.from_user.id):
        if message.chat.type == "private":
            await message.reply("🚫 သင့်အကောင့်ကို Bot အသုံးပြုခွင့် ပိတ်ထားပါတယ်။")
        return
    if message.chat.type == "private" and not await is_user_allowed(message.from_user):
        await send_force_sub_prompt(message.chat.id)
        return

    parts = (message.text or "").split(None, 1)
    if len(parts) > 1 and parts[1].strip():
        q = parts[1].strip()
        notify_if_watched(message.from_user, f"သီချင်းစာသားရှာသည် (/lyrics): {q[:120]}")
        await handle_lyrics_search(message, q)
        return

    if message.reply_to_message:
        if message.reply_to_message.photo:
            notify_if_watched(message.from_user, "ပုံကို Reply ပြန်၍ /lyrics ရှာသည်")
            await handle_photo_lyrics_search(message, message.reply_to_message.photo[-1])
            return
        rep_txt = (message.reply_to_message.text or message.reply_to_message.caption or "").strip()
        if rep_txt:
            notify_if_watched(message.from_user, f"Reply စာသားဖြင့် /lyrics ရှာသည်: {rep_txt[:120]}")
            await handle_lyrics_search(message, rep_txt)
            return

    await message.reply(
        "📝 <b>သီချင်းစာသား / Lyric ပုံနဲ့ ရှာနည်း</b>\n\n"
        "၁။ <b>စာသားရိုက်ရှာရန်:</b>\n"
        "<code>/lyrics ငါကမင်းရဲ့ ဘဝမှာ အစားထိုး ခဏပါပဲ</code>\n"
        "(သို့မဟုတ် စာသား ၂ ကြောင်းလောက် တိုက်ရိုက် Paste ပို့လိုက်ရုံနဲ့လည်း Auto ရှာပေးပါတယ်)\n\n"
        "၂။ <b>Lyric Card / Screenshot ပုံနဲ့ ရှာရန်:</b>\n"
        "သီချင်းစာသားပုံကို Bot ဆီ တိုက်ရိုက်ပို့လိုက်ရုံပါပဲ!",
        parse_mode=ParseMode.HTML,
    )


def _update_env_file_sync(key_name: str, key_val: str) -> bool:
    env_path = ".env"
    try:
        lines_out = []
        if os.path.exists(env_path):
            with open(env_path, "r", encoding="utf-8", errors="ignore") as f:
                for ln in f:
                    if not ln.startswith(f"{key_name}="):
                        lines_out.append(ln.rstrip("\n"))
        if key_val:
            lines_out.append(f"{key_name}={key_val}")
        with open(env_path, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines_out).rstrip() + "\n")
        return True
    except Exception as e:
        print(f"[Env Update Error]: {e}")
        return False


@dp.message(Command("setgemini"))
async def handle_setgemini_cmd(message: Message):
    global gemini_last_ok_model, gemini_force_warp
    if not message.from_user or message.from_user.id not in OWNER_IDS:
        return

    parts = (message.text or "").split(None, 1)
    if len(parts) < 2 or not parts[1].strip():
        await message.reply(
            "🔑 <b>Gemini Multi-Key Rotation စီမံနည်း</b>\n\n"
            "• <b>Key အားလုံး အစားထိုးထည့်ရန်:</b>\n"
            "<code>/setgemini KEY1,KEY2,KEY3</code>\n"
            "• <b>Key အသစ် ထပ်တိုးရန် (Free Multi-Key):</b>\n"
            "<code>/addgemini AIzaSy...</code> (တစ်ခါတည်း ကော်မာ/Enter ခံပြီး အများကြီး ထည့်လို့ရပါတယ်)\n"
            "• <b>Key စာရင်း &amp; Cooldown ကြည့်ရန်:</b> <code>/listgemini</code>\n"
            "• <b>Key ဖျက်ရန်:</b> <code>/delgemini 2</code>\n"
            "• <b>Key အားလုံး စမ်းစစ်ရန်:</b> <code>/aicheck</code> သို့ <code>/aicheck all</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    new_keys = _parse_gemini_keys_raw(parts[1])
    if not new_keys:
        await message.reply("❌ API Key ပုံစံ မမှန်ပါ (အနည်းဆုံး စာလုံး ၁၂ လုံး ရှိရပါမယ်)။")
        return

    with gemini_key_lock:
        GEMINI_API_KEYS.clear()
        GEMINI_API_KEYS.extend(new_keys)
        _sync_gemini_key_globals_locked()
        gemini_key_cooldowns.clear()
        gemini_key_last_errors.clear()
        gemini_no_search_fps.clear()
        gemini_vertex_disabled_fps.clear()
        gemini_aistudio_ok_fps.clear()
        keys_snap = list(GEMINI_API_KEYS)

    gemini_last_ok_model = ""
    gemini_force_warp = False
    saved = await asyncio.to_thread(_persist_gemini_keys_sync, keys_snap)
    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass
    await bot.send_message(
        message.chat.id,
        f"✅ <b>Gemini API Key စာရင်း အသစ်ပြောင်းပြီးပါပြီ!</b>\n"
        f"• စုစုပေါင်း: <b>{len(keys_snap)} ခု</b> (<code>{html.escape(get_gemini_key_kind())}</code>)\n"
        f"• .env Save: {'✅ Saved' if saved else '⚠️ RAM Only'}\n\n"
        f"👉 Key ထပ်တိုးရန် <code>/addgemini KEY</code> | စမ်းစစ်ရန် <code>/aicheck all</code> ပို့ပါ။",
        parse_mode=ParseMode.HTML,
    )


@dp.message(Command("addgemini"))
async def handle_addgemini_cmd(message: Message):
    global gemini_last_ok_model
    if not message.from_user or message.from_user.id not in OWNER_IDS:
        return

    parts = (message.text or "").split(None, 1)
    if len(parts) < 2 or not parts[1].strip():
        await message.reply(
            "➕ <b>Gemini Free Key ထပ်တိုးနည်း (Multi-Key Rotation)</b>\n\n"
            "Gmail အကောင့်တစ်ခုစီကနေ https://aistudio.google.com/apikey မှာ Free Key (<code>AIza...</code>) ထုတ်ပြီး အောက်ပါအတိုင်း ပို့လိုက်ပါ—\n"
            "• ၁ ခုချင်းထည့်ရန်: <code>/addgemini AIzaSyXXXX...</code>\n"
            "• အများကြီးတစ်ခါတည်းထည့်ရန်: <code>/addgemini KEY1, KEY2, KEY3</code>\n\n"
            "⚡ Key တစ်ခု Quota (<code>429</code>) ပြည့်တာနဲ့ နောက် Key ကို အလိုအလျောက် ပြောင်းသုံးပေးသွားပါမယ်!",
            parse_mode=ParseMode.HTML,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        return

    incoming = _parse_gemini_keys_raw(parts[1])
    if not incoming:
        await message.reply("❌ ထည့်မယ့် API Key မမှန်ပါ။")
        return

    added_cnt = 0
    dup_cnt = 0
    with gemini_key_lock:
        for k in incoming:
            if k in GEMINI_API_KEYS:
                dup_cnt += 1
            else:
                GEMINI_API_KEYS.append(k)
                added_cnt += 1
        _sync_gemini_key_globals_locked()
        keys_snap = list(GEMINI_API_KEYS)

    saved = await asyncio.to_thread(_persist_gemini_keys_sync, keys_snap)
    try:
        await bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    dup_note = f" (ထပ်နေ၍ကျော်: {dup_cnt})" if dup_cnt else ""
    await bot.send_message(
        message.chat.id,
        f"✅ <b>Gemini Key ထပ်တိုးပြီးပါပြီ!</b>\n\n"
        f"• အသစ်ထပ်တိုး: <b>+{added_cnt} ခု</b>{dup_note}\n"
        f"• စုစုပေါင်း Rotation Pool: <b>{len(keys_snap)} ခု</b> (<code>{html.escape(get_gemini_key_kind())}</code>)\n"
        f"• .env Save: {'✅ Saved' if saved else '⚠️ RAM Only'}\n\n"
        f"👉 <code>/listgemini</code> နဲ့ စာရင်းကြည့်နိုင်ပြီး <code>/aicheck all</code> နဲ့ အကုန်စမ်းစစ်နိုင်ပါတယ်။",
        parse_mode=ParseMode.HTML,
    )


@dp.message(Command("listgemini", "geminikeys"))
async def handle_listgemini_cmd(message: Message):
    if not message.from_user or message.from_user.id not in OWNER_IDS:
        return

    with gemini_key_lock:
        keys_snap = list(GEMINI_API_KEYS)
        err_snap = dict(gemini_key_last_errors)

    if not keys_snap:
        await message.reply(
            "⚠️ လက်ရှိ Gemini API Key တစ်ခုမှ မထည့်ရသေးပါ!\n\n"
            "<code>/addgemini AIza...</code> နဲ့ ထည့်နိုင်ပါတယ်။",
            parse_mode=ParseMode.HTML,
        )
        return

    primary_m = _get_active_gemini_models()[0]
    lines = [
        f"🔑 <b>Gemini Multi-Key Pool ({len(keys_snap)} ခု)</b>",
        f"• Primary Model: <code>{html.escape(primary_m)}</code>",
        f"• Fallback Chain: <code>{html.escape(' → '.join(_get_active_gemini_models()))}</code>\n",
    ]
    for idx, k in enumerate(keys_snap, start=1):
        masked = _mask_gemini_key(k)
        k_kind = "AIza" if k.startswith("AIza") else ("AQ." if k.startswith("AQ.") else "Custom")
        dead_rem = _get_key_cooldown_remaining(k, "*")
        cd_rem = _get_key_cooldown_remaining(k, primary_m)
        fp = _gemini_key_fp(k)
        last_e = err_snap.get(fp, "")
        if dead_rem > 0:
            st = f"❌ Invalid ({dead_rem}s)"
        elif cd_rem > 0:
            st = f"⏳ Cooldown {cd_rem}s"
        else:
            st = "✅ Ready"
        note = f" — <i>{html.escape(last_e[:50])}</i>" if (last_e and (dead_rem > 0 or cd_rem > 0)) else ""
        lines.append(f"<b>#{idx}.</b> <code>{html.escape(masked)}</code> [{k_kind}] • {st}{note}")

    lines.append(
        "\n• ထပ်တိုးရန်: <code>/addgemini KEY</code>\n"
        "• ဖျက်ရန်: <code>/delgemini 1</code> (သို့ Cooldown ရှင်းရန် <code>/delgemini reset</code>)\n"
        "• အားလုံးစမ်းရန်: <code>/aicheck all</code>"
    )
    await message.reply("\n".join(lines), parse_mode=ParseMode.HTML)


@dp.message(Command("delgemini"))
async def handle_delgemini_cmd(message: Message):
    global gemini_last_ok_model, gemini_force_warp
    if not message.from_user or message.from_user.id not in OWNER_IDS:
        return

    parts = (message.text or "").split(None, 1)
    if len(parts) < 2 or not parts[1].strip():
        await message.reply(
            "🗑 <b>Gemini Key ဖျက်နည်း</b>\n\n"
            "• နံပါတ်ဖြင့်ဖျက်ရန်: <code>/delgemini 1</code> (<code>/listgemini</code> မှာ နံပါတ်ကြည့်ပါ)\n"
            "• Cooldown အားလုံး ချက်ချင်းပြန်ဖွင့်ရန်: <code>/delgemini reset</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    arg = parts[1].strip().lower()
    if arg in ("reset", "cooldown", "unblock"):
        with gemini_key_lock:
            gemini_key_cooldowns.clear()
            gemini_key_last_errors.clear()
            gemini_no_search_fps.clear()
            gemini_vertex_disabled_fps.clear()
            gemini_aistudio_ok_fps.clear()
            cnt = len(GEMINI_API_KEYS)
        gemini_force_warp = False
        await message.reply(f"✅ Key <b>{cnt} ခု</b> လုံးရဲ့ Cooldown ကို ရှင်းလင်းပြီး Ready ပြန်လုပ်လိုက်ပါပြီ!", parse_mode=ParseMode.HTML)
        return

    if not arg.isdigit():
        await message.reply("⚠️ ဖျက်ချင်တဲ့ Key နံပါတ် (ဥပမာ <code>/delgemini 2</code>) သို့မဟုတ် <code>/delgemini reset</code> လို့ ပို့ပေးပါ။", parse_mode=ParseMode.HTML)
        return

    idx = int(arg)
    with gemini_key_lock:
        if idx < 1 or idx > len(GEMINI_API_KEYS):
            total_k = len(GEMINI_API_KEYS)
            await message.reply(f"⚠️ နံပါတ် မမှန်ပါ (1 မှ {total_k} အတွင်းသာ ရွေးပါ)။")
            return
        removed = GEMINI_API_KEYS.pop(idx - 1)
        fp = _gemini_key_fp(removed)
        for ck in [ck for ck in gemini_key_cooldowns if ck[0] == fp]:
            gemini_key_cooldowns.pop(ck, None)
        gemini_key_last_errors.pop(fp, None)
        _sync_gemini_key_globals_locked()
        keys_snap = list(GEMINI_API_KEYS)

    gemini_last_ok_model = ""
    saved = await asyncio.to_thread(_persist_gemini_keys_sync, keys_snap)
    await message.reply(
        f"🗑 Key <b>#{idx}</b> (<code>{html.escape(_mask_gemini_key(removed))}</code>) ကို ဖျက်လိုက်ပါပြီ!\n"
        f"• ကျန်ရှိ Key: <b>{len(keys_snap)} ခု</b> | .env: {'✅ Saved' if saved else '⚠️ RAM Only'}",
        parse_mode=ParseMode.HTML,
    )


@dp.message(Command("setmodel"))
async def handle_setmodel_cmd(message: Message):
    global GEMINI_MODEL, gemini_last_ok_model
    if not message.from_user or message.from_user.id not in OWNER_IDS:
        return

    parts = (message.text or "").split(None, 1)
    if len(parts) < 2 or not parts[1].strip():
        cur_m = GEMINI_MODEL or "Auto (gemini-3.8-flash → 3.6-flash → 3.5-flash-lite → 3-flash-preview)"
        await message.reply(
            f"🤖 <b>လက်ရှိ Gemini Model:</b> <code>{html.escape(cur_m)}</code>\n\n"
            f"• Model ပြောင်းရန်: <code>/setmodel gemini-3.8-flash</code> (သို့ <code>gemini-3.5-flash-lite</code>)\n"
            f"• Auto ပြန်ထားရန်: <code>/setmodel auto</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    val = parts[1].strip()
    if val.lower() in ("auto", "default", "reset"):
        GEMINI_MODEL = ""
        await asyncio.to_thread(_update_env_file_sync, "GEMINI_MODEL", "")
        gemini_last_ok_model = ""
        await message.reply("✅ Gemini Model ကို <b>Auto (3.8 Flash → 3.6 Flash → 3.5 Flash-Lite → 3 Flash Preview)</b> ပြန်ထားလိုက်ပါပြီ!", parse_mode=ParseMode.HTML)
    else:
        GEMINI_MODEL = val
        await asyncio.to_thread(_update_env_file_sync, "GEMINI_MODEL", val)
        gemini_last_ok_model = ""
        await message.reply(f"✅ Gemini Model ကို <code>{html.escape(val)}</code> ပြောင်းလိုက်ပါပြီ! <code>/aicheck</code> နဲ့ စမ်းကြည့်ပါ။", parse_mode=ParseMode.HTML)


@dp.message(Command("aicheck"))
async def handle_aicheck_cmd(message: Message):
    if not message.from_user or message.from_user.id not in OWNER_IDS:
        return

    with gemini_key_lock:
        keys_snap = list(GEMINI_API_KEYS)

    if not keys_snap:
        await message.reply(
            "⚠️ <code>GEMINI_API_KEY</code> မထည့်ရသေးပါ!\n\n"
            "<code>/addgemini AIza...</code> လို့ ဒီ Chat ထဲ တိုက်ရိုက်ပို့ပြီး ချိတ်ဆက်နိုင်ပါတယ်။",
            parse_mode=ParseMode.HTML,
        )
        return

    cmd_parts = (message.text or "").split()
    check_all = len(cmd_parts) > 1 and cmd_parts[1].lower() in ("all", "keys", "pool")

    if check_all:
        status_msg = await message.reply(f"🧪 Gemini Key <b>{len(keys_snap)} ခု</b> လုံးကို တစ်ပြိုင်နက် စမ်းသပ်စစ်ဆေးနေပါတယ်...", parse_mode=ParseMode.HTML)

        def _test_single_key(idx: int, k: str):
            t0 = time.time()
            p_res, dbg_s = _call_gemini_generate_sync(
                'Reply ONLY JSON: {"ok": true}',
                use_search=False,
                max_tokens=64,
                thinking_budget=0,
                timeout=12,
                forced_keys=[(idx, k)],
                max_total_sec=24.0,
            )
            ms_k = int((time.time() - t0) * 1000)
            return (idx, _mask_gemini_key(k), bool(p_res), dbg_s, ms_k)

        def _test_all_keys_sync():
            workers = max(1, min(6, len(keys_snap)))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = [pool.submit(_test_single_key, idx, k) for idx, k in enumerate(keys_snap, start=1)]
                rows = []
                for idx, fut in enumerate(futs, start=1):
                    try:
                        rows.append(fut.result(timeout=32))
                    except Exception as e:
                        rows.append((idx, _mask_gemini_key(keys_snap[idx - 1]), False, str(e)[:110], 0))
            rows.sort(key=lambda r: r[0])
            return rows

        async def _run_all_task():
            test_rows = await asyncio.to_thread(_test_all_keys_sync)
            ok_cnt = sum(1 for r in test_rows if r[2])
            out_lines = [f"🧪 <b>Multi-Key Health Check ({ok_cnt}/{len(test_rows)} OK)</b>\n"]
            for idx, masked, is_ok, dbg_s, ms_k in test_rows:
                if is_ok:
                    out_lines.append(f"✅ <b>#{idx}</b> <code>{html.escape(masked)}</code> — {ms_k}ms • <code>{html.escape(dbg_s[:70])}</code>")
                else:
                    out_lines.append(f"❌ <b>#{idx}</b> <code>{html.escape(masked)}</code> — <code>{html.escape(dbg_s[:110])}</code>")
            out_lines.append("\n👉 မကောင်းတဲ့ Key ရှိရင် <code>/delgemini နံပါတ်</code> နဲ့ ဖျက်နိုင်ပါတယ်။")
            await safe_edit_text("\n".join(out_lines), message.chat.id, status_msg.message_id, parse_mode=ParseMode.HTML)

        asyncio.create_task(_run_all_task())
        return

    status_msg = await message.reply("🧪 Gemini AI ချိတ်ဆက်မှုကို စမ်းသပ်စစ်ဆေးနေပါတယ်...")

    def _test_ai_sync():
        t0 = time.time()
        parsed, dbg = _call_gemini_generate_sync(
            'Identify the Myanmar song and singer for lyric "ငါကမင်းရဲ့ ဘဝမှာ အစားထိုး ခဏပါပဲ". '
            'Return ONLY JSON: {"found": true, "title": "...", "artist": "..."}',
            use_search=False,
            max_tokens=256,
            thinking_budget=0,
            timeout=15,
            max_total_sec=35.0,
        )
        ms = int((time.time() - t0) * 1000)
        return parsed, dbg, ms

    async def _run_single_task():
        parsed, dbg, ms = await asyncio.to_thread(_test_ai_sync)
        if parsed:
            sample = json.dumps(parsed, ensure_ascii=False)[:220]
            await safe_edit_text(
                f"✅ <b>Gemini AI ချိတ်ဆက်မှု အောင်မြင်ပါတယ်!</b>\n\n"
                f"• Key Pool: <code>{html.escape(get_gemini_key_kind())}</code>\n"
                f"• Result: <code>{html.escape(dbg)}</code>\n"
                f"• Region Bypass (WARP): <code>{html.escape(GEMINI_USE_WARP)} (active={gemini_force_warp})</code>\n"
                f"• Latency: <b>{ms} ms</b>\n"
                f"• Test Output: <code>{html.escape(sample)}</code>\n\n"
                f"💡 Key အားလုံးစစ်ရန် <code>/aicheck all</code> | စာရင်းကြည့်ရန် <code>/listgemini</code>",
                message.chat.id,
                status_msg.message_id,
                parse_mode=ParseMode.HTML,
            )
        else:
            extra_tip = ""
            m_proj = re.search(r"project\s+(\d+)", dbg)
            if m_proj and ("disabled" in dbg.lower() or "has not been used" in dbg.lower()):
                proj_num = m_proj.group(1)
                extra_tip = (
                    f"\n\n🔧 <b>ဖြေရှင်းနည်း ၁ (လက်ရှိ AQ. Key ဖွင့်ရန်):</b>\n"
                    f"https://console.cloud.google.com/apis/library/aiplatform.googleapis.com?project={proj_num} ကို ဖွင့်ပြီး <b>Enable</b> နှိပ်ပါ။\n\n"
                    f"🔧 <b>ဖြေရှင်းနည်း ၂ (Free Multi-Key Rotation):</b>\n"
                    f"https://aistudio.google.com/apikey မှာ <code>AIza...</code> Key တွေထုတ်ပြီး <code>/addgemini AIza...</code> နဲ့ ထပ်တိုးထည့်လိုက်ပါ။"
                )
            else:
                extra_tip = (
                    "\n\n💡 Free Key အသစ်ထပ်တိုးရန်: <code>/addgemini AIza...</code> | Key စာရင်းကြည့်ရန်: <code>/listgemini</code>"
                )

            await safe_edit_text(
                f"❌ <b>Gemini AI ချိတ်ဆက်မှု မအောင်မြင်ပါ</b>\n\n"
                f"• Key Pool: <code>{html.escape(get_gemini_key_kind())}</code>\n"
                f"• Error: <code>{html.escape(dbg[:360])}</code>{extra_tip}",
                message.chat.id,
                status_msg.message_id,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )

    asyncio.create_task(_run_single_task())

@dp.message(Command("stats"))
async def send_stats(message: Message):
    if not message.from_user or message.from_user.id not in OWNER_IDS:
        return

    mode_str = f"Async Webhook ({webhook_status_msg})" if RENDER_URL else "Local Async Polling"
    has_ffmpeg = "✅" if shutil.which("ffmpeg") else "❌"
    has_gdl = "✅" if shutil.which("gallery-dl") else "❌"
    js_label = get_js_runtime_label()
    cookie_lines, cookie_src = load_cookie_lines()
    cookie_status = f"✅ ({len(cookie_lines)} lines / {cookie_src})" if cookie_lines else f"❌ ({cookie_src})"
    yt_proxy, yt_proxy_label = get_youtube_proxy(auto_start=False)
    proxy_status = f"✅ {yt_proxy_label} (YouTube Only)" if yt_proxy else "⏳ Standby"
    ytdlp_ver = getattr(yt_dlp.version, "__version__", "unknown")
    q_size = download_queue.qsize() if download_queue else 0

    with users_lock:
        total_u = len(all_users)
        verified_u = len(verified_users)
        blocked_u = len(blocked_users)
        dl_count = total_downloads

    with cache_lock:
        ram_cache_count = len(media_cache)

    sys_st = get_vps_system_stats()
    ram_line = (
        f"{sys_st['ram_used_mb']} MB / {sys_st['ram_total_mb']} MB (Free: {sys_st['ram_avail_mb']} MB)"
        if sys_st["ram_total_mb"]
        else "N/A"
    )
    disk_line = (
        f"{sys_st['disk_used_gb']} GB / {sys_st['disk_total_gb']} GB ({sys_st['disk_pct']}%)"
        if sys_st["disk_total_gb"]
        else "N/A"
    )
    uptime_part = f" | Uptime: {sys_st['uptime_str']}" if sys_st["uptime_str"] else ""
    shazam_badge = "✅" if HAS_SHAZAMIO else "❌"
    limit_str = "Unlimited" if daily_download_limit == 0 else f"{daily_download_limit}/day"

    await message.reply(
        f"📊 Bot Status (VPS Ultimate • All-in-One)\n"
        f"• Mode: {mode_str}\n"
        f"• VPS RAM: {ram_line}\n"
        f"• VPS Disk: {disk_line}{uptime_part}\n"
        f"• Workers: {active_workers_count}/{MAX_WORKERS} busy | Queue: {q_size}/{MAX_QUEUE_SIZE}\n"
        f"• Cache Hits (1s): {cache_hits} (RAM: {ram_cache_count}) | Direct CDN: {direct_cdn_hits}\n"
        f"• Group Auto-DL: {group_auto_hits} | Inline: {inline_query_hits} | Spotify: {spotify_hits} | Tools: {media_tools_hits} | Lyrics/Photo: {lyrics_search_hits} | Voice: {voice_search_hits} | Artist: {artist_search_hits} | FullLyrics: {lyrics_fetch_hits}\n"
        f"• Studio+: LyricCard={lyric_card_hits} | Summary={yt_summary_hits} | Fav={favorites_hits} | GramADS={gramads_sent_hits} ({'ON' if (GRAMADS_ENABLED and GRAMADS_TOKEN) else 'OFF'})\n"
        f"• Gemini AI: {get_gemini_status_label()}\n"
        f"• Database: {db_status_msg}\n"
        f"• Users: {total_u} ဦး (Verified: {verified_u} | Blocked: {blocked_u} | Banned: {len(banned_users)})\n"
        f"• Security: Daily Limit = {limit_str} | Force-Sub: Live ({SUB_CHECK_TTL}s) | Watch: {len(WATCH_IDS)} ဦး\n"
        f"• Total Downloads: {dl_count}\n"
        f"• yt-dlp: {ytdlp_ver}\n"
        f"• FFmpeg: {has_ffmpeg} | gallery-dl: {has_gdl} | Shazam: {shazam_badge}\n"
        f"• JS Runtime: {js_label}\n"
        f"• Telethon (2GB): {telethon_status_msg}\n"
        f"• WARP: {warp_status_msg}\n"
        f"• Active YT Proxy: {proxy_status}\n"
        f"• Cookies: {cookie_status}\n"
        f"• Owner: /setads | /addgemini | /listgemini | /delgemini | /aicheck | /setcookies | /update | /ytcheck | /broadcast | /ban | /setlimit"
    )


@dp.message(Command("ytcheck"))
async def yt_diagnostic(message: Message):
    if not message.from_user or message.from_user.id not in OWNER_IDS:
        return

    status_msg = await message.reply("🔍 YouTube + Cloudflare WARP ချိတ်ဆက်မှုကို စစ်ဆေးနေပါတယ်...")

    def _run_diag_sync() -> str:
        yt_proxy, yt_proxy_label = get_youtube_proxy(auto_start=True)

        proxy_http_status = ""
        try:
            r = requests.get(
                "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                headers=BROWSER_HEADERS,
                proxies={"http": yt_proxy, "https": yt_proxy} if yt_proxy else None,
                timeout=12,
            )
            proxy_http_status = f"HTTP {r.status_code}"
        except Exception as e:
            proxy_http_status = f"Net Error: {str(e)[:80]}"

        cookie_lines, cookie_src = load_cookie_lines()
        tmp_cookie = os.path.join(DOWNLOAD_DIR, f"diag_{uuid.uuid4().hex[:6]}_cookies.txt")
        cookie_path = write_temp_cookie_file(tmp_cookie, cookie_lines)
        logger = YtdlpLogger()
        js_rt = get_yt_js_runtimes()
        ydl_result = ""

        diag_attempts = []
        if cookie_path:
            diag_attempts.append(("default+cookies", True, None, yt_proxy))
        diag_attempts.append(("default", False, None, yt_proxy))
        if cookie_path:
            diag_attempts.append(("mweb+cookies", True, ["mweb", "tv_samsung"], yt_proxy))
        if cookie_path and yt_proxy:
            diag_attempts.append(("direct+cookies", True, None, None))

        try:
            for d_label, use_ck, d_clients, d_proxy in diag_attempts:
                try:
                    opts = {
                        "quiet": True,
                        "no_warnings": False,
                        "logger": logger,
                        "skip_download": True,
                        "socket_timeout": 15,
                    }
                    if d_clients:
                        opts["extractor_args"] = {"youtube": {"player_client": d_clients}}
                    if js_rt:
                        opts["js_runtimes"] = js_rt
                        opts["remote_components"] = {"ejs:github"}
                    if use_ck and cookie_path:
                        opts["cookiefile"] = cookie_path
                    if d_proxy:
                        opts["proxy"] = d_proxy
                    else:
                        opts["source_address"] = "0.0.0.0"

                    with yt_dlp.YoutubeDL(opts) as ydl:
                        info = ydl.extract_info("https://www.youtube.com/watch?v=dQw4w9WgXcQ", download=False)
                        fmts = [
                            f for f in (info.get("formats") or [])
                            if (f.get("vcodec") not in (None, "none") or f.get("acodec") not in (None, "none"))
                            and f.get("url")
                        ]
                        if not fmts:
                            raise RuntimeError("No playable video/audio formats (SABR/images only)")
                        ydl_result = f"✅ OK [{d_label}] ({len(fmts)} formats • {info.get('title', 'Video')[:30]})"
                        break
                except Exception as e:
                    ydl_result = f"❌ [{d_label}] {str(e).splitlines()[0][:140]}"
        finally:
            if os.path.exists(tmp_cookie):
                os.remove(tmp_cookie)
            free_memory()

        warn_text = "\n".join(logger.warnings[:4]) if logger.warnings else "None"
        ytdlp_ver = getattr(yt_dlp.version, "__version__", "unknown")

        return (
            f"🧪 YouTube Diagnostic\n"
            f"• yt-dlp: {ytdlp_ver}\n"
            f"• JS Runtime: {get_js_runtime_label()}\n"
            f"• Mode: {webhook_status_msg}\n"
            f"• Database: {db_status_msg}\n"
            f"• Telethon (2GB): {telethon_status_msg}\n"
            f"• WARP: {warp_status_msg}\n"
            f"• Active Proxy: {yt_proxy_label}\n"
            f"• Proxy HTTP: {proxy_http_status}\n"
            f"• Cookies: {len(cookie_lines)} ({cookie_src})\n"
            f"• Extract: {ydl_result}\n\n"
            f"⚠️ Warnings:\n{warn_text[:500]}"
        )

    async def _task():
        report = await asyncio.to_thread(_run_diag_sync)
        await safe_edit_text(report, message.chat.id, status_msg.message_id, disable_web_page_preview=True)

    asyncio.create_task(_task())


async def execute_start_payload(chat_id: int, user, payload: str) -> bool:
    if not payload:
        return False

    if payload.startswith("ytm4a_"):
        vid_id = payload[6:].strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid_id):
            return False
        url = f"https://www.youtube.com/watch?v={vid_id}"
        link_id = store_user_link(url)
        user_id = user.id
        if user_id not in OWNER_IDS and user_id in active_user_jobs:
            await bot.send_message(chat_id, "⏳ သင့်အရင်ဖိုင် ဒေါင်းနေဆဲမို့ ပြီးမှ နောက်တစ်ခု ထပ်နှိပ်ပေးပါ!")
            return True
        active_user_jobs.add(user_id)
        status_msg = await bot.send_message(chat_id, "⏳ Audio (M4A) ကို စတင်ချိတ်ဆက်နေပါတယ်... ခဏစောင့်ပါ။")
        asyncio.create_task(
            process_media_request(chat_id, user_id, user.username, status_msg.message_id, url, "mp3", "m4a", link_id)
        )
        return True

    if payload.startswith("yt_"):
        vid_id = payload[3:].strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid_id):
            return False
        url = f"https://www.youtube.com/watch?v={vid_id}"
        link_id = store_user_link(url)
        await bot.send_message(
            chat_id,
            f"🎬 YouTube Link: {url}\n\n📥 ဘယ် Format နဲ့ ဒေါင်းချင်ပါသလဲ?",
            reply_markup=build_main_menu(link_id),
            link_preview_options=LinkPreviewOptions(is_disabled=False),
        )
        return True

    return False


async def handle_group_auto_download(message: Message, url: str):
    global group_auto_hits
    chat_id = message.chat.id
    user_id = message.from_user.id
    username = message.from_user.username
    reply_msg_id = message.message_id

    if is_tiktok_url(url):
        data = await fetch_tikwm_data(url)
        if data and data.get("images"):
            status_msg = await message.reply("⏳ TikTok ပုံများကို ဒေါင်းနေပါတယ်...")
            group_auto_hits += 1
            await download_and_send_photos(
                chat_id,
                user_id,
                status_msg.message_id,
                url,
                silent_fail=True,
                reply_to_msg_id=reply_msg_id,
            )
            return

    if user_id not in OWNER_IDS and user_id in active_user_jobs:
        return

    active_user_jobs.add(user_id)
    link_id = store_user_link(url)
    try:
        status_msg = await message.reply("⏳ ဗီဒီယိုကို Auto ဒေါင်းနေပါတယ်...")
    except Exception:
        active_user_jobs.discard(user_id)
        return

    group_auto_hits += 1
    await process_media_request(
        chat_id,
        user_id,
        username,
        status_msg.message_id,
        url,
        "video",
        "720",
        link_id,
        silent_fail=True,
        reply_to_msg_id=reply_msg_id,
    )


@dp.inline_query()
async def handle_inline_query(inline_query: InlineQuery):
    global inline_query_hits
    if inline_query.from_user and is_user_banned(inline_query.from_user.id):
        try:
            await inline_query.answer([], cache_time=10, is_personal=True)
        except Exception:
            pass
        return
    inline_query_hits += 1

    query = (inline_query.query or "").strip()
    bot_uname = BOT_USERNAME
    if not bot_uname:
        try:
            bot_uname = (await bot.get_me()).username or ""
        except Exception:
            bot_uname = ""

    results = []

    if len(query) < 2:
        results.append(
            InlineQueryResultArticle(
                id="help_hint",
                title="🔎 သီချင်းနာမည် ရိုက်ရှာပါ (ဥပမာ: လေပြေလေညင်း)",
                description="YouTube သီချင်းနာမည် သို့မဟုတ် YouTube Link ရိုက်ထည့်ပါ",
                input_message_content=InputTextMessageContent(
                    message_text=(
                        f"🎵 <b>All-in-One Downloader Bot</b>\n\n"
                        f"Chat တိုင်းမှာ <code>@{bot_uname} သီချင်းနာမည်</code> လို့ ရိုက်ပြီး သီချင်းရှာပို့နိုင်ပါတယ်။"
                    ),
                    parse_mode=ParseMode.HTML,
                ),
            )
        )
        with cache_lock:
            cached_audios = [
                (k, v)
                for k, v in list(media_cache.items())[::-1]
                if v.get("media_type") == "audio" and v.get("file_id")
            ][:5]
        for idx, (ck, entry) in enumerate(cached_audios, start=1):
            c_title = (entry.get("title") or "Audio")[:100]
            c_q = format_quality_tag(entry.get("mode", "mp3"), entry.get("quality", "m4a"))
            results.append(
                InlineQueryResultCachedAudio(
                    id=f"recent_{idx}_{ck[:24]}",
                    audio_file_id=entry["file_id"],
                    caption=f"🎵 {c_title} ({c_q}){bot_signature()}",
                )
            )
        try:
            await inline_query.answer(results, cache_time=5, is_personal=False)
        except Exception as e:
            print(f"[Inline Empty Answer Error]: {e}")
        return

    # Case A: Direct YouTube URL pasted in Inline Mode
    direct_url = extract_first_url(query)
    if direct_url and is_youtube_url(direct_url):
        yt_id = extract_youtube_id(direct_url)
        if yt_id:
            for q in ("m4a", "320", "192", "128"):
                entry = await find_cached_entry_for_key(f"yt_{yt_id}_mp3_{q}", check_firestore=(q == "m4a"))
                if entry and entry.get("media_type") == "audio" and entry.get("file_id"):
                    c_title = (entry.get("title") or "Audio")[:100]
                    c_q = format_quality_tag("mp3", q)
                    results.append(
                        InlineQueryResultCachedAudio(
                            id=f"ca_{yt_id}_{q}",
                            audio_file_id=entry["file_id"],
                            caption=f"🎵 {c_title} ({c_q}){bot_signature()}",
                        )
                    )
                    break

            for q in ("720", "1080", "480", "360"):
                entry = await find_cached_entry_for_key(f"yt_{yt_id}_video_{q}", check_firestore=(q == "720"))
                if entry and entry.get("media_type") == "video" and entry.get("file_id"):
                    c_title = (entry.get("title") or "Video")[:64]
                    results.append(
                        InlineQueryResultCachedVideo(
                            id=f"cv_{yt_id}_{q}",
                            video_file_id=entry["file_id"],
                            title=f"🎬 {c_title} ({q}p • Instant)",
                            description="Cache ရှိပြီးသားမို့ ၁ စက္ကန့်အတွင်း တန်းပို့နိုင်ပါတယ်",
                            caption=f"🎬 {c_title} ({q}p){bot_signature()}",
                        )
                    )
                    break

            kb = (
                InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(text="⚡ M4A တန်းဒေါင်းမယ်", url=f"https://t.me/{bot_uname}?start=ytm4a_{yt_id}"),
                            InlineKeyboardButton(text="🎬 Quality ရွေးမယ်", url=f"https://t.me/{bot_uname}?start=yt_{yt_id}"),
                        ]
                    ]
                )
                if bot_uname
                else None
            )
            results.append(
                InlineQueryResultArticle(
                    id=f"ytlink_{yt_id}",
                    title="🎬 YouTube Link မျှဝေရန် / ဒေါင်းရန်",
                    description="နှိပ်ပြီး Chat ထဲ ပို့နိုင်ပါတယ် (1-Tap M4A / Video ခလုတ်ပါမည်)",
                    thumbnail_url=f"https://i.ytimg.com/vi/{yt_id}/hqdefault.jpg",
                    input_message_content=InputTextMessageContent(
                        message_text=f"🎬 <b>YouTube Media</b>\n🔗 https://youtu.be/{yt_id}{bot_signature()}",
                        parse_mode=ParseMode.HTML,
                    ),
                    reply_markup=kb,
                )
            )
            try:
                await inline_query.answer(results[:10], cache_time=15, is_personal=False)
            except Exception as e:
                print(f"[Inline YT URL Answer Error]: {e}")
            return

    # Case B: YouTube Song / Video Search in Inline Mode
    try:
        async with extract_semaphore:
            items = await asyncio.wait_for(asyncio.to_thread(_search_youtube_sync, query, 6), timeout=8.5)
    except Exception as e:
        print(f"[Inline Search Timeout/Error]: {e}")
        items = []

    if not items:
        results.append(
            InlineQueryResultArticle(
                id="no_res",
                title="❌ ရှာမတွေ့ပါ",
                description="သီချင်းနာမည် စာလုံးပေါင်း ပြန်စစ်ကြည့်ပါ",
                input_message_content=InputTextMessageContent(
                    message_text=f"🔎 <b>{html.escape(query[:80])}</b> — ရှာမတွေ့ပါ။",
                    parse_mode=ParseMode.HTML,
                ),
            )
        )
        try:
            await inline_query.answer(results, cache_time=5, is_personal=False)
        except Exception:
            pass
        return

    for idx, item in enumerate(items, start=1):
        vid_id = extract_youtube_id(item["url"])
        title = item["title"]
        channel = item["channel"] or "YouTube"
        dur = item["duration"]
        dur_badge = f"⏱ {dur} • " if dur else ""

        # Cached Audio ရှိပြီးသားဆို Chat ထဲ တိုက်ရိုက်ဖွင့်လို့ရတဲ့ Audio ဖိုင်အနေနဲ့ ထိပ်ဆုံးပြမည်
        cached_audio = None
        cached_q = "m4a"
        if vid_id:
            for q in ("m4a", "320", "192", "128"):
                ent = await find_cached_entry_for_key(f"yt_{vid_id}_mp3_{q}", check_firestore=(q == "m4a"))
                if ent and ent.get("media_type") == "audio" and ent.get("file_id"):
                    cached_audio = ent
                    cached_q = q
                    break

        if cached_audio and vid_id:
            c_q = format_quality_tag("mp3", cached_q)
            results.append(
                InlineQueryResultCachedAudio(
                    id=f"ica_{idx}_{vid_id}",
                    audio_file_id=cached_audio["file_id"],
                    caption=f"🎵 {title[:100]} ({c_q}){bot_signature()}",
                )
            )
            continue

        kb = (
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(text="⚡ M4A တန်းဒေါင်းမယ်", url=f"https://t.me/{bot_uname}?start=ytm4a_{vid_id}"),
                        InlineKeyboardButton(text="🎬 Video / MP3", url=f"https://t.me/{bot_uname}?start=yt_{vid_id}"),
                    ]
                ]
            )
            if (bot_uname and vid_id)
            else None
        )
        dur_line = f" ({dur})" if dur else ""
        results.append(
            InlineQueryResultArticle(
                id=f"art_{idx}_{vid_id or uuid.uuid4().hex[:6]}",
                title=title[:64],
                description=f"{dur_badge}{channel[:32]} • နှိပ်ပြီး ပို့ / ဒေါင်းနိုင်ပါတယ်",
                thumbnail_url=f"https://i.ytimg.com/vi/{vid_id}/hqdefault.jpg" if vid_id else None,
                input_message_content=InputTextMessageContent(
                    message_text=(
                        f"🎵 <b>{html.escape(title[:100])}</b>{dur_line}\n"
                        f"👤 {html.escape(channel[:64])}\n"
                        f"🔗 {item['url']}{bot_signature()}"
                    ),
                    parse_mode=ParseMode.HTML,
                ),
                reply_markup=kb,
            )
        )

    try:
        await inline_query.answer(results[:10], cache_time=15, is_personal=False)
    except Exception as e:
        print(f"[Inline Search Answer Error]: {e}")


@dp.message(Command("start", "help"))
async def send_welcome(message: Message):
    if not message.from_user:
        return
    if is_user_banned(message.from_user.id):
        await message.reply("🚫 သင့်အကောင့်ကို Bot အသုံးပြုခွင့် ပိတ်ထားပါတယ်။")
        return
    notify_if_watched(message.from_user, f"Bot ကို ဝင်သုံးသည် ({message.text})")

    cmd_parts = (message.text or "").split(None, 1)
    start_payload = cmd_parts[1].strip() if (cmd_parts and cmd_parts[0].startswith("/start") and len(cmd_parts) > 1) else ""

    # Capture referral deep-link for brand-new users
    if start_payload.startswith("ref_"):
        ref_str = start_payload[4:].strip()
        if ref_str.isdigit():
            ref_uid = int(ref_str)
            with users_lock:
                is_brand_new = message.from_user.id not in all_users
            if is_brand_new and ref_uid != message.from_user.id:
                pending_referrers[message.from_user.id] = ref_uid
        start_payload = ""

    if message.chat.type == "private" and not await is_user_allowed(message.from_user):
        if start_payload:
            pending_start_payloads[message.from_user.id] = start_payload
        await send_force_sub_prompt(message.chat.id)
        return

    await credit_referral_if_pending(message.from_user)

    if start_payload and await execute_start_payload(message.chat.id, message.from_user, start_payload):
        return

    inline_hint = f"<code>@{BOT_USERNAME} သီချင်းနာမည်</code>" if BOT_USERNAME else "<code>@bot သီချင်းနာမည်</code>"
    welcome_text = (
        "မင်္ဂလာပါ! 🎬🎵🖼 All-in-One Downloader Bot မှ ကြိုဆိုပါတယ်။\n\n"
        "• <b>Link ပို့ပြီးဒေါင်းရန်:</b> TikTok, YouTube (+ Playlist), Spotify, Facebook, Instagram, Pinterest & X Link တွေကို ပို့လိုက်ပါ။\n"
        "• <b>သီချင်း & စာသားရှာရန်:</b> သီချင်းနာမည်၊ အဆိုတော် (<code>/artist</code>)၊ သီချင်းစာသားအပြည့် (<code>/text</code>)၊ စာသား ၁ ကြောင်း (<code>/lyrics</code>)၊ Lyric ပုံ သို့မဟုတ် <b>🎙 Voice Note</b> ပို့ရုံနဲ့ တန်းရှာဒေါင်းနိုင်ပါတယ်။\n"
        "• <b>Media Tools:</b> ဗီဒီယို/သီချင်းဖိုင် ပို့လိုက်ရုံနဲ့ <b>MP3 ခွဲထုတ်၊ Karaoke၊ 8D Audio၊ Nightcore၊ Slowed+Reverb၊ Bass Boost၊ Tag/Cover ပြင်၊ Video Sticker၊ GIF၊ ဖိုင်ချုံ့၊ Trim ဖြတ် နဲ့ Shazam</b> အကုန်သုံးနိုင်ပါတယ်။\n"
        "• <b>Lyric Card, Summary &amp; Playlist:</b> <b>🎨 Lyric Card ပုံထုတ်</b> (<code>/card</code>)၊ <b>YouTube မြန်မာလို အနှစ်ချုပ်</b> (<code>/summary</code>) နဲ့ <b>❤️ ကိုယ်ပိုင် Playlist</b> (<code>/fav</code>) တွေပါ ပါဝင်ပါတယ်။\n"
        f"• <b>Inline & Group:</b> Chat တိုင်းမှာ {inline_hint} ရိုက်ရှာနိုင်ပြီး Group ထဲထည့်ထားရင် Auto ဒေါင်းပေးပါတယ်။\n"
        "• <b>Invite & Rank:</b> <code>/invite</code> နဲ့ သူငယ်ချင်းဖိတ်ပြီး <code>/top</code> မှာ အဆင့်ကြည့်နိုင်ပါတယ်။\n\n"
        "<b>Video (MP4)</b>, <b>Music (M4A/MP3)</b> နဲ့ <b>Photo / Slideshow</b> တွေကို 2GB အထိ Free ဒေါင်းနိုင်ပါတယ်။"
    )
    await message.reply(
        welcome_text,
        parse_mode=ParseMode.HTML,
        reply_markup=build_share_markup(),
    )


@dp.message(F.chat.type == "private", F.photo)
async def handle_photo_upload(message: Message):
    if not message.from_user or not message.photo:
        return
    if is_user_banned(message.from_user.id):
        await message.reply("🚫 သင့်အကောင့်ကို Bot အသုံးပြုခွင့် ပိတ်ထားပါတယ်။")
        return
    if not await is_user_allowed(message.from_user):
        await send_force_sub_prompt(message.chat.id)
        return

    # Check pending MP3 Tag/Cover Editor session first
    tag_sess = pending_tag_sessions.get(message.from_user.id)
    if tag_sess and (time.time() - tag_sess.get("ts", 0) <= 300):
        pending_tag_sessions.pop(message.from_user.id, None)
        cap_raw = (message.caption or "").strip()
        new_t, new_a = "", ""
        if " - " in cap_raw:
            p1, p2 = cap_raw.split(" - ", 1)
            new_t, new_a = p1.strip(), p2.strip()
        elif cap_raw:
            new_t = cap_raw
        sm = await message.reply("🏷 Album Cover & Tag ထည့်သွင်းနေပါတယ်...")
        asyncio.create_task(
            run_media_tool_job(
                message.chat.id,
                message.from_user.id,
                sm.message_id,
                tag_sess["media_id"],
                "tagedit",
                tag_info={"title": new_t, "artist": new_a, "cover_file_id": message.photo[-1].file_id},
            )
        )
        return
    elif tag_sess:
        pending_tag_sessions.pop(message.from_user.id, None)

    # Photo caption ထဲမှာ URL ပါလာရင် Link အဖြစ် ဦးစားပေးမည်
    cap = (message.caption or "").strip()
    if cap:
        cap_url = extract_first_url(cap)
        if cap_url:
            link_id = store_user_link(cap_url)
            await message.reply("📥 ဘယ် Format နဲ့ ဒေါင်းချင်ပါသလဲ?", reply_markup=build_main_menu(link_id))
            return

    notify_if_watched(message.from_user, "Lyric / သီချင်းပုံ ပို့၍ ရှာသည်")
    await handle_photo_lyrics_search(message, message.photo[-1])


@dp.message(F.chat.type == "private", F.video | F.audio | F.voice | F.video_note)
async def handle_media_upload(message: Message):
    if not message.from_user:
        return
    if is_user_banned(message.from_user.id):
        await message.reply("🚫 သင့်အကောင့်ကို Bot အသုံးပြုခွင့် ပိတ်ထားပါတယ်။")
        return
    if not await is_user_allowed(message.from_user):
        await send_force_sub_prompt(message.chat.id)
        return

    media_obj = None
    kind = ""
    title = ""
    performer = ""
    duration = 0
    raw_file_name = ""

    if message.video:
        media_obj = message.video
        kind = "video"
        raw_file_name = message.video.file_name or ""
        duration = int(message.video.duration or 0)
    elif message.audio:
        media_obj = message.audio
        kind = "audio"
        raw_file_name = message.audio.file_name or ""
        duration = int(message.audio.duration or 0)
        if message.audio.performer and message.audio.performer.strip().lower() != "unknown":
            performer = message.audio.performer.strip()[:64]
        if message.audio.title and not is_ugly_internal_filename(message.audio.title):
            title = clean_media_title(message.audio.title)
    elif message.voice:
        media_obj = message.voice
        kind = "voice"
        title = "Voice Note"
        duration = int(message.voice.duration or 0)
    elif message.video_note:
        media_obj = message.video_note
        kind = "video_note"
        title = "Video Note"
        duration = int(message.video_note.duration or 0)

    if not media_obj:
        return

    # 1) Bot ကိုယ်တိုင် အရင်ပို့ပေးထားတဲ့ ဖိုင်ဆို မူရင်းသီချင်းနာမည် ပြန်ယူမည်
    with cache_lock:
        remembered = known_file_titles.get(media_obj.file_unique_id)
    if remembered:
        if not title and remembered.get("title"):
            title = remembered["title"]
        if not performer and remembered.get("performer"):
            performer = remembered["performer"]

    # 2) Caption ပါရင် Caption ပထမကြောင်းကို သန့်ရှင်းပြီး ယူမည်
    if not title and message.caption:
        cap_title = clean_media_title(message.caption)
        if cap_title and not is_ugly_internal_filename(cap_title):
            title = cap_title

    # 3) File name သန့်ရင် Extension ဖြုတ်ပြီး ယူမည် (5573233402_...mp4 လို ယာယီနာမည်တွေကို ကျော်မည်)
    if not title and raw_file_name and not is_ugly_internal_filename(raw_file_name):
        stem = os.path.splitext(raw_file_name)[0]
        title = clean_media_title(stem)

    if not title:
        title = {"video": "Video", "audio": "Audio", "voice": "Voice Note", "video_note": "Video Note"}.get(kind, "Media")

    fsize = int(media_obj.file_size or 0)
    if fsize > 20 * 1024 * 1024:
        await message.reply("⚠️ Media Tools (MP3 / Video Note / Trim / Effects / Shazam) က 20MB အောက် ဖိုင်တွေအတွက်သာ အလုပ်လုပ်ပါတယ်။")
        return

    if len(user_media_items) >= 300:
        user_media_items.pop(next(iter(user_media_items)), None)

    media_id = uuid.uuid4().hex[:8]
    user_media_items[media_id] = {
        "file_id": media_obj.file_id,
        "kind": kind,
        "title": title[:75],
        "performer": performer,
        "duration": duration,
        "file_size": fsize,
    }
    notify_if_watched(message.from_user, f"Media ဖိုင်ပို့သည် ({kind}): {title}")

    # Voice Note (🎙) ပို့လာရင် ခလုတ်မနှိပ်ရဘဲ Auto Hybrid Voice Search (Shazam + Gemini AI) တန်းရှာပေးမည်
    if kind == "voice":
        await handle_voice_search(message, media_id)
        return

    dur_badge = f" [{format_duration_str(duration)}]" if duration else ""
    await message.reply(
        f"🛠 <b>Media Tools</b> — {html.escape(title)}{dur_badge}\n\n"
        f"👇 ဒီဖိုင်ကို ဘာပြောင်းချင်ပါသလဲ?",
        reply_markup=build_media_tools_menu(media_id, kind),
        parse_mode=ParseMode.HTML,
    )


@dp.message(F.text)
async def handle_link_or_search(message: Message):
    if not message.from_user:
        return
    if is_user_banned(message.from_user.id):
        if message.chat.type == "private":
            await message.reply("🚫 သင့်အကောင့်ကို Bot အသုံးပြုခွင့် ပိတ်ထားပါတယ်။")
        return
    text = (message.text or "").strip()
    if not text or text.startswith("/"):
        return

    # Group / Supergroup Auto-Downloader (ပုံမှန်စကားပြောနေတာတွေကို မနှောင့်ယှက်ဘဲ Social Video Link တွေပဲ Auto ဒေါင်းမည်)
    if message.chat.type in ("group", "supergroup"):
        if message.chat.id in disabled_auto_groups:
            return
        url = extract_first_url(text)
        if not url or not is_group_auto_url(url):
            return

        now = time.time()
        dedupe_key = (message.chat.id, normalize_url_for_cache(url))
        if now - recent_group_links.get(dedupe_key, 0.0) < 15.0:
            return
        recent_group_links[dedupe_key] = now
        if len(recent_group_links) > 300:
            cutoff = now - 60.0
            for k in [k for k, ts in recent_group_links.items() if ts < cutoff]:
                recent_group_links.pop(k, None)

        notify_if_watched(message.from_user, f"Group ({message.chat.title}) တွင် Link ပို့သည်: {url[:200]}")
        asyncio.create_task(handle_group_auto_download(message, url))
        return

    notify_if_watched(message.from_user, f"စာ/Link ပို့သည်: {text[:200]}")

    if not await is_user_allowed(message.from_user):
        await send_force_sub_prompt(message.chat.id)
        return

    # Check pending Trim session first
    trim_sess = pending_trim_sessions.get(message.from_user.id)
    if trim_sess and (time.time() - trim_sess.get("ts", 0) <= 300):
        parsed_range = parse_trim_range(text)
        if parsed_range:
            pending_trim_sessions.pop(message.from_user.id, None)
            status_msg = await message.reply("✂️ အပိုင်းဖြတ်ရန် ပြင်ဆင်နေပါတယ်...")
            asyncio.create_task(
                run_media_tool_job(
                    message.chat.id,
                    message.from_user.id,
                    status_msg.message_id,
                    trim_sess["media_id"],
                    "trim",
                    trim_range=parsed_range,
                )
            )
            return
        elif "-" in text and any(ch.isdigit() for ch in text) and not extract_first_url(text):
            await message.reply(
                "⚠️ အချိန် Format မှားနေပါတယ်။ ဥပမာ— <code>00:30-01:00</code> သို့မဟုတ် <code>15-45</code> လို့ ပို့ပေးပါ (မလုပ်တော့ရင် <code>/cancel</code>)။",
                parse_mode=ParseMode.HTML,
            )
            return
    elif trim_sess:
        pending_trim_sessions.pop(message.from_user.id, None)

    # Check pending MP3 Tag/Cover Editor text input
    tag_sess = pending_tag_sessions.get(message.from_user.id)
    if tag_sess and (time.time() - tag_sess.get("ts", 0) <= 300) and not extract_first_url(text):
        pending_tag_sessions.pop(message.from_user.id, None)
        new_t, new_a = text.strip(), ""
        if " - " in text:
            p1, p2 = text.split(" - ", 1)
            new_t, new_a = p1.strip(), p2.strip()
        elif "-" in text and len(text.split("-", 1)[0].strip()) >= 2 and len(text.split("-", 1)[1].strip()) >= 2:
            p1, p2 = text.split("-", 1)
            new_t, new_a = p1.strip(), p2.strip()
        sm = await message.reply("🏷 MP3 Title / Artist ပြင်ဆင်နေပါတယ်...")
        asyncio.create_task(
            run_media_tool_job(
                message.chat.id,
                message.from_user.id,
                sm.message_id,
                tag_sess["media_id"],
                "tagedit",
                tag_info={"title": new_t, "artist": new_a, "cover_file_id": ""},
            )
        )
        return
    elif tag_sess:
        pending_tag_sessions.pop(message.from_user.id, None)

    url = extract_first_url(text)
    if not url:
        artist_intent = extract_artist_intent(text)
        full_lyrics_intent = None if artist_intent else extract_full_lyrics_intent(text)
        if artist_intent:
            await handle_artist_search(message, artist_intent)
        elif full_lyrics_intent:
            await handle_get_lyrics_by_query(message, full_lyrics_intent)
        elif looks_like_lyrics_text(text):
            await handle_lyrics_search(message, text)
        else:
            await handle_youtube_search(message, text)
        return

    if is_spotify_url(url):
        await handle_spotify_url(message, url)
        return

    if is_youtube_playlist_only_url(url):
        status_msg = await message.reply("📋 YouTube Playlist ကို ဖွင့်နေပါတယ်...")
        asyncio.create_task(open_youtube_playlist_view(message.chat.id, status_msg.message_id, url))
        return

    if is_direct_image_url(url):
        status_msg = await message.reply("⏳ ပုံကို ဒေါင်းလုဒ်ဆွဲနေပါတယ်... ခဏစောင့်ပါ။")
        asyncio.create_task(
            download_and_send_photos(message.chat.id, message.from_user.id, status_msg.message_id, url)
        )
        return

    link_id = store_user_link(url)
    has_pl = extract_youtube_playlist_id(url) is not None
    await message.reply(
        "📥 ဘယ် Format နဲ့ ဒေါင်းချင်ပါသလဲ?",
        reply_markup=build_main_menu(link_id, has_playlist=has_pl),
    )


@dp.callback_query()
async def handle_callbacks(call: CallbackQuery):
    if not call.from_user or not call.message:
        return
    user_id = call.from_user.id
    if is_user_banned(user_id):
        await call.answer("🚫 သင့်အကောင့်ကို ပိတ်ထားပါတယ်။", show_alert=True)
        return
    username = call.from_user.username
    chat_id = call.message.chat.id
    msg_id = call.message.message_id
    data = call.data or ""

    if data == "close_msg":
        await call.answer()
        try:
            await bot.delete_message(chat_id, msg_id)
        except Exception:
            pass
        return

    if data == "check_sub":
        notify_if_watched(call.from_user, "Channel Join ပြီးကြောင်း ခလုတ်နှိပ်သည်")
        if await is_user_allowed(call.from_user, force_refresh=True):
            await call.answer("✅ အတည်ပြုပြီးပါပြီ!")
            await safe_edit_text(
                "✅ <b>Channel Join ထားကြောင်း အတည်ပြုပြီးပါပြီ!</b>\n\n"
                "အခု Video/Photo Link ပို့နိုင်သလို သီချင်းနာမည် ရိုက်ရှာပြီးလည်း စတင်ဒေါင်းနိုင်ပါပြီ။\n"
                "<i>(Bot ကို အမြဲသုံးနိုင်ဖို့ Channel ထဲမှာ ဆက်ရှိနေပေးပါနော်)</i>",
                chat_id,
                msg_id,
                parse_mode=ParseMode.HTML,
            )
            await credit_referral_if_pending(call.from_user)
            pending_pl = pending_start_payloads.pop(user_id, None)
            if pending_pl:
                await execute_start_payload(chat_id, call.from_user, pending_pl)
        else:
            await call.answer("❌ Channel ကို အရင် Join ပေးပါဦး!", show_alert=True)
        return

    parts = data.split("|")

    # 1-Tap 2-Column Lyric Card Callback
    if parts[0] == "lcard" and len(parts) == 2:
        if call.message.chat.type == "private" and not await is_user_allowed(call.from_user):
            await call.answer("❌ Channel ကို အရင် Join ပါ!", show_alert=True)
            await send_force_sub_prompt(chat_id)
            return
        with cache_lock:
            c_entry = lyric_card_store.get(parts[1])
        if not c_entry:
            await call.answer("⚠️ Lyric Card သက်တမ်းကုန်သွားပါပြီ။ စာသားကို Reply ပြန်ပြီး /card ပို့နိုင်ပါတယ်။", show_alert=True)
            return
        await call.answer("🎨 Lyric Card ပုံ ဖန်တီးနေပါတယ်...")
        asyncio.create_task(
            handle_generate_lyric_card(chat_id, user_id, c_entry["title"], c_entry["artist"], c_entry["lyrics"])
        )
        return

    # Personal Playlist / Favorites Callbacks
    if parts[0] == "fav" and len(parts) >= 3:
        if call.message.chat.type == "private" and not await is_user_allowed(call.from_user):
            await call.answer("❌ Channel ကို အရင် Join ပါ!", show_alert=True)
            await send_force_sub_prompt(chat_id)
            return
        sub_fav = parts[1]
        if sub_fav == "add":
            lid = parts[2]
            u = user_links.get(lid)
            if not u:
                await call.answer("⚠️ Link သက်တမ်းကုန်သွားပါပြီ။", show_alert=True)
                return
            t_lbl = user_link_titles.get(lid) or ""
            added, total_f = add_user_favorite(user_id, u, t_lbl)
            if added:
                await call.answer(f"❤️ Playlist ထဲ သိမ်းပြီးပါပြီ! ({total_f}/30) • /fav မှာ ကြည့်ပါ", show_alert=True)
            else:
                await call.answer(f"❤️ ဒီသီချင်းက Playlist ထဲမှာ ရှိပြီးသားပါ! ({total_f}/30)", show_alert=True)
            return

        if sub_fav == "page":
            p_num = int(parts[2]) if parts[2].isdigit() else 0
            text_out, markup = render_favorites_page(user_id, p_num)
            await call.answer()
            await safe_edit_text(text_out, chat_id, msg_id, reply_markup=markup, parse_mode=ParseMode.HTML)
            return

        if sub_fav == "open" and len(parts) >= 3:
            fav_id = parts[2]
            back_p = int(parts[3]) if (len(parts) >= 4 and parts[3].isdigit()) else 0
            with users_lock:
                fav_item = next((it for it in (user_favorites.get(user_id) or []) if it.get("id") == fav_id), None)
            if not fav_item:
                await call.answer("⚠️ ဒီသီချင်းကို Playlist ထဲမှာ မတွေ့တော့ပါ။", show_alert=True)
                return
            await call.answer()
            lid = store_user_link(fav_item["url"], title=fav_item.get("title"))
            kb_rows = [
                [InlineKeyboardButton(text="⚡ M4A (အမြန်ဆုံး)", callback_data=f"dl|mp3|m4a|{lid}")],
                [
                    InlineKeyboardButton(text="🎧 MP3 320", callback_data=f"dl|mp3|320|{lid}"),
                    InlineKeyboardButton(text="🎬 Video (MP4)", callback_data=f"menu|video|{lid}"),
                ],
                [
                    InlineKeyboardButton(text="📜 သီချင်းစာသား", callback_data=f"dl|lyrics|full|{lid}"),
                    InlineKeyboardButton(text="🗑 ဖျက်မယ်", callback_data=f"fav|del|{fav_id}|{back_p}"),
                ],
                [InlineKeyboardButton(text="🔙 Playlist သို့ ပြန်သွားမယ်", callback_data=f"fav|page|{back_p}")],
            ]
            await safe_edit_text(
                f"❤️ <b>{html.escape((fav_item.get('title') or 'Saved Track')[:90])}</b>\n\n📥 ဘယ် Format နဲ့ ဒေါင်းချင်ပါသလဲ?",
                chat_id,
                msg_id,
                reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows),
                parse_mode=ParseMode.HTML,
            )
            return

        if sub_fav == "del" and len(parts) >= 3:
            fav_id = parts[2]
            back_p = int(parts[3]) if (len(parts) >= 4 and parts[3].isdigit()) else 0
            ok_rm, rm_title = remove_user_favorite(user_id, fav_id)
            if ok_rm:
                await call.answer(f"🗑 {rm_title[:32]} ကို ဖျက်ပြီးပါပြီ!")
            else:
                await call.answer("ℹ️ ဒီသီချင်း ဖျက်ပြီးသားဖြစ်နေပါတယ်။")
            text_out, markup = render_favorites_page(user_id, back_p)
            await safe_edit_text(text_out, chat_id, msg_id, reply_markup=markup, parse_mode=ParseMode.HTML)
            return

        if sub_fav == "clear" and len(parts) >= 3:
            step = parts[2]
            back_p = int(parts[3]) if (len(parts) >= 4 and parts[3].isdigit()) else 0
            if step == "ask":
                with users_lock:
                    cnt = len(user_favorites.get(user_id) or [])
                if cnt == 0:
                    await call.answer("ℹ️ Playlist ထဲမှာ ဖျက်စရာ မရှိပါဘူး။")
                    text_out, markup = render_favorites_page(user_id, 0)
                    await safe_edit_text(text_out, chat_id, msg_id, reply_markup=markup, parse_mode=ParseMode.HTML)
                    return
                await call.answer()
                confirm_kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(text=f"✅ အားလုံးဖျက်မယ် ({cnt} ပုဒ်)", callback_data=f"fav|clear|yes|{back_p}"),
                            InlineKeyboardButton(text="🔙 မဖျက်တော့ပါ", callback_data=f"fav|page|{back_p}"),
                        ]
                    ]
                )
                await safe_edit_text(
                    f"⚠️ <b>Playlist အားလုံး ဖျက်ရန် အတည်ပြုပါ</b>\n\n"
                    f"သိမ်းထားတဲ့ သီချင်း <b>{cnt} ပုဒ်</b> လုံးကို ဖျက်မှာ သေချာပါသလား?",
                    chat_id,
                    msg_id,
                    reply_markup=confirm_kb,
                    parse_mode=ParseMode.HTML,
                )
                return

            if step == "yes":
                cleared_cnt = clear_user_favorites(user_id)
                await call.answer(f"🗑 သီချင်း {cleared_cnt} ပုဒ်လုံး ဖျက်ပြီးပါပြီ!")
                text_out, markup = render_favorites_page(user_id, 0)
                await safe_edit_text(text_out, chat_id, msg_id, reply_markup=markup, parse_mode=ParseMode.HTML)
                return

    # Open Media Tools Menu for a Voice Note (from Voice Search result button)
    if parts[0] == "mt_menu" and len(parts) == 2:
        if call.message.chat.type == "private" and not await is_user_allowed(call.from_user):
            await call.answer("❌ Channel ကို အရင် Join ပါ!", show_alert=True)
            await send_force_sub_prompt(chat_id)
            return
        media_id = parts[1]
        item = user_media_items.get(media_id)
        if not item:
            await call.answer("⚠️ ဖိုင်သက်တမ်းကုန်သွားပါပြီ။ အသံဖိုင်ကို ပြန်ပို့ပေးပါ။", show_alert=True)
            return
        await call.answer()
        dur_v = int(item.get("duration") or 0)
        dur_b = f" [{format_duration_str(dur_v)}]" if dur_v else ""
        await safe_edit_text(
            f"🛠 <b>Media Tools</b> — {html.escape(item.get('title') or 'Voice Note')}{dur_b}\n\n"
            f"👇 ဒီအသံဖိုင်ကို ဘာပြောင်းချင်ပါသလဲ?",
            chat_id,
            msg_id,
            reply_markup=build_media_tools_menu(media_id, item.get("kind", "voice")),
            parse_mode=ParseMode.HTML,
        )
        return

    # Media Tools Callback (MP3 / Video Note / Trim / Slowed+Reverb / Bass Boost / Shazam)
    if parts[0] == "mt" and len(parts) == 3:
        if call.message.chat.type == "private" and not await is_user_allowed(call.from_user):
            await call.answer("❌ Channel ကို အရင် Join ပါ!", show_alert=True)
            await send_force_sub_prompt(chat_id)
            return
        _, action, media_id = parts
        if media_id not in user_media_items:
            await call.answer("⚠️ ဖိုင်သက်တမ်းကုန်သွားပါပြီ။ ဖိုင်ကို ပြန်ပို့ပေးပါ။", show_alert=True)
            return

        if action == "tagedit":
            await call.answer()
            pending_tag_sessions[user_id] = {
                "media_id": media_id,
                "chat_id": chat_id,
                "ts": time.time(),
            }
            cur_t = user_media_items[media_id].get("title") or "Audio"
            await safe_edit_text(
                f"🏷 <b>MP3 Cover / Tag Editor</b> — {html.escape(cur_t[:60])}\n\n"
                f"ပြင်ချင်တဲ့ အချက်အလက်ကို ပို့ပေးပါ—\n"
                f"• <b>နာမည်ပြင်ရန်:</b> <code>သီချင်းနာမည် - အဆိုတော်</code> (ဥပမာ: <code>အစားထိုး - Bunny Phyoe</code>)\n"
                f"• <b>Album Cover ပုံထည့်ရန်:</b> <b>ပုံ (Photo)</b> တစ်ပုံပို့ပါ (Caption ထဲမှာ <code>သီချင်းနာမည် - အဆိုတော်</code> တွဲရေးလို့လည်း ရပါတယ်)\n\n"
                f"မလုပ်တော့ရင် <code>/cancel</code> ရိုက်ပါ။",
                chat_id,
                msg_id,
                parse_mode=ParseMode.HTML,
            )
            return

        if action == "trim":
            await call.answer()
            pending_trim_sessions[user_id] = {
                "media_id": media_id,
                "chat_id": chat_id,
                "ts": time.time(),
            }
            dur = int(user_media_items[media_id].get("duration") or 0)
            dur_hint = f" (ဖိုင်ကြာချိန်: <code>{format_duration_str(dur)}</code>)" if dur else ""
            await safe_edit_text(
                f"✂️ <b>အပိုင်းဖြတ်ရန် (Trim / Ringtone)</b>{dur_hint}\n\n"
                f"ဖြတ်ချင်တဲ့ အချိန်အပိုင်းအခြားကို ရိုက်ပို့ပေးပါ—\n"
                f"• ဥပမာ: <code>00:30-01:00</code> သို့မဟုတ် <code>15-45</code>\n\n"
                f"မလုပ်တော့ရင် <code>/cancel</code> ရိုက်ပါ။",
                chat_id,
                msg_id,
                parse_mode=ParseMode.HTML,
            )
            return

        await call.answer()
        asyncio.create_task(run_media_tool_job(chat_id, user_id, msg_id, media_id, action))
        return

    # Spotify Playlist / Album Pagination & Track Pick
    if parts[0] == "sp_page" and len(parts) == 3:
        _, col_id, page_s = parts
        page_num = int(page_s) if page_s.isdigit() else 0
        text_out, markup = render_spotify_collection_page(col_id, page_num)
        if not text_out:
            await call.answer("⚠️ Playlist သက်တမ်းကုန်သွားပါပြီ။", show_alert=True)
            return
        await call.answer()
        await safe_edit_text(text_out, chat_id, msg_id, reply_markup=markup, parse_mode=ParseMode.HTML)
        return

    if parts[0] == "sp_pick" and len(parts) == 3:
        _, col_id, idx_s = parts
        col = spotify_collections.get(col_id)
        if not col or not idx_s.isdigit() or int(idx_s) >= len(col["tracks"]):
            await call.answer("⚠️ သီချင်းစာရင်း သက်တမ်းကုန်သွားပါပြီ။", show_alert=True)
            return
        tr = col["tracks"][int(idx_s)]
        await call.answer("🔍 သီချင်းရှာနေပါတယ်...")
        q_str = f"{tr['artist']} - {tr['title']}" if tr.get("artist") else tr["title"]

        async def _resolve_sp_track_pick():
            await safe_edit_text(
                f"🔍 <b>{html.escape(q_str[:80])}</b> ကို YouTube မှာ ရှာနေပါတယ်...",
                chat_id,
                msg_id,
                parse_mode=ParseMode.HTML,
            )
            async with extract_semaphore:
                res_list = await asyncio.to_thread(_search_youtube_sync, q_str, 2)
            if not res_list:
                await safe_edit_text("❌ YouTube မှာ ရှာမတွေ့ပါ။", chat_id, msg_id)
                return
            lid = store_user_link(res_list[0]["url"], title=q_str)
            await safe_edit_text(
                f"🎵 <b>{html.escape(q_str[:90])}</b>\n\n📥 ဘယ် Format နဲ့ ဒေါင်းချင်ပါသလဲ?",
                chat_id,
                msg_id,
                reply_markup=build_audio_quality_menu(lid),
                parse_mode=ParseMode.HTML,
            )

        asyncio.create_task(_resolve_sp_track_pick())
        return

    # YouTube Playlist Open, Pagination & Pick
    if parts[0] == "pl_open" and len(parts) == 2:
        link_id = parts[1]
        url = user_links.get(link_id)
        if not url:
            await call.answer("⚠️ Link သက်တမ်းကုန်သွားပါပြီ။", show_alert=True)
            return
        await call.answer()
        asyncio.create_task(open_youtube_playlist_view(chat_id, msg_id, url))
        return

    if parts[0] == "pl_page" and len(parts) == 3:
        _, pl_key, page_s = parts
        page_num = int(page_s) if page_s.isdigit() else 0
        text_out, markup = render_playlist_page(pl_key, page_num)
        if not text_out:
            await call.answer("⚠️ Playlist သက်တမ်းကုန်သွားပါပြီ။", show_alert=True)
            return
        await call.answer()
        await safe_edit_text(text_out, chat_id, msg_id, reply_markup=markup, parse_mode=ParseMode.HTML)
        return

    if parts[0] == "pl_pick" and len(parts) == 3:
        _, pl_key, idx_s = parts
        pl = user_playlists.get(pl_key)
        if not pl or not idx_s.isdigit() or int(idx_s) >= len(pl["entries"]):
            await call.answer("⚠️ Playlist သက်တမ်းကုန်သွားပါပြီ။", show_alert=True)
            return
        entry = pl["entries"][int(idx_s)]
        await call.answer()
        lid = store_user_link(entry["url"], title=entry["title"])
        await safe_edit_text(
            f"🎬 <b>{html.escape(entry['title'][:90])}</b>\n\n📥 ဘယ် Format နဲ့ ဒေါင်းချင်ပါသလဲ?",
            chat_id,
            msg_id,
            reply_markup=build_main_menu(lid),
            parse_mode=ParseMode.HTML,
        )
        return

    # Artist Song Catalog: open from query, paginate, or pick a song
    if parts[0] == "art_q" and len(parts) == 2:
        if call.message.chat.type == "private" and not await is_user_allowed(call.from_user):
            await call.answer("❌ Channel ကို အရင် Join ပါ!", show_alert=True)
            await send_force_sub_prompt(chat_id)
            return
        artist_q = user_search_queries.get(parts[1])
        if not artist_q:
            await call.answer("⚠️ ရှာဖွေမှု သက်တမ်းကုန်သွားပါပြီ။ အဆိုတော်နာမည် ပြန်ပို့ပေးပါ။", show_alert=True)
            return
        await call.answer("🎤 အဆိုတော်ရဲ့ သီချင်းများ ရှာနေပါတယ်...")
        asyncio.create_task(handle_artist_search(call.message, artist_q, edit_msg_id=msg_id))
        return

    if parts[0] == "art_page" and len(parts) == 3:
        _, art_key, page_s = parts
        page_num = int(page_s) if page_s.isdigit() else 0
        text_out, markup = render_artist_page(art_key, page_num)
        if not text_out:
            await call.answer("⚠️ သီချင်းစာရင်း သက်တမ်းကုန်သွားပါပြီ။ /artist နဲ့ ပြန်ရှာပေးပါ။", show_alert=True)
            return
        await call.answer()
        await safe_edit_text(text_out, chat_id, msg_id, reply_markup=markup, parse_mode=ParseMode.HTML)
        return

    if parts[0] == "art_pick" and len(parts) in (3, 4):
        art_key = parts[1]
        idx_s = parts[2]
        back_page = int(parts[3]) if (len(parts) == 4 and parts[3].isdigit()) else 0
        art_data = user_artist_lists.get(art_key)
        if not art_data or not idx_s.isdigit() or int(idx_s) >= len(art_data["entries"]):
            await call.answer("⚠️ သီချင်းစာရင်း သက်တမ်းကုန်သွားပါပြီ။", show_alert=True)
            return
        entry = art_data["entries"][int(idx_s)]
        await call.answer()
        lid = store_user_link(entry["url"], title=entry["title"])
        dur_p = f" [{entry['duration']}]" if entry.get("duration") else ""
        kb_rows = [
            [InlineKeyboardButton(text="⚡ M4A (အမြန်ဆုံး • မူရင်းအသံ)", callback_data=f"dl|mp3|m4a|{lid}")],
            [
                InlineKeyboardButton(text="🎧 MP3 320", callback_data=f"dl|mp3|320|{lid}"),
                InlineKeyboardButton(text="🎬 Video (MP4)", callback_data=f"menu|video|{lid}"),
            ],
            [
                InlineKeyboardButton(text="🖼 Thumbnail", callback_data=f"dl|photo|best|{lid}"),
                InlineKeyboardButton(text="📜 သီချင်းစာသား", callback_data=f"dl|lyrics|full|{lid}"),
            ],
            [InlineKeyboardButton(text="🔙 အဆိုတော်စာရင်းသို့ ပြန်သွားမယ်", callback_data=f"art_page|{art_key}|{back_page}")],
        ]
        await safe_edit_text(
            f"🎤 <b>{html.escape(art_data['artist'])}</b>\n"
            f"🎵 <b>{html.escape(entry['title'][:90])}</b>{dur_p}\n\n"
            f"📥 ဘယ် Format နဲ့ ဒေါင်းချင်ပါသလဲ?",
            chat_id,
            msg_id,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows),
            parse_mode=ParseMode.HTML,
        )
        return

    # Direct YouTube Music Search from heard voice lyrics button
    if parts[0] == "yt_q" and len(parts) == 2:
        if call.message.chat.type == "private" and not await is_user_allowed(call.from_user):
            await call.answer("❌ Channel ကို အရင် Join ပါ!", show_alert=True)
            await send_force_sub_prompt(chat_id)
            return
        q_text = user_search_queries.get(parts[1])
        if not q_text:
            await call.answer("⚠️ ရှာဖွေမှု သက်တမ်းကုန်သွားပါပြီ။", show_alert=True)
            return
        await call.answer("🔎 YouTube မှာ တိုက်ရိုက်ရှာနေပါတယ်...")

        async def _run_direct_yt_q():
            await safe_edit_text(
                f"🔎 <b>{html.escape(q_text[:80])}</b> ကို YouTube မှာ ရှာနေပါတယ်...",
                chat_id,
                msg_id,
                parse_mode=ParseMode.HTML,
            )
            async with extract_semaphore:
                yt_list = await asyncio.to_thread(_search_music_candidates_sync, [q_text, q_text.replace(" song", " lyrics")], q_text, 5)
            await send_song_identification_results(
                chat_id,
                user_id,
                msg_id,
                {"title": "", "artist": "", "source": "YouTube Direct", "yt_results": yt_list},
                "🔎 <b>ကြားရတဲ့စာသားဖြင့် ရှာဖွေမှု ရလဒ်များ</b>",
            )

        asyncio.create_task(_run_direct_yt_q())
        return

    # Re-run Search Query via Lyrics AI
    if parts[0] == "lyr_q" and len(parts) == 2:
        if call.message.chat.type == "private" and not await is_user_allowed(call.from_user):
            await call.answer("❌ Channel ကို အရင် Join ပါ!", show_alert=True)
            await send_force_sub_prompt(chat_id)
            return
        q_text = user_search_queries.get(parts[1])
        if not q_text:
            await call.answer("⚠️ ရှာဖွေမှု သက်တမ်းကုန်သွားပါပြီ။ စာသားပြန်ပို့ပေးပါ။", show_alert=True)
            return
        await call.answer("📝 စာသားဖြင့် ပြန်ရှာနေပါတယ်...")
        asyncio.create_task(handle_lyrics_search(call.message, q_text, edit_msg_id=msg_id, requester_id=user_id))
        return

    # Search Result Selection
    if parts[0] == "pick" and len(parts) == 2:
        link_id = parts[1]
        if link_id not in user_links:
            await call.answer("⚠️ ရှာဖွေမှု သက်တမ်းကုန်သွားပါပြီ။ ပြန်ရှာပေးပါ။", show_alert=True)
            await safe_edit_text("⚠️ ရှာဖွေမှု သက်တမ်းကုန်သွားပါပြီ။ သီချင်းနာမည် ပြန်ရိုက်ရှာပေးပါ။", chat_id, msg_id)
            return

        await call.answer()
        picked_title = user_link_titles.get(link_id, "")
        header = f"🎬 <b>{html.escape(picked_title[:90])}</b>\n\n" if picked_title else ""
        await safe_edit_text(
            f"{header}📥 ဘယ် Format နဲ့ ဒေါင်းချင်ပါသလဲ?",
            chat_id,
            msg_id,
            reply_markup=build_main_menu(link_id),
            parse_mode=ParseMode.HTML,
        )
        return

    # Broadcast Confirm / Cancel
    if parts[0] == "bc" and len(parts) == 3:
        if user_id not in OWNER_IDS:
            await call.answer("⛔ Owner သာ အသုံးပြုနိုင်ပါသည်။", show_alert=True)
            return

        _, action, bc_id = parts
        job = pending_broadcasts.pop(bc_id, None)
        if not job:
            await call.answer("⚠️ Broadcast သက်တမ်းကုန်သွားပါပြီ။", show_alert=True)
            await safe_edit_text("⚠️ Broadcast သက်တမ်းကုန်သွားပါပြီ။ /broadcast ကို ပြန်လုပ်ပါ။", chat_id, msg_id)
            return

        if action == "cancel":
            await call.answer("❌ ဖျက်သိမ်းလိုက်ပါပြီ။")
            await safe_edit_text("❌ Broadcast ကို ဖျက်သိမ်းလိုက်ပါပြီ။", chat_id, msg_id)
            return

        if action == "confirm":
            await call.answer("🚀 Broadcast စတင်နေပါပြီ!")
            asyncio.create_task(run_broadcast_job(chat_id, msg_id, job))
            return

    # Menu Navigation
    if parts[0] == "menu" and len(parts) == 3:
        _, action, link_id = parts
        if link_id not in user_links:
            await call.answer("⚠️ Link သက်တမ်းကုန်သွားပါပြီ။", show_alert=True)
            await safe_edit_text("⚠️ Link သက်တမ်းကုန်သွားလို့ Link ကို ပြန်ပို့ပေးပါ။", chat_id, msg_id)
            return

        await call.answer()
        picked_title = user_link_titles.get(link_id, "")
        header = f"🎬 <b>{html.escape(picked_title[:90])}</b>\n\n" if picked_title else ""
        if action == "video":
            limit_note = "2GB အထိ ရပါတယ်" if (API_ID and API_HASH) else "Limit: 50MB"
            await safe_edit_text(
                f"{header}🎬 <b>Video Quality</b> ရွေးချယ်ပါ ({limit_note}):",
                chat_id,
                msg_id,
                reply_markup=build_video_quality_menu(link_id),
                parse_mode=ParseMode.HTML,
            )
        elif action == "mp3":
            await safe_edit_text(
                f"{header}🎵 <b>Music Quality</b> ရွေးချယ်ပါ (⚡ <b>M4A</b> က အမြန်ဆုံးဖြစ်ပြီး ဖုန်းတိုင်းမှာ ဖွင့်လို့ရပါတယ်):",
                chat_id,
                msg_id,
                reply_markup=build_audio_quality_menu(link_id),
                parse_mode=ParseMode.HTML,
            )
        elif action == "back":
            await safe_edit_text(
                f"{header}📥 ဘယ် Format နဲ့ ဒေါင်းချင်ပါသလဲ?",
                chat_id,
                msg_id,
                reply_markup=build_main_menu(link_id),
                parse_mode=ParseMode.HTML,
            )
        return

    # Download Trigger
    if parts[0] == "dl" and len(parts) == 4:
        if call.message.chat.type == "private" and not await is_user_allowed(call.from_user):
            await call.answer("❌ Channel ကို အရင် Join ပါ!", show_alert=True)
            await send_force_sub_prompt(chat_id)
            return

        _, mode, quality, link_id = parts
        url = user_links.get(link_id)
        if not url:
            await call.answer("⚠️ Link သက်တမ်းကုန်သွားပါပြီ။", show_alert=True)
            await safe_edit_text("⚠️ Link သက်တမ်းကုန်သွားလို့ Link ကို ပြန်ပို့ပေးပါ။", chat_id, msg_id)
            return

        notify_if_watched(call.from_user, f"ဒေါင်းလုဒ်နှိပ်သည်: {mode.upper()} ({quality})\nLink: {url[:200]}")

        if mode == "photo":
            await call.answer()
            await safe_edit_text("⏳ ပုံကို ချိတ်ဆက်နေပါတယ်... ခဏစောင့်ပါ။", chat_id, msg_id)
            asyncio.create_task(download_and_send_photos(chat_id, user_id, msg_id, url))
            return

        if mode == "summary":
            allowed_dl, used_today, lim_val = check_daily_limit(user_id)
            if not allowed_dl:
                await call.answer(
                    f"⚠️ ယနေ့အတွက် အသုံးပြုခွင့် ({used_today}/{lim_val}) ပြည့်သွားပါပြီ။ မနက်ဖြန်မှ ပြန်သုံးပေးပါ!",
                    show_alert=True,
                )
                return
            await call.answer("🧠 ဗီဒီယို အနှစ်ချုပ်နေပါတယ်...")
            await safe_edit_text("🧠 YouTube ဗီဒီယိုကို ဖတ်ပြီး မြန်မာလို အနှစ်ချုပ်နေပါတယ်...", chat_id, msg_id)
            asyncio.create_task(handle_youtube_summary(chat_id, user_id, msg_id, url, link_id=link_id))
            return

        if mode == "lyrics":
            allowed_dl, used_today, lim_val = check_daily_limit(user_id)
            if not allowed_dl:
                await call.answer(
                    f"⚠️ ယနေ့အတွက် အသုံးပြုခွင့် ({used_today}/{lim_val}) ပြည့်သွားပါပြီ။ မနက်ဖြန်မှ ပြန်သုံးပေးပါ!",
                    show_alert=True,
                )
                return
            await call.answer("📜 သီချင်းစာသား ရှာဖွေနေပါတယ်...")
            await safe_edit_text("📜 သီချင်းစာသားကို ရှာဖွေထုတ်ယူနေပါတယ်...", chat_id, msg_id)
            t_hint = user_link_titles.get(link_id, "")
            asyncio.create_task(handle_get_lyrics_by_url(chat_id, user_id, msg_id, url, link_id=link_id, title_hint=t_hint))
            return

        allowed_dl, used_today, lim_val = check_daily_limit(user_id)
        if not allowed_dl:
            await call.answer(
                f"⚠️ ယနေ့အတွက် ဒေါင်းလုဒ်ကန့်သတ်ချက် ({used_today}/{lim_val}) ပြည့်သွားပါပြီ။ မနက်ဖြန်မှ ပြန်သုံးပေးပါ!",
                show_alert=True,
            )
            return

        if user_id not in OWNER_IDS and user_id in active_user_jobs:
            await call.answer("⏳ သင့်အရင်ဖိုင် ဒေါင်းနေဆဲမို့ ပြီးမှ နောက်တစ်ခု ထပ်နှိပ်ပေးပါ!", show_alert=True)
            return

        await call.answer()
        active_user_jobs.add(user_id)
        label = format_media_label(mode, quality)
        await safe_edit_text(f"⏳ {label} ကို စတင်ချိတ်ဆက်နေပါတယ်... ခဏစောင့်ပါ။", chat_id, msg_id)

        asyncio.create_task(
            process_media_request(chat_id, user_id, username, msg_id, url, mode, quality, link_id)
        )


async def process_media_request(
    chat_id: int,
    user_id: int,
    username: str | None,
    msg_id: int,
    url: str,
    mode: str,
    quality: str,
    link_id: str,
    silent_fail: bool = False,
    reply_to_msg_id: int | None = None,
):
    handed_to_worker = False
    try:
        # 1) Telegram file_id Cache ရှိပြီးသားဆို ၁ စက္ကန့်အတွင်း တန်းပို့မည်
        sent_from_cache = await try_send_cached_media(
            chat_id, user_id, msg_id, url, mode, quality, reply_to_msg_id=reply_to_msg_id
        )
        if sent_from_cache:
            return

        # 2) Direct CDN Fast-Path (TikTok / Direct MP4)
        sent_directly = await try_direct_cdn_send(
            chat_id, user_id, msg_id, url, mode, quality, reply_to_msg_id=reply_to_msg_id
        )
        if sent_directly:
            return

        # 3) Worker Queue (yt-dlp + FFmpeg + Telethon 2GB)
        if download_queue.full():
            if silent_fail:
                try:
                    await bot.delete_message(chat_id, msg_id)
                except Exception:
                    pass
            else:
                await safe_edit_text(
                    "⚠️ လက်ရှိ အသုံးပြုသူ များနေပါတယ် (Queue ပြည့်နေပါပြီ)။ ၁ မိနစ်နေမှ ပြန်စမ်းပေးပါ။",
                    chat_id,
                    msg_id,
                )
            return

        job_id = uuid.uuid4().hex[:8]
        queued_job_ids.append(job_id)
        pos = len(queued_job_ids)
        label = format_media_label(mode, quality)

        if active_workers_count >= MAX_WORKERS or pos > 1:
            await safe_edit_text(
                f"⏳ {label} ကို တန်းစီစနစ်ထဲ ထည့်ပြီးပါပြီ (အလှည့်နံပါတ်: #{pos})... ခဏစောင့်ပါ။",
                chat_id,
                msg_id,
            )

        await download_queue.put(
            (job_id, chat_id, user_id, username, msg_id, url, mode, quality, link_id, silent_fail, reply_to_msg_id)
        )
        handed_to_worker = True
    except Exception as e:
        print(f"[Process Media Error]: {e}")
        if silent_fail:
            try:
                await bot.delete_message(chat_id, msg_id)
            except Exception:
                pass
        else:
            await safe_edit_text("❌ ချိတ်ဆက်ရာတွင် အမှားဖြစ်သွားပါတယ်။ ပြန်စမ်းကြည့်ပါ။", chat_id, msg_id)
    finally:
        if not handed_to_worker:
            active_user_jobs.discard(user_id)
            cur_j = webapp_user_jobs.get(user_id)
            if cur_j and cur_j.get("active"):
                _webapp_job_finish(user_id, False, cur_j.get("stage_text") or "မအောင်မြင်ပါ")


# ================= Photo Download စနစ် (Direct CDN First + Server Fallback) =================
def download_image_file_sync(img_url: str, dest_base: str) -> str | None:
    try:
        with requests.get(img_url, headers=BROWSER_HEADERS, timeout=15, stream=True, allow_redirects=True) as resp:
            if resp.status_code != 200:
                return None
            ctype = resp.headers.get("Content-Type", "").lower().split(";")[0].strip()
            ext_map = {
                "image/jpeg": ".jpg",
                "image/jpg": ".jpg",
                "image/png": ".png",
                "image/webp": ".webp",
                "image/gif": ".gif",
            }
            ext = ext_map.get(ctype)
            if not ext:
                if ctype.startswith("image/"):
                    ext = ".jpg"
                elif is_direct_image_url(img_url):
                    ext = os.path.splitext(urlparse(img_url).path)[1].lower() or ".jpg"
                else:
                    return None

            out_path = dest_base + ext
            total = 0
            max_bytes = 15 * 1024 * 1024
            with open(out_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > max_bytes:
                        f.close()
                        os.remove(out_path)
                        return None
                    f.write(chunk)

            if os.path.getsize(out_path) < 1024:
                os.remove(out_path)
                return None
            return out_path
    except Exception:
        return None


def extract_og_image_sync(url: str) -> str | None:
    try:
        resp = requests.get(url, headers=BROWSER_HEADERS, timeout=12, allow_redirects=True)
        if resp.status_code != 200 or "text/html" not in resp.headers.get("Content-Type", "").lower():
            return None
        page = resp.text[:300000]
        patterns = [
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
            r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image["\']',
        ]
        for pat in patterns:
            m = re.search(pat, page, re.IGNORECASE)
            if m:
                img_url = html.unescape(m.group(1).strip())
                if img_url.startswith(("http://", "https://")):
                    return img_url
    except Exception:
        pass
    return None


async def try_send_direct_photo_urls(chat_id: int, user_id: int, msg_id: int, url: str) -> bool:
    global direct_cdn_hits
    urls_to_send: list[str] = []

    if is_youtube_url(url):
        yt_id = extract_youtube_id(url)
        if yt_id:
            for q_name in ("maxresdefault", "sddefault", "hqdefault"):
                cand = f"https://i.ytimg.com/vi/{yt_id}/{q_name}.jpg"
                sz = await check_remote_file_size(cand)
                if sz is not None:
                    urls_to_send.append(cand)
                    break

    elif is_direct_image_url(url) and not url.lower().endswith(".gif"):
        urls_to_send.append(url)

    elif is_tiktok_url(url):
        data = await fetch_tikwm_data(url)
        if data:
            imgs = data.get("images") or []
            if imgs:
                for u in imgs[:10]:
                    norm = _normalize_tikwm_url(u)
                    if norm:
                        urls_to_send.append(norm)
            else:
                cov = _normalize_tikwm_url(data.get("origin_cover") or data.get("cover"))
                if cov:
                    urls_to_send.append(cov)

    if not urls_to_send:
        return False

    try:
        if len(urls_to_send) >= 2:
            media = [
                InputMediaPhoto(
                    media=u,
                    caption=f"🖼 စုစုပေါင်း {len(urls_to_send)} ပုံ ဒေါင်းလုဒ်ပြီးပါပြီ။{bot_signature()}" if idx == 0 else None,
                )
                for idx, u in enumerate(urls_to_send[:10])
            ]
            await bot.send_media_group(chat_id, media=media)
        else:
            await bot.send_photo(
                chat_id,
                photo=urls_to_send[0],
                caption=f"🖼 ပုံဒေါင်းလုဒ်ပြီးပါပြီ။{bot_signature()}",
            )
        direct_cdn_hits += 1
        record_download_stat(user_id)
        maybe_show_gramads(chat_id, user_id)
        try:
            await bot.delete_message(chat_id, msg_id)
        except Exception:
            pass
        return True
    except Exception as e:
        print(f"[Direct CDN Photo fallback]: {e}")
        return False


def _download_photos_server_sync(photo_dir: str, url: str) -> tuple[list[str], list[str]]:
    image_files = []
    debug_notes = []

    if is_youtube_url(url):
        yt_id = extract_youtube_id(url)
        if yt_id:
            for quality_name in ("maxresdefault", "sddefault", "hqdefault"):
                thumb_url = f"https://i.ytimg.com/vi/{yt_id}/{quality_name}.jpg"
                saved = download_image_file_sync(thumb_url, os.path.join(photo_dir, "01_yt_thumb"))
                if saved:
                    image_files.append(saved)
                    break

    if not image_files:
        saved = download_image_file_sync(url, os.path.join(photo_dir, "01_direct"))
        if saved:
            image_files.append(saved)

    if not image_files and is_tiktok_url(url):
        try:
            r = requests.get("https://www.tikwm.com/api/", params={"url": url}, headers=BROWSER_HEADERS, timeout=15)
            data = r.json().get("data") or {}
            images = data.get("images") or []
            if images:
                for idx, img_u in enumerate(images[:10], start=1):
                    saved = download_image_file_sync(img_u, os.path.join(photo_dir, f"{idx:02d}_tt"))
                    if saved:
                        image_files.append(saved)
            else:
                cover = data.get("origin_cover") or data.get("cover")
                if cover:
                    saved = download_image_file_sync(cover, os.path.join(photo_dir, "01_tt_cover"))
                    if saved:
                        image_files.append(saved)
        except Exception as e:
            debug_notes.append(f"tikwm: {str(e)[:80]}")

    if not image_files and not is_youtube_url(url) and shutil.which("gallery-dl"):
        try:
            res = subprocess.run(
                [
                    "gallery-dl",
                    "-q",
                    "--range",
                    "1-10",
                    "--filesize-max",
                    "15m",
                    "--filter",
                    "not extension or extension.lower() in ('jpg', 'jpeg', 'png', 'webp', 'gif')",
                    "-D",
                    photo_dir,
                    url,
                ],
                capture_output=True,
                text=True,
                timeout=40,
            )
            found = sorted(
                os.path.join(photo_dir, fn)
                for fn in os.listdir(photo_dir)
                if fn.lower().endswith(IMAGE_EXTS) and os.path.getsize(os.path.join(photo_dir, fn)) > 1024
            )
            image_files.extend(found[:10])
            if not image_files and res.stderr:
                debug_notes.append(f"gdl: {res.stderr.strip()[:120]}")
        except Exception as e:
            debug_notes.append(f"gdl_err: {str(e)[:80]}")

    if not image_files and not is_youtube_url(url):
        try:
            opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True}
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
                thumb = info.get("thumbnail")
                if thumb:
                    saved = download_image_file_sync(thumb, os.path.join(photo_dir, "01_thumb"))
                    if saved:
                        image_files.append(saved)
        except Exception as e:
            debug_notes.append(f"ytdlp_thumb: {str(e)[:80]}")

    if not image_files:
        og_img = extract_og_image_sync(url)
        if og_img:
            saved = download_image_file_sync(og_img, os.path.join(photo_dir, "01_og"))
            if saved:
                image_files.append(saved)

    return image_files, debug_notes


async def send_single_local_image(chat_id: int, file_path: str, caption: str | None = None):
    size_mb = os.path.getsize(file_path) / (1024 * 1024)
    is_gif = file_path.lower().endswith(".gif")
    inp = FSInputFile(file_path)

    if is_gif:
        try:
            await bot.send_animation(chat_id, animation=inp, caption=caption)
            return
        except Exception:
            await bot.send_document(chat_id, document=FSInputFile(file_path), caption=caption)
            return

    if size_mb <= 9.5:
        try:
            await bot.send_photo(chat_id, photo=inp, caption=caption)
            return
        except Exception:
            pass
    await bot.send_document(chat_id, document=FSInputFile(file_path), caption=caption)


async def download_and_send_photos(
    chat_id: int,
    user_id: int,
    msg_id: int,
    url: str,
    silent_fail: bool = False,
    reply_to_msg_id: int | None = None,
):
    if await try_send_direct_photo_urls(chat_id, user_id, msg_id, url):
        return

    photo_dir = os.path.join(DOWNLOAD_DIR, f"photo_{chat_id}_{uuid.uuid4().hex[:6]}")
    async with photo_semaphore:
        os.makedirs(photo_dir, exist_ok=True)
        try:
            image_files, debug_notes = await asyncio.to_thread(_download_photos_server_sync, photo_dir, url)

            if not image_files:
                if silent_fail:
                    try:
                        await bot.delete_message(chat_id, msg_id)
                    except Exception:
                        pass
                    return
                msg = "❌ ဒီ Link ထဲမှာ ဒေါင်းလို့ရမယ့် ပုံရှာမတွေ့ပါ (Private Post ဖြစ်နေနိုင်ပါတယ်)။"
                if user_id in OWNER_IDS and debug_notes:
                    msg += "\n\n🛠 Owner Debug:\n" + "\n".join(debug_notes[:3])
                await safe_edit_text(msg, chat_id, msg_id, disable_web_page_preview=True)
                return

            await safe_edit_text(f"📤 ပုံ {len(image_files)} ပုံ ပို့နေပါတယ်...", chat_id, msg_id)

            static_photos = [
                p for p in image_files if not p.lower().endswith(".gif") and os.path.getsize(p) <= 9.5 * 1024 * 1024
            ]
            other_files = [p for p in image_files if p not in static_photos]

            if len(static_photos) >= 2:
                try:
                    media = [
                        InputMediaPhoto(
                            media=FSInputFile(path),
                            caption=f"🖼 စုစုပေါင်း {len(static_photos)} ပုံ ဒေါင်းလုဒ်ပြီးပါပြီ။{bot_signature()}" if idx == 0 else None,
                        )
                        for idx, path in enumerate(static_photos[:10])
                    ]
                    await bot.send_media_group(chat_id, media=media)
                except Exception:
                    for idx, path in enumerate(static_photos[:10]):
                        await send_single_local_image(
                            chat_id,
                            path,
                            caption=f"🖼 ပုံဒေါင်းလုဒ်ပြီးပါပြီ။{bot_signature()}" if idx == 0 else None,
                        )
            elif len(static_photos) == 1:
                await send_single_local_image(
                    chat_id,
                    static_photos[0],
                    caption=f"🖼 ပုံဒေါင်းလုဒ်ပြီးပါပြီ။{bot_signature()}",
                )

            for path in other_files:
                await send_single_local_image(
                    chat_id,
                    path,
                    caption=f"🖼 ပုံဒေါင်းလုဒ်ပြီးပါပြီ။{bot_signature()}",
                )

            record_download_stat(user_id)
            try:
                await bot.delete_message(chat_id, msg_id)
            except Exception:
                pass
        except Exception as e:
            print(f"[Photo Download Error]: {e}")
            await safe_edit_text("❌ ပုံပို့ရာတွင် အမှားဖြစ်သွားပါတယ်။ ပြန်စမ်းကြည့်ပါ။", chat_id, msg_id)
        finally:
            shutil.rmtree(photo_dir, ignore_errors=True)
            free_memory()


# ================= Worker Queue Video / Audio Download စနစ် =================
def build_ydl_opts(
    outtmpl: str,
    mode: str,
    quality: str,
    has_ffmpeg: bool,
    cookie_path: str | None,
    clients: list | None,
    logger: YtdlpLogger,
    proxy_url: str | None = None,
    progress_hook=None,
) -> dict:
    opts = {
        "outtmpl": outtmpl,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": False,
        "logger": logger,
        "geo_bypass": True,
        "socket_timeout": 15,
        "retries": 2,
        "fragment_retries": 2,
        "concurrent_fragment_downloads": 1,
        "buffersize": 65536,
        "http_chunk_size": 5 * 1024 * 1024,
    }

    if progress_hook:
        opts["progress_hooks"] = [progress_hook]
    if cookie_path:
        opts["cookiefile"] = cookie_path
    if proxy_url:
        opts["proxy"] = proxy_url
    else:
        opts["source_address"] = "0.0.0.0"
    if clients:
        opts["extractor_args"] = {"youtube": {"player_client": clients}}

    js_rt = get_yt_js_runtimes()
    if js_rt:
        opts["js_runtimes"] = js_rt
        opts["remote_components"] = {"ejs:github"}

    if mode == "mp3":
        if quality == "m4a" or not has_ffmpeg:
            opts["format"] = "bestaudio[ext=m4a]/bestaudio/best[height<=360]/best"
            if has_ffmpeg:
                opts["postprocessors"] = [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "m4a",
                    }
                ]
                opts["postprocessor_args"] = {"extractaudio": ["-threads", "1"]}
        else:
            opts["format"] = "bestaudio/best[height<=360]/best"
            opts["postprocessors"] = [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": quality,
                }
            ]
            opts["postprocessor_args"] = {"extractaudio": ["-threads", "1", "-compression_level", "7"]}
    else:
        if has_ffmpeg:
            opts["format"] = (
                f"bestvideo[height<={quality}][vcodec^=avc1]+bestaudio[ext=m4a]/"
                f"bestvideo[height<={quality}][ext=mp4]+bestaudio[ext=m4a]/"
                f"bestvideo[height<={quality}]+bestaudio/"
                f"best[height<={quality}][ext=mp4]/best[height<={quality}]/best"
            )
            opts["merge_output_format"] = "mp4"
            opts["postprocessor_args"] = {"merger": ["-threads", "1"]}
        else:
            opts["format"] = f"best[height<={quality}][ext=mp4]/best[height<={quality}]/best"

    return opts


def cleanup_temp_files(prefix: str):
    try:
        for fname in os.listdir(DOWNLOAD_DIR):
            if fname.startswith(prefix):
                os.remove(os.path.join(DOWNLOAD_DIR, fname))
    except Exception:
        pass


def _run_ytdlp_download_sync(
    file_prefix: str,
    chat_id: int,
    msg_id: int,
    url: str,
    mode: str,
    quality: str,
) -> dict:
    outtmpl = os.path.join(DOWNLOAD_DIR, f"{file_prefix}%(id)s.%(ext)s")
    has_ffmpeg = shutil.which("ffmpeg") is not None
    is_yt = is_youtube_url(url)
    label_name = format_media_label(mode, quality)

    cookie_lines = []
    strategies = []
    yt_proxy = None
    yt_proxy_label = "Direct"

    if is_yt:
        yt_proxy, yt_proxy_label = get_youtube_proxy(auto_start=True)
        cookie_lines, _ = load_cookie_lines()
        if cookie_lines:
            strategies.append(("yt:default+cookies", True, None, yt_proxy))
            strategies.append(("yt:default", False, None, yt_proxy))
            strategies.append(("yt:mweb+cookies", True, ["mweb", "tv_samsung"], yt_proxy))
            if yt_proxy:
                strategies.append(("yt:direct+cookies", True, None, None))
        else:
            strategies.append(("yt:default", False, None, yt_proxy))
            strategies.append(("yt:android_vr", False, ["android_vr"], yt_proxy))
            if yt_proxy:
                strategies.append(("yt:direct", False, None, None))
    else:
        strategies.append(("direct", False, None, None))

    info = None
    file_path = None
    attempt_errors = []
    all_warnings = []
    last_progress_edit = [0.0]

    def schedule_edit(text: str):
        if main_loop and main_loop.is_running():
            asyncio.run_coroutine_threadsafe(safe_edit_text(text, chat_id, msg_id), main_loop)

    def progress_hook(d: dict):
        now = time.time()
        status = d.get("status")
        if status == "downloading":
            if now - last_progress_edit[0] < 4.0:
                return
            last_progress_edit[0] = now
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            downloaded = d.get("downloaded_bytes") or 0
            speed = d.get("speed") or 0
            speed_str = f" ({speed / (1024 * 1024):.1f} MB/s)" if speed else ""
            if total > 0:
                pct = min(int(downloaded * 100 / total), 100)
                schedule_edit(f"⏳ {label_name} ဒေါင်းနေပါတယ်... {pct}%{speed_str}")
            else:
                mb = downloaded / (1024 * 1024)
                schedule_edit(f"⏳ {label_name} ဒေါင်းနေပါတယ်... {mb:.1f} MB{speed_str}")
        elif status == "finished":
            last_progress_edit[0] = now
            schedule_edit(f"⚙️ {label_name} ဖိုင်ပြင်ဆင်နေပါတယ်...")

    for label, use_cookies, clients, active_proxy in strategies:
        logger = YtdlpLogger()
        try:
            cleanup_temp_files(file_prefix)
            cookie_path = None
            if use_cookies and cookie_lines:
                cookie_path = write_temp_cookie_file(
                    os.path.join(DOWNLOAD_DIR, f"{file_prefix}cookies.txt"),
                    cookie_lines,
                )

            ydl_opts = build_ydl_opts(
                outtmpl,
                mode,
                quality,
                has_ffmpeg,
                cookie_path,
                clients,
                logger,
                proxy_url=active_proxy,
                progress_hook=progress_hook,
            )
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)
                downloads = info.get("requested_downloads")
                if downloads and downloads[0].get("filepath"):
                    file_path = downloads[0]["filepath"]
                else:
                    file_path = ydl.prepare_filename(info)

            if not file_path or not os.path.exists(file_path):
                for fname in os.listdir(DOWNLOAD_DIR):
                    if (
                        fname.startswith(file_prefix)
                        and not fname.endswith(".part")
                        and not fname.endswith("cookies.txt")
                    ):
                        file_path = os.path.join(DOWNLOAD_DIR, fname)
                        break

            if file_path and os.path.exists(file_path):
                attempt_errors.clear()
                break
        except Exception as e:
            err_short = str(e).splitlines()[0][:140]
            attempt_errors.append(f"[{label}] {err_short}")
            for w in logger.warnings[:2]:
                all_warnings.append(f"[{label}] {w[:150]}")
            print(f"[Download Attempt {label} Error]: {e} | Warnings: {logger.warnings}")
        finally:
            free_memory()

    return {
        "file_path": file_path,
        "info": info,
        "attempt_errors": attempt_errors,
        "all_warnings": all_warnings,
        "is_yt": is_yt,
        "yt_proxy_label": yt_proxy_label,
        "cookie_count": len(cookie_lines),
    }


def _prepare_audio_cover_sync(info: dict | None, url: str, file_prefix: str) -> str | None:
    """Downloads YouTube/track thumbnail and creates a crisp square 320x320 JPEG for Telegram player & embedded ID3 cover."""
    if not shutil.which("ffmpeg"):
        return None
    thumb_candidates: list[str] = []
    if isinstance(info, dict) and info.get("thumbnail"):
        thumb_candidates.append(str(info["thumbnail"]))
    if is_youtube_url(url):
        yt_id = extract_youtube_id(url)
        if yt_id:
            thumb_candidates.append(f"https://i.ytimg.com/vi/{yt_id}/hqdefault.jpg")
            thumb_candidates.append(f"https://i.ytimg.com/vi/{yt_id}/mqdefault.jpg")

    raw_base = os.path.join(DOWNLOAD_DIR, f"{file_prefix}covraw")
    saved_raw = None
    for cand in thumb_candidates[:3]:
        saved_raw = download_image_file_sync(cand, raw_base)
        if saved_raw:
            break
    if not saved_raw or not os.path.exists(saved_raw):
        return None

    sq_path = os.path.join(DOWNLOAD_DIR, f"{file_prefix}thumb.jpg")
    ok, _ = _run_ffmpeg_sync(
        ["ffmpeg", "-y", "-i", saved_raw, "-vf", "crop='min(iw,ih)':'min(iw,ih)',scale=320:320", "-q:v", "4", "-threads", "1", sq_path],
        timeout=15,
    )
    if ok and os.path.exists(sq_path) and 512 < os.path.getsize(sq_path) <= 195 * 1024:
        return sq_path
    return None


def _embed_cover_into_audio_sync(audio_path: str, thumb_jpg: str, title: str, artist: str) -> str:
    """Fast stream-copy embeds Album Cover JPEG + Title/Artist into MP3/M4A file without re-encoding audio."""
    if not thumb_jpg or not os.path.exists(thumb_jpg) or not shutil.which("ffmpeg"):
        return audio_path
    ext = os.path.splitext(audio_path)[1].lower()
    if ext not in (".mp3", ".m4a"):
        return audio_path
    out_emb = audio_path + f".cov{ext}"
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        audio_path,
        "-i",
        thumb_jpg,
        "-map",
        "0:a",
        "-map",
        "1:v",
        "-c:a",
        "copy",
        "-c:v",
        "mjpeg",
        "-disposition:v",
        "attached_pic",
    ]
    if ext == ".mp3":
        cmd += ["-id3v2_version", "3"]
    if title:
        cmd += ["-metadata", f"title={title[:64]}"]
    if artist and artist.lower() != "unknown":
        cmd += ["-metadata", f"artist={artist[:64]}"]
    cmd += ["-threads", "1", out_emb]
    ok, _ = _run_ffmpeg_sync(cmd, timeout=25)
    if ok and os.path.exists(out_emb) and os.path.getsize(out_emb) > 1024:
        try:
            os.replace(out_emb, audio_path)
        except Exception:
            return out_emb
    elif os.path.exists(out_emb):
        try:
            os.remove(out_emb)
        except Exception:
            pass
    return audio_path


async def download_worker(worker_id: int):
    global active_workers_count
    print(f"👷 Download Worker #{worker_id} အဆင်သင့်ဖြစ်ပါပြီ")

    while True:
        (
            job_id,
            chat_id,
            user_id,
            username,
            msg_id,
            url,
            mode,
            quality,
            link_id,
            silent_fail,
            reply_to_msg_id,
        ) = await download_queue.get()
        if job_id in queued_job_ids:
            queued_job_ids.remove(job_id)

        active_workers_count += 1
        file_prefix = f"{chat_id}_{link_id}_{uuid.uuid4().hex[:6]}_"
        try:
            label_name = format_media_label(mode, quality)
            await safe_edit_text(f"⏳ {label_name} ကို Server မှ စတင်ဒေါင်းနေပါတယ်...", chat_id, msg_id)

            res = await asyncio.wait_for(
                asyncio.to_thread(
                    _run_ytdlp_download_sync,
                    file_prefix,
                    chat_id,
                    msg_id,
                    url,
                    mode,
                    quality,
                ),
                timeout=240,
            )

            file_path = res["file_path"]
            info = res["info"]
            attempt_errors = res["attempt_errors"]
            all_warnings = res["all_warnings"]

            if attempt_errors or not file_path or not os.path.exists(file_path):
                if silent_fail:
                    try:
                        await bot.delete_message(chat_id, msg_id)
                    except Exception:
                        pass
                    continue

                combined_lower = "\n".join(attempt_errors + all_warnings).lower()
                if "429" in combined_lower or "too many requests" in combined_lower:
                    msg = "❌ YouTube က လက်ရှိ WARP/Proxy IP ကို ခဏကန့်သတ်ထားပါတယ် (HTTP 429)။"
                elif "sign in to confirm" in combined_lower or "not a bot" in combined_lower:
                    msg = "❌ YouTube က Bot စစ်နေလို့ ဒေါင်းမရဖြစ်နေပါတယ်။ Cookies အသစ်လဲပေးဖို့ လိုပါတယ်။"
                    trigger_cookie_expiry_alert(url)
                else:
                    msg = "❌ ဒေါင်းလုဒ်ဆွဲမရပါ။ Link မှားနေတာ သို့မဟုတ် Private Video ဖြစ်နေနိုင်ပါတယ်။"

                if user_id in OWNER_IDS:
                    warn_block = "\n".join(all_warnings[:3]) if all_warnings else "None"
                    msg += (
                        f"\n\n🛠 Owner Debug (YT={res['is_yt']}, Proxy={res['yt_proxy_label']}, "
                        f"Cookies={res['cookie_count']}):\n"
                    )
                    msg += "\n".join(attempt_errors[:3])
                    msg += f"\n\n⚠️ Warnings:\n{warn_block[:350]}"

                await safe_edit_text(msg, chat_id, msg_id, disable_web_page_preview=True)
                _webapp_job_finish(user_id, False, msg)
                continue

            file_size_mb = os.path.getsize(file_path) / (1024 * 1024)
            title = (info.get("title") or "Media") if info else "Media"
            uploader = (info.get("uploader") or "Unknown") if info else "Unknown"
            q_tag = format_quality_tag(mode, quality)
            caption = (
                f"🎵 {title[:100]} ({q_tag}){bot_signature()}"
                if mode == "mp3"
                else f"🎬 {title[:100]} ({q_tag}){bot_signature()}"
            )

            if file_size_mb > 1950:
                await safe_edit_text(
                    f"⚠️ ဖိုင်ဆိုဒ်က {file_size_mb:.1f} MB (2GB ကျော်) ရှိနေလို့ ပို့ခွင့်မပြုပါ။ Quality ပိုနိမ့်တာ ပြန်ရွေးပါ။",
                    chat_id,
                    msg_id,
                    reply_markup=build_video_quality_menu(link_id) if mode == "video" else build_audio_quality_menu(link_id),
                )
                continue

            audio_thumb_path = None
            if mode == "mp3":
                try:
                    audio_thumb_path = await asyncio.to_thread(_prepare_audio_cover_sync, info, url, file_prefix)
                    if audio_thumb_path:
                        file_path = await asyncio.to_thread(_embed_cover_into_audio_sync, file_path, audio_thumb_path, title, uploader)
                except Exception as ce:
                    print(f"[Audio Cover Embed Skip]: {ce}")

            if file_size_mb > 49.5:
                if API_ID and API_HASH and HAS_TELETHON:
                    await safe_edit_text(
                        f"📤 ဖိုင်ကြီး ({file_size_mb:.1f} MB) ကို Telethon (MTProto) နဲ့ တင်နေပါတယ်...",
                        chat_id,
                        msg_id,
                    )
                    packed_id, media_type = await upload_via_telethon(
                        chat_id, username, msg_id, file_path, mode, caption, info, thumb_path=audio_thumb_path
                    )
                    if packed_id:
                        save_media_cache(url, mode, quality, packed_id, media_type, title, size_mb=file_size_mb)
                else:
                    await safe_edit_text(
                        f"⚠️ ဖိုင်ဆိုဒ်က {file_size_mb:.1f} MB ရှိနေလို့ ပုံမှန် Bot API (50MB Limit) နဲ့ ပို့မရပါ။\n\n"
                        "👉 2GB အထိ ပို့နိုင်ဖို့ Environment မှာ API_ID နဲ့ API_HASH ထည့်ပါ (သို့) Quality ပိုနိမ့်တာ ရွေးပါ။",
                        chat_id,
                        msg_id,
                        reply_markup=build_video_quality_menu(link_id) if mode == "video" else build_audio_quality_menu(link_id),
                    )
                    _webapp_job_finish(user_id, False, f"ဖိုင်ဆိုဒ် {file_size_mb:.1f} MB ကျော်နေပါတယ်")
                    continue
            else:
                await safe_edit_text(f"📤 ဖိုင်ပို့နေပါတယ် ({file_size_mb:.1f} MB)...", chat_id, msg_id)
                file_ext = os.path.splitext(file_path)[1].lstrip(".") or ("mp3" if mode == "mp3" else "mp4")
                clean_fname = sanitize_filename(title, file_ext, fallback="Audio" if mode == "mp3" else "Video")
                inp = FSInputFile(file_path, filename=clean_fname)
                reply_params = make_reply_params(reply_to_msg_id)
                if mode == "mp3":
                    sent_msg = await bot.send_audio(
                        chat_id,
                        audio=inp,
                        thumbnail=FSInputFile(audio_thumb_path) if audio_thumb_path else None,
                        duration=int((info or {}).get("duration") or 0) or None,
                        title=title[:64],
                        performer=uploader[:64],
                        caption=caption,
                        reply_parameters=reply_params,
                    )
                else:
                    sent_msg = await bot.send_video(
                        chat_id,
                        video=inp,
                        caption=caption,
                        supports_streaming=True,
                        reply_parameters=reply_params,
                    )
                save_sent_message_cache(url, mode, quality, sent_msg, title, size_mb=file_size_mb, performer=uploader)

            record_download_stat(user_id)
            _webapp_job_finish(user_id, True, "Chat ထဲသို့ ပို့ပြီးပါပြီ!")
            maybe_show_gramads(chat_id, user_id)
            try:
                await bot.delete_message(chat_id, msg_id)
            except Exception:
                pass

        except asyncio.TimeoutError:
            print(f"[Worker #{worker_id} Timeout]: {url}")
            if silent_fail:
                try:
                    await bot.delete_message(chat_id, msg_id)
                except Exception:
                    pass
            else:
                await safe_edit_text("⏱ ဒေါင်းလုဒ်ဆွဲချိန် ကြာလွန်းနေလို့ ရပ်လိုက်ပါတယ်။ ခဏနေမှ ပြန်စမ်းပေးပါ။", chat_id, msg_id)
        except Exception as e:
            print(f"[Worker #{worker_id} Error]: {e}")
            if silent_fail:
                try:
                    await bot.delete_message(chat_id, msg_id)
                except Exception:
                    pass
            else:
                err_msg = "❌ ဖိုင်ပို့ရာတွင် အမှားဖြစ်သွားပါတယ်။ ပြန်စမ်းကြည့်ပါ။"
                if user_id in OWNER_IDS:
                    err_msg += f"\n\n🛠 Owner Debug:\n{str(e)[:250]}"
                await safe_edit_text(err_msg, chat_id, msg_id)
        finally:
            cleanup_temp_files(file_prefix)
            active_user_jobs.discard(user_id)
            cur_j = webapp_user_jobs.get(user_id)
            if cur_j and cur_j.get("active"):
                _webapp_job_finish(user_id, False, cur_j.get("stage_text") or "မအောင်မြင်ပါ")
            active_workers_count -= 1
            free_memory()
            download_queue.task_done()


# ================= Startup & aiohttp Webhook Server =================
async def init_runtime():
    global main_loop, download_queue, photo_semaphore, extract_semaphore, media_tools_semaphore
    global telethon_upload_lock, webhook_lock, broadcast_lock, update_lock, BOT_USERNAME

    main_loop = asyncio.get_running_loop()
    download_queue = asyncio.Queue(maxsize=MAX_QUEUE_SIZE)
    photo_semaphore = asyncio.Semaphore(2)
    extract_semaphore = asyncio.Semaphore(3)
    media_tools_semaphore = asyncio.Semaphore(2)
    telethon_upload_lock = asyncio.Lock()
    webhook_lock = asyncio.Lock()
    broadcast_lock = asyncio.Lock()
    update_lock = asyncio.Lock()

    for fn in os.listdir(DOWNLOAD_DIR):
        p = os.path.join(DOWNLOAD_DIR, fn)
        try:
            if os.path.isdir(p):
                shutil.rmtree(p, ignore_errors=True)
            else:
                os.remove(p)
        except Exception:
            pass

    try:
        me = await bot.get_me()
        BOT_USERNAME = me.username or ""
        print(f"🤖 Bot Ready: @{BOT_USERNAME} (Workers={MAX_WORKERS}, Queue={MAX_QUEUE_SIZE}, JS={get_js_runtime_label()})")
    except Exception as e:
        print(f"[get_me Error]: {e}")

    asyncio.create_task(setup_bot_commands())
    asyncio.create_task(vps_health_monitor_loop())
    asyncio.create_task(asyncio.to_thread(init_database))
    if not PROXY_URL:
        asyncio.create_task(asyncio.to_thread(start_warp_proxy))

    for i in range(MAX_WORKERS):
        asyncio.create_task(download_worker(i + 1))


async def setup_bot_commands():
    default_cmds = [
        BotCommand(command="start", description="Bot စတင်အသုံးပြုရန်"),
        BotCommand(command="search", description="YouTube သီချင်း / ဗီဒီယို ရှာရန်"),
        BotCommand(command="artist", description="အဆိုတော်နာမည်နဲ့ သီချင်းများ ရှာရန်"),
        BotCommand(command="text", description="သီချင်းစာသား အပြည့်အစုံ ရှာရန်"),
        BotCommand(command="lyrics", description="သီချင်းစာသား / Lyric ပုံနဲ့ ရှာရန်"),
        BotCommand(command="card", description="2-Column Lyric Card ပုံထုတ်ရန်"),
        BotCommand(command="summary", description="YouTube ဗီဒီယို မြန်မာလို အနှစ်ချုပ်ရန်"),
        BotCommand(command="fav", description="ကိုယ်ပိုင် Playlist (Favorites) ကြည့်ရန်"),
        BotCommand(command="invite", description="သူငယ်ချင်း ဖိတ်ခေါ်ရန်"),
        BotCommand(command="top", description="အဆင့်ဇယား (Leaderboard) ကြည့်ရန်"),
        BotCommand(command="help", description="အသုံးပြုနည်း ကြည့်ရန်"),
        BotCommand(command="myid", description="မိမိ Telegram ID ကြည့်ရန်"),
    ]
    owner_cmds = default_cmds + [
        BotCommand(command="stats", description="VPS + Bot အခြေအနေ စစ်ရန် (Owner)"),
        BotCommand(command="ytcheck", description="YouTube + WARP စစ်ရန် (Owner)"),
        BotCommand(command="aicheck", description="Gemini AI ချိတ်ဆက်မှု စစ်ရန် (Owner)"),
        BotCommand(command="addgemini", description="Gemini Free Key ထပ်တိုးရန် (Owner)"),
        BotCommand(command="listgemini", description="Gemini Key စာရင်း & Status ကြည့်ရန် (Owner)"),
        BotCommand(command="delgemini", description="Gemini Key ဖျက် / Cooldown ရှင်းရန် (Owner)"),
        BotCommand(command="setgemini", description="Gemini Key အားလုံး အစားထိုးရန် (Owner)"),
        BotCommand(command="setmodel", description="Gemini Model ပြောင်းရန် (Owner)"),
        BotCommand(command="setcookies", description="Cookies အသစ်လဲရန် (Owner)"),
        BotCommand(command="update", description="yt-dlp Update တင်ရန် (Owner)"),
        BotCommand(command="broadcast", description="User အားလုံးဆီ စာပို့ရန် (Owner)"),
        BotCommand(command="autogroup", description="Group Auto-DL ဖွင့်/ပိတ်ရန်"),
        BotCommand(command="ban", description="User ပိတ်ရန် (Owner)"),
        BotCommand(command="unban", description="User ပြန်ဖွင့်ရန် (Owner)"),
        BotCommand(command="setads", description="GramADS ကြော်ငြာစနစ် စီမံရန် (Owner)"),
        BotCommand(command="setlimit", description="တစ်နေ့ဒေါင်းလုဒ် Limit သတ်မှတ်ရန်"),
    ]
    try:
        await bot.set_my_commands(default_cmds, scope=BotCommandScopeDefault())
        for owner_id in OWNER_IDS:
            try:
                await bot.set_my_commands(owner_cmds, scope=BotCommandScopeChat(chat_id=owner_id))
            except Exception:
                pass
        if WEBAPP_URL.startswith("https://"):
            try:
                await bot.set_chat_menu_button(
                    menu_button=MenuButtonWebApp(text="App", web_app=WebAppInfo(url=WEBAPP_URL))
                )
                print(f"✅ Telegram Mini App Menu Button ချိတ်ဆက်ပြီးပါပြီ: {WEBAPP_URL}")
            except Exception as me:
                print(f"[set_chat_menu_button Skip]: {me}")
        print("✅ Bot Menu Commands (start, search, help, myid) ချိတ်ဆက်ပြီးပါပြီ")
    except Exception as e:
        print(f"[set_my_commands Error]: {e}")


# ================= Telegram Mini App Backend API (All-in-One) =================
class _WebAppUserProxy:
    def __init__(self, u: dict):
        self.id = int(u.get("id") or 0)
        self.username = str(u.get("username") or "")
        self.first_name = str(u.get("first_name") or "User")
        self.last_name = str(u.get("last_name") or "")


def verify_telegram_init_data(init_data: str, max_age_sec: int = 86400) -> dict | None:
    """Cryptographically verifies Telegram WebApp initData using BOT_TOKEN HMAC-SHA256."""
    if not init_data or not BOT_TOKEN:
        return None
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True)
        data_map = dict(pairs)
        received_hash = data_map.pop("hash", "")
        if not received_hash:
            return None
        auth_date = int(data_map.get("auth_date") or 0)
        if auth_date <= 0 or (time.time() - auth_date) > max_age_sec:
            return None
        data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(data_map.items()))
        secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
        calc_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc_hash, received_hash):
            return None
        user_raw = data_map.get("user")
        if not user_raw:
            return None
        user_obj = json.loads(user_raw)
        if not isinstance(user_obj, dict) or not user_obj.get("id"):
            return None
        return user_obj
    except Exception:
        return None


def _detect_platform_name(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if any(host == d or host.endswith("." + d) for d in ("youtube.com", "youtu.be", "youtube-nocookie.com")):
        return "YouTube"
    if host == "tiktok.com" or host.endswith(".tiktok.com"):
        return "TikTok"
    if any(host == d or host.endswith("." + d) for d in ("open.spotify.com", "spotify.com", "spotify.link", "spoti.fi")):
        return "Spotify"
    if "instagram.com" in host:
        return "Instagram"
    if any(d in host for d in ("facebook.com", "fb.watch", "fb.com")):
        return "Facebook"
    if any(d in host for d in ("x.com", "twitter.com")):
        return "X / Twitter"
    if any(d in host for d in ("pinterest.com", "pin.it")):
        return "Pinterest"
    return host.replace("www.", "")[:24] or "Media"


def _yt_thumb_from_url(url: str) -> str:
    vid = extract_youtube_id(url) if is_youtube_url(url) else None
    return f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg" if vid else ""


def _inspect_url_fast_sync(url: str) -> dict:
    platform = _detect_platform_name(url)
    is_yt = is_youtube_url(url)
    res = {
        "ok": True,
        "url": url,
        "platform": platform,
        "is_youtube": is_yt,
        "title": "",
        "author": "",
        "duration": "",
        "thumb": "",
    }
    if is_yt:
        vid = extract_youtube_id(url)
        if vid:
            res["thumb"] = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
        try:
            r = requests.get(
                "https://www.youtube.com/oembed",
                params={"url": url, "format": "json"},
                headers=BROWSER_HEADERS,
                timeout=6,
            )
            if r.status_code == 200:
                oe = r.json()
                res["title"] = (oe.get("title") or "").strip()[:120]
                res["author"] = (oe.get("author_name") or "").strip()[:60]
                if oe.get("thumbnail_url") and not res["thumb"]:
                    res["thumb"] = oe["thumbnail_url"]
        except Exception:
            pass
    elif is_spotify_url(url):
        try:
            r = requests.get(
                "https://open.spotify.com/oembed",
                params={"url": url},
                headers=BROWSER_HEADERS,
                timeout=6,
            )
            if r.status_code == 200:
                oe = r.json()
                res["title"] = (oe.get("title") or "").strip()[:120]
                res["thumb"] = (oe.get("thumbnail_url") or "").strip()
        except Exception:
            pass
    if not res["title"]:
        res["title"] = f"{platform} Link"
    return res


async def _authenticate_webapp_request(request: web.Request, require_sub: bool = True):
    init_data = request.headers.get("X-Telegram-Init-Data", "").strip()
    user_dict = verify_telegram_init_data(init_data)
    if not user_dict:
        return None, web.json_response({"ok": False, "error": "Telegram App အတွင်းမှသာ ဝင်သုံးနိုင်ပါသည်"}, status=401)
    proxy_user = _WebAppUserProxy(user_dict)
    if is_user_banned(proxy_user.id):
        return None, web.json_response({"ok": False, "error": "သင့်အကောင့်ကို အသုံးပြုခွင့် ပိတ်ထားပါတယ်"}, status=403)
    if require_sub:
        allowed = await is_user_allowed(proxy_user)
        if not allowed:
            return None, web.json_response(
                {"ok": False, "code": "NOT_SUBSCRIBED", "channel_url": CHANNEL_URL, "error": "Channel Join ရန် လိုအပ်ပါသည်"},
                status=403,
            )
    return proxy_user, None


def _find_custom_logo_webm() -> str | None:
    for p in ("webapp/logo.webm", "logo.webm", "webapp/download.webm", "download.webm"):
        if os.path.exists(p) and os.path.getsize(p) > 512:
            return p
    return None


async def handle_root(request: web.Request) -> web.Response:
    existing = [p for p in ("webapp/index.html", "index.html") if os.path.exists(p)]
    if existing:
        existing.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        for candidate in existing:
            try:
                with open(candidate, "r", encoding="utf-8") as f:
                    body = f.read()
                return web.Response(
                    text=body,
                    content_type="text/html",
                    charset="utf-8",
                    headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
                )
            except Exception as e:
                print(f"[WebApp Static Read Error]: {e}")
    return web.Response(text=f"MM Video Saver is running! ({webhook_status_msg})")


async def handle_logo_webm(request: web.Request) -> web.Response:
    p = _find_custom_logo_webm()
    if not p:
        return web.Response(status=404, text="Not found")
    return web.FileResponse(p, headers={"Cache-Control": "public, max-age=3600"})


async def handle_health(request: web.Request) -> web.Response:
    return web.json_response(
        {
            "ok": True,
            "bot": BOT_USERNAME,
            "workers": MAX_WORKERS,
            "webapp": WEBAPP_URL,
        }
    )


async def handle_api_me(request: web.Request) -> web.Response:
    user, err = await _authenticate_webapp_request(request, require_sub=True)
    if err:
        return err
    with users_lock:
        prof = user_profiles.get(user.id) or {}
        fav_cnt = len(user_favorites.get(user.id) or [])
    invite_link = f"https://t.me/{BOT_USERNAME}?start=ref_{user.id}" if BOT_USERNAME else ""
    return web.json_response(
        {
            "ok": True,
            "user_id": user.id,
            "first_name": user.first_name,
            "username": user.username,
            "downloads": int(prof.get("downloads") or 0),
            "referrals": int(prof.get("referrals") or 0),
            "fav_count": fav_cnt,
            "is_owner": user.id in OWNER_IDS,
            "bot_username": BOT_USERNAME,
            "channel_url": CHANNEL_URL,
            "channel_footer": LYRIC_CARD_CHANNEL_TEXT,
            "invite_link": invite_link,
            "has_custom_logo": _find_custom_logo_webm() is not None,
            "busy": _webapp_job_is_busy(user.id),
            "job": _webapp_job_get(user.id),
        }
    )


async def handle_api_status(request: web.Request) -> web.Response:
    user, err = await _authenticate_webapp_request(request, require_sub=False)
    if err:
        return err
    return web.json_response(
        {
            "ok": True,
            "busy": _webapp_job_is_busy(user.id),
            "job": _webapp_job_get(user.id),
        }
    )


async def handle_api_inspect(request: web.Request) -> web.Response:
    user, err = await _authenticate_webapp_request(request, require_sub=True)
    if err:
        return err
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400)
    raw_url = extract_first_url(str(payload.get("url") or ""))
    if not raw_url:
        return web.json_response({"ok": False, "error": "Link ပုံစံ မမှန်ပါ"}, status=400)

    if is_tiktok_url(raw_url):
        tk = await fetch_tikwm_data(raw_url)
        if tk:
            return web.json_response(
                {
                    "ok": True,
                    "url": raw_url,
                    "platform": "TikTok",
                    "is_youtube": False,
                    "title": (tk.get("title") or "TikTok Media").strip()[:120],
                    "author": ((tk.get("author") or {}).get("nickname") or "TikTok").strip()[:60],
                    "duration": format_duration_str(tk.get("duration")),
                    "thumb": _normalize_tikwm_url(tk.get("cover")) or "",
                }
            )

    res = await asyncio.to_thread(_inspect_url_fast_sync, raw_url)
    return web.json_response(res)


async def handle_api_download(request: web.Request) -> web.Response:
    user, err = await _authenticate_webapp_request(request, require_sub=True)
    if err:
        return err
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400)

    raw_url = extract_first_url(str(payload.get("url") or ""))
    mode = str(payload.get("mode") or "video").strip().lower()
    quality = str(payload.get("quality") or "720").strip().lower()
    title_hint = str(payload.get("title") or "").strip()[:100]

    if not raw_url:
        return web.json_response({"ok": False, "error": "Link မမှန်ပါ"}, status=400)
    if mode not in ("video", "mp3", "photo", "lyrics", "summary"):
        return web.json_response({"ok": False, "error": "Format မမှန်ပါ"}, status=400)

    allowed_dl, used_today, lim_val = check_daily_limit(user.id)
    if not allowed_dl:
        return web.json_response(
            {"ok": False, "error": f"ယနေ့အတွက် အသုံးပြုခွင့် ({used_today}/{lim_val}) ပြည့်သွားပါပြီ"},
            status=429,
        )

    # Strict 1-at-a-time download lock inside Mini App (applies to ALL users so 1 finishes before next starts)
    if _webapp_job_is_busy(user.id):
        return web.json_response(
            {
                "ok": False,
                "code": "BUSY",
                "error": "လက်ရှိ ၁ ပုဒ် ဒေါင်းနေဆဲမို့ ပြီးအောင် ခဏစောင့်ပေးပါ",
                "job": _webapp_job_get(user.id),
            },
            status=429,
        )

    chat_id = user.id
    active_user_jobs.add(user.id)

    try:
        # If Spotify track link sent directly from Mini App, resolve to YouTube first
        target_url = raw_url
        if is_spotify_url(raw_url):
            sp = await asyncio.to_thread(_resolve_spotify_sync, raw_url)
            yt_list = (sp or {}).get("yt_results") or []
            if not yt_list:
                active_user_jobs.discard(user.id)
                return web.json_response({"ok": False, "error": "Spotify သီချင်းကို ရှာမတွေ့ပါ"}, status=404)
            target_url = yt_list[0]["url"]
            if not title_hint and sp.get("title"):
                title_hint = f"{sp.get('artist', '')} - {sp['title']}".strip(" -")

        link_id = store_user_link(target_url, title=title_hint or None)
        disp_title = title_hint or _detect_platform_name(target_url)

        if mode == "photo":
            sm = await bot.send_message(chat_id, "⏳ App မှ ပို့လိုက်တဲ့ ပုံကို ဒေါင်းနေပါတယ်...")
            job = _webapp_job_start(user.id, disp_title, "Photo", "ပုံကို ဒေါင်းနေပါတယ်...", msg_id=sm.message_id)

            async def _run_photo_wrapped():
                try:
                    await download_and_send_photos(chat_id, user.id, sm.message_id, target_url)
                    _webapp_job_finish(user.id, True, "ပုံကို Chat ထဲသို့ ပို့ပြီးပါပြီ!")
                except Exception:
                    _webapp_job_finish(user.id, False, "ပုံဒေါင်းရာတွင် အမှားဖြစ်သွားပါတယ်")
                finally:
                    active_user_jobs.discard(user.id)

            asyncio.create_task(_run_photo_wrapped())
            return web.json_response({"ok": True, "message": "ပုံကို Bot Chat ထဲသို့ ပို့နေပါပြီ", "job": job})

        if mode == "lyrics":
            sm = await bot.send_message(chat_id, "📜 သီချင်းစာသားကို ရှာဖွေထုတ်ယူနေပါတယ်...")
            job = _webapp_job_start(user.id, disp_title, "Lyrics", "သီချင်းစာသား ထုတ်ယူနေပါတယ်...", msg_id=sm.message_id)

            async def _run_lyrics_wrapped():
                try:
                    await handle_get_lyrics_by_url(chat_id, user.id, sm.message_id, target_url, link_id=link_id, title_hint=title_hint)
                    _webapp_job_finish(user.id, True, "သီချင်းစာသား Chat ထဲသို့ ပို့ပြီးပါပြီ!")
                except Exception:
                    _webapp_job_finish(user.id, False, "သီချင်းစာသား ထုတ်မရပါ")
                finally:
                    active_user_jobs.discard(user.id)

            asyncio.create_task(_run_lyrics_wrapped())
            return web.json_response({"ok": True, "message": "သီချင်းစာသားကို Chat ထဲသို့ ပို့နေပါပြီ", "job": job})

        if mode == "summary":
            if not is_youtube_url(target_url):
                active_user_jobs.discard(user.id)
                return web.json_response({"ok": False, "error": "YouTube ဗီဒီယိုများသာ အနှစ်ချုပ်နိုင်ပါတယ်"}, status=400)
            sm = await bot.send_message(chat_id, "🧠 YouTube ဗီဒီယိုကို မြန်မာလို အနှစ်ချုပ်နေပါတယ်...")
            job = _webapp_job_start(user.id, disp_title, "Summary", "မြန်မာလို အနှစ်ချုပ်နေပါတယ်...", msg_id=sm.message_id)

            async def _run_sum_wrapped():
                try:
                    await handle_youtube_summary(chat_id, user.id, sm.message_id, target_url, link_id=link_id)
                    _webapp_job_finish(user.id, True, "အနှစ်ချုပ် Chat ထဲသို့ ပို့ပြီးပါပြီ!")
                except Exception:
                    _webapp_job_finish(user.id, False, "အနှစ်ချုပ်ရာတွင် အမှားဖြစ်သွားပါတယ်")
                finally:
                    active_user_jobs.discard(user.id)

            asyncio.create_task(_run_sum_wrapped())
            return web.json_response({"ok": True, "message": "အနှစ်ချုပ်ကို Chat ထဲသို့ ပို့နေပါပြီ", "job": job})

        label = format_media_label(mode, quality)
        sm = await bot.send_message(chat_id, f"⏳ {label} ကို App မှတဆင့် စတင်ဒေါင်းနေပါတယ်...")
        job = _webapp_job_start(user.id, disp_title, label, f"{label} စတင်ဒေါင်းနေပါတယ်...", msg_id=sm.message_id)
    except Exception:
        active_user_jobs.discard(user.id)
        return web.json_response({"ok": False, "error": "Bot Chat ကို /start အရင်နှိပ်ထားပေးပါ"}, status=400)

    asyncio.create_task(
        process_media_request(chat_id, user.id, user.username, sm.message_id, target_url, mode, quality, link_id)
    )
    return web.json_response({"ok": True, "message": f"{label} ကို စတင်ဒေါင်းနေပါပြီ", "job": job})


async def handle_api_search(request: web.Request) -> web.Response:
    user, err = await _authenticate_webapp_request(request, require_sub=True)
    if err:
        return err
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400)

    q = str(payload.get("query") or "").strip()[:160]
    s_type = str(payload.get("type") or "youtube").strip().lower()
    if len(q) < 2:
        return web.json_response({"ok": False, "error": "အနည်းဆုံး စာလုံး ၂ လုံး ရိုက်ပါ"}, status=400)

    items_out = []
    identified = None

    async with extract_semaphore:
        if s_type == "artist":
            art = await asyncio.to_thread(_search_artist_songs_sync, q, 16)
            raw_items = (art or {}).get("entries") or []
        elif s_type == "lyrics":
            res_lyr = await asyncio.to_thread(_identify_song_from_lyrics_sync, q)
            raw_items = (res_lyr or {}).get("yt_results") or []
            if res_lyr and (res_lyr.get("title") or res_lyr.get("artist")):
                identified = {"title": res_lyr.get("title") or "", "artist": res_lyr.get("artist") or ""}
        else:
            raw_items = await asyncio.to_thread(_search_youtube_sync, q, 8)

    for it in raw_items:
        u = it.get("url") or ""
        if not u:
            continue
        items_out.append(
            {
                "url": u,
                "title": it.get("title") or "Untitled",
                "channel": it.get("channel") or "",
                "duration": it.get("duration") or "",
                "thumb": _yt_thumb_from_url(u),
            }
        )

    return web.json_response({"ok": True, "items": items_out, "identified": identified})


async def handle_api_favorites_list(request: web.Request) -> web.Response:
    user, err = await _authenticate_webapp_request(request, require_sub=True)
    if err:
        return err
    with users_lock:
        raw_list = list(user_favorites.get(user.id) or [])
    items = []
    for it in raw_list:
        u = it.get("url") or ""
        items.append(
            {
                "id": it.get("id") or "",
                "url": u,
                "title": it.get("title") or "Saved Track",
                "thumb": _yt_thumb_from_url(u),
            }
        )
    return web.json_response({"ok": True, "items": items})


async def handle_api_favorites_add(request: web.Request) -> web.Response:
    user, err = await _authenticate_webapp_request(request, require_sub=True)
    if err:
        return err
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400)
    raw_url = extract_first_url(str(payload.get("url") or ""))
    title = str(payload.get("title") or "").strip()[:100]
    if not raw_url:
        return web.json_response({"ok": False, "error": "Link မမှန်ပါ"}, status=400)
    added, total = add_user_favorite(user.id, raw_url, title=title)
    return web.json_response({"ok": True, "added": added, "total": total})


async def handle_api_favorites_remove(request: web.Request) -> web.Response:
    user, err = await _authenticate_webapp_request(request, require_sub=True)
    if err:
        return err
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400)
    fav_id = str(payload.get("id") or "").strip()
    if not fav_id:
        return web.json_response({"ok": False, "error": "Invalid ID"}, status=400)
    ok, _ = remove_user_favorite(user.id, fav_id)
    return web.json_response({"ok": ok})


async def handle_api_lyric_card(request: web.Request) -> web.Response:
    user, err = await _authenticate_webapp_request(request, require_sub=True)
    if err:
        return err
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400)
    title = str(payload.get("title") or "Lyrics").strip()[:90]
    artist = str(payload.get("artist") or "").strip()[:70]
    lyrics = str(payload.get("lyrics") or "").strip()[:4500]
    if len(lyrics) < 15:
        return web.json_response({"ok": False, "error": "သီချင်းစာသား အနည်းဆုံး ၁၅ လုံး ထည့်ပါ"}, status=400)
    asyncio.create_task(handle_generate_lyric_card(user.id, user.id, title, artist, lyrics))
    return web.json_response({"ok": True, "message": "Lyric Card ကို Bot Chat ထဲ ပို့နေပါပြီ"})


def register_webapp_routes(app: web.Application):
    app.router.add_get("/", handle_root)
    app.router.add_get("/app", handle_root)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/logo.webm", handle_logo_webm)
    app.router.add_post("/api/me", handle_api_me)
    app.router.add_post("/api/status", handle_api_status)
    app.router.add_post("/api/inspect", handle_api_inspect)
    app.router.add_post("/api/download", handle_api_download)
    app.router.add_post("/api/search", handle_api_search)
    app.router.add_post("/api/favorites/list", handle_api_favorites_list)
    app.router.add_post("/api/favorites/add", handle_api_favorites_add)
    app.router.add_post("/api/favorites/remove", handle_api_favorites_remove)
    app.router.add_post("/api/lyric-card", handle_api_lyric_card)


async def handle_fixwebhook(request: web.Request) -> web.Response:
    if not RENDER_URL:
        return web.Response(text="Local polling mode (no webhook).")
    ok = await set_webhook_with_retry(drop_pending=False, max_attempts=2)
    return web.Response(status_code=200 if ok else 500, text=f"Webhook Status: {webhook_status_msg}\n")


async def handle_webhook(request: web.Request) -> web.Response:
    try:
        data = await request.json()
        asyncio.create_task(dp.feed_raw_update(bot, data))
    except Exception as e:
        print(f"[Webhook Update Error]: {e}")
    return web.Response(text="OK")


async def on_startup(app: web.Application):
    await init_runtime()
    if RENDER_URL:
        asyncio.create_task(webhook_watchdog_loop())


async def on_shutdown(app: web.Application):
    if warp_proc and warp_proc.poll() is None:
        warp_proc.terminate()
    await bot.session.close()


async def run_local_polling():
    global webhook_status_msg
    webhook_status_msg = "💻 Local Async Polling + Mini App"
    await init_runtime()
    await bot.delete_webhook(drop_pending_updates=True)

    # Start embedded Mini App + API HTTP server on localhost (for Cloudflare Tunnel)
    web_app = web.Application()
    register_webapp_routes(web_app)
    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, WEBAPP_HOST, WEBAPP_PORT)
    await site.start()
    print(f"🌐 Mini App Server Ready: http://{WEBAPP_HOST}:{WEBAPP_PORT} -> {WEBAPP_URL}")
    print("💻 Local Async Polling Mode စတင်နေပါပြီ...")
    try:
        await dp.start_polling(bot)
    finally:
        try:
            await runner.cleanup()
        except Exception:
            pass
        if warp_proc and warp_proc.poll() is None:
            warp_proc.terminate()
        await bot.session.close()


if __name__ == "__main__":
    port = int(os.getenv("PORT", 8080))
    if RENDER_URL:
        app = web.Application()
        register_webapp_routes(app)
        app.router.add_get("/fixwebhook", handle_fixwebhook)
        app.router.add_post(WEBHOOK_PATH, handle_webhook)
        app.on_startup.append(on_startup)
        app.on_shutdown.append(on_shutdown)
        print(f"🚀 Async Webhook + Mini App Server စတင်နေပါပြီ (Port {port})...")
        web.run_app(app, host="0.0.0.0", port=port, print=None)
    else:
        asyncio.run(run_local_polling())
