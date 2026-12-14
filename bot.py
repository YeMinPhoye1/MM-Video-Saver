import asyncio
import base64
from contextlib import ExitStack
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
from urllib.parse import urlparse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Render Free (512MB RAM) မပြည့်အောင် Deno JS Runtime ရဲ့ RAM ကို 128MB မှာ ကန့်သတ်ထားမယ်
os.environ.setdefault("DENO_V8_FLAGS", "--max-old-space-size=128")

import requests
import telebot
from telebot.apihelper import ApiTelegramException
from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto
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

# ================= Setting များ (Render Environment မှ ဖတ်မည်) =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise RuntimeError("❌ BOT_TOKEN Environment Variable မထည့်ရသေးပါ!")

RAW_CHANNEL_ID = os.getenv("CHANNEL_ID", "@MelodyScript").strip()
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/MelodyScript").strip()
RAW_OWNER_IDS = os.getenv("OWNER_IDS", "5573233402").strip()
RAW_WATCH_IDS = os.getenv("WATCH_IDS", "").strip()
RENDER_URL = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
PROXY_URL = os.getenv("PROXY_URL", "").strip()

# Telethon (MTProto 2GB Upload - 50MB ကျော်မှသာ ခေါ်သုံးမည်)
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

bot = telebot.TeleBot(BOT_TOKEN, threaded=False)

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

users_lock = threading.Lock()
db_init_lock = threading.Lock()
warp_lock = threading.Lock()
telethon_upload_lock = threading.Lock()
webhook_lock = threading.Lock()
broadcast_lock = threading.Lock()
# 512MB RAM မပြည့်အောင် Download ကို တစ်ကြိမ် ၁ ခုစီ Queue စီလုပ်မယ်
download_semaphore = threading.Semaphore(1)

user_links = {}
pending_broadcasts = {}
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
all_users = set()
verified_users = set()
blocked_users = set()
total_downloads = 0


