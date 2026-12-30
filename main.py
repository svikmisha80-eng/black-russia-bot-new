import os
import re
import logging
import requests
from bs4 import BeautifulSoup
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes

TOKEN = os.getenv("BOT_TOKEN")
CHANNEL = os.getenv("CHANNEL", "@promo_blackru")
ONLINE_URL = ONLINE_URL = "http://api.blackrussia.online/servers.json"

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

def fetch_servers():
    url = url = "http://api.blackrussia.online/servers.json"

    response = requests.get(
        url,
        timeout=30,
        headers={"User-Agent": "Mozilla/5.0"}
    )
    response.raise_for_status()
    data = response.json()

    found = []
    seen = set()

    def scan(obj):
        if isinstance(obj, dict):
            name = obj.get("name")
            online = obj.get("online")
            capacity = obj.get("maxplayers")

            if name is not None and online is not None and capacity is not None:
                try:
                    online = int(online)
                    capacity = int(capacity)

                    if capacity > 0 and 0 <= online <= capacity:
                        key = str(name).strip().lower()

                        if key and key not in seen:
                            seen.add(key)
                            found.append((str(name).strip(), online, capacity))
                except (ValueError, TypeError):
                    pass

            for value in obj.values():
                scan(value)

        elif isinstance(obj, list):
            for item in obj:
                scan(item)

    scan(data)

    if len(found) < 10:
        raise RuntimeError(
            f"API вернул только {len(found)} серверов"
        )

    return found

def menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🌐 Онлайн серверов", callback_data="online")],
        [InlineKeyboardButton("🔄 Обновить", callback_data="online"),
         InlineKeyboardButton("🏆 Топ", callback_data="top")],
        [InlineKeyboardButton("ℹ️ Помощь", callback_data="help")]
    ])

async def is_subscribed(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return False
    try:
        member = await context.bot.get_chat_member(CHANNEL, user.id)
        return member.status in ("member", "administrator", "creator")
    except Exception:
        log.exception("Subscription check failed")
        return False

async def subscription_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 Подписаться", url=f"https://t.me/{CHANNEL.lstrip('@')}")],
        [InlineKeyboardButton("✅ Проверить подписку", callback_data="check")]
    ])
    msg = "Чтобы пользоваться ботом, подпишись на канал и нажми «Проверить подписку»."
    await update.effective_message.reply_text(msg, reply_markup=kb)

