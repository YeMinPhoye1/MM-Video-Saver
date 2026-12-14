import asyncio
import base64
from datetime import datetime, timedelta, timezone
import gc
import hashlib
import html
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import quote, urlparse
import uuid

import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    LinkPreviewOptions,
    Message,
)
import requests
import yt_dlp

# Render Logs ထဲမှာ Print တွေ ချက်ချင်းပေါ်အောင် Line Buffering ဖွင့်ထားမယ်
try:
    sys.stdout.reconfigure(line_buffering=True)
    sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass

try:
    from telethon import TelegramClient
    from telethon.tl.types import DocumentAttributeAudio, DocumentAttributeVideo, InputPeerUser

    HAS_TELETHON = True
except ImportError:
    HAS_TELETHON = False

try:
    import firebase_admin
    from firebase_admin import credentials, firestore

    HAS_FIREBASE = True
except ImportError:
    HAS_FIREBASE = False

# ================= Setting များ (Render / Oracle Environment မှ ဖတ်မည်) =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise RuntimeError("❌ BOT_TOKEN Environment Variable မထည့်ရသေးပါ!")

RAW_CHANNEL_ID = os.getenv("CHANNEL_ID", "@MelodyScript").strip()
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/MelodyScript").strip()
RAW_OWNER_IDS = os.getenv("OWNER_IDS", "5573233402").strip()
RAW_WATCH_IDS = os.getenv("WATCH_IDS", "").strip()
RENDER_URL = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
PROXY_URL = os.getenv("PROXY_URL", "").strip()

# Worker Queue Setting (Render Free=1, Oracle Cloud=6 စသည်ဖြင့် Environment မှာ ပြောင်းနိုင်)
MAX_WORKERS = max(1, int(os.getenv("MAX_WORKERS", "1")))
MAX_QUEUE_SIZE = max(3, int(os.getenv("MAX_QUEUE_SIZE", "8")))

# Telethon (MTProto 2GB Upload - 50MB ကျော်မှသာ On-Demand ဖွင့်မည်)
RAW_API_ID = os.getenv("API_ID", "").strip()
API_HASH = os.getenv("API_HASH", "").strip()
API_ID = int(RAW_API_ID) if RAW_API_ID.isdigit() else 0
# =======================================================================================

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

# Locks & Async Queues
users_lock = threading.Lock()
db_init_lock = threading.Lock()
warp_lock = threading.Lock()

main_loop: asyncio.AbstractEventLoop | None = None
download_queue: asyncio.Queue | None = None
photo_semaphore: asyncio.Semaphore | None = None
extract_semaphore: asyncio.Semaphore | None = None
telethon_upload_lock: asyncio.Lock | None = None
webhook_lock: asyncio.Lock | None = None
broadcast_lock: asyncio.Lock | None = None

BOT_USERNAME = ""
user_links: dict[str, str] = {}
pending_broadcasts: dict[str, dict] = {}
active_user_jobs: set[int] = set()
queued_job_ids: list[str] = []
active_workers_count = 0
direct_cdn_hits = 0
broadcast_running = False

warp_proc = None
warp_proxy_url = None
warp_last_ok = 0.0
warp_status_msg = "⏳ Starting..."

telethon_status_msg = (
    "💤 Standby (50MB+ မှသာ ဖွင့်မည်)" if (API_ID and API_HASH and HAS_TELETHON) else "❌ API_ID/API_HASH မထည့်ရသေးပါ"
)
webhook_status_msg = "⏳ Starting..."

firestore_db = None
db_status_msg = "⚠️ Local JSON (firebase.json မထည့်ရသေးပါ)"
all_users: set[int] = set()
verified_users: set[int] = set()
blocked_users: set[int] = set()
total_downloads = 0


def bot_signature() -> str:
    return f"\n\n📥 Downloaded via @{BOT_USERNAME}" if BOT_USERNAME else ""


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
    for path in ("/etc/secrets/firebase.json", "firebase.json"):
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

            firestore_db = client
            db_status_msg = f"✅ Firebase Firestore ({src})"
            print(f"✅ Firebase Firestore ချိတ်ဆက်ပြီးပါပြီ (Users: {user_count}, Downloads: {total_downloads})")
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


# ================= Telethon (Async Native On-Demand 2GB Upload) =================
async def upload_via_telethon(
    chat_id: int,
    username: str | None,
    msg_id: int,
    file_path: str,
    mode: str,
    caption: str,
    info: dict | None,
):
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
        telethon_status_msg = "📤 Uploading (2GB Mode)..."
        client = TelegramClient(
            TELETHON_SESSION_PATH,
            API_ID,
            API_HASH,
            receive_updates=False,
            flood_sleep_threshold=60,
        )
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
                    entity = InputPeerUser(chat_id, 0)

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

            await client.send_file(
                entity,
                file_path,
                caption=caption,
                supports_streaming=(mode != "mp3"),
                attributes=attributes or None,
                part_size_kb=512,
                progress_callback=progress_cb,
            )
            telethon_status_msg = "💤 Standby (50MB+ မှသာ ဖွင့်မည်)"
        except Exception as e:
            telethon_status_msg = f"❌ Error: {str(e)[:50]}"
            raise
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass
            gc.collect()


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
                stderr=subprocess.PIPE,
                text=True,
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


