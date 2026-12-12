import base64
import hashlib
import json
import os
import shutil
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import telebot
from telebot.apihelper import ApiTelegramException
from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup
import yt_dlp

# ================= Setting များ =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "9164621466:AAEDCjTtUFShapXYkH7mhfwoeslXOK9dNR0")
RAW_CHANNEL_ID = os.getenv("CHANNEL_ID", "@MelodyScript")
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/MelodyScript")
RAW_OWNER_IDS = os.getenv("OWNER_IDS", "5573233402")
RENDER_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
PROXY_URL = os.getenv("PROXY_URL", "").strip()
# ================================================

try:
    CHANNEL_ID = int(RAW_CHANNEL_ID)
except ValueError:
    CHANNEL_ID = RAW_CHANNEL_ID

OWNER_IDS = {int(x.strip()) for x in RAW_OWNER_IDS.split(",") if x.strip().isdigit()}
WEBHOOK_SECRET = hashlib.sha256(BOT_TOKEN.encode("utf-8")).hexdigest()[:24]
WEBHOOK_PATH = f"/webhook/{WEBHOOK_SECRET}"

bot = telebot.TeleBot(BOT_TOKEN, threaded=False)

DOWNLOAD_DIR = "downloads"
USERS_FILE = "verified_users.json"
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

users_lock = threading.Lock()
user_links = {}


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


def load_verified_users() -> set:
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception:
            return set()
    return set()


def save_verified_user(user_id: int):
    with users_lock:
        if user_id not in verified_users:
            verified_users.add(user_id)
            with open(USERS_FILE, "w", encoding="utf-8") as f:
                json.dump(list(verified_users), f)


verified_users = load_verified_users()


def is_user_allowed(user_id: int) -> bool:
    if user_id in OWNER_IDS or user_id in verified_users:
        return True
    try:
        member = bot.get_chat_member(CHANNEL_ID, user_id)
        if member.status in ("member", "administrator", "creator"):
            save_verified_user(user_id)
            return True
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


@bot.message_handler(commands=["myid"])
def send_my_id(message):
    bot.reply_to(message, f"🆔 သင့် Telegram User ID: `{message.from_user.id}`", parse_mode="Markdown")


@bot.message_handler(commands=["stats"])
def send_stats(message):
    if message.from_user.id not in OWNER_IDS:
        return
    mode_str = "Webhook (No 409)" if RENDER_URL else "Local Polling"
    has_ffmpeg = "✅" if shutil.which("ffmpeg") else "❌"
    has_deno = "✅" if shutil.which("deno") else "❌"
    cookie_lines, cookie_src = load_cookie_lines()
    cookie_status = f"✅ ({len(cookie_lines)} lines / {cookie_src})" if cookie_lines else f"❌ ({cookie_src})"
    proxy_status = "✅" if PROXY_URL else "❌"
    ytdlp_ver = getattr(yt_dlp.version, "__version__", "unknown")

    bot.reply_to(
        message,
        f"📊 Bot Status\n"
        f"• Mode: {mode_str}\n"
        f"• yt-dlp: {ytdlp_ver}\n"
        f"• Users: {len(verified_users)} ဦး\n"
        f"• FFmpeg: {has_ffmpeg} | Deno: {has_deno} | Proxy: {proxy_status}\n"
        f"• Cookies: {cookie_status}",
    )


