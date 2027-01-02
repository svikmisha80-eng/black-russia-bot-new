import os
import logging
import asyncio
import sqlite3
import random
import json
import html
import psycopg2
from urllib.parse import quote
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup, InputMediaPhoto, InputMediaVideo, WebAppInfo, MenuButtonDefault, MenuButtonWebApp, ReplyKeyboardRemove
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, ContextTypes, filters

TOKEN = os.getenv("BOT_TOKEN")
CHANNEL = os.getenv("CHANNEL", "@BlackRussiaStars")
REQUIRED_CHANNEL = "@promo_blackru"
REQUIRED_CHANNEL_URL = "https://t.me/promo_blackru"
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
REFERRALS_PER_STAR = 2
REFERRAL_STAR_REWARD = 1
DB_PATH = os.getenv("DB_PATH", "stars.db")
MINI_APP_URL = os.getenv("MINI_APP_URL", "")

logging.basicConfig(level=logging.INFO)
# Avoid logging Telegram API request URLs, which contain the bot token.
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger(__name__)

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("""CREATE TABLE IF NOT EXISTS giveaways (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, prize TEXT NOT NULL, winners INTEGER NOT NULL, channel TEXT NOT NULL, created_at TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1)""")
    giveaway_columns_initial = {row[1] for row in conn.execute("PRAGMA table_info(giveaways)").fetchall()}
    if "end_at" not in giveaway_columns_initial:
        conn.execute("ALTER TABLE giveaways ADD COLUMN end_at TEXT")
    if "target_participants" not in giveaway_columns_initial:
        conn.execute("ALTER TABLE giveaways ADD COLUMN target_participants INTEGER")
    if "captcha_enabled" not in giveaway_columns_initial:
        conn.execute("ALTER TABLE giveaways ADD COLUMN captcha_enabled INTEGER NOT NULL DEFAULT 0")
    if "required_invites" not in giveaway_columns_initial:
        conn.execute("ALTER TABLE giveaways ADD COLUMN required_invites INTEGER NOT NULL DEFAULT 0")
    conn.execute("""CREATE TABLE IF NOT EXISTS giveaway_channels (giveaway_id INTEGER NOT NULL, channel TEXT NOT NULL, UNIQUE(giveaway_id, channel))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS saved_channels (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, channel TEXT NOT NULL, title TEXT NOT NULL, UNIQUE(user_id, channel))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS giveaway_entries (giveaway_id INTEGER NOT NULL, user_id INTEGER NOT NULL, UNIQUE(giveaway_id, user_id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS scheduled_publications (id INTEGER PRIMARY KEY AUTOINCREMENT, publish_at TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT "pending")""")
    giveaway_columns = {row[1] for row in conn.execute("PRAGMA table_info(giveaways)").fetchall()}
    if "creator_id" not in giveaway_columns:
        conn.execute("ALTER TABLE giveaways ADD COLUMN creator_id INTEGER")