async def require_sub(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await is_subscribed(update, context):
        return True
    await subscription_message(update, context)
    return False

def format_servers(servers, limit=94):
    lines = ["<b>🟢 BLACK RUSSIA — ОНЛАЙН</b>", ""]
    for i, (name, online, cap) in enumerate(servers[:limit], 1):
        lines.append(f"{i}. {name} — <b>{online:,}</b>/{cap:,}".replace(",", " "))
    lines += ["", f"<i>Показано: {min(len(servers), limit)} из {len(servers)} найденных</i>",
              "<i>Источник: LiveGG; возможна задержка обновления.</i>"]
    return "\n".join(lines)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await require_sub(update, context):
        await update.effective_message.reply_text(
            "Привет! Я показываю онлайн серверов Black Russia.", reply_markup=menu())

async def online(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await require_sub(update, context):
        return
    msg = await update.effective_message.reply_text("⏳ Загружаю онлайн…")
    try:
        servers = fetch_servers()
        await msg.edit_text(format_servers(servers), parse_mode=ParseMode.HTML, reply_markup=menu())
    except Exception:
        log.exception("Online fetch failed")
        await msg.edit_text("Не удалось получить достоверный онлайн из LiveGG. Попробуй позже.",
                            reply_markup=menu())

async def top(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await require_sub(update, context):
        return
    try:
        servers = sorted(fetch_servers(), key=lambda x: x[1], reverse=True)[:10]
        body = "<b>🏆 ТОП-10 ПО ОНЛАЙНУ</b>\n\n" + "\n".join(
            f"{i}. {n} — <b>{o:,}</b>/{c:,}".replace(",", " ")
            for i, (n, o, c) in enumerate(servers, 1))
        await update.effective_message.reply_text(body, parse_mode=ParseMode.HTML, reply_markup=menu())
    except Exception:
        await update.effective_message.reply_text("Не удалось получить онлайн из LiveGG.", reply_markup=menu())

async def check_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await is_subscribed(update, context):
        await update.effective_message.reply_text("✅ Подписка подтверждена!", reply_markup=menu())
    else:
        await subscription_message(update, context)

async def publish_games(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    try:
        member = await context.bot.get_chat_member(CHANNEL, user.id)
        if member.status not in ("administrator", "creator"):
            await update.effective_message.reply_text("⛔ Команда доступна только администраторам канала.")
            return
        bot_member = await context.bot.get_chat_member(CHANNEL, context.bot.id)
        if bot_member.status not in ("administrator", "creator"):
            await update.effective_message.reply_text("⛔ Сначала назначь бота администратором канала с правом публиковать сообщения.")
            return
        text = (
            "<b>🎰 НОВИНКА В EMPIRE SWAROVSKI!</b>\\n\\n"
            "В игру добавлены казино-игры:\\n"
            "🎲 <b>Кости</b> — играй с другими участниками и забирай банк!\\n"
            "🎡 <b>Рулетка</b> — делай ставку и проверяй удачу!\\n"
            "🚀 <b>Ракетка</b> — следи за ростом множителя и успей забрать выигрыш до падения!\\n\\n"
            "💰 Испытай удачу, зарабатывай и развивай свою империю!\\n\\n"
            "👇 <b>ЖМИ НА КНОПКУ И ЗАХОДИ В ИГРУ!</b>"
        )
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🎮 ИГРАТЬ", url="https://t.me/BlackfarmBR_bot?startapp")]
        ])
        await context.bot.send_message(
            chat_id=CHANNEL,
            text=text,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
            disable_web_page_preview=True
        )
        await update.effective_message.reply_text("✅ Объявление опубликовано в канале " + CHANNEL)
    except Exception:
        log.exception("Game announcement publish failed")
        await update.effective_message.reply_text(
            "❌ Не удалось опубликовать. Проверь, что бот добавлен администратором канала и имеет право публиковать сообщения."
        )

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "/start — меню\n/online — онлайн серверов\n/top — топ серверов\n/check — проверить подписку\\n/publish_games — опубликовать анонс казино (для администраторов канала)",
        reply_markup=menu())

async def buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "check":
        if await is_subscribed(update, context):
            await q.message.reply_text("✅ Подписка подтверждена!", reply_markup=menu())
        else:
            await q.message.reply_text("Подписка пока не найдена. Проверь, что бот — администратор канала.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("📢 Подписаться", url=f"https://t.me/{CHANNEL.lstrip('@')}")],
                    [InlineKeyboardButton("✅ Проверить подписку", callback_data="check")]]))
    elif q.data == "online":
        if await is_subscribed(update, context):
            msg = await q.message.reply_text("⏳ Загружаю онлайн…")
            try:
                await msg.edit_text(format_servers(fetch_servers()), parse_mode=ParseMode.HTML, reply_markup=menu())
            except Exception:
                await msg.edit_text("Не удалось получить достоверный онлайн из LiveGG.", reply_markup=menu())
        else:
            await q.message.reply_text("Сначала подпишись на канал и нажми «Проверить подписку».")
    elif q.data == "top":
        if await is_subscribed(update, context):
            try:
                servers = sorted(fetch_servers(), key=lambda x: x[1], reverse=True)[:10]
                body = "<b>🏆 ТОП-10 ПО ОНЛАЙНУ</b>\n\n" + "\n".join(
                    f"{i}. {n} — <b>{o}</b>/{c}" for i, (n, o, c) in enumerate(servers, 1))
                await q.message.reply_text(body, parse_mode=ParseMode.HTML, reply_markup=menu())
            except Exception:
                await q.message.reply_text("Не удалось получить онлайн из LiveGG.", reply_markup=menu())
        else:
            await q.message.reply_text("Сначала подпишись на канал.")
    elif q.data == "help":
        await q.message.reply_text("/start /online /top /check", reply_markup=menu())

def main():
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN в переменных Railway")
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("online", online))
    app.add_handler(CommandHandler("top", top))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("check", check_cmd))
    app.add_handler(CommandHandler("publish_games", publish_games))
    app.add_handler(CallbackQueryHandler(buttons))
    app.run_polling()

if __name__ == "__main__":
    main()