def load_cookie_lines() -> tuple[list[str], str]:
    raw_content = ""
    source = "None"

    for path in ("/etc/secrets/cookies.txt", "cookies.txt"):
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

    valid_lines = [
        line.strip()
        for line in raw_content.splitlines()
        if line.strip() and (line.startswith("#HttpOnly_") or not line.startswith("#")) and "\t" in line
    ]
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
    share_text = quote("TikTok, YouTube, FB, IG, Pinterest ဗီဒီယိုနဲ့ MP3 တွေကို 2GB အထိ Free ဒေါင်းလို့ရတဲ့ Bot လေး 🔥")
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
                InlineKeyboardButton(text="🎵 Music (MP3)", callback_data=f"menu|mp3|{link_id}"),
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
            [InlineKeyboardButton(text="🎧 320 kbps (High Quality)", callback_data=f"dl|mp3|320|{link_id}")],
            [InlineKeyboardButton(text="🎵 192 kbps (Standard)", callback_data=f"dl|mp3|192|{link_id}")],
            [InlineKeyboardButton(text="⚡ 128 kbps (Small Size)", callback_data=f"dl|mp3|128|{link_id}")],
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
    """Non-YouTube site တွေအတွက် single-file progressive MP4 Direct URL ဆွဲထုတ်မည်"""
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

            # Fallback: info ကိုယ်တိုင်မှာ direct progressive URL ပါနေရင်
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
    return None, None


async def try_direct_cdn_send(
    chat_id: int,
    user_id: int,
    msg_id: int,
    url: str,
    mode: str,
    quality: str,
) -> bool:
    """Direct CDN Link နဲ့ Telegram ဆီ တိုက်ရိုက်ပို့ကြည့်မည် (အောင်မြင်ရင် True ပြန်မည်)"""
    global direct_cdn_hits

    # YouTube က FFmpeg merge/convert နဲ့ WARP လိုလို့ Direct CDN ကျော်ပြီး Worker Queue သွားမယ်
    if is_youtube_url(url):
        return False

    # 1. TikTok Fast-Path (tikwm API -> No Watermark HD/SD Video & MP3)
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
                await bot.send_audio(
                    chat_id,
                    audio=music_url,
                    title=title[:64],
                    performer=author,
                    caption=caption,
                )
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
                    await bot.send_video(
                        chat_id,
                        video=vid_url,
                        caption=caption,
                        supports_streaming=True,
                    )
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

    # 2. Other Non-YouTube Video Fast-Path (FB / IG / X / Pinterest progressive MP4 <= 19.5MB)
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
            await bot.send_video(
                chat_id,
                video=direct_url,
                caption=caption,
                supports_streaming=True,
            )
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


