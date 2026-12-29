import os
import logging
import sqlite3
from datetime import datetime
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, ContextTypes, filters

TOKEN = os.getenv("BOT_TOKEN")
CHANNEL = os.getenv("CHANNEL", "@BlackRussiaStars")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
REFERRALS_PER_STAR = 2
REFERRAL_STAR_REWARD = 1
DB_PATH = os.getenv("DB_PATH", "stars.db")

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("""CREATE TABLE IF NOT EXISTS giveaways (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, prize TEXT NOT NULL, winners INTEGER NOT NULL, channel TEXT NOT NULL, created_at TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS giveaway_channels (giveaway_id INTEGER NOT NULL, channel TEXT NOT NULL, UNIQUE(giveaway_id, channel))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS giveaway_entries (giveaway_id INTEGER NOT NULL, user_id INTEGER NOT NULL, UNIQUE(giveaway_id, user_id))""")

# Giveaway feature: admin setup, sponsor channel membership checks, participant registry
    conn.execute("""CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY, username TEXT, balance INTEGER NOT NULL DEFAULT 0,
        invited INTEGER NOT NULL DEFAULT 0, referrer INTEGER, joined_at TEXT
    )""")
    # Migration: track whether a referral was credited only after subscription.
    columns = {row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
    if "referral_rewarded" not in columns:
        conn.execute("ALTER TABLE users ADD COLUMN referral_rewarded INTEGER NOT NULL DEFAULT 0")
    conn.commit()
    return conn

def credit_referral(user_id):
    conn = db()
    row = conn.execute("SELECT referrer, referral_rewarded FROM users WHERE user_id=?", (user_id,)).fetchone()
    if row and row[0] and not row[1]:
        referrer = row[0]
        conn.execute("UPDATE users SET referral_rewarded=1 WHERE user_id=?", (user_id,))
        conn.execute("UPDATE users SET invited=invited+1 WHERE user_id=?", (referrer,))
        invited = conn.execute("SELECT invited FROM users WHERE user_id=?", (referrer,)).fetchone()
        if invited and invited[0] % REFERRALS_PER_STAR == 0:
            conn.execute("UPDATE users SET balance=balance+? WHERE user_id=?", (REFERRAL_STAR_REWARD, referrer))
        conn.commit()
    conn.close()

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

def back_menu():
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Вернуться в меню", callback_data="back_menu")]])

def menu(user_id=None):
    buttons = [
        [InlineKeyboardButton("👤 Профиль", callback_data="profile"),
         InlineKeyboardButton("🔗 Пригласить", callback_data="ref")],
        [InlineKeyboardButton("🏆 Рейтинг", callback_data="rating"),
         InlineKeyboardButton("💸 Вывод награды", callback_data="withdraw")],
        [InlineKeyboardButton("📢 Наш канал", url=f"https://t.me/{CHANNEL.lstrip('@')}")],
        [InlineKeyboardButton("⭐ Отзывы", url="https://t.me/SHRinckoOTZ")],
        [InlineKeyboardButton("🎁 Конкурсы", callback_data="giveaways")]
    ]
    buttons.append([InlineKeyboardButton("➕ Создать конкурс", callback_data="create_contest")])
    return InlineKeyboardMarkup(buttons)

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
        conn = db()
        banner = conn.execute("SELECT value FROM settings WHERE key='welcome_photo'").fetchone()
        conn.close()
        caption = "⭐ Добро пожаловать в Black Russia Stars!\n\nПодпишись на канал, чтобы пользоваться ботом."
        if banner:
            await update.message.reply_photo(photo=banner[0], caption=caption, reply_markup=keyboard)
        else:
            await update.message.reply_text(caption, reply_markup=keyboard)
        return
    conn = db()
    banner = conn.execute("SELECT value FROM settings WHERE key='welcome_photo'").fetchone()
    conn.close()
    caption = "⭐ Black Russia Stars\nЗарабатывай награды, приглашая друзей!"
    if banner:
        await update.message.reply_photo(photo=banner[0], caption=caption, reply_markup=menu(user.id))
    else:
        await update.message.reply_text(caption, reply_markup=menu())


async def save_welcome_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not ADMIN_ID or update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Фото баннера может установить только администратор бота.")
        return
    photo_id = update.message.photo[-1].file_id
    conn = db()
    conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('welcome_photo', ?)", (photo_id,))
    conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('profile_photo', ?)", (photo_id,))
    conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('withdraw_photo', ?)", (photo_id,))
    conn.commit()
    conn.close()
    await update.message.reply_text("✅ Фото сохранено. Теперь оно будет показываться в первом меню бота.")

async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    user = q.from_user
    ensure_user(user)
    if q.data == "create_contest":
        await q.message.reply_text("➕ Создать свой конкурс\\n\\n1) Добавь @BlackfarmBR_bot в свой канал администратором с правом публикации сообщений.\\n2) Отправь боту команду в формате:\\n/contest Название | Приз | Количество_победителей | @канал_публикации | @канал1,@канал2\\n\\nПример:\\n/contest Розыгрыш Stars | 100 Stars | 3 | @mychannel | @mychannel,@sponsor\\n\\nПоследний список — каналы, на которые участники должны подписаться. Ты должен быть администратором канала публикации. Бот проверит права и опубликует конкурс.", reply_markup=back_menu())
        return
    if q.data == "giveaways":
        conn = db()
        lots = conn.execute("SELECT id, title, prize FROM giveaways WHERE active=1 ORDER BY id DESC").fetchall()
        conn.close()
        if not lots:
            await q.message.reply_text("🎁 Сейчас активных конкурсов нет.", reply_markup=back_menu())
        else:
            for lot_id, title, prize in lots:
                kb = InlineKeyboardMarkup([[InlineKeyboardButton("🎉 Участвовать", callback_data=f"lot_join_{lot_id}")], [InlineKeyboardButton("⬅️ В меню", callback_data="back_menu")]])
                await q.message.reply_text(f"🎁 {title}\\n🏆 Приз: {prize}\\n\\nПодпишись на каналы конкурса и нажми «Участвовать».", reply_markup=kb)
        return
    if q.data.startswith("lot_join_"):
        lot_id = int(q.data.rsplit("_", 1)[1])
        conn = db()
        channels = conn.execute("SELECT channel FROM giveaway_channels WHERE giveaway_id=?", (lot_id,)).fetchall()
        lot = conn.execute("SELECT title FROM giveaways WHERE id=? AND active=1", (lot_id,)).fetchone()
        conn.close()
        if not lot:
            await q.answer("Конкурс завершён или не найден.", show_alert=True)
            return
        missing=[]
        for (channel,) in channels:
            if not await subscribed_to_channel(context, user.id, channel): missing.append(channel)
        if missing:
            buttons=[[InlineKeyboardButton(f"📢 Подписаться: {ch}", url=channel_url(ch))] for ch in missing]
            buttons.append([InlineKeyboardButton("🔄 Проверить и участвовать", callback_data=f"lot_join_{lot_id}")])
            await q.message.reply_text("Для участия подпишись на все каналы конкурса:", reply_markup=InlineKeyboardMarkup(buttons))
            return
        conn=db(); conn.execute("INSERT OR IGNORE INTO giveaway_entries(giveaway_id,user_id) VALUES(?,?)", (lot_id,user.id)); conn.commit(); conn.close()
        await q.answer("Ты участвуешь в конкурсе! 🎉", show_alert=True)
        return
    if q.data == "back_menu":
        conn = db()
        banner = conn.execute("SELECT value FROM settings WHERE key='welcome_photo'").fetchone()
        conn.close()
        caption = "⭐ Black Russia Stars\nЗарабатывай награды, приглашая друзей!"
        if banner:
            await q.message.reply_photo(photo=banner[0], caption=caption, reply_markup=menu())
        else:
            await q.message.reply_text(caption, reply_markup=menu())
        return
    if q.data == "check_sub":
        if await subscribed(context, user.id):
            credit_referral(user.id)
            conn = db()
            banner = conn.execute("SELECT value FROM settings WHERE key='welcome_photo'").fetchone()
            conn.close()
            caption = "⭐ Black Russia Stars\nЗарабатывай награды, приглашая друзей!"
            try:
                await q.message.delete()
            except Exception:
                pass
            if banner:
                await context.bot.send_photo(chat_id=q.message.chat_id, photo=banner[0], caption=caption, reply_markup=menu())
            else:
                await context.bot.send_message(chat_id=q.message.chat_id, text=caption, reply_markup=menu())
        else:
            await q.answer("Подпишись на канал и нажми ещё раз.", show_alert=True)
        return
    if not await subscribed(context, user.id):
        await q.answer("Сначала подпишись на канал.", show_alert=True)
        return
    conn = db()
    row = conn.execute("SELECT balance, invited FROM users WHERE user_id=?", (user.id,)).fetchone()
    if q.data == "profile":
        banner = conn.execute("SELECT value FROM settings WHERE key='profile_photo'").fetchone()
        caption = f"👤 Профиль Black Russia Stars\n\n🆔 ID: {user.id}\n👤 Ник: @{user.username or 'не задан'}\n⭐ Баланс: {row[0]}\n👥 Приглашено: {row[1]}"
        if banner:
            await q.message.reply_photo(photo=banner[0], caption=caption, reply_markup=back_menu())
        else:
            await q.message.reply_text(caption, reply_markup=back_menu())
    elif q.data == "ref":
        link = f"https://t.me/{context.bot.username}?start=ref{user.id}"
        await q.message.reply_text(f"🔗 Твоя реферальная ссылка:\n{link}\n\n⭐ За каждых 2 новых пользователей начисляется 1 звезда.", reply_markup=back_menu())
    elif q.data == "rating":
        top = conn.execute("SELECT username, invited FROM users ORDER BY invited DESC LIMIT 10").fetchall()
        text = "🏆 ТОП приглашений\n\n" + "\n".join(f"{i+1}. {name or 'User'} — {count}" for i, (name, count) in enumerate(top))
        await q.message.reply_text(text, reply_markup=back_menu())
    elif q.data == "withdraw":
        if row[0] < 15:
            await q.message.reply_text(f"⛔ Недостаточно звёзд для вывода.\\n\\nМинимальный баланс для вывода — 15 звёзд.\\nТвой баланс: {row[0]} ⭐", reply_markup=back_menu())
        else:
            await q.message.reply_text("💸 Заявка на вывод принята. Администратор увидит твой профиль и свяжется с тобой.", reply_markup=back_menu())
            if ADMIN_ID:
                await context.bot.send_message(ADMIN_ID, f"💸 Запрос на вывод награды\\n\\n👤 Профиль пользователя\\n🆔 ID: {user.id}\\n👤 Ник: @{user.username or 'не задан'}\\n⭐ Баланс: {row[0]}\\n👥 Приглашено: {row[1]}")
    conn.close()

async def admin_user_profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not ADMIN_ID or update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Команда доступна только администратору.")
        return
    if not context.args:
        await update.message.reply_text("Укажи Telegram ID или @username пользователя.\\nПример: /user 123456789 или /user @nickname")
        return
    target = context.args[0].lstrip("@")
    conn = db()
    if target.isdigit():
        row = conn.execute("SELECT user_id, username, balance, invited, joined_at FROM users WHERE user_id=?", (int(target),)).fetchone()
    else:
        row = conn.execute("SELECT user_id, username, balance, invited, joined_at FROM users WHERE username=? OR username=?", (target, "@" + target)).fetchone()
    conn.close()
    if not row:
        await update.message.reply_text("Пользователь не найден в базе бота. Он должен хотя бы один раз запустить бота.")
        return
    await update.message.reply_text(f"👤 Профиль пользователя\\n\\n🆔 ID: {row[0]}\\n👤 Ник: @{row[1] or 'не задан'}\\n⭐ Баланс: {row[2]}\\n👥 Приглашено: {row[3]}\\n📅 Регистрация: {row[4] or 'не указана'}")


def channel_url(channel):
    ch=channel.strip()
    return ch if ch.startswith("https://t.me/") else "https://t.me/"+ch.lstrip("@")

async def subscribed_to_channel(context, user_id, channel):
    try:
        member=await context.bot.get_chat_member(channel, user_id)
        return member.status in ("member", "administrator", "creator", "restricted")
    except Exception:
        return False

async def admin_giveaway(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args)<4:
        await update.message.reply_text("Создать конкурс: /contest Название | Приз | Количество_победителей | @канал_публикации | @канал1,@канал2\\nПример: /contest Летний розыгрыш | 100 Stars | 3 | @mychannel | @mychannel,@sponsor")
        return
    parts=update.message.text.split("/contest",1)[1].strip().split("|")
    if len(parts)<5:
        await update.message.reply_text("Раздели параметры символом |: Название | Приз | победителей | канал публикации | каналы проверки"); return
    title, prize, count, publish, checks=[p.strip() for p in parts[:5]]
    try:
        owner = await context.bot.get_chat_member(publish, update.effective_user.id)
        if owner.status not in ("administrator", "creator"):
            await update.message.reply_text("⛔ Ты должен быть администратором канала, где публикуешь конкурс.")
            return
        bot_member = await context.bot.get_chat_member(publish, (await context.bot.get_me()).id)
        if bot_member.status not in ("administrator", "creator"):
            await update.message.reply_text("➕ Сначала добавь @BlackfarmBR_bot в канал администратором с правом публикации сообщений, затем повтори команду.")
            return
    except Exception:
        await update.message.reply_text("Не удалось проверить канал. Укажи публичный @username канала и добавь бота администратором.")
        return
    try: winners=max(1,int(count))
    except ValueError: await update.message.reply_text("Количество победителей должно быть числом."); return
    conn=db(); cur=conn.execute("INSERT INTO giveaways(title,prize,winners,channel,created_at) VALUES(?,?,?,?,?)", (title,prize,winners,publish,datetime.utcnow().isoformat())); lot_id=cur.lastrowid
    for ch in checks.split(","):
        if ch.strip(): conn.execute("INSERT OR IGNORE INTO giveaway_channels(giveaway_id,channel) VALUES(?,?)",(lot_id,ch.strip()))
    conn.commit(); conn.close()
    try:
        await context.bot.send_message(chat_id=publish, text=f"🎁 КОНКУРС: {title}\\n🏆 Приз: {prize}\\n👑 Победителей: {winners}\\n\\nНажми кнопку ниже, чтобы участвовать и пройти проверку подписок.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🎉 Участвовать", callback_data=f"lot_join_{lot_id}")]]))
        await update.message.reply_text(f"✅ Конкурс #{lot_id} создан и опубликован.")
    except Exception as e:
        await update.message.reply_text(f"Конкурс сохранён, но публикация не удалась. Проверь, что бот администратор канала. Ошибка: {e}")

async def post_init(app):
    me = await app.bot.get_me()
    log.info("Black Russia Stars started as @%s", me.username)

def main():
    if not TOKEN:
        raise RuntimeError("Set BOT_TOKEN in Railway Variables")
    app = Application.builder().token(TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("user", admin_user_profile))
    app.add_handler(CommandHandler("contest", admin_giveaway))
    app.add_handler(MessageHandler(filters.PHOTO, save_welcome_photo))
    app.add_handler(CallbackQueryHandler(callbacks))
    app.run_polling()

if __name__ == "__main__":
    main()