def safe_edit_text(
    text: str,
    chat_id: int,
    msg_id: int,
    reply_markup=None,
    disable_web_page_preview: bool = False,
    parse_mode: str | None = None,
):
    try:
        bot.edit_message_text(
            text,
            chat_id,
            msg_id,
            reply_markup=reply_markup,
            disable_web_page_preview=disable_web_page_preview,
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

    def _send_alert():
        for owner_id in OWNER_IDS:
            try:
                bot.send_message(
                    owner_id,
                    alert_text,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
            except Exception as e:
                print(f"[Watch Alert Error]: {e}")

    threading.Thread(target=_send_alert, daemon=True).start()


# ================= Auto-Retry & Auto-Heal Webhook Watchdog =================
def set_webhook_with_retry(drop_pending: bool = False, max_attempts: int = 5) -> bool:
    global webhook_status_msg
    if not RENDER_URL:
        webhook_status_msg = "💻 Local Polling"
        return False

    webhook_url = f"{RENDER_URL}{WEBHOOK_PATH}"
    delays = [2, 5, 10, 15, 30]

    with webhook_lock:
        for attempt in range(max_attempts):
            try:
                bot.set_webhook(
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
                    time.sleep(delays[min(attempt, len(delays) - 1)])

        webhook_status_msg = "❌ Failed (Watchdog retrying...)"
        return False


def webhook_watchdog_loop():
    global webhook_status_msg
    time.sleep(2)
    set_webhook_with_retry(drop_pending=False, max_attempts=5)

    expected_url = f"{RENDER_URL}{WEBHOOK_PATH}"

    while True:
        time.sleep(300)
        try:
            info = bot.get_webhook_info()
            if info.url != expected_url:
                print("⚠️ Webhook ပြုတ်နေသည်ကို တွေ့ရှိရသဖြင့် အလိုအလျောက် ပြန်ချိတ်နေပါသည်...")
                set_webhook_with_retry(drop_pending=False, max_attempts=3)
            elif info.last_error_message:
                err_short = str(info.last_error_message)[:60]
                webhook_status_msg = f"⚠️ Active (Last err: {err_short})"
                if (info.pending_update_count or 0) > 0:
                    print(f"⚠️ Webhook pending={info.pending_update_count}, err={err_short} -> Re-registering...")
                    set_webhook_with_retry(drop_pending=False, max_attempts=2)
            else:
                webhook_status_msg = "✅ Active (Auto-Heal ON)"
        except Exception as e:
            print(f"[Webhook Watchdog Error]: {e}")
            set_webhook_with_retry(drop_pending=False, max_attempts=2)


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


def mark_user_blocked(user_id: int):
    with users_lock:
        blocked_users.add(user_id)
    if firestore_db is not None:
        try:
            firestore_db.collection("bot_users").document(str(user_id)).set(
                {"blocked": True, "blocked_at": datetime.now(timezone.utc).isoformat()},
                merge=True,
            )
        except Exception:
            pass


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
        threading.Thread(
            target=_write_user_to_firestore,
            args=(user_id, username, first_name, verified),
            daemon=True,
        ).start()
    elif verified:
        save_local_users()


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
        threading.Thread(target=_increment_download_firestore, args=(user_id,), daemon=True).start()


load_local_users()


# ================= Telethon (On-Demand 2GB Upload - RAM ချွေတာရန်) =================
def upload_via_telethon(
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
        threading.Thread(target=safe_edit_text, args=(text, chat_id, msg_id), daemon=True).start()

    async def _connect_and_send():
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
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass

    with telethon_upload_lock:
        telethon_status_msg = "📤 Uploading (2GB Mode)..."
        loop = asyncio.new_event_loop()
        try:
            asyncio.set_event_loop(loop)
            loop.run_until_complete(_connect_and_send())
            telethon_status_msg = "💤 Standby (50MB+ မှသာ ဖွင့်မည်)"
        except Exception as e:
            telethon_status_msg = f"❌ Error: {str(e)[:50]}"
            raise
        finally:
            try:
                loop.close()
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
            # UDP ချိတ်ဆက်မှု မပြတ်အောင် PersistentKeepalive = 25 ထည့်မယ်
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


def is_user_allowed(user) -> bool:
    user_id = user.id
    if user_id in OWNER_IDS:
        save_user_record(user, verified=True)
        return True
    if user_id in verified_users:
        if user_id in blocked_users:
            save_user_record(user, verified=True)
        return True
    try:
        member = bot.get_chat_member(CHANNEL_ID, user_id)
        if member.status in ("member", "administrator", "creator"):
            save_user_record(user, verified=True)
            return True
        save_user_record(user, verified=False)
        return False
    except ApiTelegramException as e:
        print(f"[Channel Check Error]: {e}")
        return False


def send_force_sub_prompt(chat_id: int):
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("📢 Channel Join ရန်", url=CHANNEL_URL))
    markup.add(InlineKeyboardButton("✅ Join ပြီးပါပြီ (ပြန်စစ်ရန်)", callback_data="check_sub"))
    bot.send_message(
        chat_id,
        "⚠️ ဒီ Bot ကို အသုံးပြုဖို့ ကျွန်တော်တို့ရဲ့ Channel ကို တစ်ကြိမ် Join ထားပေးဖို့ လိုအပ်ပါတယ်။\n\n"
        "Join ပြီးရင် အောက်က **Join ပြီးပါပြီ** ခလုတ်ကို နှိပ်ပါ။",
        reply_markup=markup,
        parse_mode="Markdown",
    )


def build_main_menu(link_id: str) -> InlineKeyboardMarkup:
    markup = InlineKeyboardMarkup(row_width=2)
    markup.add(
        InlineKeyboardButton("🎬 Video (MP4)", callback_data=f"menu|video|{link_id}"),
        InlineKeyboardButton("🎵 Music (MP3)", callback_data=f"menu|mp3|{link_id}"),
    )
    markup.add(
        InlineKeyboardButton("🖼 Photo / Thumbnail", callback_data=f"dl|photo|best|{link_id}")
    )
    return markup


def build_video_quality_menu(link_id: str) -> InlineKeyboardMarkup:
    markup = InlineKeyboardMarkup(row_width=2)
    markup.add(
        InlineKeyboardButton("🔥 1080p (Full HD)", callback_data=f"dl|video|1080|{link_id}"),
        InlineKeyboardButton("✨ 720p (HD)", callback_data=f"dl|video|720|{link_id}"),
        InlineKeyboardButton("📱 480p (SD)", callback_data=f"dl|video|480|{link_id}"),
        InlineKeyboardButton("⚡ 360p (Low Data)", callback_data=f"dl|video|360|{link_id}"),
    )
    markup.add(InlineKeyboardButton("🔙 နောက်သို့", callback_data=f"menu|back|{link_id}"))
    return markup


def build_audio_quality_menu(link_id: str) -> InlineKeyboardMarkup:
    markup = InlineKeyboardMarkup(row_width=1)
    markup.add(
        InlineKeyboardButton("🎧 320 kbps (High Quality)", callback_data=f"dl|mp3|320|{link_id}"),
        InlineKeyboardButton("🎵 192 kbps (Standard)", callback_data=f"dl|mp3|192|{link_id}"),
        InlineKeyboardButton("⚡ 128 kbps (Small Size)", callback_data=f"dl|mp3|128|{link_id}"),
        InlineKeyboardButton("🔙 နောက်သို့", callback_data=f"menu|back|{link_id}"),
    )
    return markup


# ================= Broadcast System (Owner Only) =================
def run_broadcast_job(owner_chat_id: int, status_msg_id: int, job: dict):
    global broadcast_running

    with broadcast_lock:
        if broadcast_running:
            safe_edit_text("⚠️ အခြား Broadcast တစ်ခု ပို့နေဆဲဖြစ်ပါတယ်။ ပြီးမှ ထပ်စမ်းပါ။", owner_chat_id, status_msg_id)
            return
        broadcast_running = True

    start_ts = time.time()
    sent_count = 0
    blocked_count = 0
    failed_count = 0

    try:
        if firestore_db is not None:
            try:
                sync_users_from_firestore(firestore_db)
            except Exception as e:
                print(f"[Broadcast Sync Error]: {e}")

        with users_lock:
            targets = sorted(uid for uid in all_users if uid not in blocked_users)

        total_targets = len(targets)
        if total_targets == 0:
            safe_edit_text("⚠️ ပို့စရာ Active User မရှိသေးပါ။", owner_chat_id, status_msg_id)
            return

        safe_edit_text(
            f"📣 Broadcast စတင်ပို့နေပါပြီ...\n• စုစုပေါင်း Target: {total_targets} ဦး",
            owner_chat_id,
            status_msg_id,
        )

        last_update = time.time()

        for idx, uid in enumerate(targets, start=1):
            for attempt in range(2):
                try:
                    if job["type"] == "copy":
                        bot.copy_message(uid, job["from_chat_id"], job["message_id"])
                    else:
                        bot.send_message(uid, job["text"])
                    sent_count += 1
                    break
                except ApiTelegramException as e:
                    err_str = str(e).lower()
                    if e.error_code == 429 and attempt == 0:
                        retry_after = 5
                        try:
                            retry_after = int(e.result_json.get("parameters", {}).get("retry_after", 5))
                        except Exception:
                            pass
                        time.sleep(min(retry_after, 60) + 1)
                        continue
                    elif (
                        e.error_code == 403
                        or "blocked" in err_str
                        or "deactivated" in err_str
                        or "chat not found" in err_str
                    ):
                        blocked_count += 1
                        mark_user_blocked(uid)
                        break
                    else:
                        failed_count += 1
                        print(f"[Broadcast Error uid={uid}]: {e}")
                        break
                except Exception as e:
                    failed_count += 1
                    print(f"[Broadcast Unexpected uid={uid}]: {e}")
                    break

            time.sleep(0.05)

            now = time.time()
            if idx % 25 == 0 or (now - last_update >= 4.0 and idx < total_targets):
                last_update = now
                pct = int(idx * 100 / total_targets)
                safe_edit_text(
                    f"📣 Broadcast ပို့နေပါတယ်... ({pct}%)\n"
                    f"• တိုးတက်မှု: {idx} / {total_targets}\n"
                    f"• ✅ ပို့ပြီး: {sent_count} | 🚫 Block: {blocked_count} | ❌ Error: {failed_count}",
                    owner_chat_id,
                    status_msg_id,
                )

        elapsed = int(time.time() - start_ts)
        safe_edit_text(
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
        with broadcast_lock:
            broadcast_running = False


@bot.message_handler(commands=["broadcast"])
def handle_broadcast_cmd(message):
    if message.from_user.id not in OWNER_IDS:
        return

    if broadcast_running:
        bot.reply_to(message, "⚠️ လက်ရှိ Broadcast တစ်ခု ပို့နေဆဲဖြစ်ပါတယ်။ ပြီးမှ ထပ်လုပ်ပါ။")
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
            preview_label = f"စာသား: {text_to_send[:120]}"

    if not job:
        bot.reply_to(
            message,
            "📣 **Broadcast အသုံးပြုနည်း**\n\n"
            "၁။ **စာသားပို့ရန်:**\n"
            "`/broadcast မင်္ဂလာပါ ကြော်ငြာစာသား...`\n\n"
            "၂။ **ပုံ / ဗီဒီယို / Channel Post ပို့ရန် (အကောင်းဆုံး):**\n"
            "အရင်ဆုံး Bot ဆီ ပုံ (သို့) ကြော်ငြာ Post ကို ပို့လိုက်ပါ။ ပြီးရင် အဲ့ဒီ Post ကို **Reply** ပြန်ပြီး `/broadcast` လို့ ရေးပို့ပါ။",
            parse_mode="Markdown",
        )
        return

    if firestore_db is not None:
        try:
            sync_users_from_firestore(firestore_db)
        except Exception:
            pass

    with users_lock:
        active_count = len([uid for uid in all_users if uid not in blocked_users])

    bc_id = uuid.uuid4().hex[:8]
    pending_broadcasts[bc_id] = job
    if len(pending_broadcasts) > 20:
        pending_broadcasts.pop(next(iter(pending_broadcasts)))

    markup = InlineKeyboardMarkup(row_width=2)
    markup.add(
        InlineKeyboardButton(f"✅ ပို့မယ် ({active_count} ဦး)", callback_data=f"bc|confirm|{bc_id}"),
        InlineKeyboardButton("❌ ဖျက်သိမ်းမယ်", callback_data=f"bc|cancel|{bc_id}"),
    )

    bot.reply_to(
        message,
        f"📣 **Broadcast အတည်ပြုရန်**\n\n"
        f"• ပို့မည့်အကြောင်းအရာ: {preview_label}\n"
        f"• Active Users: {active_count} ဦး\n\n"
        f"အားလုံးဆီ ပို့မှာ သေချာပါသလား?",
        reply_markup=markup,
        parse_mode="Markdown",
    )


# ================= Owner & Basic Commands =================
@bot.message_handler(commands=["myid"])
def send_my_id(message):
    notify_if_watched(message.from_user, "/myid နှိပ်သည်")
    bot.reply_to(message, f"🆔 သင့် Telegram User ID: `{message.from_user.id}`", parse_mode="Markdown")


@bot.message_handler(commands=["stats"])
def send_stats(message):
    if message.from_user.id not in OWNER_IDS:
        return
    mode_str = f"Webhook ({webhook_status_msg})" if RENDER_URL else "Local Polling"
    has_ffmpeg = "✅" if shutil.which("ffmpeg") else "❌"
    has_deno = "✅" if shutil.which("deno") else "❌"
    has_gdl = "✅" if shutil.which("gallery-dl") else "❌"
    cookie_lines, cookie_src = load_cookie_lines()
    cookie_status = f"✅ ({len(cookie_lines)} lines / {cookie_src})" if cookie_lines else f"❌ ({cookie_src})"
    yt_proxy, yt_proxy_label = get_youtube_proxy(auto_start=False)
    proxy_status = f"✅ {yt_proxy_label} (YouTube Only)" if yt_proxy else "⏳ Standby"
    ytdlp_ver = getattr(yt_dlp.version, "__version__", "unknown")

    with users_lock:
        total_u = len(all_users)
        verified_u = len(verified_users)
        blocked_u = len(blocked_users)
        dl_count = total_downloads

    bot.reply_to(
        message,
        f"📊 Bot Status\n"
        f"• Mode: {mode_str}\n"
        f"• Database: {db_status_msg}\n"
        f"• Users: {total_u} ဦး (Verified: {verified_u} | Blocked: {blocked_u})\n"
        f"• Total Downloads: {dl_count}\n"
        f"• Watch Alerts: {len(WATCH_IDS)} ဦး\n"
        f"• yt-dlp: {ytdlp_ver}\n"
        f"• FFmpeg: {has_ffmpeg} | Deno: {has_deno} | gallery-dl: {has_gdl}\n"
        f"• Telethon (2GB): {telethon_status_msg}\n"
        f"• WARP: {warp_status_msg}\n"
        f"• Active YT Proxy: {proxy_status}\n"
        f"• Cookies: {cookie_status}",
    )


@bot.message_handler(commands=["ytcheck"])
def yt_diagnostic(message):
    if message.from_user.id not in OWNER_IDS:
        return
    status_msg = bot.reply_to(message, "🔍 YouTube + Cloudflare WARP ချိတ်ဆက်မှုကို စစ်ဆေးနေပါတယ်...")

    def run_check():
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

        report = (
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
        safe_edit_text(report, message.chat.id, status_msg.message_id, disable_web_page_preview=True)

    threading.Thread(target=run_check, daemon=True).start()


@bot.message_handler(commands=["start", "help"])
def send_welcome(message):
    notify_if_watched(message.from_user, f"Bot ကို ဝင်သုံးသည် ({message.text})")
    if not is_user_allowed(message.from_user):
        send_force_sub_prompt(message.chat.id)
        return

    welcome_text = (
        "မင်္ဂလာပါ! 🎬🎵🖼 All-in-One Downloader Bot မှ ကြိုဆိုပါတယ်။\n\n"
        "TikTok, Facebook, Instagram, Pinterest, X နဲ့ YouTube Link တွေကို ပို့လိုက်ပါ။\n"
        "**Video (MP4)**, **Music (MP3)** နဲ့ **Photo / Slideshow / Thumbnail** တွေကို ကြိုက်ရာ ရွေးဒေါင်းနိုင်ပါတယ်။"
    )
    bot.reply_to(message, welcome_text, parse_mode="Markdown")


@bot.message_handler(func=lambda message: True)
def handle_link(message):
    url = message.text.strip() if message.text else ""
    notify_if_watched(message.from_user, f"စာ/Link ပို့သည်: {url[:200]}")

    if not is_user_allowed(message.from_user):
        send_force_sub_prompt(message.chat.id)
        return

    if not url.startswith(("http://", "https://")):
        bot.reply_to(message, "⚠️ မှန်ကန်တဲ့ Video သို့မဟုတ် Photo Link (https://...) ပို့ပေးပါ။")
        return

    if is_direct_image_url(url):
        status_msg = bot.reply_to(message, "⏳ ပုံကို ဒေါင်းလုဒ်ဆွဲနေပါတယ်... ခဏစောင့်ပါ။")
        threading.Thread(
            target=download_and_send_photos,
            args=(message.chat.id, message.from_user.id, status_msg.message_id, url),
            daemon=True,
        ).start()
        return

    if len(user_links) >= 500:
        user_links.pop(next(iter(user_links)))

    link_id = uuid.uuid4().hex[:8]
    user_links[link_id] = url

    bot.reply_to(
        message,
        "📥 ဘယ် Format နဲ့ ဒေါင်းချင်ပါသလဲ?",
        reply_markup=build_main_menu(link_id),
    )


@bot.callback_query_handler(func=lambda call: True)
def handle_callbacks(call):
    user_id = call.from_user.id
    username = call.from_user.username
    chat_id = call.message.chat.id
    msg_id = call.message.message_id

    if call.data == "check_sub":
        notify_if_watched(call.from_user, "Channel Join ပြီးကြောင်း ခလုတ်နှိပ်သည်")
        if is_user_allowed(call.from_user):
            bot.answer_callback_query(call.id, "✅ အတည်ပြုပြီးပါပြီ!")
            safe_edit_text(
                "✅ အကောင့်ကို မှတ်ထားပြီးပါပြီ! နောက်တစ်ခါ ထပ် Join စရာမလိုတော့ပါဘူး။\n\n"
                "အခု Video သို့မဟုတ် Photo Link တစ်ခုခု ပို့ပြီး စတင်ဒေါင်းနိုင်ပါပြီ။",
                chat_id,
                msg_id,
            )
        else:
            bot.answer_callback_query(call.id, "❌ Channel ကို အရင် Join ပေးပါဦး!", show_alert=True)
        return

    parts = call.data.split("|")

    if parts[0] == "bc" and len(parts) == 3:
        if user_id not in OWNER_IDS:
            bot.answer_callback_query(call.id, "⛔ Owner သာ အသုံးပြုနိုင်ပါသည်။", show_alert=True)
            return

        _, action, bc_id = parts
        job = pending_broadcasts.pop(bc_id, None)
        if not job:
            bot.answer_callback_query(call.id, "⚠️ Broadcast သက်တမ်းကုန်သွားပါပြီ။", show_alert=True)
            safe_edit_text("⚠️ Broadcast သက်တမ်းကုန်သွားပါပြီ။ `/broadcast` ကို ပြန်လုပ်ပါ။", chat_id, msg_id)
            return

        if action == "cancel":
            bot.answer_callback_query(call.id, "❌ ဖျက်သိမ်းလိုက်ပါပြီ။")
            safe_edit_text("❌ Broadcast ကို ဖျက်သိမ်းလိုက်ပါပြီ။", chat_id, msg_id)
            return

        if action == "confirm":
            bot.answer_callback_query(call.id, "🚀 Broadcast စတင်နေပါပြီ!")
            threading.Thread(
                target=run_broadcast_job,
                args=(chat_id, msg_id, job),
                daemon=True,
            ).start()
            return

    if parts[0] == "menu" and len(parts) == 3:
        _, action, link_id = parts
        if link_id not in user_links:
            bot.answer_callback_query(call.id, "⚠️ Link သက်တမ်းကုန်သွားပါပြီ။", show_alert=True)
            safe_edit_text("⚠️ Link သက်တမ်းကုန်သွားလို့ Link ကို ပြန်ပို့ပေးပါ။", chat_id, msg_id)
            return

        bot.answer_callback_query(call.id)
        if action == "video":
            limit_note = "2GB အထိ ရပါတယ်" if (API_ID and API_HASH) else "Limit: 50MB"
            bot.edit_message_text(
                f"🎬 **Video Quality** ရွေးချယ်ပါ ({limit_note}):",
                chat_id,
                msg_id,
                reply_markup=build_video_quality_menu(link_id),
                parse_mode="Markdown",
            )
        elif action == "mp3":
            bot.edit_message_text(
                "🎵 **Music Quality (MP3)** ရွေးချယ်ပါ:",
                chat_id,
                msg_id,
                reply_markup=build_audio_quality_menu(link_id),
                parse_mode="Markdown",
            )
        elif action == "back":
            bot.edit_message_text(
                "📥 ဘယ် Format နဲ့ ဒေါင်းချင်ပါသလဲ?",
                chat_id,
                msg_id,
                reply_markup=build_main_menu(link_id),
            )
        return

    if parts[0] == "dl" and len(parts) == 4:
        if not is_user_allowed(call.from_user):
            bot.answer_callback_query(call.id, "❌ Channel ကို အရင် Join ပါ!", show_alert=True)
            send_force_sub_prompt(chat_id)
            return

        _, mode, quality, link_id = parts
        url = user_links.get(link_id)
        if not url:
            bot.answer_callback_query(call.id, "⚠️ Link သက်တမ်းကုန်သွားပါပြီ။", show_alert=True)
            safe_edit_text("⚠️ Link သက်တမ်းကုန်သွားလို့ Link ကို ပြန်ပို့ပေးပါ။", chat_id, msg_id)
            return

        notify_if_watched(call.from_user, f"ဒေါင်းလုဒ်နှိပ်သည်: {mode.upper()} ({quality})\nLink: {url[:200]}")
        bot.answer_callback_query(call.id)

        if mode == "photo":
            safe_edit_text("⏳ ပုံကို ဒေါင်းလုဒ်ဆွဲနေပါတယ်... ခဏစောင့်ပါ။", chat_id, msg_id)
            threading.Thread(
                target=download_and_send_photos,
                args=(chat_id, user_id, msg_id, url),
                daemon=True,
            ).start()
            return

        label = f"MP3 ({quality}kbps)" if mode == "mp3" else f"Video ({quality}p)"
        safe_edit_text(f"⏳ {label} ကို စတင်ချိတ်ဆက်နေပါတယ်... ခဏစောင့်ပါ။", chat_id, msg_id)

        threading.Thread(
            target=download_and_send,
            args=(chat_id, user_id, username, msg_id, url, mode, quality, link_id),
            daemon=True,
        ).start()


# ================= Photo Download စနစ် (Direct - Proxy မသုံးပါ) =================
def download_image_file(img_url: str, dest_base: str) -> str | None:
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


def extract_og_image(url: str) -> str | None:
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


def send_single_image(chat_id: int, file_path: str, caption: str | None = None):
    size_mb = os.path.getsize(file_path) / (1024 * 1024)
    is_gif = file_path.lower().endswith(".gif")

    with open(file_path, "rb") as f:
        if is_gif:
            try:
                bot.send_animation(chat_id, f, caption=caption)
                return
            except ApiTelegramException:
                f.seek(0)
                bot.send_document(chat_id, f, caption=caption)
                return

        if size_mb <= 9.5:
            try:
                bot.send_photo(chat_id, f, caption=caption)
                return
            except ApiTelegramException:
                f.seek(0)
        bot.send_document(chat_id, f, caption=caption)


def download_and_send_photos(chat_id: int, user_id: int, msg_id: int, url: str):
    photo_dir = os.path.join(DOWNLOAD_DIR, f"photo_{chat_id}_{uuid.uuid4().hex[:6]}")
    os.makedirs(photo_dir, exist_ok=True)
    image_files = []
    debug_notes = []

    try:
        if is_youtube_url(url):
            yt_id = extract_youtube_id(url)
            if yt_id:
                for quality_name in ("maxresdefault", "sddefault", "hqdefault"):
                    thumb_url = f"https://i.ytimg.com/vi/{yt_id}/{quality_name}.jpg"
                    saved = download_image_file(thumb_url, os.path.join(photo_dir, "01_yt_thumb"))
                    if saved:
                        image_files.append(saved)
                        break

        if not image_files:
            saved = download_image_file(url, os.path.join(photo_dir, "01_direct"))
            if saved:
                image_files.append(saved)

        if not image_files and is_tiktok_url(url):
            try:
                r = requests.get("https://www.tikwm.com/api/", params={"url": url}, headers=BROWSER_HEADERS, timeout=15)
                data = r.json().get("data") or {}
                images = data.get("images") or []
                if images:
                    for idx, img_u in enumerate(images[:10], start=1):
                        saved = download_image_file(img_u, os.path.join(photo_dir, f"{idx:02d}_tt"))
                        if saved:
                            image_files.append(saved)
                else:
                    cover = data.get("origin_cover") or data.get("cover")
                    if cover:
                        saved = download_image_file(cover, os.path.join(photo_dir, "01_tt_cover"))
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
                        saved = download_image_file(thumb, os.path.join(photo_dir, "01_thumb"))
                        if saved:
                            image_files.append(saved)
            except Exception as e:
                debug_notes.append(f"ytdlp_thumb: {str(e)[:80]}")

        if not image_files:
            og_img = extract_og_image(url)
            if og_img:
                saved = download_image_file(og_img, os.path.join(photo_dir, "01_og"))
                if saved:
                    image_files.append(saved)

        if not image_files:
            msg = "❌ ဒီ Link ထဲမှာ ဒေါင်းလို့ရမယ့် ပုံရှာမတွေ့ပါ (Private Post ဖြစ်နေနိုင်ပါတယ်)။"
            if user_id in OWNER_IDS and debug_notes:
                msg += "\n\n🛠 Owner Debug:\n" + "\n".join(debug_notes[:3])
            safe_edit_text(msg, chat_id, msg_id, disable_web_page_preview=True)
            return

        safe_edit_text(f"📤 ပုံ {len(image_files)} ပုံ ပို့နေပါတယ်...", chat_id, msg_id)

        static_photos = [
            p for p in image_files if not p.lower().endswith(".gif") and os.path.getsize(p) <= 9.5 * 1024 * 1024
        ]
        other_files = [p for p in image_files if p not in static_photos]

        if len(static_photos) >= 2:
            try:
                with ExitStack() as stack:
                    media = []
                    for idx, path in enumerate(static_photos[:10]):
                        fh = stack.enter_context(open(path, "rb"))
                        cap = f"🖼 စုစုပေါင်း {len(static_photos)} ပုံ ဒေါင်းလုဒ်ပြီးပါပြီ။" if idx == 0 else None
                        media.append(InputMediaPhoto(fh, caption=cap))
                    bot.send_media_group(chat_id, media)
            except ApiTelegramException:
                for idx, path in enumerate(static_photos[:10]):
                    send_single_image(chat_id, path, caption="🖼 ပုံဒေါင်းလုဒ်ပြီးပါပြီ။" if idx == 0 else None)
        elif len(static_photos) == 1:
            send_single_image(chat_id, static_photos[0], caption="🖼 ပုံဒေါင်းလုဒ်ပြီးပါပြီ။")

        for path in other_files:
            send_single_image(chat_id, path, caption="🖼 ပုံဒေါင်းလုဒ်ပြီးပါပြီ။")

        record_download_stat(user_id)
        try:
            bot.delete_message(chat_id, msg_id)
        except Exception:
            pass

    except Exception as e:
        print(f"[Photo Download Error]: {e}")
        safe_edit_text("❌ ပုံပို့ရာတွင် အမှားဖြစ်သွားပါတယ်။ ပြန်စမ်းကြည့်ပါ။", chat_id, msg_id)
    finally:
        shutil.rmtree(photo_dir, ignore_errors=True)
        gc.collect()


# ================= Video / MP3 Download စနစ် (Low-RAM Optimized) =================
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
            # FFmpeg thread 1 ခုတည်းသုံးမှ RAM spike မတက်ပါ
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


def download_and_send(
    chat_id: int,
    user_id: int,
    username: str | None,
    msg_id: int,
    url: str,
    mode: str,
    quality: str,
    link_id: str,
):
    acquired = download_semaphore.acquire(blocking=False)
    if not acquired:
        safe_edit_text("⏳ အခြားဖိုင်တစ်ခု ဒေါင်းနေဆဲမို့ အလှည့်စောင့်နေပါတယ်...", chat_id, msg_id)
        download_semaphore.acquire()

    file_prefix = f"{chat_id}_{link_id}_{uuid.uuid4().hex[:6]}_"
    try:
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
                    safe_edit_text(
                        f"⏳ {label_name} ဒေါင်းနေပါတယ်... {pct}%{speed_str}",
                        chat_id,
                        msg_id,
                    )
                else:
                    mb = downloaded / (1024 * 1024)
                    safe_edit_text(
                        f"⏳ {label_name} ဒေါင်းနေပါတယ်... {mb:.1f} MB{speed_str}",
                        chat_id,
                        msg_id,
                    )
            elif status == "finished":
                last_progress_edit[0] = now
                safe_edit_text(f"⚙️ {label_name} ဖိုင်ပြင်ဆင်နေပါတယ်...", chat_id, msg_id)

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

        if attempt_errors or not file_path or not os.path.exists(file_path):
            combined = "\n".join(attempt_errors + all_warnings)
            combined_lower = combined.lower()

            if "429" in combined_lower or "too many requests" in combined_lower:
                msg = "❌ YouTube က လက်ရှိ WARP/Proxy IP ကို ခဏကန့်သတ်ထားပါတယ် (HTTP 429)။"
            elif "sign in to confirm" in combined_lower or "not a bot" in combined_lower:
                msg = "❌ YouTube က Bot စစ်နေလို့ ဒေါင်းမရဖြစ်နေပါတယ်။ Cookies အသစ်လဲပေးဖို့ လိုပါတယ်။"
            else:
                msg = "❌ ဒေါင်းလုဒ်ဆွဲမရပါ။ Link မှားနေတာ သို့မဟုတ် Private Video ဖြစ်နေနိုင်ပါတယ်။"

            if user_id in OWNER_IDS:
                warn_block = "\n".join(all_warnings[:3]) if all_warnings else "None"
                msg += f"\n\n🛠 Owner Debug (YT={is_yt}, Proxy={yt_proxy_label}, Cookies={len(cookie_lines)}):\n"
                msg += "\n".join(attempt_errors[:2])
                msg += f"\n\n⚠️ Warnings:\n{warn_block[:350]}"

            safe_edit_text(msg, chat_id, msg_id, disable_web_page_preview=True)
            return

        file_size_mb = os.path.getsize(file_path) / (1024 * 1024)
        title = info.get("title", "Media") if info else "Media"
        uploader = info.get("uploader", "Unknown") if info else "Unknown"
        caption = (
            f"🎵 {title[:100]} ({quality}kbps)"
            if mode == "mp3"
            else f"🎬 {title[:100]} ({quality}p)"
        )

        if file_size_mb > 1950:
            safe_edit_text(
                f"⚠️ ဖိုင်ဆိုဒ်က {file_size_mb:.1f} MB (2GB ကျော်) ရှိနေလို့ ပို့ခွင့်မပြုပါ။ Quality ပိုနိမ့်တာ ပြန်ရွေးပါ။",
                chat_id,
                msg_id,
                reply_markup=build_video_quality_menu(link_id) if mode == "video" else build_audio_quality_menu(link_id),
            )
            return

        if file_size_mb > 49.5:
            if API_ID and API_HASH and HAS_TELETHON:
                safe_edit_text(
                    f"📤 ဖိုင်ကြီး ({file_size_mb:.1f} MB) ကို Telethon (MTProto) နဲ့ တင်နေပါတယ်...",
                    chat_id,
                    msg_id,
                )
                upload_via_telethon(chat_id, username, msg_id, file_path, mode, caption, info)
            else:
                safe_edit_text(
                    f"⚠️ ဖိုင်ဆိုဒ်က {file_size_mb:.1f} MB ရှိနေလို့ ပုံမှန် Bot API (50MB Limit) နဲ့ ပို့မရပါ။\n\n"
                    "👉 2GB အထိ ပို့နိုင်ဖို့ Render Environment မှာ API_ID နဲ့ API_HASH ထည့်ပါ (သို့) Quality ပိုနိမ့်တာ ရွေးပါ။",
                    chat_id,
                    msg_id,
                    reply_markup=build_video_quality_menu(link_id) if mode == "video" else build_audio_quality_menu(link_id),
                )
                return
        else:
            safe_edit_text(f"📤 ဖိုင်ပို့နေပါတယ် ({file_size_mb:.1f} MB)...", chat_id, msg_id)
            with open(file_path, "rb") as media_file:
                if mode == "mp3":
                    bot.send_audio(
                        chat_id,
                        media_file,
                        title=title[:64],
                        performer=uploader[:64],
                        caption=caption,
                    )
                else:
                    bot.send_video(
                        chat_id,
                        media_file,
                        caption=caption,
                        supports_streaming=True,
                    )

        record_download_stat(user_id)
        try:
            bot.delete_message(chat_id, msg_id)
        except Exception:
            pass

    except Exception as e:
        print(f"[Unexpected Error]: {e}")
        err_msg = "❌ ဖိုင်ပို့ရာတွင် အမှားဖြစ်သွားပါတယ်။ ပြန်စမ်းကြည့်ပါ။"
        if user_id in OWNER_IDS:
            err_msg += f"\n\n🛠 Owner Debug:\n{str(e)[:250]}"
        safe_edit_text(err_msg, chat_id, msg_id)
    finally:
        cleanup_temp_files(file_prefix)
        gc.collect()
        download_semaphore.release()


# --- Render Webhook + Health Check Server ---
class BotHTTPHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/fixwebhook" and RENDER_URL:
            ok = set_webhook_with_retry(drop_pending=False, max_attempts=2)
            self.send_response(200 if ok else 500)
            self.end_headers()
            self.wfile.write(f"Webhook Status: {webhook_status_msg}\n".encode("utf-8"))
            return

        self.send_response(200)
        self.end_headers()
        self.wfile.write(f"Bot is running! ({webhook_status_msg})".encode("utf-8"))

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def do_POST(self):
        if self.path != WEBHOOK_PATH:
            self.send_response(404)
            self.end_headers()
            return

        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length).decode("utf-8")

        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

        try:
            update = telebot.types.Update.de_json(body)
            threading.Thread(target=bot.process_new_updates, args=([update],), daemon=True).start()
        except Exception as e:
            print(f"[Webhook Update Error]: {e}")

    def log_message(self, format, *args):
        return


if __name__ == "__main__":
    threading.Thread(target=init_database, daemon=True).start()
    if not PROXY_URL:
        threading.Thread(target=start_warp_proxy, daemon=True).start()

    port = int(os.getenv("PORT", 8080))
    if RENDER_URL:
        threading.Thread(target=webhook_watchdog_loop, daemon=True).start()
        print(f"🚀 Webhook Server စတင်နေပါပြီ (Port {port})...")
        ThreadingHTTPServer(("0.0.0.0", port), BotHTTPHandler).serve_forever()
    else:
        bot.remove_webhook()
        print("💻 Local Polling Mode စတင်နေပါပြီ...")
        bot.infinity_polling(skip_pending=True)
