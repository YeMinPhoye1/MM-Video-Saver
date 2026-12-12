import hashlib
import json
import os
import shutil
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import telebot
from telebot.apihelper import ApiTelegramException
from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup
import yt_dlp

# ================= Setting များ =================
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
RAW_CHANNEL_ID = os.getenv("CHANNEL_ID", "@MelodyScript")
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/MelodyScript")
RAW_OWNER_IDS = os.getenv("OWNER_IDS", "5573233402")
# Render က RENDER_EXTERNAL_URL ကို အလိုအလျောက် ပေးပါတယ်
RENDER_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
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
COOKIES_FILE = "cookies.txt"
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

COOKIES_ENV = os.getenv("COOKIES_TXT", "").strip()
if COOKIES_ENV:
    with open(COOKIES_FILE, "w", encoding="utf-8") as cf:
        cf.write(COOKIES_ENV)

users_lock = threading.Lock()
user_links = {}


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
    has_ffmpeg = "✅ ရှိပါတယ်" if shutil.which("ffmpeg") else "❌ မရှိသေးပါ"
    has_deno = "✅ ရှိပါတယ်" if shutil.which("deno") else "❌ မရှိသေးပါ"
    has_cookies = "✅ ရှိပါတယ်" if os.path.exists(COOKIES_FILE) else "❌ မရှိသေးပါ"
    bot.reply_to(
        message,
        f"📊 **Bot Status**\n"
        f"• Mode: `{mode_str}`\n"
        f"• အတည်ပြုပြီး User: **{len(verified_users)} ဦး**\n"
        f"• FFmpeg: {has_ffmpeg}\n"
        f"• Deno (YouTube JS): {has_deno}\n"
        f"• YouTube Cookies: {has_cookies}",
        parse_mode="Markdown",
    )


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


def build_ydl_opts(outtmpl: str, mode: str, quality: str, has_ffmpeg: bool, client_mode: str = "default") -> dict:
    # User-Agent ကို အတင်းမပြောင်းဘဲ yt-dlp ရဲ့ Default Header အတိုင်း သုံးမှ Player Response မှန်ကန်ပါမယ်
    opts = {
        "outtmpl": outtmpl,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "geo_bypass": True,
    }

    has_cookies = os.path.exists(COOKIES_FILE) and os.path.getsize(COOKIES_FILE) > 0
    if has_cookies:
        opts["cookiefile"] = COOKIES_FILE

    if client_mode == "android":
        opts["extractor_args"] = {
            "youtube": {
                "player_client": ["android", "web_safari"],
            }
        }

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

    info = None
    file_path = None
    last_error = None

    try:
        for client_mode in ("default", "android"):
            try:
                cleanup_temp_files(file_prefix)
                ydl_opts = build_ydl_opts(outtmpl, mode, quality, has_ffmpeg, client_mode=client_mode)
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(url, download=True)
                    downloads = info.get("requested_downloads")
                    if downloads and downloads[0].get("filepath"):
                        file_path = downloads[0]["filepath"]
                    else:
                        file_path = ydl.prepare_filename(info)

                if not file_path or not os.path.exists(file_path):
                    for fname in os.listdir(DOWNLOAD_DIR):
                        if fname.startswith(file_prefix) and not fname.endswith(".part"):
                            file_path = os.path.join(DOWNLOAD_DIR, fname)
                            break

                if file_path and os.path.exists(file_path):
                    last_error = None
                    break
            except Exception as e:
                last_error = e
                print(f"[Download Attempt mode={client_mode} Error]: {e}")

        if last_error or not file_path or not os.path.exists(file_path):
            err_str = str(last_error) if last_error else "File not found"
            err_lower = err_str.lower()

            if "sign in to confirm" in err_lower or "not a bot" in err_lower or "cookies" in err_lower:
                msg = (
                    "❌ YouTube က Cloud Server IP ကို Bot စစ်နေလို့ ဒေါင်းမရဖြစ်နေပါတယ်။\n"
                    "👉 Render Environment Variables ထဲမှာ COOKIES_TXT ထည့်ပေးလိုက်ရင် ချက်ချင်းရပါမယ်။"
                )
            else:
                msg = "❌ ဒေါင်းလုဒ်ဆွဲမရပါ။ Link မှားနေတာ သို့မဟုတ် Private Video ဖြစ်နေနိုင်ပါတယ်။"
                if user_id in OWNER_IDS:
                    msg += f"\n\n🛠 Owner Debug:\n{err_str[:250]}"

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


# --- Render Webhook + Health Check Server ---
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
        # Render ပေါ်မှာ Webhook Mode နဲ့ Run မယ် (Error 409 လုံးဝမတက်တော့ပါ)
        threading.Thread(target=register_webhook, daemon=True).start()
        print(f"🚀 Webhook Server စတင်နေပါပြီ (Port {port})...")
        ThreadingHTTPServer(("0.0.0.0", port), BotHTTPHandler).serve_forever()
    else:
        # ကိုယ့်ကွန်ပျူတာမှာ စမ်းရင် Polling Mode နဲ့ Run မယ်
        bot.remove_webhook()
        print("💻 Local Polling Mode စတင်နေပါပြီ...")
        bot.infinity_polling(skip_pending=True)