@dp.message(Command("stats"))
async def send_stats(message: Message):
    if not message.from_user or message.from_user.id not in OWNER_IDS:
        return

    mode_str = f"Async Webhook ({webhook_status_msg})" if RENDER_URL else "Local Async Polling"
    has_ffmpeg = "✅" if shutil.which("ffmpeg") else "❌"
    has_deno = "✅" if shutil.which("deno") else "❌"
    has_gdl = "✅" if shutil.which("gallery-dl") else "❌"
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

    await message.reply(
        f"📊 Bot Status (Async Pro)\n"
        f"• Mode: {mode_str}\n"
        f"• Workers: {active_workers_count}/{MAX_WORKERS} busy | Queue: {q_size}/{MAX_QUEUE_SIZE}\n"
        f"• Direct CDN Hits (0MB): {direct_cdn_hits}\n"
        f"• Database: {db_status_msg}\n"
        f"• Users: {total_u} ဦး (Verified: {verified_u} | Blocked: {blocked_u})\n"
        f"• Total Downloads: {dl_count}\n"
        f"• Watch Alerts: {len(WATCH_IDS)} ဦး\n"
        f"• yt-dlp: {ytdlp_ver}\n"
        f"• FFmpeg: {has_ffmpeg} | Deno: {has_deno} | gallery-dl: {has_gdl}\n"
        f"• Telethon (2GB): {telethon_status_msg}\n"
        f"• WARP: {warp_status_msg}\n"
        f"• Active YT Proxy: {proxy_status}\n"
        f"• Cookies: {cookie_status}"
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
        ydl_result = ""

        try:
            opts = {
                "quiet": True,
                "no_warnings": False,
                "logger": logger,
                "skip_download": True,
                "socket_timeout": 15,
            }
            if cookie_path:
                opts["cookiefile"] = cookie_path
            if yt_proxy:
                opts["proxy"] = yt_proxy
            else:
                opts["source_address"] = "0.0.0.0"

            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info("https://www.youtube.com/watch?v=dQw4w9WgXcQ", download=False)
                ydl_result = f"✅ OK ({info.get('title', 'Video')[:40]})"
        except Exception as e:
            ydl_result = f"❌ {str(e).splitlines()[0][:150]}"
        finally:
            if os.path.exists(tmp_cookie):
                os.remove(tmp_cookie)
            gc.collect()

        warn_text = "\n".join(logger.warnings[:4]) if logger.warnings else "None"
        ytdlp_ver = getattr(yt_dlp.version, "__version__", "unknown")
        has_deno = "✅" if shutil.which("deno") else "❌"

        return (
            f"🧪 YouTube Diagnostic\n"
            f"• yt-dlp: {ytdlp_ver} | Deno: {has_deno}\n"
            f"• Webhook: {webhook_status_msg}\n"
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


@dp.message(Command("start", "help"))
async def send_welcome(message: Message):
    if not message.from_user:
        return
    notify_if_watched(message.from_user, f"Bot ကို ဝင်သုံးသည် ({message.text})")
    if not await is_user_allowed(message.from_user):
        await send_force_sub_prompt(message.chat.id)
        return

    welcome_text = (
        "မင်္ဂလာပါ! 🎬🎵🖼 All-in-One Downloader Bot မှ ကြိုဆိုပါတယ်။\n\n"
        "TikTok, Facebook, Instagram, Pinterest, X နဲ့ YouTube Link တွေကို ပို့လိုက်ပါ။\n"
        "<b>Video (MP4)</b>, <b>Music (MP3)</b> နဲ့ <b>Photo / Slideshow / Thumbnail</b> တွေကို 2GB အထိ ကြိုက်ရာ ရွေးဒေါင်းနိုင်ပါတယ်။"
    )
    await message.reply(
        welcome_text,
        parse_mode=ParseMode.HTML,
        reply_markup=build_share_markup(),
    )


@dp.message(F.text)
async def handle_link(message: Message):
    if not message.from_user:
        return
    url = (message.text or "").strip()
    notify_if_watched(message.from_user, f"စာ/Link ပို့သည်: {url[:200]}")

    if not await is_user_allowed(message.from_user):
        await send_force_sub_prompt(message.chat.id)
        return

    if not url.startswith(("http://", "https://")):
        await message.reply("⚠️ မှန်ကန်တဲ့ Video သို့မဟုတ် Photo Link (https://...) ပို့ပေးပါ။")
        return

    if is_direct_image_url(url):
        status_msg = await message.reply("⏳ ပုံကို ဒေါင်းလုဒ်ဆွဲနေပါတယ်... ခဏစောင့်ပါ။")
        asyncio.create_task(
            download_and_send_photos(message.chat.id, message.from_user.id, status_msg.message_id, url)
        )
        return

    if len(user_links) >= 500:
        user_links.pop(next(iter(user_links)))

    link_id = uuid.uuid4().hex[:8]
    user_links[link_id] = url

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

    if data == "check_sub":
        notify_if_watched(call.from_user, "Channel Join ပြီးကြောင်း ခလုတ်နှိပ်သည်")
        if await is_user_allowed(call.from_user):
            await call.answer("✅ အတည်ပြုပြီးပါပြီ!")
            await safe_edit_text(
                "✅ အကောင့်ကို မှတ်ထားပြီးပါပြီ! နောက်တစ်ခါ ထပ် Join စရာမလိုတော့ပါဘူး။\n\n"
                "အခု Video သို့မဟုတ် Photo Link တစ်ခုခု ပို့ပြီး စတင်ဒေါင်းနိုင်ပါပြီ။",
                chat_id,
                msg_id,
            )
        else:
            await call.answer("❌ Channel ကို အရင် Join ပေးပါဦး!", show_alert=True)
        return

    parts = data.split("|")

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
        if action == "video":
            limit_note = "2GB အထိ ရပါတယ်" if (API_ID and API_HASH) else "Limit: 50MB"
            await safe_edit_text(
                f"🎬 <b>Video Quality</b> ရွေးချယ်ပါ ({limit_note}):",
                chat_id,
                msg_id,
                reply_markup=build_video_quality_menu(link_id),
                parse_mode=ParseMode.HTML,
            )
        elif action == "mp3":
            await safe_edit_text(
                "🎵 <b>Music Quality (MP3)</b> ရွေးချယ်ပါ:",
                chat_id,
                msg_id,
                reply_markup=build_audio_quality_menu(link_id),
                parse_mode=ParseMode.HTML,
            )
        elif action == "back":
            await safe_edit_text(
                "📥 ဘယ် Format နဲ့ ဒေါင်းချင်ပါသလဲ?",
                chat_id,
                msg_id,
                reply_markup=build_main_menu(link_id),
            )
        return

    # Download Trigger
    if parts[0] == "dl" and len(parts) == 4:
        if not await is_user_allowed(call.from_user):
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

        # Anti-Spam: User တစ်ယောက် တစ်ကြိမ် ၁ ဖိုင်သာ (Owner မှအပ)
        if user_id not in OWNER_IDS and user_id in active_user_jobs:
            await call.answer("⏳ သင့်အရင်ဖိုင် ဒေါင်းနေဆဲမို့ ပြီးမှ နောက်တစ်ခု ထပ်နှိပ်ပေးပါ!", show_alert=True)
            return

        await call.answer()
        active_user_jobs.add(user_id)
        label = f"MP3 ({quality}kbps)" if mode == "mp3" else f"Video ({quality}p)"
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
):
    """Fast-Path Direct CDN စမ်းမည် -> မရမှ Worker Queue ထဲ စနစ်တကျ တန်းစီထည့်မည်"""
    handed_to_worker = False
    try:
        # 1. Direct CDN Fast-Path (Bypass Queue, 0 Server RAM/Bandwidth)
        sent_directly = await try_direct_cdn_send(chat_id, user_id, msg_id, url, mode, quality)
        if sent_directly:
            return

        # 2. Fallback to Worker Queue
        if download_queue.full():
            await safe_edit_text(
                "⚠️ လက်ရှိ အသုံးပြုသူ များနေပါတယ် (Queue ပြည့်နေပါပြီ)။ ၁ မိနစ်နေမှ ပြန်စမ်းပေးပါ။",
                chat_id,
                msg_id,
            )
            return

        job_id = uuid.uuid4().hex[:8]
        queued_job_ids.append(job_id)
        pos = len(queued_job_ids)
        label = f"MP3 ({quality}kbps)" if mode == "mp3" else f"Video ({quality}p)"

        if active_workers_count >= MAX_WORKERS or pos > 1:
            await safe_edit_text(
                f"⏳ {label} ကို တန်းစီစနစ်ထဲ ထည့်ပြီးပါပြီ (အလှည့်နံပါတ်: #{pos})... ခဏစောင့်ပါ။",
                chat_id,
                msg_id,
            )

        await download_queue.put((job_id, chat_id, user_id, username, msg_id, url, mode, quality, link_id))
        handed_to_worker = True
    except Exception as e:
        print(f"[Process Media Error]: {e}")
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

    # 1. YouTube Thumbnail Direct URL
    if is_youtube_url(url):
        yt_id = extract_youtube_id(url)
        if yt_id:
            for q_name in ("maxresdefault", "sddefault", "hqdefault"):
                cand = f"https://i.ytimg.com/vi/{yt_id}/{q_name}.jpg"
                sz = await check_remote_file_size(cand)
                if sz is not None:
                    urls_to_send.append(cand)
                    break

    # 2. Direct Image URL
    elif is_direct_image_url(url) and not url.lower().endswith(".gif"):
        urls_to_send.append(url)

    # 3. TikTok Slideshow / Cover Direct URLs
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


async def download_and_send_photos(chat_id: int, user_id: int, msg_id: int, url: str):
    # 1. Try Direct CDN Photo first (0 Server Bandwidth)
    if await try_send_direct_photo_urls(chat_id, user_id, msg_id, url):
        return

    # 2. Fallback to Server Download (protected by photo_semaphore)
    photo_dir = os.path.join(DOWNLOAD_DIR, f"photo_{chat_id}_{uuid.uuid4().hex[:6]}")
    async with photo_semaphore:
        os.makedirs(photo_dir, exist_ok=True)
        try:
            image_files, debug_notes = await asyncio.to_thread(_download_photos_server_sync, photo_dir, url)

            if not image_files:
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
            gc.collect()


# ================= Worker Queue Video / MP3 Download စနစ် =================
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

    if mode == "mp3":
        if has_ffmpeg:
            opts["format"] = "bestaudio/best"
            opts["postprocessors"] = [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": quality,
                }
            ]
            opts["postprocessor_args"] = {"extractaudio": ["-threads", "1"]}
        else:
            opts["format"] = "bestaudio[ext=m4a]/bestaudio/best"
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
    label_name = f"MP3 ({quality}kbps)" if mode == "mp3" else f"Video ({quality}p)"

    cookie_lines = []
    strategies = []
    yt_proxy = None
    yt_proxy_label = "Direct"

    if is_yt:
        yt_proxy, yt_proxy_label = get_youtube_proxy(auto_start=True)
        cookie_lines, _ = load_cookie_lines()
        if cookie_lines:
            strategies.append(("yt:web+cookies", True, None, yt_proxy))
            strategies.append(("yt:mweb+cookies", True, ["mweb", "web"], yt_proxy))
        strategies.append(("yt:android_vr", False, ["android_vr", "web"], yt_proxy))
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
        job_id, chat_id, user_id, username, msg_id, url, mode, quality, link_id = await download_queue.get()
        if job_id in queued_job_ids:
            queued_job_ids.remove(job_id)

        active_workers_count += 1
        file_prefix = f"{chat_id}_{link_id}_{uuid.uuid4().hex[:6]}_"
        try:
            label_name = f"MP3 ({quality}kbps)" if mode == "mp3" else f"Video ({quality}p)"
            await safe_edit_text(f"⏳ {label_name} ကို Server မှ စတင်ဒေါင်းနေပါတယ်...", chat_id, msg_id)

            res = await asyncio.to_thread(
                _run_ytdlp_download_sync,
                file_prefix,
                chat_id,
                msg_id,
                url,
                mode,
                quality,
            )

            file_path = res["file_path"]
            info = res["info"]
            attempt_errors = res["attempt_errors"]
            all_warnings = res["all_warnings"]

            if attempt_errors or not file_path or not os.path.exists(file_path):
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
                    msg += "\n".join(attempt_errors[:2])
                    msg += f"\n\n⚠️ Warnings:\n{warn_block[:350]}"

                await safe_edit_text(msg, chat_id, msg_id, disable_web_page_preview=True)
                continue

            file_size_mb = os.path.getsize(file_path) / (1024 * 1024)
            title = (info.get("title") or "Media") if info else "Media"
            uploader = (info.get("uploader") or "Unknown") if info else "Unknown"
            caption = (
                f"🎵 {title[:100]} ({quality}kbps){bot_signature()}"
                if mode == "mp3"
                else f"🎬 {title[:100]} ({quality}p){bot_signature()}"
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
                    await upload_via_telethon(chat_id, username, msg_id, file_path, mode, caption, info)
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
                if mode == "mp3":
                    await bot.send_audio(
                        chat_id,
                        audio=inp,
                        title=title[:64],
                        performer=uploader[:64],
                        caption=caption,
                    )
                else:
                    await bot.send_video(
                        chat_id,
                        video=inp,
                        caption=caption,
                        supports_streaming=True,
                    )

            record_download_stat(user_id)
            try:
                await bot.delete_message(chat_id, msg_id)
            except Exception:
                pass

        except Exception as e:
            print(f"[Worker #{worker_id} Error]: {e}")
            err_msg = "❌ ဖိုင်ပို့ရာတွင် အမှားဖြစ်သွားပါတယ်။ ပြန်စမ်းကြည့်ပါ။"
            if user_id in OWNER_IDS:
                err_msg += f"\n\n🛠 Owner Debug:\n{str(e)[:250]}"
            await safe_edit_text(err_msg, chat_id, msg_id)
        finally:
            cleanup_temp_files(file_prefix)
            active_user_jobs.discard(user_id)
            active_workers_count -= 1
            gc.collect()
            download_queue.task_done()


# ================= Startup & aiohttp Webhook Server =================
async def init_runtime():
    global main_loop, download_queue, photo_semaphore, extract_semaphore
    global telethon_upload_lock, webhook_lock, broadcast_lock, BOT_USERNAME

    main_loop = asyncio.get_running_loop()
    download_queue = asyncio.Queue(maxsize=MAX_QUEUE_SIZE)
    photo_semaphore = asyncio.Semaphore(2)
    extract_semaphore = asyncio.Semaphore(3)
    telethon_upload_lock = asyncio.Lock()
    webhook_lock = asyncio.Lock()
    broadcast_lock = asyncio.Lock()

    # Old temp files cleanup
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
        print(f"🤖 Bot Ready: @{BOT_USERNAME} (Workers={MAX_WORKERS}, Queue={MAX_QUEUE_SIZE})")
    except Exception as e:
        print(f"[get_me Error]: {e}")

    asyncio.create_task(asyncio.to_thread(init_database))
    if not PROXY_URL:
        asyncio.create_task(asyncio.to_thread(start_warp_proxy))

    for i in range(MAX_WORKERS):
        asyncio.create_task(download_worker(i + 1))


async def handle_root(request: web.Request) -> web.Response:
    return web.Response(text=f"Bot is running! (Async Pro | {webhook_status_msg})")


async def handle_fixwebhook(request: web.Request) -> web.Response:
    if not RENDER_URL:
        return web.Response(text="Local polling mode (no webhook).")
    ok = await set_webhook_with_retry(drop_pending=False, max_attempts=2)
    return web.Response(status=200 if ok else 500, text=f"Webhook Status: {webhook_status_msg}\n")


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
        app.on_shutdown.append(import asyncio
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
from urllib.parse import quote, urlparse
import uuid

import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    LinkPreviewOptions,
    Message,
)
import requests
import yt_dlp

# Render 512MB RAM အတွက် Deno ကို 128MB (Crash) နဲ့ Unlimited (512MB Freeze) ကြား 192MB မှာ မျှထားမယ်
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

# ================= Setting များ (Render / Oracle Environment မှ ဖတ်မည်) =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise RuntimeError("❌ BOT_TOKEN Environment Variable မထည့်ရသေးပါ!")

RAW_CHANNEL_ID = os.getenv("CHANNEL_ID", "@MelodyScript").strip()
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/MelodyScript").strip()
RAW_OWNER_IDS = os.getenv("OWNER_IDS", "5573233402").strip()
RAW_WATCH_IDS = os.getenv("WATCH_IDS", "").strip()
RENDER_URL = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
PROXY_URL = os.getenv("PROXY_URL", "").strip()

# Worker Queue Setting (Render Free=1, Oracle Cloud=6 စသည်ဖြင့် Environment မှာ ပြောင်းနိုင်)
MAX_WORKERS = max(1, int(os.getenv("MAX_WORKERS", "1")))
MAX_QUEUE_SIZE = max(3, int(os.getenv("MAX_QUEUE_SIZE", "8")))

# Telethon (MTProto 2GB Upload - 50MB ကျော်မှသာ On-Demand ဖွင့်မည်)
RAW_API_ID = os.getenv("API_ID", "").strip()
API_HASH = os.getenv("API_HASH", "").strip()
API_ID = int(RAW_API_ID) if RAW_API_ID.isdigit() else 0
# =======================================================================================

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

# Locks & Async Queues
users_lock = threading.Lock()
db_init_lock = threading.Lock()
warp_lock = threading.Lock()

main_loop: asyncio.AbstractEventLoop | None = None
download_queue: asyncio.Queue | None = None
photo_semaphore: asyncio.Semaphore | None = None
extract_semaphore: asyncio.Semaphore | None = None
telethon_upload_lock: asyncio.Lock | None = None
webhook_lock: asyncio.Lock | None = None
broadcast_lock: asyncio.Lock | None = None

BOT_USERNAME = ""
user_links: dict[str, str] = {}
pending_broadcasts: dict[str, dict] = {}
active_user_jobs: set[int] = set()
queued_job_ids: list[str] = []
active_workers_count = 0
direct_cdn_hits = 0
broadcast_running = False

warp_proc = None
warp_proxy_url = None
warp_last_ok = 0.0
warp_status_msg = "⏳ Starting..."

telethon_status_msg = (
    "💤 Standby (50MB+ မှသာ ဖွင့်မည်)" if (API_ID and API_HASH and HAS_TELETHON) else "❌ API_ID/API_HASH မထည့်ရသေးပါ"
)
webhook_status_msg = "⏳ Starting..."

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


def bot_signature() -> str:
    return f"\n\n📥 Downloaded via @{BOT_USERNAME}" if BOT_USERNAME else ""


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
    for path in ("/etc/secrets/firebase.json", "firebase.json"):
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


# ================= Telethon (Lazy Import On-Demand 2GB Upload) =================
async def upload_via_telethon(
    chat_id: int,
    username: str | None,
    msg_id: int,
    file_path: str,
    mode: str,
    caption: str,
    info: dict | None,
):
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

        telethon_status_msg = "📤 Uploading (2GB Mode)..."
        client = TelegramClient(
            TELETHON_SESSION_PATH,
            API_ID,
            API_HASH,
            receive_updates=False,
            flood_sleep_threshold=60,
        )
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
                    entity = InputPeerUser(chat_id, 0)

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

            await client.send_file(
                entity,
                file_path,
                caption=caption,
                supports_streaming=(mode != "mp3"),
                attributes=attributes or None,
                part_size_kb=512,
                progress_callback=progress_cb,
            )
            telethon_status_msg = "💤 Standby (50MB+ မှသာ ဖွင့်မည်)"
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


def load_cookie_lines() -> tuple[list[str], str]:
    raw_content = ""
    source = "None"

    for path in ("/etc/secrets/cookies.txt", "cookies.txt"):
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

    valid_lines = [
        line.strip()
        for line in raw_content.splitlines()
        if line.strip() and (line.startswith("#HttpOnly_") or not line.startswith("#")) and "\t" in line
    ]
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
    share_text = quote("TikTok, YouTube, FB, IG, Pinterest ဗီဒီယိုနဲ့ MP3 တွေကို 2GB အထိ Free ဒေါင်းလို့ရတဲ့ Bot လေး 🔥")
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
                InlineKeyboardButton(text="🎵 Music (MP3)", callback_data=f"menu|mp3|{link_id}"),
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
            [InlineKeyboardButton(text="🎧 320 kbps (High Quality)", callback_data=f"dl|mp3|320|{link_id}")],
            [InlineKeyboardButton(text="🎵 192 kbps (Standard)", callback_data=f"dl|mp3|192|{link_id}")],
            [InlineKeyboardButton(text="⚡ 128 kbps (Small Size)", callback_data=f"dl|mp3|128|{link_id}")],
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
) -> bool:
    global direct_cdn_hits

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
                await bot.send_audio(
                    chat_id,
                    audio=music_url,
                    title=title[:64],
                    performer=author,
                    caption=caption,
                )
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
                    await bot.send_video(
                        chat_id,
                        video=vid_url,
                        caption=caption,
                        supports_streaming=True,
                    )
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
            await bot.send_video(
                chat_id,
                video=direct_url,
                caption=caption,
                supports_streaming=True,
            )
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


