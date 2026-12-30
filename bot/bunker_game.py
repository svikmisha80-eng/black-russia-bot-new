import os, sqlite3, json, random, html
from datetime import datetime
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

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