@bot.message_handler(commands=["ytcheck"])
def yt_diagnostic(message):
    if message.from_user.id not in OWNER_IDS:
        return
    status_msg = bot.reply_to(message, "🔍 YouTube ချိတ်ဆက်မှုကို စစ်ဆေးနေပါတယ်...")

    def run_check():
        # 1. Direct HTTP Status Check
        http_status = ""
        try:
            req = urllib.request.Request(
                "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                headers={"User-Agent": "Mozilla/5.0"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                http_status = f"HTTP {resp.status}"
        except urllib.error.HTTPError as e:
            http_status = f"HTTP {e.code} ({e.reason})"
        except Exception as e:
            http_status = f"Net Error: {str(e)[:80]}"

        # 2. yt-dlp Extract Check with full warnings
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
                "source_address": "0.0.0.0",
                "skip_download": True,
            }
            if cookie_path:
                opts["cookiefile"] = cookie_path
            if PROXY_URL:
                opts["proxy"] = PROXY_URL

            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info("https://www.youtube.com/watch?v=dQw4w9WgXcQ", download=False)
                ydl_result = f"✅ OK ({info.get('title', 'Video')[:40]})"
        except Exception as e:
            ydl_result = f"❌ {str(e).splitlines()[0][:150]}"
        finally:
            if os.path.exists(tmp_cookie):
                os.remove(tmp_cookie)

        warn_text = "\n".join(logger.warnings[:4]) if logger.warnings else "None"
        ytdlp_ver = getattr(yt_dlp.version, "__version__", "unknown")
        has_deno = "✅" if shutil.which("deno") else "❌"

        report = (
            f"🧪 YouTube Diagnostic\n"
            f"• yt-dlp: {ytdlp_ver} | Deno: {has_deno}\n"
            f"• Cookies: {len(cookie_lines)} ({cookie_src})\n"
            f"• Direct HTTP: {http_status}\n"
            f"• Extract: {ydl_result}\n\n"
            f"⚠️ Warnings:\n{warn_text[:600]}"
        )
        bot.edit_message_text(report, message.chat.id, status_msg.message_id, disable_web_page_preview=True)

    threading.Thread(target=run_check, daemon=True).start()


@bot.message_handler(commands=["start", "help"])
def send_welcome(message):
    if not is_user_allowed(message.from_user.id):
        send_force_sub_prompt(message.chat.id)
        return

    welcome_text = (
        "မင်္ဂလာပါ! 🎬🎵 All-in-One Downloader Bot မှ ကြိုဆိုပါတယ်။\n\n"
        "TikTok, Facebook, Instagram Reels နဲ့ YouTube Link တွေကို ပို့လိုက်ပါ။\n"
        "ကြိုက်ရာ **Video Quality** နဲ့ **Music Quality** ရွေးဒေါင်းနိုင်ပါတယ်။"
    )
    bot.reply_to(message, welcome_text, parse_mode="Markdown")


