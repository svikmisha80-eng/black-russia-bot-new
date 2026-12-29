import os
import logging
import sqlite3
from datetime import datetime
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes

TOKEN = os.getenv("BOT_TOKEN")
CHANNEL = os.getenv("CHANNEL", "@BlackRussiaStars")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
REF_REWARD = int(os.getenv("REF_REWARD", "5"))
MILESTONE_INVITES = 25
MILESTONE_REWARD = 15
DB_PATH = os.getenv("DB_PATH", "stars.db")

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY, username TEXT, balance INTEGER NOT NULL DEFAULT 0,
        invited INTEGER NOT NULL DEFAULT 0, referrer INTEGER, joined_at TEXT
    )""")
    try:
        conn.execute("ALTER TABLE users ADD COLUMN rewarded INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass
    conn.commit()
    return conn

def claim_referral(conn, user_id):
    row = conn.execute("SELECT referrer, rewarded FROM users WHERE user_id=?", (user_id,)).fetchone()
    if row and row[0] and not row[1]:
        conn.execute("UPDATE users SET invited=invited+1, balance=balance+? WHERE user_id=?", (REF_REWARD, row[0]))
        conn.execute("UPDATE users SET rewarded=1 WHERE user_id=?", (user_id,))
        invited = conn.execute("SELECT invited FROM users WHERE user_id=?", (row[0],)).fetchone()[0]
        if invited == MILESTONE_INVITES:
            conn.execute("UPDATE users SET balance=balance+? WHERE user_id=?", (MILESTONE_REWARD, row[0]))
        conn.commit()

def ensure_user(user):
    conn = db()
    row = conn.execute("SELECT user_id FROM users WHERE user_id=?", (user.id,)).fetchone()
    if not row:
        conn.execute("INSERT INTO users(user_id, username, joined_at) VALUES(?,?,?)",
                     (user.id, user.username or user.full_name, datetime.utcnow().isoformat()))
        conn.commit()
    else:
        conn.execute("UPDATE users SET username=? WHERE user_id=?", (user.username or user.full_name, user.id))
        conn.commit()
    conn.close()

async def subscribed(context, user_id):
    try:
        member = await context.bot.get_chat_member(CHANNEL, user_id)
        return member.status in ("member", "administrator", "creator")
    except Exception:
        return False

def menu():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("👤 Профиль", callback_data="profile"),
         InlineKeyboardButton("🔗 Пригласить", callback_data="ref")],
        [InlineKeyboardButton("🏆 Рейтинг", callback_data="rating"),
         InlineKeyboardButton("💸 Вывод награды", callback_data="withdraw")],
        [InlineKeyboardButton("📢 Наш канал", url=f"https://t.me/{CHANNEL.lstrip('@')}")]
    ])

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    ensure_user(user)
    conn = db()
    if context.args and context.args[0].startswith("ref"):
        try:
            referrer = int(context.args[0][3:])
            existing = conn.execute("SELECT referrer FROM users WHERE user_id=?", (user.id,)).fetchone()
            if referrer != user.id and existing and existing[0] is None:
                ref_exists = conn.execute("SELECT user_id FROM users WHERE user_id=?", (referrer,)).fetchone()
                if ref_exists:
                    conn.execute("UPDATE users SET referrer=? WHERE user_id=?", (referrer, user.id))
                    conn.commit()
        except (ValueError, IndexError):
            pass
    conn.close()
    if not await subscribed(context, user.id):
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("📢 Подписаться на канал", url=f"https://t.me/{CHANNEL.lstrip('@')}")],
            [InlineKeyboardButton("✅ Проверить подписку", callback_data="check_sub")]
        ])
        await update.message.reply_text(
            "⭐ Добро пожаловать в Black Russia Stars!\n\nПодпишись на канал, чтобы пользоваться ботом.",
            reply_markup=keyboard)
        return
    await update.message.reply_text("⭐ Black Russia Stars\nЗарабатывай награды, приглашая друзей!", reply_markup=menu())

async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    user = q.from_user
    ensure_user(user)
    if q.data == "check_sub":
        if await subscribed(context, user.id):
            conn = db()
            claim_referral(conn, user.id)
            conn.close()
            await q.edit_message_text("✅ Подписка подтверждена! Награда пригласившему начислена (если ты пришёл по ссылке). Открой /start", reply_markup=menu())
        else:
            await q.answer("Подпишись на канал и нажми ещё раз.", show_alert=True)
        return
    if not await subscribed(context, user.id):
        await q.answer("Сначала подпишись на канал.", show_alert=True)
        return
    conn = db()
    row = conn.execute("SELECT balance, invited FROM users WHERE user_id=?", (user.id,)).fetchone()
    if q.data == "profile":
        await q.message.reply_text(f"👤 Профиль Black Russia Stars\n\n🆔 ID: {user.id}\n👤 Ник: @{user.username or 'не задан'}\n⭐ Баланс: {row[0]}\n👥 Приглашено: {row[1]}")
    elif q.data == "ref":
        link = f"https://t.me/{context.bot.username}?start=ref{user.id}"
        await q.message.reply_text(f"🔗 Твоя реферальная ссылка:\\n{link}\\n\\n⭐ За каждого нового пользователя начисляется {REF_REWARD} звёзд.\\n🎁 Бонус: за 25 приглашённых — ещё {MILESTONE_REWARD} звёзд.")
    elif q.data == "rating":
        top = conn.execute("SELECT username, invited FROM users ORDER BY invited DESC LIMIT 10").fetchall()
        text = "🏆 ТОП приглашений\n\n" + "\n".join(f"{i+1}. {name or 'User'} — {count}" for i, (name, count) in enumerate(top))
        await q.message.reply_text(text)
    elif q.data == "withdraw":
        await q.message.reply_text("💸 Для вывода награды напиши администратору и укажи тип награды (Telegram Stars или Black Coin), сумму и реквизиты. Автоматический вывод подключим отдельно.")
        if ADMIN_ID:
            await context.bot.send_message(ADMIN_ID, f"Пользователь {user.id} запросил инструкцию по выводу.")
    conn.close()

async def post_init(app):
    me = await app.bot.get_me()
    log.info("Black Russia Stars started as @%s", me.username)

def main():
    if not TOKEN:
        raise RuntimeError("Set BOT_TOKEN in Railway Variables")
    app = Application.builder().token(TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(callbacks))
    app.run_polling()

if __name__ == "__main__":
    main()