@dp.message(Command("stats"))
async def send_stats(message: Message):
    if not message.from_user or message.from_user.id not in OWNER_IDS:
        return

    mode_str = f"Async Webhook ({webhook_status_msg})" if RENDER_URL else "Local Async Polling"
    has_ffmpeg = "✅" if shutil.which("ffmpeg") else "❌"
    has_deno = "✅" if shutil.which("deno") else "❌"
    has_gdl = "✅" if shutil.which("gallery-dl") else "❌"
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

    await message.reply(
        f"📊 Bot Status (Async Pro Low-RAM)\n"
        f"• Mode: {mode_str}\n"
        f"• Workers: {active_workers_count}/{MAX_WORKERS} busy | Queue: {q_size}/{MAX_QUEUE_SIZE}\n"
        f"• Direct CDN Hits (0MB): {direct_cdn_hits}\n"
        f"• Database: {db_status_msg}\n"
        f"• Users: {total_u} ဦး (Verified: {verified_u} | Blocked: {blocked_u})\n"
        f"• Total Downloads: {dl_count}\n"
        f"• Watch Alerts: {len(WATCH_IDS)} ဦး\n"
        f"• yt-dlp: {ytdlp_ver}\n"
        f"• FFmpeg: {has_ffmpeg} | Deno (192MB): {has_deno} | gallery-dl: {has_gdl}\n"
        f"• Telethon (2GB): {telethon_status_msg}\n"
        f"• WARP: {warp_status_msg}\n"
        f"• Active YT Proxy: {proxy_status}\n"
        f"• Cookies: {cookie_status}"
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
        ydl_result = ""

        try:
            opts = {
                "quiet": True,
                "no_warnings": False,
                "logger": logger,
                "skip_download": True,
                "socket_timeout": 15,
                "extractor_args": {"youtube": {"player_client": ["android_vr"]}},
            }
            if yt_proxy:
                opts["proxy"] = yt_proxy
            else:
                opts["source_address"] = "0.0.0.0"

            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info("https://www.youtube.com/watch?v=dQw4w9WgXcQ", download=False)
                ydl_result = f"✅ OK [android_vr] ({info.get('title', 'Video')[:40]})"
        except Exception:
            try:
                opts2 = {
                    "quiet": True,
                    "no_warnings": False,
                    "logger": logger,
                    "skip_download": True,
                    "socket_timeout": 15,
                    "extractor_args": {"youtube": {"player_client": ["web"]}},
                }
                if cookie_path:
                    opts2["cookiefile"] = cookie_path
                if yt_proxy:
                    opts2["proxy"] = yt_proxy
                else:
                    opts2["source_address"] = "0.0.0.0"

                with yt_dlp.YoutubeDL(opts2) as ydl:
                    info = ydl.extract_info("https://www.youtube.com/watch?v=dQw4w9WgXcQ", download=False)
                    ydl_result = f"✅ OK [web+cookies] ({info.get('title', 'Video')[:40]})"
            except Exception as e2:
                ydl_result = f"❌ {str(e2).splitlines()[0][:150]}"
        finally:
            if os.path.exists(tmp_cookie):
                os.remove(tmp_cookie)
            free_memory()

        warn_text = "\n".join(logger.warnings[:4]) if logger.warnings else "None"
        ytdlp_ver = getattr(yt_dlp.version, "__version__", "unknown")
        has_deno = "✅" if shutil.which("deno") else "❌"

        return (
            f"🧪 YouTube Diagnostic\n"
            f"• yt-dlp: {ytdlp_ver} | Deno (192MB): {has_deno}\n"
            f"• Webhook: {webhook_status_msg}\n"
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


@dp.message(Command("start", "help"))
async def send_welcome(message: Message):
    if not message.from_user:
        return
    notify_if_watched(message.from_user, f"Bot ကို ဝင်သုံးသည် ({message.text})")
    if not await is_user_allowed(message.from_user):
        await send_force_sub_prompt(message.chat.id)
        return

    welcome_text = (
        "မင်္ဂလာပါ! 🎬🎵🖼 All-in-One Downloader Bot မှ ကြိုဆိုပါတယ်။\n\n"
        "TikTok, Facebook, Instagram, Pinterest, X နဲ့ YouTube Link တွေကို ပို့လိုက်ပါ။\n"
        "<b>Video (MP4)</b>, <b>Music (MP3)</b> နဲ့ <b>Photo / Slideshow / Thumbnail</b> တွေကို 2GB အထိ ကြိုက်ရာ ရွေးဒေါင်းနိုင်ပါတယ်။"
    )
    await message.reply(
        welcome_text,
        parse_mode=ParseMode.HTML,
        reply_markup=build_share_markup(),
    )


@dp.message(F.text)
async def handle_link(message: Message):
    if not message.from_user:
        return
    url = (message.text or "").strip()
    notify_if_watched(message.from_user, f"စာ/Link ပို့သည်: {url[:200]}")

    if not await is_user_allowed(message.from_user):
        await send_force_sub_prompt(message.chat.id)
        return

    if not url.startswith(("http://", "https://")):
        await message.reply("⚠️ မှန်ကန်တဲ့ Video သို့မဟုတ် Photo Link (https://...) ပို့ပေးပါ။")
        return

    if is_direct_image_url(url):
        status_msg = await message.reply("⏳ ပုံကို ဒေါင်းလုဒ်ဆွဲနေပါတယ်... ခဏစောင့်ပါ။")
        asyncio.create_task(
            download_and_send_photos(message.chat.id, message.from_user.id, status_msg.message_id, url)
        )
        return

    if len(user_links) >= 500:
        user_links.pop(next(iter(user_links)))

    link_id = uuid.uuid4().hex[:8]
    user_links[link_id] = url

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

    if data == "check_sub":
        notify_if_watched(call.from_user, "Channel Join ပြီးကြောင်း ခလုတ်နှိပ်သည်")
        if await is_user_allowed(call.from_user):
            await call.answer("✅ အတည်ပြုပြီးပါပြီ!")
            await safe_edit_text(
                "✅ အကောင့်ကို မှတ်ထားပြီးပါပြီ! နောက်တစ်ခါ ထပ် Join စရာမလိုတော့ပါဘူး။\n\n"
                "အခု Video သို့မဟုတ် Photo Link တစ်ခုခု ပို့ပြီး စတင်ဒေါင်းနိုင်ပါပြီ။",
                chat_id,
                msg_id,
            )
        else:
            await call.answer("❌ Channel ကို အရင် Join ပေးပါဦး!", show_alert=True)
        return

    parts = data.split("|")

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
        if action == "video":
            limit_note = "2GB အထိ ရပါတယ်" if (API_ID and API_HASH) else "Limit: 50MB"
            await safe_edit_text(
                f"🎬 <b>Video Quality</b> ရွေးချယ်ပါ ({limit_note}):",
                chat_id,
                msg_id,
                reply_markup=build_video_quality_menu(link_id),
                parse_mode=ParseMode.HTML,
            )
        elif action == "mp3":
            await safe_edit_text(
                "🎵 <b>Music Quality (MP3)</b> ရွေးချယ်ပါ:",
                chat_id,
                msg_id,
                reply_markup=build_audio_quality_menu(link_id),
                parse_mode=ParseMode.HTML,
            )
        elif action == "back":
            await safe_edit_text(
                "📥 ဘယ် Format နဲ့ ဒေါင်းချင်ပါသလဲ?",
                chat_id,
                msg_id,
                reply_markup=build_main_menu(link_id),
            )
        return

    # Download Trigger
    if parts[0] == "dl" and len(parts) == 4:
        if not await is_user_allowed(call.from_user):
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
        label = f"MP3 ({quality}kbps)" if mode == "mp3" else f"Video ({quality}p)"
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
):
    handed_to_worker = False
    try:
        sent_directly = await try_direct_cdn_send(chat_id, user_id, msg_id, url, mode, quality)
        if sent_directly:
            return

        if download_queue.full():
            await safe_edit_text(
                "⚠️ လက်ရှိ အသုံးပြုသူ များနေပါတယ် (Queue ပြည့်နေပါပြီ)။ ၁ မိနစ်နေမှ ပြန်စမ်းပေးပါ။",
                chat_id,
                msg_id,
            )
            return

        job_id = uuid.uuid4().hex[:8]
        queued_job_ids.append(job_id)
        pos = len(queued_job_ids)
        label = f"MP3 ({quality}kbps)" if mode == "mp3" else f"Video ({quality}p)"

        if active_workers_count >= MAX_WORKERS or pos > 1:
            await safe_edit_text(
                f"⏳ {label} ကို တန်းစီစနစ်ထဲ ထည့်ပြီးပါပြီ (အလှည့်နံပါတ်: #{pos})... ခဏစောင့်ပါ။",
                chat_id,
                msg_id,
            )

        await download_queue.put((job_id, chat_id, user_id, username, msg_id, url, mode, quality, link_id))
        handed_to_worker = True
    except Exception as e:
        print(f"[Process Media Error]: {e}")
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


async def download_and_send_photos(chat_id: int, user_id: int, msg_id: int, url: str):
    if await try_send_direct_photo_urls(chat_id, user_id, msg_id, url):
        return

    photo_dir = os.path.join(DOWNLOAD_DIR, f"photo_{chat_id}_{uuid.uuid4().hex[:6]}")
    async with photo_semaphore:
        os.makedirs(photo_dir, exist_ok=True)
        try:
            image_files, debug_notes = await asyncio.to_thread(_download_photos_server_sync, photo_dir, url)

            if not image_files:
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


# ================= Worker Queue Video / MP3 Download စနစ် =================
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

    if mode == "mp3":
        if has_ffmpeg:
            opts["format"] = "bestaudio/best"
            opts["postprocessors"] = [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": quality,
                }
            ]
            opts["postprocessor_args"] = {"extractaudio": ["-threads", "1"]}
        else:
            opts["format"] = "bestaudio[ext=m4a]/bestaudio/best"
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
    label_name = f"MP3 ({quality}kbps)" if mode == "mp3" else f"Video ({quality}p)"

    cookie_lines = []
    strategies = []
    yt_proxy = None
    yt_proxy_label = "Direct"

    if is_yt:
        yt_proxy, yt_proxy_label = get_youtube_proxy(auto_start=True)
        cookie_lines, _ = load_cookie_lines()
        # Deno လုံးဝမလိုတဲ့ android_vr ကို အရင်စမ်းမယ် (RAM ~200MB သက်သာ) -> မရမှ web+cookies (Deno 192MB)
        strategies.append(("yt:android_vr", False, ["android_vr"], yt_proxy))
        if cookie_lines:
            strategies.append(("yt:web+cookies", True, ["web"], yt_proxy))
            strategies.append(("yt:mweb+cookies", True, ["mweb"], yt_proxy))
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
        job_id, chat_id, user_id, username, msg_id, url, mode, quality, link_id = await download_queue.get()
        if job_id in queued_job_ids:
            queued_job_ids.remove(job_id)

        active_workers_count += 1
        file_prefix = f"{chat_id}_{link_id}_{uuid.uuid4().hex[:6]}_"
        try:
            label_name = f"MP3 ({quality}kbps)" if mode == "mp3" else f"Video ({quality}p)"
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
            caption = (
                f"🎵 {title[:100]} ({quality}kbps){bot_signature()}"
                if mode == "mp3"
                else f"🎬 {title[:100]} ({quality}p){bot_signature()}"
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
                    await upload_via_telethon(chat_id, username, msg_id, file_path, mode, caption, info)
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
                if mode == "mp3":
                    await bot.send_audio(
                        chat_id,
                        audio=inp,
                        title=title[:64],
                        performer=uploader[:64],
                        caption=caption,
                    )
                else:
                    await bot.send_video(
                        chat_id,
                        video=inp,
                        caption=caption,
                        supports_streaming=True,
                    )

            record_download_stat(user_id)
            try:
                await bot.delete_message(chat_id, msg_id)
            except Exception:
                pass

        except asyncio.TimeoutError:
            print(f"[Worker #{worker_id} Timeout]: {url}")
            await safe_edit_text("⏱ ဒေါင်းလုဒ်ဆွဲချိန် ကြာလွန်းနေလို့ ရပ်လိုက်ပါတယ်။ ခဏနေမှ ပြန်စမ်းပေးပါ။", chat_id, msg_id)
        except Exception as e:
            print(f"[Worker #{worker_id} Error]: {e}")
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
    global telethon_upload_lock, webhook_lock, broadcast_lock, BOT_USERNAME

    main_loop = asyncio.get_running_loop()
    download_queue = asyncio.Queue(maxsize=MAX_QUEUE_SIZE)
    photo_semaphore = asyncio.Semaphore(2)
    extract_semaphore = asyncio.Semaphore(3)
    telethon_upload_lock = asyncio.Lock()
    webhook_lock = asyncio.Lock()
    broadcast_lock = asyncio.Lock()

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
        print(f"🤖 Bot Ready: @{BOT_USERNAME} (Workers={MAX_WORKERS}, Queue={MAX_QUEUE_SIZE})")
    except Exception as e:
        print(f"[get_me Error]: {e}")

    asyncio.create_task(asyncio.to_thread(init_database))
    if not PROXY_URL:
        asyncio.create_task(asyncio.to_thread(start_warp_proxy))

    for i in range(MAX_WORKERS):
        asyncio.create_task(download_worker(i + 1))


async def handle_root(request: web.Request) -> web.Response:
    return web.Response(text=f"Bot is running! (Async Pro Low-RAM | {webhook_status_msg})")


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
        asyncio.run(run_local_polling()))
        print(f"🚀 Async Webhook Server စတင်နေပါပြီ (Port {port})...")
        web.run_app(app, host="0.0.0.0", port=port, print=None)
    else:
        asyncio.run(run_local_polling())