@bot.message_handler(func=lambda message: True)
def handle_link(message):
    if not is_user_allowed(message.from_user.id):
        send_force_sub_prompt(message.chat.id)
        return

    url = message.text.strip() if message.text else ""
    if not url.startswith(("http://", "https://")):
        bot.reply_to(message, "⚠️ မှန်ကန်တဲ့ Video Link (https://...) ပို့ပေးပါ။")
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
    chat_id = call.message.chat.id
    msg_id = call.message.message_id

    if call.data == "check_sub":
        if is_user_allowed(user_id):
            bot.answer_callback_query(call.id, "✅ အတည်ပြုပြီးပါပြီ!")
            bot.edit_message_text(
                "✅ အကောင့်ကို မှတ်ထားပြီးပါပြီ! နောက်တစ်ခါ ထပ် Join စရာမလိုတော့ပါဘူး။\n\n"
                "အခု Video Link တစ်ခုခု ပို့ပြီး စတင်ဒေါင်းနိုင်ပါပြီ။",
                chat_id,
                msg_id,
            )
        else:
            bot.answer_callback_query(call.id, "❌ Channel ကို အရင် Join ပေးပါဦး!", show_alert=True)
        return

    parts = call.data.split("|")

    if parts[0] == "menu" and len(parts) == 3:
        _, action, link_id = parts
        if link_id not in user_links:
            bot.answer_callback_query(call.id, "⚠️ Link သက်တမ်းကုန်သွားပါပြီ။", show_alert=True)
            bot.edit_message_text("⚠️ Link သက်တမ်းကုန်သွားလို့ Link ကို ပြန်ပို့ပေးပါ။", chat_id, msg_id)
            return

        bot.answer_callback_query(call.id)
        if action == "video":
            bot.edit_message_text(
                "🎬 **Video Quality** ရွေးချယ်ပါ (Telegram Limit: 50MB):",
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
        if not is_user_allowed(user_id):
            bot.answer_callback_query(call.id, "❌ Channel ကို အရင် Join ပါ!", show_alert=True)
            send_force_sub_prompt(chat_id)
            return

        _, mode, quality, link_id = parts
        url = user_links.get(link_id)
        if not url:
            bot.answer_callback_query(call.id, "⚠️ Link သက်တမ်းကုန်သွားပါပြီ။", show_alert=True)
            bot.edit_message_text("⚠️ Link သက်တမ်းကုန်သွားလို့ Link ကို ပြန်ပို့ပေးပါ။", chat_id, msg_id)
            return

        bot.answer_callback_query(call.id)
        label = f"MP3 ({quality}kbps)" if mode == "mp3" else f"Video ({quality}p)"
        bot.edit_message_text(f"⏳ {label} ကို ဒေါင်းလုဒ်ဆွဲနေပါတယ်... ခဏစောင့်ပါ။", chat_id, msg_id)

        threading.Thread(
            target=download_and_send,
            args=(chat_id, user_id, msg_id, url, mode, quality, link_id),
            daemon=True,
        ).start()


def build_ydl_opts(
    outtmpl: str,
    mode: str,
    quality: str,
    has_ffmpeg: bool,
    cookie_path: str | None,
    clients: list | None,
    logger: YtdlpLogger,
) -> dict:
    opts = {
        "outtmpl": outtmpl,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": False,
        "logger": logger,
        "geo_bypass": True,
        "source_address": "0.0.0.0",
    }

    if cookie_path:
        opts["cookiefile"] = cookie_path

    if PROXY_URL:
        opts["proxy"] = PROXY_URL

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
        else:
            opts["format"] = "bestaudio[ext=m4a]/bestaudio/best"
    else:
        if has_ffmpeg:
            opts["format"] = (
                f"bestvideo[height<={quality}][ext=mp4]+bestaudio[ext=m4a]/"
                f"bestvideo[height<={quality}]+bestaudio/"
                f"best[height<={quality}][ext=mp4]/best[height<={quality}]/best"
            )
            opts["merge_output_format"] = "mp4"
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


def download_and_send(chat_id: int, user_id: int, msg_id: int, url: str, mode: str, quality: str, link_id: str):
    file_prefix = f"{chat_id}_{link_id}_{uuid.uuid4().hex[:6]}_"
    outtmpl = os.path.join(DOWNLOAD_DIR, f"{file_prefix}%(id)s.%(ext)s")
    has_ffmpeg = shutil.which("ffmpeg") is not None
    cookie_lines, _ = load_cookie_lines()

    strategies = []
    if cookie_lines:
        strategies.append(("web+cookies", True, None))
        strategies.append(("mweb+cookies", True, ["mweb", "web"]))
    # Cookies မပါဘဲ android_vr client နဲ့ပါ Fallback စမ်းမယ်
    strategies.append(("android_vr", False, ["android_vr", "web"]))

    info = None
    file_path = None
    attempt_errors = []
    all_warnings = []

    try:
        for label, use_cookies, clients in strategies:
            logger = YtdlpLogger()
            try:
                cleanup_temp_files(file_prefix)
                cookie_path = None
                if use_cookies and cookie_lines:
                    cookie_path = write_temp_cookie_file(
                        os.path.join(DOWNLOAD_DIR, f"{file_prefix}cookies.txt"),
                        cookie_lines,
                    )

                ydl_opts = build_ydl_opts(outtmpl, mode, quality, has_ffmpeg, cookie_path, clients, logger)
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
                msg = "❌ YouTube က လက်ရှိ Server IP ကို ခဏကန့်သတ်ထားပါတယ် (HTTP 429)။"
            elif "sign in to confirm" in combined_lower or "not a bot" in combined_lower:
                msg = "❌ YouTube က Server IP ကို Bot စစ်နေလို့ ဒေါင်းမရဖြစ်နေပါတယ်။ Cookies အသစ်လဲပေးဖို့ လိုပါတယ်။"
            else:
                msg = "❌ ဒေါင်းလုဒ်ဆွဲမရပါ။ Link မှားနေတာ သို့မဟုတ် Private Video ဖြစ်နေနိုင်ပါတယ်။"

            if user_id in OWNER_IDS:
                warn_block = "\n".join(all_warnings[:3]) if all_warnings else "None"
                msg += f"\n\n🛠 Owner Debug (Cookies={len(cookie_lines)}):\n"
                msg += "\n".join(attempt_errors[:2])
                msg += f"\n\n⚠️ Warnings:\n{warn_block[:350]}"

            bot.edit_message_text(msg, chat_id, msg_id, disable_web_page_preview=True)
            return

        file_size_mb = os.path.getsize(file_path) / (1024 * 1024)
        if file_size_mb > 49.5:
            bot.edit_message_text(
                f"⚠️ ရွေးလိုက်တဲ့ Quality က {file_size_mb:.1f} MB ရှိနေလို့ Telegram က ပို့ခွင့်မပြုပါ (50MB အောက်သာ ရပါတယ်)။\n\n"
                "👉 Quality ပိုနိမ့်တာ ပြန်ရွေးဒေါင်းကြည့်ပါ။",
                chat_id,
                msg_id,
                reply_markup=build_video_quality_menu(link_id) if mode == "video" else build_audio_quality_menu(link_id),
            )
            return

        bot.edit_message_text(f"📤 ဖိုင်ပို့နေပါတယ် ({file_size_mb:.1f} MB)...", chat_id, msg_id)
        title = info.get("title", "Media") if info else "Media"
        uploader = info.get("uploader", "Unknown") if info else "Unknown"

        with open(file_path, "rb") as media_file:
            if mode == "mp3":
                bot.send_audio(
                    chat_id,
                    media_file,
                    title=title[:64],
                    performer=uploader[:64],
                    caption=f"🎵 {title[:100]} ({quality}kbps)",
                )
            else:
                bot.send_video(
                    chat_id,
                    media_file,
                    caption=f"🎬 {title[:100]} ({quality}p)",
                    supports_streaming=True,
                )

        bot.delete_message(chat_id, msg_id)

    except Exception as e:
        print(f"[Unexpected Error]: {e}")
        bot.edit_message_text("❌ ဖိုင်ပို့ရာတွင် အမှားဖြစ်သွားပါတယ်။ ပြန်စမ်းကြည့်ပါ။", chat_id, msg_id)
    finally:
        cleanup_temp_files(file_prefix)


class BotHTTPHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot is running!")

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


def register_webhook():
    time.sleep(2)
    webhook_url = f"{RENDER_URL}{WEBHOOK_PATH}"
    try:
        bot.set_webhook(url=webhook_url, drop_pending_updates=True)
        print(f"✅ Webhook ချိတ်ဆက်ပြီးပါပြီ: {RENDER_URL}/webhook/****")
    except Exception as e:
        print(f"❌ Webhook Error: {e}")


if __name__ == "__main__":
    port = int(os.getenv("PORT", 8080))
    if RENDER_URL:
        threading.Thread(target=register_webhook, daemon=True).start()
        print(f"🚀 Webhook Server စတင်နေပါပြီ (Port {port})...")
        ThreadingHTTPServer(("0.0.0.0", port), BotHTTPHandler).serve_forever()
    else:
        bot.remove_webhook()
        print("💻 Local Polling Mode စတင်နေပါပြီ...")
        bot.infinity_polling(skip_pending=True)
