import json
import os
import shutil
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer

import telebot
from telebot.apihelper import ApiTelegramException
from telebot.types import InlineKeyboardButton, InlineKeyboardMarkup
import yt_dlp

# ================= ပြင်ဆင်ရမည့် နေရာ =================
# Cloud ပေါ်တင်ရင် Environment Variables ကနေ အလိုအလျောက် ဖတ်ပါမယ်
# ကွန်ပျူတာမှာ စမ်းမယ်ဆိုရင် ဒုတိယနေရာက စာသားတွေကို ကိုယ့်ဟာနဲ့ အစားထိုးပါ
BOT_TOKEN = os.getenv("BOT_TOKEN", "9164621466:AAEDCjTtUFShapXYkH7mhfwoeslXOK9dNR0")
RAW_CHANNEL_ID = os.getenv("CHANNEL_ID", "@MelodyScript")
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/MelodyScript")

# Owner ID ထည့်ရန် (တစ်ယောက်ထက်ပိုရင် ကော်မာခံထည့်နိုင်ပါတယ် ဥပမာ "12345,67890")
# ကိုယ့် ID မသိသေးရင် Bot ကို Run ပြီး /myid လို့ ပို့ကြည့်ပါ
RAW_OWNER_IDS = os.getenv("OWNER_IDS", "5573233402")
# =====================================================

# Private Channel ID (-100...) ဆိုရင် int ပြောင်းမယ်
try:
    CHANNEL_ID = int(RAW_CHANNEL_ID)
except ValueError:
    CHANNEL_ID = RAW_CHANNEL_ID

OWNER_IDS = {int(x.strip()) for x in RAW_OWNER_IDS.split(",") if x.strip().isdigit()}

bot = telebot.TeleBot(BOT_TOKEN)

DOWNLOAD_DIR = "downloads"
USERS_FILE = "verified_users.json"
os.makedirs(DOWNLOAD_DIR, exist_ok=True)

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
    """Owner ဖြစ်ရင်၊ ဒါမှမဟုတ် တစ်ခါ Join ပြီးသားဆိုရင် ချက်ချင်းခွင့်ပြုမယ်"""
    if user_id in OWNER_IDS:
        return True

    if user_id in verified_users:
        return True

    try:
        member = bot.get_chat_member(CHANNEL_ID, user_id)
        if member.status in ("member", "administrator", "creator"):
            save_verified_user(user_id)
            return True
        return False
    except ApiTelegramException as e:
        print(f"[Channel Check Error] Bot ကို Channel မှာ Admin ခန့်ထား/CHANNEL_ID စစ်ပါ: {e}")
        return False


def send_force_sub_prompt(chat_id: int):
    markup = InlineKeyboardMarkup()
    markup.add(InlineKeyboardButton("📢 Channel Join ရန်", url=CHANNEL_URL))
    markup.add(InlineKeyboardButton("✅ Join ပြီးပါပြီ (ပြန်စစ်ရန်)", callback_data="check_sub"))
    bot.send_message(
        chat_id,
        "⚠️ ဒီ Bot ကို အသုံးပြုဖို့ ကျွန်တော်တို့ရဲ့ Channel ကို တစ်ကြိမ် Join ထားပေးဖို့ လိုအပ်ပါတယ်။\n\n"
        "Join ပြီးရင် အောက်က **Join ပြီးပါပြီ** ခလုတ်ကို နှိပ်ပါ (တစ်ခါအတည်ပြုပြီးရင် နောက်ထပ်မမေးတော့ပါဘူး)။",
        reply_markup=markup,
        parse_mode="Markdown",
    )


@bot.message_handler(commands=["myid"])
def send_my_id(message):
    bot.reply_to(message, f"🆔 သင့် Telegram User ID: `{message.from_user.id}`", parse_mode="Markdown")


@bot.message_handler(commands=["stats"])
def send_stats(message):
    if message.from_user.id not in OWNER_IDS:
        return
    bot.reply_to(message, f"📊 အတည်ပြုပြီးသား User စုစုပေါင်း: **{len(verified_users)} ဦး**", parse_mode="Markdown")


