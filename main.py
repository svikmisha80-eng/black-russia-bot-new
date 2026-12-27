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
ONLINE_URL = "https://livegg.io/mobile/black-russia/live/"

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

def fetch_servers():
    response = requests.get(ONLINE_URL, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    text = soup.get_text(" ", strip=True)
    # This parser is best-effort: it only reports values actually present in the page.
    pattern = re.compile(r"([A-Za-zА-Яа-яЁё0-9 _.-]{2,40}?)\s+(\d{1,5})\s*/\s*(\d{1,5})")
    found = []
    seen = set()
    for name, online, capacity in pattern.findall(text):
        online, capacity = int(online), int(capacity)
        name = " ".join(name.split()).strip(" -|:")
        if not name or capacity <= 0 or online > capacity:
            continue
        key = (name.lower(), online, capacity)
        if key not in seen:
            seen.add(key)
            found.append((name, online, capacity))
    if len(found) < 10:
        raise RuntimeError("Источник не вернул распознаваемый список серверов")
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
    except Exception as e:
        log.warning("Subscription check failed: %s", e)
        return False

async def subscription_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 Подписаться", url=f"https://t.me/{CHANNEL.lstrip('@')}")],
        [InlineKeyboardButton("✅ Проверить подписку", callback_data="check")]
    ])
    msg = "Чтобы пользоваться ботом, подпишись на канал и нажми «Проверить подписку»."
    if update.callback_query:
        await update.callback_query.message.reply_text(msg, reply_markup=kb)
    elif update.effective_message:
        await update.effective_message.reply_text(msg, reply_markup=kb)

async def require_sub(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await is_subscribed(update, context):
        return True
    await subscription_message(update, context)
    return False

def format_servers(servers, limit=30):
    lines = ["<b>🟢 BLACK RUSSIA — ОНЛАЙН</b>", ""]
    for i, (name, online, cap) in enumerate(servers[:limit], 1):
        lines.append(f"{i}. {name} — <b>{online:,}</b>/{cap:,}".replace(",", " "))
    lines.append("")
    lines.append(f"<i>Показано: {min(len(servers), limit)} из {len(servers)} найденных</i>")
    lines.append("<i>Данные берутся со стороннего источника и могут обновляться с задержкой.</i>")
    return "\n".join(lines)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await require_sub(update, context):
        return
    await update.effective_message.reply_text(
        "Привет! Я показываю онлайн серверов Black Russia.",
        reply_markup=menu()
    )

async def online(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await require_sub(update, context):
        return
    msg = await update.effective_message.reply_text("⏳ Загружаю онлайн…")
    try:
        servers = fetch_servers()
        await msg.edit_text(format_servers(servers), parse_mode=ParseMode.HTML, reply_markup=menu())
    except Exception as e:
        log.exception("Online fetch failed")
        await msg.edit_text("Не удалось получить достоверный онлайн из источника. Попробуй позже.\n"
                            "Я не буду показывать выдуманные цифры.", reply_markup=menu())

async def top(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await require_sub(update, context):
        return
    try:
        servers = sorted(fetch_servers(), key=lambda x: x[1], reverse=True)[:10]
        text = "<b>🏆 ТОП-10 ПО ОНЛАЙНУ</b>\n\n" + "\n".join(
            f"{i}. {n} — <b>{o:,}</b>/{c:,}".replace(",", " ")
            for i, (n, o, c) in enumerate(servers, 1)
        )
        await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=menu())
    except Exception:
        await update.effective_message.reply_text("Не удалось получить онлайн из источника.", reply_markup=menu())

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "/start — меню\n/online — онлайн серверов\n/top — топ серверов\n/check — проверить подписку",
        reply_markup=menu()
    )

async def check_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await is_subscribed(update, context):
        await update.effective_message.reply_text("✅ Подписка подтверждена!", reply_markup=menu())
    else:
        await subscription_message(update, context)

async def buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "check":
        if await is_subscribed(update, context):
            await q.message.reply_text("✅ Подписка подтверждена!", reply_markup=menu())
        else:
            await subscription_message(update, context)
    elif q.data == "online":
        if await require_sub(update, context):
            await online_from_callback(q, context)
    elif q.data == "top":
        if await require_sub(update, context):
            try:
                servers = sorted(fetch_servers(), key=lambda x: x[1], reverse=True)[:10]
                body = "<b>🏆 ТОП-10 ПО ОНЛАЙНУ</b>\n\n" + "\n".join(
                    f"{i}. {n} — <b>{o}</b>/{c}" for i, (n, o, c) in enumerate(servers, 1))
                await q.message.reply_text(body, parse_mode=ParseMode.HTML, reply_markup=menu())
            except Exception:
                await q.message.reply_text("Не удалось получить онлайн из источника.", reply_markup=menu())
    elif q.data == "help":
        await q.message.reply_text("/start /online /top /check", reply_markup=menu())

async def online_from_callback(q, context):
    msg = await q.message.reply_text("⏳ Загружаю онлайн…")
    try:
        servers = fetch_servers()
        await msg.edit_text(format_servers(servers), parse_mode=ParseMode.HTML, reply_markup=menu())
    except Exception:
        await msg.edit_text("Не удалось получить достоверный онлайн из источника. Цифры не выдумываю.",
                            reply_markup=menu())

def main():
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN в переменных Railway")
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("online", online))
    app.add_handler(CommandHandler("top", top))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("check", check_cmd))
    app.add_handler(CallbackQueryHandler(buttons))
    app.run_polling()

if __name__ == "__main__":
    main()
