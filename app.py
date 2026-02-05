# ========================= IMPORTS =========================
import os
import re
import json
import time
import asyncio
import threading
import logging
from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup, Bot
)
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, ContextTypes, filters
)
from telegram.error import RetryAfter, TimedOut, NetworkError

# ========================= CONFIG =========================
BOT_TOKEN = os.getenv("BOT_TOKEN")
LOG_CHANNEL_ID = -1003586285016
DATA_FILE = "bot_data.json"
RATE_DELAY = 1.5
OWNER_ID = 5360311781

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN missing")

logging.basicConfig(level=logging.INFO)
bot = Bot(BOT_TOKEN)

# ========================= DEFAULT DATA =========================
DEFAULT_DATA = {
    "admins": [OWNER_ID],
    "source": None,
    "dest": None,
    "button_enabled": True,
    "button_text": "🔔 Join Channel",
    "button_url": "https://t.me/yourchannel",
    "replace_words": {},
    "last_post_id": 0,
    "image_url": "https://files.catbox.moe/hn7kyr.jpg"
}

def load_data():
    if not os.path.exists(DATA_FILE):
        return DEFAULT_DATA.copy()
    return json.load(open(DATA_FILE, "r"))

def save_data():
    json.dump(config, open(DATA_FILE, "w"), indent=2)

config = load_data()

# ========================= GLOBAL STATE =========================
forwarding_active = False
topic_cache = {}

# ========================= TOPIC EMOJI MAP (#9) =========================
TOPIC_EMOJIS = {
    "math": "📘", "maths": "📘", "mathematics": "📘",
    "science": "🧪",
    "physics": "⚛️",
    "chemistry": "🧬",
    "biology": "🧫",
    "history": "🏛️",
    "geography": "🌍",
    "gk": "🌐", "general knowledge": "🌐",
    "english": "📖",
    "hindi": "✍️",
    "computer": "💻", "coding": "💻", "programming": "💻"
}

def apply_topic_emoji(topic: str) -> str:
    key = topic.lower()
    for k, emoji in TOPIC_EMOJIS.items():
        if k in key:
            return f"{emoji} {topic}"
    return f"📌 {topic}"

# ========================= PERMISSIONS =========================
def is_admin(uid):
    return uid in config["admins"]

def is_owner(uid):
    return uid == OWNER_ID

# ========================= UTILS =========================
def extract_post_id(link):
    m = re.search(r"/(\d+)$|/s/(\d+)$", link)
    return int(m.group(1) or m.group(2)) if m else 0

def process_caption(caption):
    topic = None
    if caption:
        for line in caption.splitlines():
            if line.lower().startswith("topic:"):
                raw = line.split(":", 1)[1].strip()
                topic = apply_topic_emoji(raw)
                break

        text = caption
        for old, new in config["replace_words"].items():
            text = re.sub(
                rf"\b{re.escape(old)}\b",
                new,
                text,
                flags=re.IGNORECASE
            )
        return topic, text
    return None, caption

async def safe_api(call, *args, **kwargs):
    for _ in range(5):
        try:
            return await call(*args, **kwargs)
        except RetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
        except (TimedOut, NetworkError):
            await asyncio.sleep(3)
    raise RuntimeError("Telegram API failed")

async def get_or_create_topic(chat_id, topic):
    key = (chat_id, topic.lower())
    if key in topic_cache:
        return topic_cache[key]
    forum = await bot.create_forum_topic(chat_id=chat_id, name=topic)
    topic_cache[key] = forum.message_thread_id
    return forum.message_thread_id

# ========================= UI PANEL =========================
def panel_caption():
    return (
        "🤖 **Smart Topic Forward Bot**\n\n"
        "• Topic from caption (`Topic:`)\n"
        "• Auto Emoji Topics\n"
        "• Resume after crash\n"
        "• Button ON / OFF\n\n"
        "👇 Configure below"
    )

def settings_keyboard(owner=False):
    rows = [
        [
            InlineKeyboardButton("📡 Source", callback_data="set_source"),
            InlineKeyboardButton("📺 Destination", callback_data="set_dest")
        ],
        [
            InlineKeyboardButton("🔘 Btn Text", callback_data="set_btn_text"),
            InlineKeyboardButton("🔗 Btn URL", callback_data="set_btn_url")
        ],
        [
            InlineKeyboardButton(
                "🔕 Button OFF" if config["button_enabled"] else "🔘 Button ON",
                callback_data="toggle_button"
            ),
            InlineKeyboardButton("✍ Replace", callback_data="set_replace")
        ],
        [
            InlineKeyboardButton("▶️ Start Fresh", callback_data="start_fresh"),
            InlineKeyboardButton("🔁 Resume", callback_data="resume")
        ],
        [InlineKeyboardButton("⏹ Stop", callback_data="stop")]
    ]

    if owner:
        rows += [
            [
                InlineKeyboardButton("➕ Add Admin", callback_data="add_admin"),
                InlineKeyboardButton("➖ Remove Admin", callback_data="remove_admin")
            ],
            [InlineKeyboardButton("👥 List Admins", callback_data="list_admins")]
        ]

    return InlineKeyboardMarkup(rows)