@bot.message_handler(commands=["start", "help"])
def send_welcome(message):
    if not is_user_allowed(message.from_user.id):
        send_force_sub_prompt(message.chat.id)
        return

    welcome_text = (
        "မင်္ဂလာပါ! 🎬🎵 All-in-One Downloader Bot မှ ကြိုဆိုပါတယ်။\n\n"
        "TikTok, Facebook, Instagram Reels နဲ့ YouTube Link တွေကို ပို့လိုက်ပါ။\n"
        "**Video (MP4)** ဒါမှမဟုတ် **Audio (MP3)** ကြိုက်ရာ ရွေးဒေါင်းနိုင်ပါတယ်။"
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

    markup = InlineKeyboardMarkup(row_width=2)
    markup.add(
        InlineKeyboardButton("🎬 Video (MP4)", callback_data=f"dl|video|{link_id}"),
        InlineKeyboardButton("🎵 Audio (MP3)", callback_data=f"dl|mp3|{link_id}"),
    )
    bot.reply_to(message, "📥 ဘယ် Format နဲ့ ဒေါင်းချင်ပါသလဲ?", reply_markup=markup)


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
                "အခု TikTok, Facebook, Instagram, YouTube Link တစ်ခုခု ပို့ပြီး စတင်ဒေါင်းနိုင်ပါပြီ။",
                chat_id,
                msg_id,
            )
        else:
            bot.answer_callback_query(call.id, "❌ Channel ကို အရင် Join ပေးပါဦး!", show_alert=True)
        return

    if call.data.startswith("dl|"):
        if not is_user_allowed(user_id):
            bot.answer_callback_query(call.id, "❌ Channel ကို အရင် Join ပါ!", show_alert=True)
            send_force_sub_prompt(chat_id)
            return

        _, mode, link_id = call.data.split("|")
        url = user_links.get(link_id)

        if not url:
            bot.answer_callback_query(call.id, "⚠️ Link သက်တမ်းကုန်သွားပါပြီ။", show_alert=True)
            bot.edit_message_text("⚠️ Link သက်တမ်းကုန်သွားလို့ Link ကို ပြန်ပို့ပေးပါ။", chat_id, msg_id)
            return

        bot.answer_callback_query(call.id)
        label = "MP3 အသံဖိုင်" if mode == "mp3" else "MP4 ဗီဒီယို"
        bot.edit_message_text(f"⏳ {label} ကို ဒေါင်းလုဒ်ဆွဲနေပါတယ်... ခဏစောင့်ပါ။", chat_id, msg_id)

        download_and_send(chat_id, msg_id, url, mode, link_id)


def download_and_send(chat_id: int, msg_id: int, url: str, mode: str, link_id: str):
    file_path = None
    outtmpl = os.path.join(DOWNLOAD_DIR, f"{chat_id}_{link_id}_%(id)s.%(ext)s")
    has_ffmpeg = shutil.which("ffmpeg") is not None

    if mode == "mp3":
        if has_ffmpeg:
            ydl_opts = {
                "format": "bestaudio/best",
                "outtmpl": outtmpl,
                "noplaylist": True,
                "quiet": True,
                "no_warnings": True,
                "postprocessors": [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": "192",
                    }
                ],
            }
        else:
            ydl_opts = {
                "format": "bestaudio[ext=m4a]/bestaudio",
                "outtmpl": outtmpl,
                "noplaylist": True,
                "quiet": True,
                "no_warnings": True,
            }
    else:
        ydl_opts = {
            "format": "best[ext=mp4][filesize<48M]/best[ext=mp4]/best",
            "outtmpl": outtmpl,
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
        }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            downloads = info.get("requested_downloads")
            if downloads and downloads[0].get("filepath"):
                file_path = downloads[0]["filepath"]
            else:
                file_path = ydl.prepare_filename(info)
                if mode == "mp3" and has_ffmpeg:
                    file_path = os.path.splitext(file_path)[0] + ".mp3"

        if not file_path or not os.path.exists(file_path):
            bot.edit_message_text("❌ ဖိုင်ရှာမတွေ့ပါ။ Link ကို ပြန်စစ်ပေးပါ။", chat_id, msg_id)
            return

        file_size_mb = os.path.getsize(file_path) / (1024 * 1024)
        if file_size_mb > 50:
            bot.edit_message_text(
                f"⚠️ ဖိုင်ဆိုဒ်က {file_size_mb:.1f} MB ရှိနေလို့ Telegram က ပို့ခွင့်မပြုပါ (50MB အောက်သာ ရပါတယ်)။",
                chat_id,
                msg_id,
            )
            return

        bot.edit_message_text("📤 ဖိုင်ပို့နေပါတယ်...", chat_id, msg_id)
        title = info.get("title", "Media")

        with open(file_path, "rb") as media_file:
            if mode == "mp3":
                bot.send_audio(
                    chat_id,
                    media_file,
                    title=title[:64],
                    performer=info.get("uploader", "Unknown")[:64],
                    caption=f"🎵 {title[:100]}",
                )
            else:
                bot.send_video(
                    chat_id,
                    media_file,
                    caption=f"🎬 {title[:100]}",
                )

        bot.delete_message(chat_id, msg_id)

    except Exception as e:
        print(f"[Download Error]: {e}")
        bot.edit_message_text(
            "❌ ဒေါင်းလုဒ်ဆွဲမရပါ။ Link မှားနေတာ သို့မဟုတ် Private Video ဖြစ်နေနိုင်ပါတယ်။",
            chat_id,
            msg_id,
        )
    finally:
        if file_path and os.path.exists(file_path):
            os.remove(file_path)


# --- Render / Koyeb Free Tier အတွက် Keep-Alive Web Server ---
class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Bot is running!")

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, format, *args):
        return  # Console log မရှုပ်အောင် ပိတ်ထားမယ်


def start_health_server():
    port = int(os.getenv("PORT", 8080))
    server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
    server.serve_forever()


if __name__ == "__main__":
    threading.Thread(target=start_health_server, daemon=True).start()
    print("Bot စတင်အလုပ်လုပ်နေပါပြီ (24/7 Ready)...")
    bot.infinity_polling(skip_pending=True)