# Giveaway feature: admin setup, sponsor channel membership checks, participant registry
    conn.execute("""CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY, username TEXT, balance INTEGER NOT NULL DEFAULT 0,
        invited INTEGER NOT NULL DEFAULT 0, referrer INTEGER, joined_at TEXT
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS promo_codes (
        code TEXT PRIMARY KEY, reward INTEGER NOT NULL, max_uses INTEGER NOT NULL DEFAULT 0,
        uses INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS promo_redemptions (
        code TEXT NOT NULL, user_id INTEGER NOT NULL, redeemed_at TEXT NOT NULL,
        UNIQUE(code, user_id)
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
    created = not bool(row)
    if created:
        conn.execute("INSERT INTO users(user_id, username, joined_at) VALUES(?,?,?)",
                     (user.id, user.username or user.full_name, datetime.utcnow().isoformat()))
        conn.commit()
    else:
        conn.execute("UPDATE users SET username=? WHERE user_id=?", (user.username or user.full_name, user.id))
        conn.commit()
    conn.close()
    return created

async def get_bot_membership(context, chat_id):
    """Проверяет статус бота; при ошибке getChatMember использует список администраторов."""
    bot_id = (await context.bot.get_me()).id
    first_error = None
    try:
        member = await context.bot.get_chat_member(chat_id, bot_id)
        log.info("Bot membership in chat %s: status=%s can_post_messages=%s", chat_id, member.status, getattr(member, "can_post_messages", None))
        return member
    except Exception as exc:
        first_error = exc
        log.warning("get_chat_member failed for bot in chat %s: %s", chat_id, exc)
    try:
        admins = await context.bot.get_chat_administrators(chat_id)
        for member in admins:
            if member.user.id == bot_id:
                log.info("Bot found in administrator list for chat %s: status=%s", chat_id, member.status)
                return member
        raise RuntimeError("Бот не найден в списке администраторов канала.")
    except Exception as fallback_error:
        log.exception("Could not verify bot administrator status in chat %s", chat_id)
        raise RuntimeError(f"Telegram не подтвердил права бота. getChatMember: {first_error}; список администраторов: {fallback_error}") from fallback_error
async def subscribed(context, user_id):
    """Проверяет подписку на оба канала; учитывает restricted с is_member=True."""
    for channel in (CHANNEL, REQUIRED_CHANNEL):
        try:
            chat = await context.bot.get_chat(channel)
            member = await context.bot.get_chat_member(chat.id, user_id)
            status = member.status
            is_subscribed = status in ("member", "administrator", "creator") or (
                status == "restricted" and bool(getattr(member, "is_member", False))
            )
            log.info("Subscription check: channel=%s (%s), user=%s, status=%s, subscribed=%s",
                     getattr(chat, "username", None) or chat.id, chat.id, user_id, status, is_subscribed)
            if not is_subscribed:
                return False
        except Exception as exc:
            log.error(
                "Subscription check ERROR: channel=%s user=%s. "
                "Убедитесь, что бот добавлен администратором канала и CHANNEL/REQUIRED_CHANNEL указаны верно. Ошибка: %s",
                channel, user_id, exc, exc_info=True
            )
            return False
    return True

def back_menu():
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Вернуться в меню", callback_data="back_menu")]])

def game_reply_keyboard():
    """Persistent launch button shown beside the message input in private chat."""
    if MINI_APP_URL:
        return ReplyKeyboardMarkup([[KeyboardButton("🎮 ИГРАТЬ", web_app=WebAppInfo(url=MINI_APP_URL))]], resize_keyboard=True, is_persistent=True, input_field_placeholder="Нажми ИГРАТЬ, чтобы открыть игру")
    return ReplyKeyboardMarkup([[KeyboardButton("🎮 ИГРАТЬ")]], resize_keyboard=True, is_persistent=True)

def menu(user_id=None):
    buttons = [
        [InlineKeyboardButton("🔴 EMPIRE SWAROVSKI", web_app=WebAppInfo(url=MINI_APP_URL))] if MINI_APP_URL else [],
        [InlineKeyboardButton("👤 Профиль", callback_data="profile"),
         InlineKeyboardButton("🔗 Пригласить", callback_data="ref")],
        [InlineKeyboardButton("🏆 Рейтинг", callback_data="rating"),
         InlineKeyboardButton("💸 Вывод награды", callback_data="withdraw")],
        [InlineKeyboardButton("📢 Наш канал", url=f"https://t.me/{CHANNEL.lstrip('@')}")],
        [InlineKeyboardButton("⭐ Отзывы", url="https://t.me/SHRinckoOTZ")],
        [InlineKeyboardButton("🛡 Гарант", url="https://t.me/SHRincko")],
    ]
    return InlineKeyboardMarkup(buttons)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message:
        try:
            if update.message.message_id > 1:
                await context.bot.delete_message(update.message.chat_id, update.message.message_id)
        except Exception:
            pass
    user = update.effective_user
    newly_registered = ensure_user(user)
    conn = db()
    if newly_registered and context.args and context.args[0].startswith("ref"):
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
            [InlineKeyboardButton("📢 Подписаться на канал Black Russia Stars", url=f"https://t.me/{CHANNEL.lstrip('@')}")],
            [InlineKeyboardButton("📢 Подписаться на обязательный канал", url=REQUIRED_CHANNEL_URL)],
            [InlineKeyboardButton("✅ Проверить подписку", callback_data="check_sub")]
        ])
        conn = db()
        banner = conn.execute("SELECT value FROM settings WHERE key='welcome_photo'").fetchone()
        conn.close()
        caption = "⭐ Добро пожаловать в Black Russia Stars!\n\nЧтобы пользоваться ботом, подпишись на оба канала:\n• Black Russia Stars\n• @promo_blackru"
        if banner:
            await update.message.reply_photo(photo=banner[0], caption=caption, reply_markup=keyboard)
        else:
            await update.message.reply_text(caption, reply_markup=keyboard)
        await update.message.reply_text("Открой игру кнопкой 🔴 EMPIRE SWAROVSKI в меню выше.", reply_markup=ReplyKeyboardRemove())
        return
    # Credit referral also when the invitee was already subscribed before opening the bot.
    credit_referral(user.id)
    conn = db()
    banner = conn.execute("SELECT value FROM settings WHERE key='welcome_photo'").fetchone()
    conn.close()
    caption = "⭐ Black Russia Stars\nЗарабатывай награды, приглашая друзей!"
    if banner:
        await update.message.reply_photo(photo=banner[0], caption=caption, reply_markup=menu(user.id))
        await update.message.reply_text("Играй в Empire Swarovski кнопкой 🔴 EMPIRE SWAROVSKI в меню выше.", reply_markup=ReplyKeyboardRemove())
    else:
        await update.message.reply_text(caption, reply_markup=menu())
        await update.message.reply_text("Играй в Empire Swarovski кнопкой 🔴 EMPIRE SWAROVSKI в меню выше.", reply_markup=ReplyKeyboardRemove())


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

async def process_giveaway_join(q, context, user, lot_id):
    # Все сообщения об участии отправляем только в личный чат пользователя.
    async def send_private(text, reply_markup=None):
        try:
            await context.bot.send_message(
                chat_id=user.id, text=text, reply_markup=reply_markup
            )
            return True
        except Exception:
            log.warning("Could not send giveaway DM to user %s", user.id, exc_info=True)
            return False

    conn = db()
    channels = conn.execute("SELECT channel FROM giveaway_channels WHERE giveaway_id=?", (lot_id,)).fetchall()
    lot = conn.execute("SELECT captcha_enabled, required_invites FROM giveaways WHERE id=? AND active=1", (lot_id,)).fetchone()
    conn.close()
    if not lot:
        await send_private("Конкурс завершён или не найден.")
        return
    if lot[0] and not context.user_data.get(f"captcha_passed_{lot_id}"):
        a, b = random.randint(2, 9), random.randint(1, 9)
        answer = a + b
        choices = [answer, answer + 1, max(0, answer - 1)]
        random.shuffle(choices)
        context.user_data[f"captcha_answer_{lot_id}"] = answer
        kb = InlineKeyboardMarkup([[InlineKeyboardButton(str(v), callback_data=f"lot_captcha_{lot_id}_{v}") for v in choices]])
        await send_private(f"🛡 Проверка от ботов: сколько будет {a} + {b}?", reply_markup=kb)
        return
    missing = []
    for (channel,) in channels:
        if not await subscribed_to_channel(context, user.id, channel):
            missing.append(channel)
    if missing:
        buttons = [[InlineKeyboardButton(f"📢 Подписаться: {ch}", url=channel_url(ch))] for ch in missing]
        buttons.append([InlineKeyboardButton("🔄 Проверить и участвовать", callback_data=f"lot_join_{lot_id}")])
        await send_private("Для участия подпишись на все каналы конкурса:", reply_markup=InlineKeyboardMarkup(buttons))
        return
    required_invites = max(0, int(lot[1] or 0))
    if required_invites:
        conn = db()
        referral_row = conn.execute("SELECT invited FROM users WHERE user_id=?", (user.id,)).fetchone()
        invited_count = int(referral_row[0]) if referral_row else 0
        conn.close()
        if invited_count < required_invites:
            bot_username = (await context.bot.get_me()).username
            referral_link = f"https://t.me/{bot_username}?start=ref{user.id}"
            invite_text = "Присоединяйся к конкурсу Black Russia Stars! Открой бота по ссылке и подпишись на обязательные каналы."
            share_url = f"https://t.me/share/url?url={quote(referral_link, safe='')}&text={quote(invite_text, safe='')}"
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("👥 Пригласить друга", url=share_url)],
                [InlineKeyboardButton("🔄 Проверить приглашение", callback_data=f"lot_join_{lot_id}")]
            ])
            await send_private(
                f"⛔ Для участия нужно пригласить минимум {required_invites} нового человека.\n\n"
                f"Подтверждено приглашений: {invited_count}/{required_invites}.\n"
                "Друг должен открыть бота по твоей ссылке и выполнить обязательную подписку. После этого нажми «Проверить приглашение».\n\n"
                f"Твоя ссылка: {referral_link}", reply_markup=kb
            )
            return
    conn = db()
    cur = conn.execute("INSERT OR IGNORE INTO giveaway_entries(giveaway_id,user_id) VALUES(?,?)", (lot_id, user.id))
    added = cur.rowcount > 0
    referral_row = conn.execute("SELECT invited FROM users WHERE user_id=?", (user.id,)).fetchone()
    invited_count = referral_row[0] if referral_row else 0
    extra_tickets = invited_count // 2
    total_tickets = 1 + extra_tickets
    participant_count = conn.execute(
        "SELECT COUNT(*) FROM giveaway_entries WHERE giveaway_id=?", (lot_id,)
    ).fetchone()[0]
    conn.commit()
    conn.close()
    context.user_data.pop(f"captcha_passed_{lot_id}", None)
    if added:
        bot_username = (await context.bot.get_me()).username
        referral_link = f"https://t.me/{bot_username}?start=ref{user.id}"
        invite_text = "Присоединяйся к конкурсам Black Russia Stars! Подпишись на канал и участвуй."
        share_url = f"https://t.me/share/url?url={quote(referral_link, safe='')}&text={quote(invite_text, safe='')}"
        channel_link = channel_url(CHANNEL)
        ticket_note = (
            f"\n🎟 Твои билеты в этом конкурсе: {total_tickets} "
            f"(включая {extra_tickets} дополнительных за приглашения)."
            if extra_tickets
            else "\n🎟 Сейчас у тебя 1 билет. Пригласи ещё 2 друзей, чтобы получить дополнительный!"
        )
        invite_keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("👥 Пригласить друзей", url=share_url)],
            [InlineKeyboardButton("📢 Перейти в канал", url=channel_link)],
        ])
        await send_private(
            "Ты участвуешь в конкурсе! 🎉"
            + f"\n\n👥 Сейчас участвуют: {participant_count}"
            + ticket_note
            + f"\n\n🔗 Твоя реферальная ссылка:\n{referral_link}",
            reply_markup=invite_keyboard,
        )
    else:
        await send_private("Ты уже участвуешь в этом конкурсе. Удачи! 🍀")
    if added:
        await check_giveaway_participant_limit(context.application, lot_id)

async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q.data.startswith("bunker_"):
        await bunker_callback(q, context)
        return
    await q.answer()
    # Remove the previous bot screen before showing the next one.
    try:
        if q.message:
            await q.message.delete()
    except Exception:
        pass
    user = q.from_user
    ensure_user(user)
    if q.data == "create_contest":
        context.user_data["awaiting_contest_content"] = True
        context.user_data.pop("contest_post", None)
        context.user_data.pop("contest_pending", None)
        await q.message.reply_text(
            "📝 <b>Создание конкурса</b>\n\n"
            "Отправьте текст для конкурса. Вместе с текстом можно прикрепить <b>от 1 до 10 фото и видео</b> или одну GIF и пользоваться разметкой.\n\n"
            "Если файлов больше одного, пост станет каруселью. Прикрепляйте их в том порядке, в котором они будут листаться.\n\n"
            "🧃 <b>Rich-разметка:</b> с Telegram Premium можно прислать пост из редактора Telegram — с заголовками, таблицами, списками и фото прямо в тексте.",
            parse_mode="HTML", reply_markup=back_menu())
        return
    if q.data.startswith("contest_button_"):
        value = q.data.removeprefix("contest_button_")
        if value == "custom":
            context.user_data["awaiting_contest_button_text"] = True
            await q.message.reply_text("📝 Отправьте свой текст для кнопки.")
        else:
            labels = {"join": "🎉 Участвовать", "more": "Подробнее", "enter": "Принять участие"}
            context.user_data["contest_button_text"] = labels.get(value, "🎉 Участвовать")
            await prompt_contest_channels(q.message, context)
        return
    if q.data == "contest_add_publish_channel":
        context.user_data["awaiting_saved_publish_channel"] = True
        await q.message.reply_text("➕ Отправь публичный канал в формате @channelname или перешли сообщение из него. Бот должен быть администратором канала.")
        return
    if q.data == "contest_publish_now":
        context.user_data["contest_scheduled_at"] = None
        context.user_data["awaiting_contest_schedule"] = False
        await ask_contest_end_mode(q.message)
        return
    if q.data == "contest_publish_schedule":
        context.user_data["awaiting_contest_schedule"] = True
        moscow_now = datetime.now(ZoneInfo("Europe/Moscow"))
        examples = [
            (timedelta(minutes=10), "через 10 минут"),
            (timedelta(hours=1), "через час"),
            (timedelta(days=1), "через день"),
            (timedelta(days=7), "через неделю"),
        ]
        example_lines = "\n".join(
            f"{(moscow_now + delta).strftime('%d.%m.%Y %H:%M')} — {label}"
            for delta, label in examples
        )
        await q.message.reply_text(
            "🗓 Отправь дату и время публикации по Москве в формате ДД.ММ.ГГГГ ЧЧ:ММ.\n\n"
            "Примеры:\n" + example_lines +
            "\n\nВведи дату и время одним сообщением. Публикация будет выполнена автоматически."
        )
        return
    if q.data == "contest_end_by_time":
        context.user_data["awaiting_contest_end_time"] = True
        context.user_data["awaiting_contest_end_participants"] = False
        await q.message.reply_text("⏰ Когда завершить конкурс? Отправь дату и время по Москве в формате ДД.ММ.ГГГГ ЧЧ:ММ.")
        return
    if q.data == "contest_end_by_participants":
        context.user_data["awaiting_contest_end_participants"] = True
        context.user_data["awaiting_contest_end_time"] = False
        await q.message.reply_text("👥 Сколько участников должно набраться, чтобы конкурс завершился? Отправь целое число.")
        return
    if q.data.startswith("contest_publish_"):
        channel_id = q.data.removeprefix("contest_publish_")
        try:
            channel_id = int(channel_id)
        except ValueError:
            await q.message.reply_text("Некорректный выбор канала. Выбери канал из списка.")
            return
        conn = db()
        saved = conn.execute("SELECT channel, title FROM saved_channels WHERE id=? AND user_id=?", (channel_id, user.id)).fetchone()
        conn.close()
        if not saved:
            await q.message.reply_text("Канал не найден. Начни создание конкурса заново.")
            return
        try:
            owner = await context.bot.get_chat_member(saved[0], user.id)
            bot_member = await get_bot_membership(context, saved[0])
            if owner.status not in ("administrator", "creator"):
                await q.message.reply_text("⛔ Ты должен быть администратором выбранного канала.")
                return
            if bot_member.status not in ("administrator", "creator") or (getattr(bot_member, "can_post_messages", None) is False):
                await q.message.reply_text("⛔ Добавь бота администратором выбранного канала с правом публикации сообщений.")
                return
        except Exception:
            await q.message.reply_text("⛔ Не удалось проверить права в канале. Проверь username и права бота.")
            return
        context.user_data["contest_publish_channel"] = saved[0]
        context.user_data["contest_publish_title"] = saved[1]
        await q.message.reply_text(
            f"✅ Канал публикации выбран: {saved[1]} ({saved[0]}).\n\n"
            "🕒 Когда нужно опубликовать конкурс?",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("Прямо сейчас", callback_data="contest_publish_now")],
                [InlineKeyboardButton("Запланировать публикацию", callback_data="contest_publish_schedule")]
            ]))
        return
    if q.data in ("contest_channels_done", "contest_channels_skip"):
        context.user_data["awaiting_contest_channels"] = False
        if q.data == "contest_channels_skip":
            context.user_data["contest_extra_channels"] = []
        context.user_data["awaiting_contest_winners"] = True
        await q.message.reply_text(
            "🍍 <b>Четвёртый этап</b>\n\n"
            "🍍 Сколько победителей выбрать боту?\n\n"
            "Отправь целое число — например: 1, 3 или 10.",
            parse_mode="HTML")
        return
    if q.data == "contest_review_toggle_place":
        current = context.user_data.get("contest_button_placement", "classic")
        context.user_data["contest_button_placement"] = "bottom" if current == "classic" else "classic"
        await show_contest_review(q.message, context)
        return
    if q.data == "contest_review_toggle_captcha":
        context.user_data["contest_captcha_enabled"] = not bool(context.user_data.get("contest_captcha_enabled", False))
        await show_contest_review(q.message, context)
        return
    if q.data == "contest_review_cancel":
        for key in list(context.user_data):
            if key.startswith("contest_") or key.startswith("awaiting_contest_"):
                context.user_data.pop(key, None)
        await q.message.reply_text("❌ Создание конкурса отменено.")
        return
    if q.data == "contest_review_save":
        pending = context.user_data.get("contest_pending")
        if not pending:
            await q.message.reply_text("Черновик конкурса не найден. Начни создание конкурса заново.")
            return
        if context.user_data.get("contest_saving"):
            await q.message.reply_text("⏳ Конкурс уже сохраняется. Подожди немного.")
            return
        context.user_data["contest_saving"] = True
        placement = context.user_data.get("contest_button_placement", "classic")
        await finalize_contest(update, context, pending, placement)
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
                await q.message.reply_text(f"🎁 {title}\n🏆 Приз: {prize}\n\nПодпишись на каналы конкурса и нажми «Участвовать».", reply_markup=kb)
        return
    if q.data.startswith("lot_captcha_"):
        parts = q.data.split("_")
        lot_id, selected = int(parts[2]), int(parts[3])
        expected = context.user_data.pop(f"captcha_answer_{lot_id}", None)
        if expected is None or selected != expected:
            await q.message.reply_text("❌ Неверный ответ. Нажми «Участвовать» и попробуй ещё раз.")
            return
        context.user_data[f"captcha_passed_{lot_id}"] = True
        await process_giveaway_join(q, context, user, lot_id)
        return
    if q.data.startswith("lot_join_"):
        lot_id = int(q.data.rsplit("_", 1)[1])
        await process_giveaway_join(q, context, user, lot_id)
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
            await q.message.reply_text(
                "❌ Подписка пока не подтверждена.\n\n"
                "Подпишись на оба канала:\n"
                f"• {channel_url(CHANNEL)}\n"
                f"• {REQUIRED_CHANNEL_URL}\n\n"
                "После подписки нажми «✅ Проверить подписку» ещё раз. "
                "Если всё равно не пропускает, сообщи администратору — возможно, боту нужны права администратора в канале."
            )
        return
    if not await subscribed(context, user.id):
        await q.message.reply_text("⛔ Сначала подпишись на канал, затем снова нажми нужную кнопку.")
        return
    # Retry referral credit whenever a subscribed user interacts with the bot.
    credit_referral(user.id)
    conn = db()
    row = conn.execute("SELECT balance, invited FROM users WHERE user_id=?", (user.id,)).fetchone()
    if q.data == "profile":
        banner = conn.execute("SELECT value FROM settings WHERE key='profile_photo'").fetchone()
        caption = f"👤 Профиль Black Russia Stars\n\n🆔 ID: {user.id}\n👤 Ник: @{user.username or 'не задан'}\n⭐ Баланс: {row[0]}\n👥 Приглашено: {row[1]}"
        profile_keyboard = InlineKeyboardMarkup(([ [InlineKeyboardButton("🎮 ИГРАТЬ EMPIRE SWAROVSKI", web_app=WebAppInfo(url=MINI_APP_URL))] ] if MINI_APP_URL else []) + [[InlineKeyboardButton("🎟 Промокод", callback_data="promo")], [InlineKeyboardButton("⬅️ Вернуться в меню", callback_data="back_menu")]])
        if banner:
            await q.message.reply_photo(photo=banner[0], caption=caption, reply_markup=profile_keyboard)
        else:
            await q.message.reply_text(caption, reply_markup=profile_keyboard)
    elif q.data == "promo":
        context.user_data["awaiting_promo_code"] = True
        await q.message.reply_text("🎟 <b>Активация промокода</b>\\n\\nОтправь промокод одним сообщением. Если он действителен и ещё не использован тобой, награда будет начислена на баланс.", parse_mode="HTML", reply_markup=back_menu())
    elif q.data == "ref":
        link = f"https://t.me/{context.bot.username}?start=ref{user.id}"
        await q.message.reply_text(f"🔗 Твоя реферальная ссылка:\n{link}\n\n⭐ За каждых 2 новых пользователей начисляется 1 звезда.\n🎟 А ещё за каждых 2 приглашённых друзей ты получаешь +1 дополнительный билет в каждом конкурсе!", reply_markup=back_menu())
    elif q.data == "rating":
        top = conn.execute(
            "SELECT user_id, username, invited FROM users WHERE invited > 0 ORDER BY invited DESC, user_id ASC"
        ).fetchall()
        if not top:
            text = "🏆 Рейтинг приглашений\n\nПока никто не пригласил подтверждённых пользователей."
        else:
            lines = []
            for i, (uid, name, count) in enumerate(top, 1):
                display_name = name or "Без username"
                lines.append(f"{i}. {html.escape(display_name)} (ID: {uid}) — {count} приглашённых")
            text = "🏆 Рейтинг приглашений\n\n" + "\n".join(lines) + "\n\n📊 Учитываются только уникальные пользователи, которые перешли по реферальной ссылке и подтвердили подписку."
        await q.message.reply_text(text, parse_mode="HTML", reply_markup=back_menu())
    elif q.data == "withdraw":
        if row[0] < 15:
            await q.message.reply_text(f"⛔ Недостаточно звёзд для вывода.\n\nМинимальный баланс для вывода — 15 звёзд.\nТвой баланс: {row[0]} ⭐", reply_markup=back_menu())
        else:
            await q.message.reply_text("💸 Заявка на вывод принята. Администратор увидит твой профиль и свяжется с тобой.", reply_markup=back_menu())
            if ADMIN_ID:
                await context.bot.send_message(ADMIN_ID, f"💸 Запрос на вывод награды\n\n👤 Профиль пользователя\n🆔 ID: {user.id}\n👤 Ник: @{user.username or 'не задан'}\n⭐ Баланс: {row[0]}\n👥 Приглашено: {row[1]}")
    conn.close()

async def admin_user_profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not ADMIN_ID or update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Команда доступна только администратору.")
        return
    if not context.args:
        await update.message.reply_text("Укажи Telegram ID или @username пользователя.\nПример: /user 123456789 или /user @nickname")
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
    await update.message.reply_text(f"👤 Профиль пользователя\n\n🆔 ID: {row[0]}\n👤 Ник: @{row[1] or 'не задан'}\n⭐ Баланс: {row[2]}\n👥 Приглашено: {row[3]}\n📅 Регистрация: {row[4] or 'не указана'}")


def channel_url(channel):
    ch=channel.strip()
    return ch if ch.startswith("https://t.me/") else "https://t.me/"+ch.lstrip("@")

async def subscribed_to_channel(context, user_id, channel):
    try:
        member=await context.bot.get_chat_member(channel, user_id)
        return member.status in ("member", "administrator", "creator") or (member.status == "restricted" and bool(getattr(member, "is_member", False)))
    except Exception:
        return False

async def ask_contest_end_mode(message):
    await message.reply_text("📩 Как завершить конкурс?", reply_markup=InlineKeyboardMarkup([
        [InlineKeyboardButton("⏰ По времени", callback_data="contest_end_by_time")],
        [InlineKeyboardButton("👥 По кол-ву участников", callback_data="contest_end_by_participants")]
    ]))

async def continue_contest_after_end(message, context):
    title = context.user_data.get("contest_title")
    prize = context.user_data.get("contest_prize_draft")
    publish = context.user_data.get("contest_publish_channel")
    winners = context.user_data.get("contest_winners")
    if title and prize and publish and winners:
        checks = list(dict.fromkeys([publish] + context.user_data.get("contest_extra_channels", [])))
        context.user_data["contest_pending"] = {
            "title": title, "prize": prize, "winners": winners,
            "publish": publish, "checks": ",".join(checks)
        }
        context.user_data["awaiting_contest_prize"] = False
        context.user_data.pop("contest_prize_draft", None)
        context.user_data["contest_button_placement"] = "classic"
        context.user_data.setdefault("contest_captcha_enabled", False)
        await show_contest_review(message, context)
        return
    context.user_data["awaiting_contest_title"] = True
    await message.reply_text("📝 Напиши название конкурса:")

async def show_contest_review(message, context):
    pending = context.user_data.get("contest_pending")
    if not pending:
        await message.reply_text("Черновик конкурса не найден. Начни создание конкурса заново.")
        return
    if context.user_data.get("contest_end_at"):
        end = datetime.fromisoformat(context.user_data["contest_end_at"]).astimezone(ZoneInfo("Europe/Moscow"))
        end_line = f"⏰ Конкурс завершится: {end.strftime('%d.%m.%Y в %H:%M')} (МСК)"
    elif context.user_data.get("contest_target_participants"):
        target = context.user_data["contest_target_participants"]
        end_line = f"👍 Конкурс завершится, когда количество участников станет равно {target}"
    else:
        end_line = "🏁 Завершение конкурса: вручную командой /draw ID"
    placement = context.user_data.get("contest_button_placement", "classic")
    placement_label = "под постом" if placement == "classic" else "внизу поста"
    captcha = bool(context.user_data.get("contest_captcha_enabled", False))
    scheduled_at = context.user_data.get("contest_scheduled_at")
    publish_line = f"\n🗓 Публикация: {datetime.fromisoformat(scheduled_at).astimezone(ZoneInfo('Europe/Moscow')).strftime('%d.%m.%Y в %H:%M')} (МСК)" if scheduled_at else "\n🗓 Публикация: сразу"
    review = (
        "Внимательно перепроверьте конкурс\n\n" +
        f"🎁 Название: <b>{html.escape(pending['title'])}</b>\n"
        f"🏆 Приз: <b>{html.escape(pending['prize'])}</b>\n"
        f"📢 Канал: <b>{html.escape(pending['publish'])}</b>" + publish_line +
        f"\n\n{end_line}" +
        f"\n\n📩 Количество победителей: {pending['winners']}" +
        "\n\n👥 <b>Обязательное условие: пригласить минимум 1 нового человека через персональную ссылку бота.</b>" +
        f"\n\n🧃 <b>Кнопка участия: {placement_label}.</b> Поменять место кнопки можно кнопкой «Расположение кнопки» ниже." +
        f"\n\n🛡 Капча: {'включена' if captcha else 'выключена'}"
    )
    await message.reply_text(review, parse_mode="HTML", reply_markup=InlineKeyboardMarkup([
        [InlineKeyboardButton(f"1️⃣ Расположение кнопки: {placement_label}", callback_data="contest_review_toggle_place")],
        [InlineKeyboardButton(f"2️⃣ Использовать капчу: {'ВКЛ' if captcha else 'ВЫКЛ'}", callback_data="contest_review_toggle_captcha")],
        [InlineKeyboardButton("🚀 Опубликовать конкурс", callback_data="contest_review_save")],
        [InlineKeyboardButton("❌ Отмена", callback_data="contest_review_cancel")]]))

async def contest_content_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    if context.user_data.get("awaiting_promo_code"):
        code = (message.text or "").strip().upper()
        if not code or len(code) > 64 or code.startswith("/"):
            await message.reply_text("⛔ Отправь промокод обычным сообщением (до 64 символов).")
            return
        context.user_data["awaiting_promo_code"] = False
        conn = db()
        promo = conn.execute("SELECT reward, max_uses, uses, active FROM promo_codes WHERE code=?", (code,)).fetchone()
        if not promo or not promo[3] or (promo[1] > 0 and promo[2] >= promo[1]):
            conn.close()
            await message.reply_text("❌ Промокод не найден, отключён или лимит активаций исчерпан.")
            return
        try:
            conn.execute("INSERT INTO promo_redemptions(code,user_id,redeemed_at) VALUES(?,?,?)", (code, update.effective_user.id, datetime.utcnow().isoformat()))
        except sqlite3.IntegrityError:
            conn.close()
            await message.reply_text("⚠️ Ты уже активировал этот промокод.")
            return
        conn.execute("UPDATE promo_codes SET uses=uses+1 WHERE code=?", (code,))
        conn.execute("UPDATE users SET balance=balance+? WHERE user_id=?", (promo[0], update.effective_user.id))
        conn.commit()
        balance = conn.execute("SELECT balance FROM users WHERE user_id=?", (update.effective_user.id,)).fetchone()[0]
        conn.close()
        await message.reply_text(f"🎉 Промокод активирован!\\n\\n⭐ Начислено: {promo[0]} звёзд\\n💰 Твой баланс: {balance} ⭐", reply_markup=back_menu())
        return
    # Remove user input in private bot chats to keep the conversation tidy.
    try:
        if message and message.chat.type == "private":
            await message.delete()
    except Exception:
        pass
    if context.user_data.get("awaiting_contest_end_time"):
        try:
            end_at = datetime.strptime(message.text.strip(), "%d.%m.%Y %H:%M").replace(tzinfo=ZoneInfo("Europe/Moscow")) if message.text else None
            publish_at = context.user_data.get("contest_scheduled_at")
            earliest_end = datetime.fromisoformat(publish_at) if publish_at else datetime.now(ZoneInfo("Europe/Moscow"))
            if end_at is None or end_at <= datetime.now(ZoneInfo("Europe/Moscow")) or end_at <= earliest_end:
                raise ValueError
        except ValueError:
            await message.reply_text("⛔ Укажи будущую дату и время по Москве в формате ДД.ММ.ГГГГ ЧЧ:ММ.")
            return
        context.user_data["contest_end_at"] = end_at.isoformat()
        context.user_data["contest_target_participants"] = None
        context.user_data["awaiting_contest_end_time"] = False
        context.user_data["awaiting_contest_title"] = False
        await message.reply_text("✅ Время завершения сохранено.")
        await continue_contest_after_end(message, context)
        return
    if context.user_data.get("awaiting_contest_end_participants"):
        try:
            target = int(message.text.strip()) if message.text else 0
            if target < 1 or target > 1000000:
                raise ValueError
        except ValueError:
            await message.reply_text("⛔ Укажи целое число участников от 1 до 1 000 000.")
            return
        context.user_data["contest_target_participants"] = target
        context.user_data["contest_end_at"] = None
        context.user_data["awaiting_contest_end_participants"] = False
        context.user_data["awaiting_contest_title"] = False
        await message.reply_text("✅ Количество участников сохранено.")
        await continue_contest_after_end(message, context)
        return
    if context.user_data.get("awaiting_contest_title"):
        if not message.text or message.text.startswith("/"):
            await message.reply_text("Отправь название конкурса обычным сообщением.")
            return
        title = message.text.strip()
        if len(title) > 100:
            await message.reply_text("Название слишком длинное. Максимум 100 символов.")
            return
        context.user_data["contest_title"] = title
        context.user_data["awaiting_contest_title"] = False
        context.user_data["awaiting_contest_prize"] = True
        await message.reply_text("🏆 Теперь напиши, какой приз получит победитель:")
        return
    if context.user_data.get("awaiting_contest_prize"):
        if not message.text or message.text.startswith("/"):
            await message.reply_text("Отправь описание приза обычным сообщением.")
            return
        prize = message.text.strip()
        if len(prize) > 300:
            await message.reply_text("Описание приза слишком длинное. Максимум 300 символов.")
            return
        publish = context.user_data.get("contest_publish_channel")
        winners = context.user_data.get("contest_winners")
        if not publish or not winners:
            context.user_data["contest_prize_draft"] = prize
            context.user_data["awaiting_contest_prize"] = False
            if not winners:
                context.user_data["awaiting_contest_winners"] = True
                await message.reply_text("🍍 Сколько победителей выбрать боту? Отправь число от 1 до 100. Название и приз уже сохранены.")
            else:
                conn = db()
                saved = conn.execute("SELECT id, title FROM saved_channels WHERE user_id=? ORDER BY title COLLATE NOCASE", (update.effective_user.id,)).fetchall()
                conn.close()
                rows = [[InlineKeyboardButton(f"📢 {title}", callback_data=f"contest_publish_{channel_id}")] for channel_id, title in saved]
                rows.append([InlineKeyboardButton("➕ Добавить канал", callback_data="contest_add_publish_channel")])
                await message.reply_text("📢 Выбери канал публикации. Название, приз и победители уже сохранены:", reply_markup=InlineKeyboardMarkup(rows))
            return
        checks = list(dict.fromkeys([publish] + context.user_data.get("contest_extra_channels", [])))
        context.user_data["contest_pending"] = {
            "title": context.user_data.get("contest_title", ""),
            "prize": prize,
            "winners": winners,
            "publish": publish,
            "checks": ",".join(checks)
        }
        context.user_data["awaiting_contest_prize"] = False
        context.user_data["contest_button_placement"] = "classic"
        context.user_data.setdefault("contest_captcha_enabled", False)
        await show_contest_review(message, context)
        return
    if context.user_data.get("awaiting_contest_schedule"):
        try:
            scheduled = datetime.strptime(message.text.strip(), "%d.%m.%Y %H:%M").replace(tzinfo=ZoneInfo("Europe/Moscow")) if message.text else None
            if scheduled is None or scheduled <= datetime.now(ZoneInfo("Europe/Moscow")):
                raise ValueError
        except ValueError:
            await message.reply_text("⛔ Укажи будущую дату и время по Москве: ДД.ММ.ГГГГ ЧЧ:ММ")
            return
        context.user_data["contest_scheduled_at"] = scheduled.isoformat()
        context.user_data["awaiting_contest_schedule"] = False
        await message.reply_text(f"✅ Публикация запланирована на {scheduled.strftime('%d.%m.%Y в %H:%M')} по Москве.")
        await ask_contest_end_mode(message)
        return
    if context.user_data.get("awaiting_contest_winners"):
        if not message.text or message.text.startswith("/"):
            await message.reply_text("Отправь количество победителей числом, например 3.")
            return
        try:
            winners = int(message.text.strip())
            if winners < 1 or winners > 100:
                raise ValueError
        except ValueError:
            await message.reply_text("⛔ Укажи целое число от 1 до 100.")
            return
        context.user_data["contest_winners"] = winners
        context.user_data["awaiting_contest_winners"] = False
        await message.reply_text(
            f"✅ Победителей: {winners}.\n\n"
            "📢 В каком канале публикуем конкурс?")
        conn = db()
        saved = conn.execute("SELECT id, title, channel FROM saved_channels WHERE user_id=? ORDER BY title COLLATE NOCASE", (update.effective_user.id,)).fetchall()
        conn.close()
        rows = [[InlineKeyboardButton(f"📢 {title}", callback_data=f"contest_publish_{channel_id}")] for channel_id, title, channel in saved]
        rows.append([InlineKeyboardButton("➕ Добавить канал", callback_data="contest_add_publish_channel")])
        if saved:
            await message.reply_text("Выбери один из сохранённых каналов:", reply_markup=InlineKeyboardMarkup(rows))
        else:
            await message.reply_text("Сохранённых каналов пока нет. Добавь первый канал:", reply_markup=InlineKeyboardMarkup(rows))
        return
    if context.user_data.get("awaiting_contest_button_text"):
        if not message.text or message.text.startswith("/"):
            await message.reply_text("Отправь текст кнопки обычным сообщением.")
            return
        label = message.text.strip()
        if len(label) > 64:
            await message.reply_text("Текст кнопки слишком длинный. Максимум — 64 символа.")
            return
        context.user_data["contest_button_text"] = label
        context.user_data["awaiting_contest_button_text"] = False
        await prompt_contest_channels(message, context)
        return
    if context.user_data.get("awaiting_saved_publish_channel"):
        channel = None
        if message.text:
            candidate = message.text.strip()
            if candidate.startswith("@") and len(candidate) > 1 and " " not in candidate:
                channel = candidate
        origin = getattr(message, "forward_origin", None)
        origin_chat = getattr(origin, "chat", None)
        if origin_chat and getattr(origin_chat, "username", None):
            channel = "@" + origin_chat.username
        legacy_chat = getattr(message, "forward_from_chat", None)
        if legacy_chat and getattr(legacy_chat, "username", None):
            channel = "@" + legacy_chat.username
        if not channel:
            await message.reply_text("Отправь публичный канал в формате @channelname или перешли сообщение из публичного канала.")
            return
        try:
            chat = await context.bot.get_chat(channel)
            bot_member = await get_bot_membership(context, chat.id)
            if bot_member.status not in ("administrator", "creator"):
                await message.reply_text(f"⛔ Сначала добавь бота администратором в {channel}, затем отправь канал ещё раз.")
                return
            normalized = "@" + (chat.username or channel.lstrip("@"))
            conn = db()
            conn.execute("INSERT OR IGNORE INTO saved_channels(user_id, channel, title) VALUES(?,?,?)", (update.effective_user.id, normalized, chat.title or normalized))
            conn.commit()
            saved = conn.execute("SELECT id, title, channel FROM saved_channels WHERE user_id=? ORDER BY title COLLATE NOCASE", (update.effective_user.id,)).fetchall()
            conn.close()
            context.user_data["awaiting_saved_publish_channel"] = False
            rows = [[InlineKeyboardButton(f"📢 {title}", callback_data=f"contest_publish_{channel_id}")] for channel_id, title, channel in saved]
            rows.append([InlineKeyboardButton("➕ Добавить канал", callback_data="contest_add_publish_channel")])
            await message.reply_text(f"✅ Канал {chat.title or normalized} сохранён. Теперь выбери канал для публикации:", reply_markup=InlineKeyboardMarkup(rows))
        except Exception:
            await message.reply_text("Не удалось проверить канал. Убедись, что он публичный и бот добавлен туда администратором.")
        return
    if context.user_data.get("awaiting_contest_channels"):
        channel = None
        if message.text:
            candidate = message.text.strip()
            if candidate.startswith("@") and len(candidate) > 1 and " " not in candidate:
                channel = candidate
        origin = getattr(message, "forward_origin", None)
        origin_chat = getattr(origin, "chat", None)
        if origin_chat and getattr(origin_chat, "username", None):
            channel = "@" + origin_chat.username
        legacy_chat = getattr(message, "forward_from_chat", None)
        if legacy_chat and getattr(legacy_chat, "username", None):
            channel = "@" + legacy_chat.username
        if not channel:
            await message.reply_text("Отправь публичный канал в формате @channelname или перешли сообщение из публичного канала.")
            return
        try:
            chat = await context.bot.get_chat(channel)
            bot_member = await get_bot_membership(context, chat.id)
            if bot_member.status not in ("administrator", "creator"):
                await message.reply_text(f"⛔ Сначала добавь бота администратором в {channel}, затем отправь канал ещё раз.")
                return
            stored = context.user_data.setdefault("contest_extra_channels", [])
            normalized = "@" + (chat.username or channel.lstrip("@"))
            if normalized not in stored:
                stored.append(normalized)
            conn = db()
            conn.execute("INSERT OR IGNORE INTO saved_channels(user_id, channel, title) VALUES(?,?,?)", (update.effective_user.id, normalized, chat.title or normalized))
            conn.commit()
            conn.close()
            await message.reply_text(
                f"✅ Канал {normalized} добавлен. Всего дополнительных каналов: {len(stored)}.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("Готово", callback_data="contest_channels_done")],
                    [InlineKeyboardButton("Без дополнительных подписок", callback_data="contest_channels_skip")]
                ]))
        except Exception:
            await message.reply_text("Не удалось проверить канал. Убедись, что канал публичный и бот добавлен туда администратором.")
        return
    if not context.user_data.get("awaiting_contest_content"):
        if message.photo:
            await save_welcome_photo(update, context)
        return
    if message.text and message.text.startswith("/"):
        return
    if message.animation:
        await finish_contest_content(update, context, message.caption_html or "", [{"type": "animation", "file_id": message.animation.file_id}])
        return
    if message.photo or message.video:
        key = f"{message.chat_id}:{message.from_user.id}:{message.media_group_id or message.message_id}"
        groups = context.application.bot_data.setdefault("contest_media_groups", {})
        group = groups.setdefault(key, {"updates": [], "done": False})
        group["updates"].append(update)
        await asyncio.sleep(1.3 if message.media_group_id else 0.2)
        if group["done"]:
            return
        group["done"] = True
        updates = sorted(group["updates"], key=lambda u: u.effective_message.message_id)
        groups.pop(key, None)
        files, post_text = [], ""
        for item in updates:
            m = item.effective_message
            if not post_text:
                post_text = m.caption_html or ""
            if m.photo:
                files.append({"type": "photo", "file_id": m.photo[-1].file_id})
            elif m.video:
                files.append({"type": "video", "file_id": m.video.file_id})
        if len(files) > 10:
            await message.reply_text("⛔ Можно прикрепить не более 10 фото и видео. Отправь материалы ещё раз одним альбомом.")
            return
        await finish_contest_content(update, context, post_text, files)
        return
    if message.text:
        await finish_contest_content(update, context, message.text_html or message.text, [])
        return
    await message.reply_text("Отправь текст конкурса, фото, видео или одну GIF-анимацию.")

async def prompt_contest_channels(message, context):
    context.user_data["awaiting_contest_channels"] = True
    context.user_data["contest_extra_channels"] = []
    await message.reply_text(
        "📢 <b>Третий этап</b>\n\n"
        "Добавьте каналы, на которые пользователям нужно будет подписаться для участия в конкурсе.\n\n"
        "<b>Подписка на канал, в котором проводится конкурс, обязательна и включена по умолчанию.</b>\n\n"
        "Чтобы добавить канал, нужно:\n"
        "1. Добавить бота в ваш канал <b>как администратора</b> (это нужно, чтобы бот мог проверить подписку).\n\n"
        "2. Отправить боту канал в формате @channelname (или переслать сообщение из канала).\n\n"
        "⚠️ Если вы хотите участвовать без дополнительных подписок, нажмите кнопку ниже. Канал проведения конкурса всё равно останется обязательным.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("Готово", callback_data="contest_channels_done")],
            [InlineKeyboardButton("Без дополнительных подписок", callback_data="contest_channels_skip")]
        ]))

async def finish_contest_content(update, context, post_text, media):
    if not post_text and not media:
        await update.effective_message.reply_text("Не удалось получить текст или вложения. Попробуй ещё раз.")
        return
    context.user_data["contest_post"] = {"text": post_text, "media": media}
    context.user_data["awaiting_contest_content"] = False
    await update.effective_message.reply_text(
        "📝 Отправьте текст, который будет отображаться на кнопке, или выберите один из вариантов кнопкой.\n\n"
        "❕ Вы также можете добавить премиум эмодзи в начале текста кнопки.\n\n"
        "🧃 Где будет кнопка — <b>под постом</b> (классическая) или <b>внизу поста</b> (новая) — выберете в конце, перед сохранением конкурса.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🎉 Участвовать", callback_data="contest_button_join")],
            [InlineKeyboardButton("Подробнее", callback_data="contest_button_more"),
             InlineKeyboardButton("Принять участие", callback_data="contest_button_enter")],
            [InlineKeyboardButton("✍️ Свой текст", callback_data="contest_button_custom")]
        ])
    )

async def publish_contest_post(context, publish, post, lot_id, button_text, placement):
    body, media = post.get("text", ""), post.get("media", [])
    conn = db()
    requirement = conn.execute("SELECT required_invites FROM giveaways WHERE id=?", (lot_id,)).fetchone()
    conn.close()
    required_invites = max(0, int(requirement[0] or 0)) if requirement else 0
    if required_invites:
        body = (body + f"\n\n👥 Для участия обязательно пригласи {required_invites} нового друга через бота.").strip()
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(button_text, callback_data=f"lot_join_{lot_id}")]])
    attached = placement == "classic" and len(media) <= 1
    if not media:
        await context.bot.send_message(chat_id=publish, text=body or "🎁 Новый конкурс", parse_mode="HTML", reply_markup=keyboard if attached else None)
    elif media[0]["type"] == "animation":
        await context.bot.send_animation(chat_id=publish, animation=media[0]["file_id"], caption=body or None, parse_mode="HTML", reply_markup=keyboard if attached else None)
    elif len(media) == 1:
        item = media[0]
        if item["type"] == "photo":
            await context.bot.send_photo(chat_id=publish, photo=item["file_id"], caption=body or None, parse_mode="HTML", reply_markup=keyboard if attached else None)
        else:
            await context.bot.send_video(chat_id=publish, video=item["file_id"], caption=body or None, parse_mode="HTML", reply_markup=keyboard if attached else None)
    else:
        items = []
        for i, item in enumerate(media):
            caption = body if i == 0 else None
            if item["type"] == "photo":
                items.append(InputMediaPhoto(media=item["file_id"], caption=caption, parse_mode="HTML" if caption else None))
            else:
                items.append(InputMediaVideo(media=item["file_id"], caption=caption, parse_mode="HTML" if caption else None))
        await context.bot.send_media_group(chat_id=publish, media=items)
    if not attached:
        await context.bot.send_message(chat_id=publish, text=button_text, reply_markup=keyboard)

async def finalize_contest(update, context, pending, placement):
    lot_id = None
    post = context.user_data.get("contest_post") or {
        "text": f"🎁 КОНКУРС: {pending['title']}\n🏆 Приз: {pending['prize']}\n👑 Победителей: {pending['winners']}",
        "media": []
    }
    button_text = context.user_data.get("contest_button_text", "🎉 Участвовать")
    scheduled_at = context.user_data.get("contest_scheduled_at")
    try:
        conn = db()
        cur = conn.execute(
            "INSERT INTO giveaways(title,prize,winners,channel,created_at,creator_id,end_at,target_participants,captcha_enabled,required_invites) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (pending["title"], pending["prize"], pending["winners"], pending["publish"],
             datetime.utcnow().isoformat(), update.effective_user.id,
             context.user_data.get("contest_end_at"),
             context.user_data.get("contest_target_participants"),
             int(bool(context.user_data.get("contest_captcha_enabled", False))), 1)
        )
        lot_id = cur.lastrowid
        for ch in pending["checks"].split(","):
            if ch.strip():
                conn.execute("INSERT OR IGNORE INTO giveaway_channels(giveaway_id,channel) VALUES(?,?)", (lot_id, ch.strip()))
        if scheduled_at:
            payload = {"publish": pending["publish"], "post": post, "lot_id": lot_id,
                       "button_text": button_text, "placement": placement}
            conn.execute(
                "INSERT INTO scheduled_publications(publish_at,payload,status) VALUES(?,?,'pending')",
                (scheduled_at, json.dumps(payload, ensure_ascii=False))
            )
        conn.commit()
        conn.close()

        if scheduled_at:
            when = datetime.fromisoformat(scheduled_at).astimezone(ZoneInfo("Europe/Moscow")).strftime("%d.%m.%Y в %H:%M")
            result_text = f"✅ Конкурс #{lot_id} создан. Публикация запланирована на {when} по московскому времени."
        else:
            await publish_contest_post(context, pending["publish"], post, lot_id, button_text, placement)
            result_text = f"✅ Конкурс #{lot_id} создан и опубликован."

        context.user_data.pop("contest_post", None)
        for key in (
            "contest_pending", "contest_button_text", "contest_publish_channel",
            "contest_publish_title", "contest_scheduled_at", "contest_end_at",
            "contest_target_participants", "contest_captcha_enabled",
            "contest_button_placement", "contest_winners", "contest_title", "contest_prize_draft",
            "contest_saving", "awaiting_contest_end_time",
            "awaiting_contest_end_participants", "awaiting_contest_title",
            "awaiting_contest_prize"
        ):
            context.user_data.pop(key, None)
        await update.effective_message.reply_text(result_text)
    except Exception as e:
        log.exception("Could not save/publish giveaway")
        if lot_id is not None:
            conn = db()
            conn.execute("DELETE FROM scheduled_publications WHERE status='pending' AND payload LIKE ?", (f'%"lot_id": {lot_id}%',))
            conn.execute("DELETE FROM giveaway_channels WHERE giveaway_id=?", (lot_id,))
            conn.execute("DELETE FROM giveaway_entries WHERE giveaway_id=?", (lot_id,))
            conn.execute("DELETE FROM giveaways WHERE id=?", (lot_id,))
            conn.commit()
            conn.close()
        context.user_data["contest_saving"] = False
        await update.effective_message.reply_text(
            "⛔ Не удалось сохранить или опубликовать конкурс. Черновик оставлен — проверь права бота в канале и попробуй нажать «Сохранить конкурс» ещё раз.\n"
            f"Подробность: {e}"
        )

async def admin_giveaway(update: Update, context: ContextTypes.DEFAULT_TYPE):
    parts = update.message.text.split("/contest", 1)[1].strip().split("|")
    fields = [p.strip() for p in parts]
    if len(fields) >= 4:
        # Совместимость со старым форматом команды: количество победителей передавалось прямо в /contest.
        title, prize, count, publish = fields[:4]
        legacy_checks = fields[4] if len(fields) > 4 else ""
    elif len(fields) == 2 and context.user_data.get("contest_winners") and context.user_data.get("contest_publish_channel"):
        title, prize = fields
        publish = context.user_data["contest_publish_channel"]
        count = str(context.user_data["contest_winners"])
        legacy_checks = ""
    elif len(fields) == 3 and context.user_data.get("contest_winners"):
        title, prize, publish = fields
        count = str(context.user_data["contest_winners"])
        legacy_checks = ""
    else:
        await update.message.reply_text("Формат: /contest Название | Приз | @канал_публикации")
        return
    try:
        owner = await context.bot.get_chat_member(publish, update.effective_user.id)
        if owner.status not in ("administrator", "creator"):
            await update.message.reply_text("⛔ Ты должен быть администратором канала, где публикуешь конкурс.")
            return
        bot_member = await get_bot_membership(context, publish)
        if bot_member.status not in ("administrator", "creator"):
            await update.message.reply_text("➕ Сначала добавь @BlackfarmBR_bot в канал администратором с правом публикации сообщений, затем повтори команду.")
            return
    except Exception:
        await update.message.reply_text("Не удалось проверить канал. Укажи публичный @username канала и добавь бота администратором.")
        return
    try:
        winners = max(1, int(count))
    except ValueError:
        await update.message.reply_text("Количество победителей должно быть числом.")
        return
    extra_channels = context.user_data.get("contest_extra_channels", [])
    all_checks = list(dict.fromkeys([publish] + extra_channels + [x.strip() for x in legacy_checks.split(",") if x.strip()]))
    context.user_data["contest_pending"] = {"title": title, "prize": prize, "winners": winners, "publish": publish, "checks": ",".join(all_checks)}
    context.user_data["contest_button_placement"] = "classic"
    context.user_data["contest_captcha_enabled"] = False
    context.user_data.pop("contest_winners", None)
    await show_contest_review(update.message, context)

async def finish_giveaway(app, lot_id):
    # Serialize automatic, manual and participant-limit draws for the same giveaway.
    locks = app.bot_data.setdefault("giveaway_finish_locks", {})
    lock = locks.setdefault(lot_id, asyncio.Lock())
    async with lock:
        conn = db()
        lot = conn.execute("SELECT title, prize, winners, channel, active, required_invites FROM giveaways WHERE id=?", (lot_id,)).fetchone()
        if not lot or not lot[4]:
            conn.close()
            return False
        title, prize, winner_count, channel, _, required_invites = lot
        participants = conn.execute(
            "SELECT e.user_id, COALESCE(u.invited, 0) FROM giveaway_entries e LEFT JOIN users u ON u.user_id=e.user_id WHERE e.giveaway_id=? AND COALESCE(u.invited, 0)>=?",
            (lot_id, int(required_invites or 0))
        ).fetchall()
        # One base ticket plus one extra ticket for every two verified referrals.
        entries = [uid for uid, invited in participants for _ in range(1 + invited // 2)]
        conn.close()
        if not entries:
            return False
        winners = random.sample(entries, min(winner_count, len(entries)))
        mentions = []
        for uid in winners:
            try:
                chat = await app.bot.get_chat(uid)
                display = html.escape(chat.first_name or str(uid))
                mentions.append(f'<a href="tg://user?id={uid}">{display}</a>')
            except Exception:
                mentions.append(f'<a href="tg://user?id={uid}">Участник</a>')
        announcement = (
            f"🏆 <b>Итоги конкурса #{lot_id}</b>\n"
            f"🎁 {html.escape(title)}\n"
            f"Приз: {html.escape(prize)}\n\n"
            "🍍 Победители:\n" +
            "\n".join(f"{i+1}. {name}" for i, name in enumerate(mentions))
        )
        # Keep the giveaway active if Telegram rejects the announcement; the worker can retry.
        await app.bot.send_message(chat_id=channel, text=announcement, parse_mode="HTML")
        conn = db()
        conn.execute("UPDATE giveaways SET active=0 WHERE id=? AND active=1", (lot_id,))
        conn.commit()
        conn.close()
        log.info("Giveaway %s finished", lot_id)
        return True

async def check_giveaway_participant_limit(app, lot_id):
    conn = db()
    row = conn.execute("SELECT g.target_participants, g.active, COUNT(e.user_id) FROM giveaways g LEFT JOIN giveaway_entries e ON e.giveaway_id=g.id WHERE g.id=? GROUP BY g.id", (lot_id,)).fetchone()
    conn.close()
    if row and row[1] and row[0] and row[2] >= row[0]:
        try:
            await finish_giveaway(app, lot_id)
        except Exception:
            log.exception("Could not finish giveaway %s after participant target", lot_id)

async def publish_update(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user or not ADMIN_ID or user.id != ADMIN_ID:
        await update.effective_message.reply_text("⛔ Команда /post доступна только владельцу бота.")
        return
    try:
        await get_bot_membership(context, "@promo_blackru")
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🎮 ИГРАТЬ SWAROVSKI GAME", url="https://t.me/BlackfarmBR_bot?startapp")]
        ])
        announcement = (
            "👑 <b>BLACK RUSSIA | БОЛЬШОЕ ОБНОВЛЕНИЕ</b> 👑\\n\\n"
            "🚀 Мы провели масштабное обновление нашей мини-игры!\\n\\n"
            "✨ <b>ЧТО НОВОГО?</b>\\n"
            "🎨 Обновили интерфейс — стало красивее, удобнее и эффектнее.\\n"
            "🎰 Добавили новые игры в казино — больше азарта и возможностей испытать удачу!\\n"
            "🏢 Исправили ошибки в системе бизнесов — теперь всё работает стабильнее.\\n"
            "⚡ Исправили баги и улучшили игровой функционал.\\n\\n"
            "🎁 <b>СЕКРЕТНЫЕ ПОДАРКИ</b>\\n"
            "В случайный момент отправляю 🧸 <b>МИШЕК</b> и 🪙 <b>BLACK COIN</b> игрокам из топа рейтинга!\\n"
            "🏆 Будь активным, попади в топ и получи шанс забрать награду!\\n\\n"
            "💰 Строй империю, зарабатывай и испытай удачу!\\n"
            "👇 <b>ЖМИ НА КНОПКУ И НАЧИНАЙ ИГРУ!</b>"
        )
        await context.bot.send_message(
            chat_id="@promo_blackru",
            text=announcement,
            parse_mode="HTML",
            reply_markup=keyboard,
            disable_web_page_preview=True
        )
        await update.effective_message.reply_text("✅ Пост обновления опубликован в @promo_blackru с кнопкой «🎮 ИГРАТЬ SWAROVSKI GAME».")
    except Exception as exc:
        log.exception("Could not publish update announcement")
        await update.effective_message.reply_text(
            "❌ Не удалось опубликовать пост. Проверь, что бот — администратор @promo_blackru с правом публикации. "
            f"Ошибка: {exc}"
        )

async def publish_games(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not user:
        return
    try:
        admin = await context.bot.get_chat_member("@promo_blackru", user.id)
        if admin.status not in ("administrator", "creator"):
            await update.effective_message.reply_text("⛔ Команда доступна только администраторам канала @promo_blackru.")
            return
        await get_bot_membership(context, "@promo_blackru")
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("🎮 ИГРАТЬ", url="https://t.me/BlackfarmBR_bot?startapp")]
        ])
        announcement = (
            "🎰 <b>НОВИНКА В EMPIRE SWAROVSKI!</b>\n\n"
            "В игру добавлены казино-игры:\n"
            "🎲 <b>Кости</b> — играй с другими участниками и забирай банк!\n"
            "🎡 <b>Рулетка</b> — делай ставку и проверяй удачу!\n"
            "🚀 <b>Ракетка</b> — следи за ростом множителя и успей забрать выигрыш до падения!\n\n"
            "💰 Испытай удачу, зарабатывай и развивай свою империю!\n\n"
            "👇 <b>ЖМИ НА КНОПКУ И ЗАХОДИ В ИГРУ!</b>"
        )
        await context.bot.send_message(
            chat_id="@promo_blackru",
            text=announcement,
            parse_mode="HTML",
            reply_markup=keyboard,
            disable_web_page_preview=True
        )
        await update.effective_message.reply_text("✅ Анонс казино опубликован в @promo_blackru.")
    except Exception as exc:
        log.exception("Could not publish casino announcement")
        await update.effective_message.reply_text(
            "❌ Не удалось опубликовать. Убедись, что бот — администратор @promo_blackru с правом публикации. "
            f"Ошибка: {exc}"
        )

async def admin_draw(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Формат: /draw ID_конкурса")
        return
    lot_id = int(context.args[0])
    conn = db()
    lot = conn.execute("SELECT creator_id, active FROM giveaways WHERE id=?", (lot_id,)).fetchone()
    conn.close()
    if not lot:
        await update.message.reply_text("Конкурс не найден.")
        return
    creator_id, active = lot
    if update.effective_user.id != creator_id and update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Провести итоги может только создатель конкурса или администратор бота.")
        return
    if not active:
        await update.message.reply_text("Итоги этого конкурса уже подведены.")
        return
    try:
        if await finish_giveaway(context.application, lot_id):
            await update.message.reply_text("✅ Итоги опубликованы в канале.")
        else:
            await update.message.reply_text("Пока никто не участвует в конкурсе.")
    except Exception as e:
        await update.message.reply_text(f"Не удалось опубликовать итоги. Проверь права бота. Ошибка: {e}")

async def scheduled_publication_worker(app):
    while True:
        conn = db()
        now = datetime.now(ZoneInfo("Europe/Moscow")).isoformat()
        due = conn.execute("SELECT id, payload FROM scheduled_publications WHERE status='pending' AND publish_at<=? ORDER BY id", (now,)).fetchall()
        timed_giveaways = conn.execute("SELECT id FROM giveaways WHERE active=1 AND end_at IS NOT NULL AND end_at<=?", (now,)).fetchall()
        conn.close()
        for schedule_id, raw_payload in due:
            try:
                payload = json.loads(raw_payload)
                await publish_contest_post(app, payload["publish"], payload["post"], payload["lot_id"], payload["button_text"], payload["placement"])
                conn = db()
                conn.execute("UPDATE scheduled_publications SET status='published' WHERE id=?", (schedule_id,))
                conn.commit()
                conn.close()
                log.info("Scheduled publication %s completed", schedule_id)
            except Exception:
                log.exception("Scheduled publication %s failed", schedule_id)
        for (lot_id,) in timed_giveaways:
            try:
                await finish_giveaway(app, lot_id)
            except Exception:
                log.exception("Timed giveaway %s could not be finished", lot_id)
        await asyncio.sleep(15)

async def post_init(app):
    me = await app.bot.get_me()
    log.info("Black Russia Stars started as @%s", me.username)
    try:
        await app.bot.set_chat_menu_button(menu_button=MenuButtonDefault())
        log.info("Telegram chat menu button reset to default")
    except Exception:
        log.exception("Could not reset Telegram chat menu button")
    # Telegram keeps old reply keyboards in users' chats until the bot sends
    # ReplyKeyboardRemove. Clear it for known users once after this deployment.
    try:
        conn = db()
        user_ids = [row[0] for row in conn.execute("SELECT user_id FROM users").fetchall()]
        conn.close()
        for user_id in user_ids:
            try:
                await app.bot.send_message(
                    chat_id=user_id,
                    text="🎮 Запуск игры — через кнопку 🔴 EMPIRE SWAROVSKI в меню.",
                    reply_markup=ReplyKeyboardRemove()
                )
            except Exception:
                log.warning("Could not clear reply keyboard for user %s", user_id)
        log.info("Sent reply-keyboard removal to %s known users", len(user_ids))
    except Exception:
        log.exception("Could not clear stored reply keyboards")
    app.bot_data["scheduled_publication_task"] = asyncio.create_task(scheduled_publication_worker(app))

async def post_shutdown(app):
    task = app.bot_data.get("scheduled_publication_task")
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

async def admin_create_promo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not ADMIN_ID or update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Команда доступна только администратору.")
        return
    if len(context.args) < 2 or not context.args[1].isdigit():
        await update.message.reply_text("Формат: /promocreate КОД ЗВЁЗД [ЛИМИТ]\nПример: /promocreate START2027 10 100\\nЛимит 0 или пропущенный — без ограничений.")
        return
    code = context.args[0].strip().upper()
    reward = int(context.args[1])
    max_uses = int(context.args[2]) if len(context.args) > 2 and context.args[2].isdigit() else 0
    if not code or len(code) > 64 or reward < 1 or reward > 1000000 or max_uses < 0:
        await update.message.reply_text("⛔ Проверь код, награду (1–1 000 000) и лимит активаций.")
        return
    conn = db()
    try:
        conn.execute("INSERT INTO promo_codes(code,reward,max_uses,created_at) VALUES(?,?,?,?)", (code,reward,max_uses,datetime.utcnow().isoformat()))
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        await update.message.reply_text("❌ Такой промокод уже существует.")
        return
    conn.close()
    await update.message.reply_text(f"✅ Промокод {code} создан. Награда: {reward} ⭐; лимит активаций: {max_uses or 'без ограничений'}.")

async def admin_minapp_promo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not ADMIN_ID or update.effective_user.id != ADMIN_ID:
        await update.effective_message.reply_text("⛔ Команда доступна только администратору.")
        return
    if len(context.args) < 2:
        await update.effective_message.reply_text(
            "Формат: /minipromo КОД TELEGRAM_ID_ВЛАДЕЛЬЦА [ЛИМИТ] [НАГРАДА]\n"
            "Пример: /minipromo BASHKORT 8212128173 0\n"
            "По умолчанию активировавшему — 3000 ₽. Можно указать награду последним аргументом. Лимит 0 — без ограничений."
        )
        return
    code=context.args[0].strip().upper()
    owner_id=context.args[1].strip()
    max_uses=int(context.args[2]) if len(context.args)>2 and context.args[2].isdigit() else 0
    if not code or len(code)>64 or not code.replace("_","").replace("-","").isalnum() or (owner_id!='0' and not owner_id.isdigit()) or len(owner_id)>20 or max_uses<0:
        await update.effective_message.reply_text("⛔ Проверь код, Telegram ID и лимит.")
        return
    database_url=os.getenv("DATABASE_URL")
    if not database_url:
        await update.effective_message.reply_text("❌ На сервисе бота не настроен DATABASE_URL. Добавь переменную Railway из Mini App.")
        return
    try:
        conn=psycopg2.connect(database_url,sslmode="require")
        cur=conn.cursor()
        cur.execute("INSERT INTO casino_users(telegram_id,username) VALUES(%s,%s) ON CONFLICT(telegram_id) DO NOTHING",(int(owner_id) if owner_id!='0' else 0,"Владелец промокода"))
        cur.execute("INSERT INTO miniapp_promo_codes(code,reward,max_uses,owner_id) VALUES(%s,%s,%s,%s)",(code,reward,max_uses,(int(owner_id) if owner_id!='0' else None)))
        conn.commit();cur.close();conn.close()
        await update.effective_message.reply_text(
            f"✅ Персональный промокод {code} создан в Mini App!\n"
            f"👤 Владелец ID: {owner_id}\n💰 Владельцу: 5000 ₽\n🎁 Активировавшему: 3000 ₽\n"
            f"🔢 Лимит: {max_uses or 'без ограничений'}"
        )
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        if getattr(e,"pgcode",None)=="23505":
            await update.effective_message.reply_text("❌ Такой промокод уже существует в Mini App.")
        else:
            log.exception("Mini App promo creation failed")
            await update.effective_message.reply_text("❌ Не удалось создать код в Mini App. Проверь DATABASE_URL и таблицы промокодов.")

async def admin_give(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not ADMIN_ID or update.effective_user.id != ADMIN_ID:
        await update.effective_message.reply_text("⛔ Команда доступна только администратору.")
        return
    if len(context.args) != 2 or not context.args[0].isdigit() or not context.args[1].isdigit():
        await update.effective_message.reply_text("Формат: /give TELEGRAM_ID СУММА\nПример: /give 7825360083 500000")
        return
    target_id, amount = int(context.args[0]), int(context.args[1])
    if target_id <= 0 or amount <= 0 or amount > 1000000000:
        await update.effective_message.reply_text("⛔ ID и сумма должны быть положительными. Максимум — 1 000 000 000 ₽.")
        return
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        await update.effective_message.reply_text("❌ Не настроен DATABASE_URL.")
        return
    try:
        conn = psycopg2.connect(database_url, sslmode="require")
        cur = conn.cursor()
        cur.execute("INSERT INTO casino_users(telegram_id,username) VALUES(%s,%s) ON CONFLICT(telegram_id) DO NOTHING", (target_id, "Игрок"))
        cur.execute("INSERT INTO empire_admin_grants(telegram_id,amount,created_by) VALUES(%s,%s,%s)", (target_id, amount, update.effective_user.id))
        conn.commit(); cur.close(); conn.close()
        await update.effective_message.reply_text(
            f"✅ Бонус поставлен в очередь для Mini App!\n👤 ID: {target_id}\n💰 Начисление: +{amount:,} ₽\nИгроку нужно открыть Mini App через Telegram, чтобы получить деньги.".replace(",", " ")
        )
    except Exception:
        log.exception("Admin Mini App grant failed")
        try: conn.rollback(); conn.close()
        except Exception: pass
        await update.effective_message.reply_text("❌ Не удалось создать начисление. Проверь DATABASE_URL и доступность Mini App БД.")

async def admin_disable_promo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not ADMIN_ID or update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("⛔ Команда доступна только администратору.")
        return
    if not context.args:
        await update.message.reply_text("Формат: /promodisable КОД")
        return
    conn = db()
    cur = conn.execute("UPDATE promo_codes SET active=0 WHERE code=?", (context.args[0].strip().upper(),))
    conn.commit(); conn.close()
    await update.message.reply_text("✅ Промокод отключён." if cur.rowcount else "❌ Промокод не найден.")


async def admin_reset_top1(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not ADMIN_ID or update.effective_user.id != ADMIN_ID:
        await update.effective_message.reply_text("⛔ Команда доступна только администратору.")
        return
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        await update.effective_message.reply_text("❌ Не настроен DATABASE_URL.")
        return
    confirm = len(context.args) == 1 and context.args[0].lower() == "confirm"
    conn = None
    try:
        conn = psycopg2.connect(database_url, sslmode="require")
        cur = conn.cursor()
        cur.execute("SELECT telegram_id::text, COALESCE(username,'Игрок'), balance::text FROM casino_users ORDER BY balance DESC, telegram_id ASC LIMIT 1")
        row = cur.fetchone()
        if not row:
            await update.effective_message.reply_text("В игре пока нет игроков.")
            return
        target_id, username, balance = row
        if not confirm:
            await update.effective_message.reply_text(
                f"🏆 Сейчас на 1-м месте: {username}\\n🆔 ID: {target_id}\\n💰 Баланс: {balance} ₽\\n\\n"
                "Чтобы обнулить только баланс этого игрока, отправь команду: /reset_top1 confirm"
            )
            return
        cur.execute("BEGIN")
        cur.execute("SELECT telegram_id::text, COALESCE(username,'Игрок'), balance::text FROM casino_users ORDER BY balance DESC, telegram_id ASC LIMIT 1 FOR UPDATE")
        row = cur.fetchone()
        if not row or row[0] != target_id or row[2] != balance:
            conn.rollback()
            await update.effective_message.reply_text("⚠️ Топ изменился. Повтори /reset_top1, чтобы проверить нового лидера.")
            return
        amount = int(balance)
        if amount > 0:
            cur.execute("UPDATE casino_users SET balance=0 WHERE telegram_id=%s", (target_id,))
            cur.execute("INSERT INTO casino_transactions(telegram_id,amount,kind) VALUES(%s,%s,'admin_balance_reset')", (target_id, str(-amount)))
        conn.commit()
        await update.effective_message.reply_text(
            f"✅ Баланс игрока на 1-м месте обнулён.\\n👤 {username}\\n🆔 ID: {target_id}\\n💰 Было: {balance} ₽\\n💰 Стало: 0 ₽"
        )
    except Exception:
        if conn:
            conn.rollback()
        log.exception("Admin top-1 balance reset failed")
        await update.effective_message.reply_text("❌ Не удалось обнулить баланс. Проверь подключение к базе Mini App.")
    finally:
        if conn:
            conn.close()

def main():
    if not TOKEN:
        raise RuntimeError("Set BOT_TOKEN in Railway Variables")
    app = Application.builder().token(TOKEN).post_init(post_init).post_shutdown(post_shutdown).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("user", admin_user_profile))
    app.add_handler(CommandHandler("promocreate", admin_create_promo))
    app.add_handler(CommandHandler("minipromo", admin_minapp_promo))
    app.add_handler(CommandHandler("give", admin_give))
    app.add_handler(CommandHandler("reset_top1", admin_reset_top1))
    app.add_handler(CommandHandler("promodisable", admin_disable_promo))
    app.add_handler(CommandHandler("contest", admin_giveaway))
    app.add_handler(CommandHandler("draw", admin_draw))
    app.add_handler(CommandHandler("publish_games", publish_games))
    app.add_handler(CommandHandler("post", publish_update))
    app.add_handler(CommandHandler("bunker", bunker_cmd))
    app.add_handler(CommandHandler("bunkerstart", bunker_start_cmd))
    app.add_handler(CommandHandler("bunkervote", bunker_vote_cmd))
    app.add_handler(CommandHandler("bunkernext", bunker_next_cmd))
    app.add_handler(MessageHandler((filters.TEXT & ~filters.COMMAND) | filters.PHOTO | filters.VIDEO | filters.ANIMATION, contest_content_message))
    app.add_handler(CallbackQueryHandler(callbacks))
    app.run_polling()

DB_PATH = os.getenv("DB_PATH", "stars.db")
FIELDS = ["profession", "age", "health", "hobby", "baggage", "phobia", "special"]
LABELS = {
    "profession": "👨‍🔧 Профессия", "age": "🎂 Возраст", "health": "🩺 Здоровье",
    "hobby": "🎯 Хобби", "baggage": "🎒 Багаж", "phobia": "😨 Фобия", "special": "🃏 Спецкарта"
}
VALUES = {
    "profession": ["Врач-хирург", "Инженер-энергетик", "Фермер", "Повар", "Спасатель", "Учитель", "Психолог", "Механик", "Химик", "Строитель", "Программист", "Военный"],
    "age": ["19 лет", "24 года", "31 год", "38 лет", "45 лет", "52 года", "60 лет", "67 лет"],
    "health": ["Полностью здоров", "Астма", "Сломана рука", "Диабет", "Слабое зрение", "Иммунитет снижен", "Отличная физическая форма", "Аллергия на пыль"],
    "hobby": ["Рыбалка", "Охота", "Садоводство", "Радиотехника", "Первая помощь", "Кулинария", "Картография", "Ремонт техники", "Спорт", "Выживание"],
    "baggage": ["Аптечка", "Набор инструментов", "Фильтр для воды", "Семена овощей", "Рация", "Топор", "Запас еды на 3 дня", "Книга по медицине", "Фонарик и батарейки", "Пустые руки"],
    "phobia": ["Темнота", "Замкнутые пространства", "Высота", "Кровь", "Одиночество", "Насекомые", "Вода", "Нет фобии"],
    "special": ["Можно открыть любую характеристику повторно", "Обменяться багажом с игроком", "Иммунитет от одного голосования", "Дополнительный голос", "Скрыть одну характеристику до финала", "Ничего особенного"]
}

def conn():
    c = sqlite3.connect(DB_PATH)
    c.execute("""CREATE TABLE IF NOT EXISTS bunker_games(chat_id INTEGER PRIMARY KEY, creator_id INTEGER NOT NULL, status TEXT NOT NULL, round_no INTEGER NOT NULL DEFAULT 0, target INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS bunker_players(chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL, username TEXT, display_name TEXT NOT NULL, card TEXT NOT NULL, alive INTEGER NOT NULL DEFAULT 1, revealed INTEGER NOT NULL DEFAULT 0, UNIQUE(chat_id,user_id))""")
    c.execute("""CREATE TABLE IF NOT EXISTS bunker_votes(chat_id INTEGER NOT NULL, round_no INTEGER NOT NULL, voter_id INTEGER NOT NULL, target_id INTEGER NOT NULL, UNIQUE(chat_id,round_no,voter_id))""")
    c.commit()
    return c

def name(user):
    return user.full_name or ("@" + user.username if user.username else str(user.id))

def card():
    return json.dumps({k: random.choice(v) for k,v in VALUES.items()}, ensure_ascii=False)

def state(chat_id):
    c=conn()
    game=c.execute("SELECT creator_id,status,round_no,target FROM bunker_games WHERE chat_id=?",(chat_id,)).fetchone()
    players=c.execute("SELECT user_id,username,display_name,alive,revealed FROM bunker_players WHERE chat_id=? ORDER BY user_id",(chat_id,)).fetchall()
    c.close()
    return game,players

async def bunker_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat=update.effective_chat; user=update.effective_user
    if chat.type=="private":
        await update.effective_message.reply_text("🎲 «Бункер» запускается в групповом чате. Добавь меня в группу и напиши /bunker.")
        return
    c=conn(); old=c.execute("SELECT status FROM bunker_games WHERE chat_id=?",(chat.id,)).fetchone()
    if old and old[0] in ("registration","playing"):
        c.close(); await update.effective_message.reply_text("В этом чате уже идёт игра «Бункер»."); return
    c.execute("DELETE FROM bunker_players WHERE chat_id=?",(chat.id,))
    c.execute("DELETE FROM bunker_votes WHERE chat_id=?",(chat.id,))
    c.execute("INSERT OR REPLACE INTO bunker_games(chat_id,creator_id,status,round_no,target,created_at) VALUES(?,?,'registration',0,0,?)",(chat.id,user.id,datetime.utcnow().isoformat()))
    c.commit(); c.close()
    kb=InlineKeyboardMarkup([[InlineKeyboardButton("🧍 Войти в игру",callback_data=f"bunker_join_{chat.id}")]])
    await update.effective_message.reply_text("☢️ <b>Бункер — регистрация открыта!</b>\n\nПосле катастрофы мест хватит только половине игроков. Получи карточку, раскрывай характеристики и убеждай чат, что полезен для выживания.\n\n👥 Нужно минимум 8 игроков.\nНажми «Войти в игру». Создатель запускает игру командой /bunkerstart.",parse_mode="HTML",reply_markup=kb)

async def bunker_start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id=update.effective_chat.id; game,players=state(chat_id)
    if not game or game[1]!="registration":
        await update.effective_message.reply_text("Нет открытой регистрации. Напиши /bunker."); return
    if update.effective_user.id!=game[0] and int(os.getenv("ADMIN_ID","0"))!=update.effective_user.id:
        await update.effective_message.reply_text("Запустить игру может создатель или администратор бота."); return
    if len(players)<8:
        await update.effective_message.reply_text(f"Нужно минимум 8 игроков. Сейчас: {len(players)}."); return
    target=len(players)//2
    c=conn(); c.execute("UPDATE bunker_games SET status='playing',round_no=1,target=? WHERE chat_id=?",(target,chat_id)); c.commit(); c.close()
    await update.effective_message.reply_text(f"🚨 <b>Катастрофа произошла!</b>\nИгроков: {len(players)}. Мест в бункере: {target}.\n\nРаунд 1 — раскрывайте характеристики и аргументируйте в чате. Карточки отправлены в личку.",parse_mode="HTML")
    c=conn()
    for uid,_,display,alive,_ in players:
        row=c.execute("SELECT card FROM bunker_players WHERE chat_id=? AND user_id=?",(chat_id,uid)).fetchone()
        try:
            values=json.loads(row[0])
            kb=InlineKeyboardMarkup([[InlineKeyboardButton("🔓 Раскрыть характеристику раунда",callback_data=f"bunker_reveal_{chat_id}")]])
            await context.bot.send_message(uid,"☢️ <b>Твоя карточка персонажа</b>\n\n"+"\n".join(f"{LABELS[k]}: <b>{v}</b>" for k,v in values.items())+"\n\nКаждый раунд раскрывай одну характеристику в чат и доказывай, почему тебя нельзя изгонять.",parse_mode="HTML",reply_markup=kb)
        except Exception:
            await context.bot.send_message(chat_id,f"⚠️ {html.escape(display)}: открой личку бота и нажми /start, чтобы получить карточку.")
    c.close()
    await update.effective_message.reply_text("Когда игроки раскроют характеристики и обсудят их, создатель запускает голосование: /bunkervote")

async def bunker_vote_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id=update.effective_chat.id; game,players=state(chat_id)
    if not game or game[1]!="playing":
        await update.effective_message.reply_text("Игра «Бункер» не запущена."); return
    alive=[(uid,n) for uid,_,n,a,_ in players if a]
    if len(alive)<=game[3]:
        await update.effective_message.reply_text("🏆 Бункер заполнен! Выжившие делят победу."); return
    c=conn(); c.execute("DELETE FROM bunker_votes WHERE chat_id=? AND round_no=?",(chat_id,game[2])); c.commit(); c.close()
    kb=InlineKeyboardMarkup([[InlineKeyboardButton("🚪 Изгнать: "+n[:45],callback_data=f"bunker_vote_{chat_id}_{uid}")] for uid,n in alive])
    await update.effective_message.reply_text(f"🗳 <b>Голосование раунда {game[2]}</b>\nВыберите игрока для изгнания. Голосуют только участники, каждый один раз.",parse_mode="HTML",reply_markup=kb)

async def bunker_next_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id=update.effective_chat.id; game,players=state(chat_id)
    if not game or game[1]!="playing":
        await update.effective_message.reply_text("Игра «Бункер» не запущена."); return
    if update.effective_user.id!=game[0] and int(os.getenv("ADMIN_ID","0"))!=update.effective_user.id:
        await update.effective_message.reply_text("Следующий раунд запускает создатель игры."); return
    c=conn(); alive=c.execute("SELECT COUNT(*) FROM bunker_players WHERE chat_id=? AND alive=1",(chat_id,)).fetchone()[0]
    c.execute("UPDATE bunker_games SET round_no=round_no+1 WHERE chat_id=?",(chat_id,)); c.execute("UPDATE bunker_players SET revealed=0 WHERE chat_id=?",(chat_id,)); c.commit(); c.close()
    game,players=state(chat_id)
    await update.effective_message.reply_text(f"🔄 Раунд {game[2]}. Раскройте следующую характеристику в личке, затем обсудите её в чате.")
    for uid,_,_,a,_ in players:
        if a:
            try: await context.bot.send_message(uid,f"Раунд {game[2]}: раскрой характеристику в группе.",reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔓 Раскрыть характеристику",callback_data=f"bunker_reveal_{chat_id}")]]))
            except Exception: pass

async def bunker_callback(q,context):
    data=q.data
    if data.startswith("bunker_join_"):
        chat_id=int(data.removeprefix("bunker_join_")); game,players=state(chat_id)
        if not game or game[1]!="registration": await q.answer("Регистрация закрыта.",show_alert=True); return
        if any(p[0]==q.from_user.id for p in players): await q.answer("Ты уже зарегистрирован!",show_alert=True); return
        c=conn(); c.execute("INSERT INTO bunker_players(chat_id,user_id,username,display_name,card) VALUES(?,?,?,?,?)",(chat_id,q.from_user.id,q.from_user.username,name(q.from_user),card())); c.commit()
        count=c.execute("SELECT COUNT(*) FROM bunker_players WHERE chat_id=?",(chat_id,)).fetchone()[0]; c.close()
        await q.answer("Ты в игре! Открой личку бота /start.")
        await context.bot.send_message(chat_id,f"✅ {html.escape(name(q.from_user))} присоединился. Игроков: {count}")
        return
    if data.startswith("bunker_reveal_"):
        chat_id=int(data.removeprefix("bunker_reveal_")); game,players=state(chat_id)
        player=next((p for p in players if p[0]==q.from_user.id and p[3]),None)
        if not game or game[1]!="playing" or not player: await q.answer("Ты не участник активной игры.",show_alert=True); return
        c=conn(); row=c.execute("SELECT card,revealed FROM bunker_players WHERE chat_id=? AND user_id=?",(chat_id,q.from_user.id)).fetchone()
        index=min(row[1],len(FIELDS)-1); field=FIELDS[index]; val=json.loads(row[0])[field]
        c.execute("UPDATE bunker_players SET revealed=revealed+1 WHERE chat_id=? AND user_id=?",(chat_id,q.from_user.id)); c.commit(); c.close()
        await q.answer("Характеристика раскрыта!")
        await context.bot.send_message(chat_id,f"☢️ <b>{html.escape(player[2])}</b> раскрывает: {LABELS[field]} — <b>{html.escape(val)}</b>\n\n🎤 Объясни чату, почему тебя нельзя изгонять!",parse_mode="HTML")
        return
    if data.startswith("bunker_vote_"):
        _,_,chatraw,targetraw=data.split("_",3); chat_id=int(chatraw); target_id=int(targetraw)
        game,players=state(chat_id)
        voter=next((p for p in players if p[0]==q.from_user.id and p[3]),None); target=next((p for p in players if p[0]==target_id and p[3]),None)
        if not game or game[1]!="playing" or not voter or not target or target_id==q.from_user.id:
            await q.answer("Голосовать могут живые игроки за другого живого участника.",show_alert=True); return
        c=conn()
        try: c.execute("INSERT INTO bunker_votes(chat_id,round_no,voter_id,target_id) VALUES(?,?,?,?)",(chat_id,game[2],q.from_user.id,target_id)); c.commit()
        except sqlite3.IntegrityError: c.close(); await q.answer("Ты уже голосовал!",show_alert=True); return
        votes=c.execute("SELECT target_id,COUNT(*) FROM bunker_votes WHERE chat_id=? AND round_no=? GROUP BY target_id",(chat_id,game[2])).fetchall()
        total=c.execute("SELECT COUNT(*) FROM bunker_votes WHERE chat_id=? AND round_no=?",(chat_id,game[2])).fetchone()[0]
        alive=c.execute("SELECT COUNT(*) FROM bunker_players WHERE chat_id=? AND alive=1",(chat_id,)).fetchone()[0]; c.close()
        await q.answer("Голос принят!")
        if total>=alive and votes:
            top=max(v[1] for v in votes); expelled=random.choice([v[0] for v in votes if v[1]==top])
            c=conn(); c.execute("UPDATE bunker_players SET alive=0 WHERE chat_id=? AND user_id=?",(chat_id,expelled))
            remaining=c.execute("SELECT user_id,display_name FROM bunker_players WHERE chat_id=? AND alive=1",(chat_id,)).fetchall(); c.commit(); c.close()
            expelled_name=next((p[2] for p in players if p[0]==expelled),"Игрок")
            await context.bot.send_message(chat_id,f"🚪 Изгнан: <b>{html.escape(expelled_name)}</b> ({top} голосов).",parse_mode="HTML")
            if len(remaining)<=game[3]:
                await context.bot.send_message(chat_id,"🏆 <b>ФИНАЛ!</b> Выжившие делят победу:\n"+"\n".join(html.escape(n) for _,n in remaining),parse_mode="HTML")
                c=conn(); c.execute("UPDATE bunker_games SET status='finished' WHERE chat_id=?",(chat_id,)); c.commit(); c.close()
            else: await context.bot.send_message(chat_id,"Раунд завершён. Обсудите и запустите следующий: /bunkernext")


if __name__ == "__main__":
    main()