async def restore_panel(chat_id, context, uid):
    msg_id = context.user_data.get("panel_msg_id")
    if not msg_id:
        return
    await bot.edit_message_caption(
        chat_id=chat_id,
        message_id=msg_id,
        caption=panel_caption(),
        parse_mode="Markdown",
        reply_markup=settings_keyboard(is_owner(uid))
    )

# ========================= FORWARD LOGIC =========================
async def forward_post(post_id):
    source = int(config["source"])
    dest = int(config["dest"])

    log_msg = await safe_api(
        bot.forward_message,
        chat_id=LOG_CHANNEL_ID,
        from_chat_id=source,
        message_id=post_id
    )

    topic, caption = process_caption(log_msg.caption)

    thread_id = None
    if topic:
        thread_id = await get_or_create_topic(dest, topic)

    reply_markup = None
    if config["button_enabled"]:
        reply_markup = InlineKeyboardMarkup([
            [InlineKeyboardButton(config["button_text"], url=config["button_url"])]
        ])

    try:
        if log_msg.video:
            await safe_api(bot.send_video, dest, log_msg.video.file_id,
                           caption=caption, message_thread_id=thread_id,
                           reply_markup=reply_markup, supports_streaming=True)
        elif log_msg.document:
            await safe_api(bot.send_document, dest, log_msg.document.file_id,
                           caption=caption, message_thread_id=thread_id,
                           reply_markup=reply_markup)
        elif log_msg.photo:
            await safe_api(bot.send_photo, dest, log_msg.photo[-1].file_id,
                           caption=caption, message_thread_id=thread_id,
                           reply_markup=reply_markup)
        else:
            await safe_api(bot.send_message, dest, caption or "",
                           message_thread_id=thread_id,
                           reply_markup=reply_markup)
    finally:
        await safe_api(bot.delete_message, LOG_CHANNEL_ID, log_msg.message_id)

    config["last_post_id"] = post_id
    save_data()

def forward_range(start, end):
    global forwarding_active
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    forwarding_active = True

    for pid in range(start, end + 1):
        if not forwarding_active:
            break
        if pid <= config["last_post_id"]:
            continue
        try:
            loop.run_until_complete(forward_post(pid))
        except Exception as e:
            logging.error(f"FAILED {pid}: {e}")
        time.sleep(RATE_DELAY)

    forwarding_active = False

# ========================= HANDLERS =========================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_admin(uid):
        return await update.message.reply_text("❌ Access denied")

    msg = await update.message.reply_photo(
        photo=config["image_url"],
        caption=panel_caption(),
        parse_mode="Markdown",
        reply_markup=settings_keyboard(is_owner(uid))
    )
    context.user_data["panel_msg_id"] = msg.message_id

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    uid = q.from_user.id
    await q.answer()
    if not is_admin(uid):
        return

    step_map = {
        "set_source": "source",
        "set_dest": "dest",
        "set_btn_text": "btn_text",
        "set_btn_url": "btn_url",
        "set_replace": "replace",
        "add_admin": "add_admin",
        "remove_admin": "remove_admin"
    }

    if q.data == "toggle_button":
        config["button_enabled"] = not config["button_enabled"]
        save_data()
        return await restore_panel(q.message.chat_id, context, uid)

    if q.data in step_map:
        if q.data in ["add_admin", "remove_admin"] and not is_owner(uid):
            return
        context.user_data["step"] = step_map[q.data]
        return await q.edit_message_caption("✍ Send value:")

    if q.data == "list_admins":
        return await q.edit_message_caption(
            "👥 Admins:\n" + "\n".join(map(str, config["admins"]))
        )

    if q.data == "start_fresh":
        config["last_post_id"] = 0
        save_data()
        context.user_data["step"] = "start_range"
        return await q.edit_message_caption("▶️ Start Fresh\n\nSend START post link:")

    if q.data == "resume":
        context.user_data["step"] = "start_range"
        return await q.edit_message_caption("🔁 Resume\n\nSend START post link:")

    if q.data == "stop":
        global forwarding_active
        forwarding_active = False
        return await restore_panel(q.message.chat_id, context, uid)

async def message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_admin(uid):
        return

    step = context.user_data.get("step")
    if not step:
        return

    txt = update.message.text.strip()

    if step == "add_admin":
        aid = int(txt)
        if aid not in config["admins"]:
            config["admins"].append(aid)

    elif step == "remove_admin":
        rid = int(txt)
        if rid != OWNER_ID and rid in config["admins"]:
            config["admins"].remove(rid)

    elif step == "source":
        config["source"] = txt

    elif step == "dest":
        config["dest"] = txt

    elif step == "btn_text":
        config["button_text"] = txt

    elif step == "btn_url":
        config["button_url"] = txt

    elif step == "replace":
        config["replace_words"].clear()
        for line in txt.splitlines():
            if "=" in line:
                a, b = line.split("=", 1)
                config["replace_words"][a.strip()] = b.strip()

    elif step == "start_range":
        context.user_data["start"] = extract_post_id(txt)
        context.user_data["step"] = "end_range"
        return await update.message.reply_text("🔚 End post link:")

    elif step == "end_range":
        start = context.user_data["start"]
        end = extract_post_id(txt)
        threading.Thread(target=forward_range, args=(start, end), daemon=True).start()

    save_data()
    context.user_data["step"] = None
    await restore_panel(update.effective_chat.id, context, uid)

# ========================= MAIN =========================
def main():
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, message_handler))
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
