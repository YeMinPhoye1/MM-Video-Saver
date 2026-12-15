import asyncio
import base64
import ctypes
from datetime import datetime, timedelta, timezone
import gc
import hashlib
import html
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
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
    Message,
    ReplyParameters,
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

# Telethon ကို စတက်ချိန် RAM ထဲ မတင်သေးဘဲ 50MB+ ဖိုင်ပို့မှ Import လုပ်မည် (~35MB RAM သက်သာ)
HAS_TELETHON = importlib.util.find_spec("telethon") is not None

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

# Telethon (MTProto 2GB Upload - 50MB ကျော်မှသာ On-Demand ဖွင့်မည်)
RAW_API_ID = os.getenv("API_ID", "").strip()
API_HASH = os.getenv("API_HASH", "").strip()
API_ID = int(RAW_API_ID) if RAW_API_ID.isdigit() else 0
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
disabled_auto_groups: set[int] = set()
recent_group_links: dict[tuple[int, str], float] = {}
active_user_jobs: set[int] = set()
queued_job_ids: list[str] = []
active_workers_count = 0
direct_cdn_hits = 0
cache_hits = 0
group_auto_hits = 0
inline_query_hits = 0
broadcast_running = False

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


async def safe_edit_text(
    text: str,
    chat_id: int,
    msg_id: int,
    reply_markup: InlineKeyboardMarkup | None = None,
    disable_web_page_preview: bool = True,
    parse_mode: str | None = None,
):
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

    with users_lock:
        all_users.update(loaded_all)
        verified_users.update(loaded_verified)
        blocked_users.clear()
        blocked_users.update(loaded_blocked)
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
        was_blocked = user_id in blocked_users
        if is_new:
            all_users.add(user_id)
            should_sync = True
        if newly_verified:
            verified_users.add(user_id)
            should_sync = True
        if was_blocked:
            blocked_users.discard(user_id)
            should_sync = True

    if not should_sync:
        return

    if firestore_db is not None:
        asyncio.create_task(asyncio.to_thread(_write_user_to_firestore, user_id, username, first_name, verified))
    elif verified:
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


def record_download_stat(user_id: int):
    global total_downloads
    with users_lock:
        total_downloads += 1
    if firestore_db is not None:
        asyncio.create_task(asyncio.to_thread(_increment_download_firestore, user_id))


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


def save_sent_message_cache(url: str, mode: str, quality: str, sent_msg: Message | None, title: str, size_mb: float = 0.0):
    if not sent_msg:
        return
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
            await bot.send_audio(chat_id, audio=file_id, caption=caption, reply_parameters=reply_params)
        elif media_type == "video":
            await bot.send_video(
                chat_id,
                video=file_id,
                caption=caption,
                supports_streaming=True,
                reply_parameters=reply_params,
            )
        else:
            await bot.send_document(chat_id, document=file_id, caption=caption, reply_parameters=reply_params)

        cache_hits += 1
        record_download_stat(user_id)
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
        from telethon.tl.types import DocumentAttributeAudio, DocumentAttributeVideo, InputPeerUser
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

            attributes = []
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

    buttons.append([InlineKeyboardButton(text="❌ ပိတ်မယ်", callback_data="close_msg")])
    lines.append("\n👇 ဒေါင်းချင်တဲ့ သီချင်း / ဗီဒီယိုကို နှိပ်ရွေးပါ:")

    await safe_edit_text(
        "\n".join(lines),
        message.chat.id,
        status_msg.message_id,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode=ParseMode.HTML,
    )


# ================= Force Sub & Keyboards =================
async def is_user_allowed(user) -> bool:
    user_id = user.id
    if user_id in OWNER_IDS:
        save_user_record(user, verified=True)
        return True
    if user_id in verified_users:
        if user_id in blocked_users:
            save_user_record(user, verified=True)
        return True
    try:
        member = await bot.get_chat_member(CHANNEL_ID, user_id)
        if member.status in ("member", "administrator", "creator"):
            save_user_record(user, verified=True)
            return True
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
        "⚠️ ဒီ Bot ကို အသုံးပြုဖို့ ကျွန်တော်တို့ရဲ့ Channel ကို တစ်ကြိမ် Join ထားပေးဖို့ လိုအပ်ပါတယ်။\n\n"
        "Join ပြီးရင် အောက်က <b>Join ပြီးပါပြီ</b> ခလုတ်ကို နှိပ်ပါ။",
        reply_markup=markup,
        parse_mode=ParseMode.HTML,
    )


def build_share_markup() -> InlineKeyboardMarkup | None:
    if not BOT_USERNAME:
        return None
    share_text = quote("TikTok, YouTube, FB, IG, Pinterest ဗီဒီယိုနဲ့ သီချင်းတွေကို 2GB အထိ Free ဒေါင်းလို့ရတဲ့ Bot လေး 🔥")
    share_url = f"https://t.me/share/url?url=https://t.me/{BOT_USERNAME}&text={share_text}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📤 သူငယ်ချင်းများကို မျှဝေရန်", url=share_url)],
        ]
    )


def build_main_menu(link_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🎬 Video (MP4)", callback_data=f"menu|video|{link_id}"),
                InlineKeyboardButton(text="🎵 Music (Audio)", callback_data=f"menu|mp3|{link_id}"),
            ],
            [InlineKeyboardButton(text="🖼 Photo / Thumbnail", callback_data=f"dl|photo|best|{link_id}")],
        ]
    )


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

    await message.reply(
        f"📊 Bot Status (VPS Pro • All-in-One)\n"
        f"• Mode: {mode_str}\n"
        f"• Workers: {active_workers_count}/{MAX_WORKERS} busy | Queue: {q_size}/{MAX_QUEUE_SIZE}\n"
        f"• Cache Hits (1s): {cache_hits} (RAM: {ram_cache_count})\n"
        f"• Direct CDN Hits (0MB): {direct_cdn_hits}\n"
        f"• Group Auto-DL: {group_auto_hits} | Inline Searches: {inline_query_hits}\n"
        f"• Database: {db_status_msg}\n"
        f"• Users: {total_u} ဦး (Verified: {verified_u} | Blocked: {blocked_u})\n"
        f"• Total Downloads: {dl_count}\n"
        f"• Watch Alerts: {len(WATCH_IDS)} ဦး\n"
        f"• yt-dlp: {ytdlp_ver}\n"
        f"• FFmpeg: {has_ffmpeg} | gallery-dl: {has_gdl}\n"
        f"• JS Runtime: {js_label}\n"
        f"• Telethon (2GB): {telethon_status_msg}\n"
        f"• WARP: {warp_status_msg}\n"
        f"• Active YT Proxy: {proxy_status}\n"
        f"• Cookies: {cookie_status}\n"
        f"• Owner Tools: /setcookies | /update | /ytcheck | /broadcast | /autogroup"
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
            diag_attempts.append(("tv+cookies", True, ["tv"]))
        diag_attempts.append(("android_vr", False, ["android_vr"]))
        if cookie_path:
            diag_attempts.append(("web+cookies", True, ["web"]))

        try:
            for d_label, use_ck, d_clients in diag_attempts:
                try:
                    opts = {
                        "quiet": True,
                        "no_warnings": False,
                        "logger": logger,
                        "skip_download": True,
                        "socket_timeout": 15,
                        "extractor_args": {"youtube": {"player_client": d_clients}},
                    }
                    if js_rt:
                        opts["js_runtimes"] = js_rt
                    if use_ck and cookie_path:
                        opts["cookiefile"] = cookie_path
                    if yt_proxy:
                        opts["proxy"] = yt_proxy
                    else:
                        opts["source_address"] = "0.0.0.0"

                    with yt_dlp.YoutubeDL(opts) as ydl:
                        info = ydl.extract_info("https://www.youtube.com/watch?v=dQw4w9WgXcQ", download=False)
                        ydl_result = f"✅ OK [{d_label}] ({info.get('title', 'Video')[:40]})"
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
    notify_if_watched(message.from_user, f"Bot ကို ဝင်သုံးသည် ({message.text})")

    cmd_parts = (message.text or "").split(None, 1)
    start_payload = cmd_parts[1].strip() if (cmd_parts and cmd_parts[0].startswith("/start") and len(cmd_parts) > 1) else ""

    if message.chat.type == "private" and not await is_user_allowed(message.from_user):
        if start_payload:
            pending_start_payloads[message.from_user.id] = start_payload
        await send_force_sub_prompt(message.chat.id)
        return

    if start_payload and await execute_start_payload(message.chat.id, message.from_user, start_payload):
        return

    inline_hint = f"<code>@{BOT_USERNAME} သီချင်းနာမည်</code>" if BOT_USERNAME else "<code>@bot သီချင်းနာမည်</code>"
    welcome_text = (
        "မင်္ဂလာပါ! 🎬🎵🖼 All-in-One Downloader Bot မှ ကြိုဆိုပါတယ်။\n\n"
        "• <b>Link ပို့ပြီးဒေါင်းရန်:</b> TikTok, Facebook, Instagram, Pinterest, X နဲ့ YouTube Link တွေကို ပို့လိုက်ပါ။\n"
        "• <b>သီချင်းနာမည်ရိုက်ရှာရန်:</b> Link မရှိလည်း သီချင်းနာမည် (ဥပမာ— <code>လေပြေလေညင်း Richal</code>) ရိုက်ပို့ရုံနဲ့ YouTube ကနေ ရှာပြီး တန်းဒေါင်းနိုင်ပါတယ်။\n"
        f"• <b>Inline Mode:</b> ဘယ် Chat မှာမဆို {inline_hint} လို့ ရိုက်ပြီး သီချင်းရှာပို့နိုင်ပါတယ်။\n"
        "• <b>Group Auto-DL:</b> Bot ကို Group ထဲ ထည့်ထားရင် TikTok / IG / FB / X / Shorts Link တွေကို အလိုအလျောက် ဒေါင်းပေးပါတယ်။\n\n"
        "<b>Video (MP4)</b>, <b>Music (M4A/MP3)</b> နဲ့ <b>Photo / Slideshow / Thumbnail</b> တွေကို 2GB အထိ Free ဒေါင်းနိုင်ပါတယ်။"
    )
    await message.reply(
        welcome_text,
        parse_mode=ParseMode.HTML,
        reply_markup=build_share_markup(),
    )


@dp.message(F.text)
async def handle_link_or_search(message: Message):
    if not message.from_user:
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

    url = extract_first_url(text)
    if not url:
        await handle_youtube_search(message, text)
        return

    if is_direct_image_url(url):
        status_msg = await message.reply("⏳ ပုံကို ဒေါင်းလုဒ်ဆွဲနေပါတယ်... ခဏစောင့်ပါ။")
        asyncio.create_task(
            download_and_send_photos(message.chat.id, message.from_user.id, status_msg.message_id, url)
        )
        return

    link_id = store_user_link(url)
    await message.reply(
        "📥 ဘယ် Format နဲ့ ဒေါင်းချင်ပါသလဲ?",
        reply_markup=build_main_menu(link_id),
    )


@dp.callback_query()
async def handle_callbacks(call: CallbackQuery):
    if not call.from_user or not call.message:
        return
    user_id = call.from_user.id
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
        if await is_user_allowed(call.from_user):
            await call.answer("✅ အတည်ပြုပြီးပါပြီ!")
            await safe_edit_text(
                "✅ အကောင့်ကို မှတ်ထားပြီးပါပြီ! နောက်တစ်ခါ ထပ် Join စရာမလိုတော့ပါဘူး။\n\n"
                "အခု Video/Photo Link ပို့နိုင်သလို သီချင်းနာမည် ရိုက်ရှာပြီးလည်း စတင်ဒေါင်းနိုင်ပါပြီ။",
                chat_id,
                msg_id,
            )
            pending_pl = pending_start_payloads.pop(user_id, None)
            if pending_pl:
                await execute_start_payload(chat_id, call.from_user, pending_pl)
        else:
            await call.answer("❌ Channel ကို အရင် Join ပေးပါဦး!", show_alert=True)
        return

    parts = data.split("|")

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
            strategies.append(("yt:tv+cookies", True, ["tv"], yt_proxy))
        strategies.append(("yt:android_vr", False, ["android_vr"], yt_proxy))
        if cookie_lines:
            strategies.append(("yt:web+cookies", True, ["web"], yt_proxy))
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

            if file_size_mb > 49.5:
                if API_ID and API_HASH and HAS_TELETHON:
                    await safe_edit_text(
                        f"📤 ဖိုင်ကြီး ({file_size_mb:.1f} MB) ကို Telethon (MTProto) နဲ့ တင်နေပါတယ်...",
                        chat_id,
                        msg_id,
                    )
                    packed_id, media_type = await upload_via_telethon(
                        chat_id, username, msg_id, file_path, mode, caption, info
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
                    continue
            else:
                await safe_edit_text(f"📤 ဖိုင်ပို့နေပါတယ် ({file_size_mb:.1f} MB)...", chat_id, msg_id)
                inp = FSInputFile(file_path)
                reply_params = make_reply_params(reply_to_msg_id)
                if mode == "mp3":
                    sent_msg = await bot.send_audio(
                        chat_id,
                        audio=inp,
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
                save_sent_message_cache(url, mode, quality, sent_msg, title, size_mb=file_size_mb)

            record_download_stat(user_id)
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
            active_workers_count -= 1
            free_memory()
            download_queue.task_done()


# ================= Startup & aiohttp Webhook Server =================
async def init_runtime():
    global main_loop, download_queue, photo_semaphore, extract_semaphore
    global telethon_upload_lock, webhook_lock, broadcast_lock, update_lock, BOT_USERNAME

    main_loop = asyncio.get_running_loop()
    download_queue = asyncio.Queue(maxsize=MAX_QUEUE_SIZE)
    photo_semaphore = asyncio.Semaphore(2)
    extract_semaphore = asyncio.Semaphore(3)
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
    asyncio.create_task(asyncio.to_thread(init_database))
    if not PROXY_URL:
        asyncio.create_task(asyncio.to_thread(start_warp_proxy))

    for i in range(MAX_WORKERS):
        asyncio.create_task(download_worker(i + 1))


async def setup_bot_commands():
    default_cmds = [
        BotCommand(command="start", description="Bot စတင်အသုံးပြုရန်"),
        BotCommand(command="search", description="YouTube သီချင်း / ဗီဒီယို ရှာရန်"),
        BotCommand(command="help", description="အသုံးပြုနည်း ကြည့်ရန်"),
        BotCommand(command="myid", description="မိမိ Telegram ID ကြည့်ရန်"),
    ]
    owner_cmds = default_cmds + [
        BotCommand(command="stats", description="Bot အခြေအနေ စစ်ရန် (Owner)"),
        BotCommand(command="ytcheck", description="YouTube + WARP စစ်ရန် (Owner)"),
        BotCommand(command="setcookies", description="Cookies အသစ်လဲရန် (Owner)"),
        BotCommand(command="update", description="yt-dlp Update တင်ရန် (Owner)"),
        BotCommand(command="broadcast", description="User အားလုံးဆီ စာပို့ရန် (Owner)"),
        BotCommand(command="autogroup", description="Group Auto-DL ဖွင့်/ပိတ်ရန်"),
    ]
    try:
        await bot.set_my_commands(default_cmds, scope=BotCommandScopeDefault())
        for owner_id in OWNER_IDS:
            try:
                await bot.set_my_commands(owner_cmds, scope=BotCommandScopeChat(chat_id=owner_id))
            except Exception:
                pass
        print("✅ Bot Menu Commands (start, search, help, myid) ချိတ်ဆက်ပြီးပါပြီ")
    except Exception as e:
        print(f"[set_my_commands Error]: {e}")


async def handle_root(request: web.Request) -> web.Response:
    return web.Response(text=f"Bot is running! (VPS Pro • Search + Cache | {webhook_status_msg})")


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
    webhook_status_msg = "💻 Local Async Polling"
    await init_runtime()
    await bot.delete_webhook(drop_pending_updates=True)
    print("💻 Local Async Polling Mode စတင်နေပါပြီ...")
    try:
        await dp.start_polling(bot)
    finally:
        if warp_proc and warp_proc.poll() is None:
            warp_proc.terminate()
        await bot.session.close()


if __name__ == "__main__":
    port = int(os.getenv("PORT", 8080))
    if RENDER_URL:
        app = web.Application()
        app.router.add_get("/", handle_root)
        app.router.add_get("/fixwebhook", handle_fixwebhook)
        app.router.add_post(WEBHOOK_PATH, handle_webhook)
        app.on_startup.append(on_startup)
        app.on_shutdown.append(on_shutdown)
        print(f"🚀 Async Webhook Server စတင်နေပါပြီ (Port {port})...")
        web.run_app(app, host="0.0.0.0", port=port, print=None)
    else:
        asyncio.run(run_local_polling())
