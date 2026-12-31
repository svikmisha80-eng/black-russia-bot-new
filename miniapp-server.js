const http=require('http'),fs=require('fs'),path=require('path'),crypto=require('crypto');
const {Pool}=require('pg');
const root=path.join(__dirname,'webapp'),port=Number(process.env.PORT||8080);
const MAINTENANCE_MODE=false;
const pool=new Pool({connectionString:process.env.DATABASE_URL,ssl:process.env.DATABASE_URL?{rejectUnauthorized:false}:undefined,max:10});
async function initDb(){
 await pool.query("CREATE TABLE IF NOT EXISTS casino_users(telegram_id BIGINT PRIMARY KEY,username TEXT NOT NULL DEFAULT 'Игрок',balance BIGINT NOT NULL DEFAULT 1500 CHECK(balance>=0),created_at TIMESTAMPTZ NOT NULL DEFAULT NOW());"+
 "CREATE TABLE IF NOT EXISTS casino_rooms(id BIGSERIAL PRIMARY KEY,code TEXT UNIQUE NOT NULL,host_id BIGINT NOT NULL REFERENCES casino_users(telegram_id),stake BIGINT NOT NULL CHECK(stake>=1500),status TEXT NOT NULL DEFAULT 'waiting',result JSONB,created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),finished_at TIMESTAMPTZ);"+
 "CREATE TABLE IF NOT EXISTS casino_players(room_id BIGINT NOT NULL REFERENCES casino_rooms(id) ON DELETE CASCADE,telegram_id BIGINT NOT NULL REFERENCES casino_users(telegram_id),username TEXT NOT NULL,joined_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),rolls JSONB NOT NULL DEFAULT '[]'::jsonb,PRIMARY KEY(room_id,telegram_id));"+
 "CREATE TABLE IF NOT EXISTS casino_transactions(id BIGSERIAL PRIMARY KEY,telegram_id BIGINT NOT NULL REFERENCES casino_users(telegram_id),room_id BIGINT REFERENCES casino_rooms(id),amount BIGINT NOT NULL,kind TEXT NOT NULL,created_at TIMESTAMPTZ NOT NULL DEFAULT NOW());"+
 "CREATE TABLE IF NOT EXISTS casino_rocket_rounds(id BIGSERIAL PRIMARY KEY,telegram_id BIGINT NOT NULL REFERENCES casino_users(telegram_id),stake BIGINT NOT NULL,crash_at NUMERIC(6,2) NOT NULL,started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),status TEXT NOT NULL DEFAULT 'running',cashout_multiplier NUMERIC(6,2),payout BIGINT,finished_at TIMESTAMPTZ);"+"CREATE UNIQUE INDEX IF NOT EXISTS casino_rocket_one_active ON casino_rocket_rounds(telegram_id) WHERE status='running';CREATE TABLE IF NOT EXISTS casino_rocket_live_rounds(id BIGSERIAL PRIMARY KEY,crash_at NUMERIC(6,2) NOT NULL,started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),status TEXT NOT NULL DEFAULT 'running',finished_at TIMESTAMPTZ);CREATE INDEX IF NOT EXISTS casino_rocket_live_rounds_status ON casino_rocket_live_rounds(status,id DESC);CREATE TABLE IF NOT EXISTS casino_rocket_live_bets(id BIGSERIAL PRIMARY KEY,round_id BIGINT NOT NULL REFERENCES casino_rocket_live_rounds(id) ON DELETE CASCADE,telegram_id BIGINT NOT NULL REFERENCES casino_users(telegram_id),username TEXT NOT NULL,stake BIGINT NOT NULL,status TEXT NOT NULL DEFAULT 'active',cashout_multiplier NUMERIC(6,2),payout BIGINT,created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),UNIQUE(round_id,telegram_id));"+"ALTER TABLE casino_rooms ADD COLUMN IF NOT EXISTS countdown_started_at TIMESTAMPTZ;"+"CREATE TABLE IF NOT EXISTS empire_leaderboard(telegram_id BIGINT PRIMARY KEY,username TEXT NOT NULL DEFAULT 'Игрок',capital BIGINT NOT NULL DEFAULT 0,level INTEGER NOT NULL DEFAULT 1,assets INTEGER NOT NULL DEFAULT 0,updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW());"+"CREATE TABLE IF NOT EXISTS empire_chat_messages(id BIGSERIAL PRIMARY KEY,telegram_id BIGINT NOT NULL REFERENCES casino_users(telegram_id) ON DELETE CASCADE,username TEXT NOT NULL,message TEXT NOT NULL CHECK(char_length(message)<=500),created_at TIMESTAMPTZ NOT NULL DEFAULT NOW());"+"CREATE TABLE IF NOT EXISTS empire_families(id BIGSERIAL PRIMARY KEY,name TEXT NOT NULL UNIQUE,leader_id BIGINT NOT NULL REFERENCES casino_users(telegram_id),created_at TIMESTAMPTZ NOT NULL DEFAULT NOW());"+"CREATE TABLE IF NOT EXISTS empire_family_members(family_id BIGINT NOT NULL REFERENCES empire_families(id) ON DELETE CASCADE,telegram_id BIGINT NOT NULL REFERENCES casino_users(telegram_id) ON DELETE CASCADE,role TEXT NOT NULL DEFAULT 'member',joined_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),PRIMARY KEY(family_id,telegram_id),UNIQUE(telegram_id));"+"ALTER TABLE casino_users ADD COLUMN IF NOT EXISTS selected_server INTEGER;"+"CREATE TABLE IF NOT EXISTS miniapp_promo_codes(code TEXT PRIMARY KEY,reward BIGINT NOT NULL CHECK(reward>0),max_uses INTEGER NOT NULL DEFAULT 0,uses INTEGER NOT NULL DEFAULT 0,active BOOLEAN NOT NULL DEFAULT TRUE,created_at TIMESTAMPTZ NOT NULL DEFAULT NOW());"+"ALTER TABLE miniapp_promo_codes ADD COLUMN IF NOT EXISTS owner_id BIGINT REFERENCES casino_users(telegram_id);"+"CREATE TABLE IF NOT EXISTS miniapp_promo_redemptions(code TEXT NOT NULL REFERENCES miniapp_promo_codes(code),telegram_id BIGINT NOT NULL REFERENCES casino_users(telegram_id),redeemed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),PRIMARY KEY(code,telegram_id));"+"CREATE INDEX IF NOT EXISTS empire_chat_messages_created ON empire_chat_messages(id DESC);"+"CREATE INDEX IF NOT EXISTS empire_leaderboard_capital ON empire_leaderboard(capital DESC,updated_at ASC);"+"CREATE INDEX IF NOT EXISTS casino_rooms_status_created ON casino_rooms(status,created_at DESC);"+"CREATE TABLE IF NOT EXISTS empire_admin_grants(id BIGSERIAL PRIMARY KEY,telegram_id BIGINT NOT NULL,amount BIGINT NOT NULL CHECK(amount>0),created_by BIGINT NOT NULL,created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),claimed_at TIMESTAMPTZ);"+"CREATE TABLE IF NOT EXISTS empire_daily_referrals(referrer_id BIGINT NOT NULL REFERENCES casino_users(telegram_id),invitee_id BIGINT PRIMARY KEY REFERENCES casino_users(telegram_id),created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())");
}
function verifyInitData(data){
 if(!process.env.BOT_TOKEN||!data)throw Error('Открой игру через Telegram-бота.');
 const p=new URLSearchParams(data),hash=p.get('hash');if(!hash)throw Error('Не удалось проверить Telegram-профиль.');
 p.delete('hash');const now=Math.floor(Date.now()/1000),authDate=Number(p.get('auth_date')||0);
 if(!authDate||now-authDate>86400||authDate>now+60)throw Error('Сессия Telegram устарела. Перезапусти Mini App.');
 const check=Array.from(p.entries()).sort((a,b)=>a[0].localeCompare(b[0])).map(x=>x[0]+'='+x[1]).join('\n');
 const secret=crypto.createHmac('sha256','WebAppData').update(process.env.BOT_TOKEN).digest();
 const calc=crypto.createHmac('sha256',secret).update(check).digest('hex'),a=Buffer.from(calc,'hex'),b=Buffer.from(hash,'hex');
 if(a.length!==b.length||!crypto.timingSafeEqual(a,b))throw Error('Проверка Telegram не пройдена.');
 const raw=p.get('user');if(!raw)throw Error('Telegram не передал данные игрока.');
 const u=JSON.parse(raw);if(!u.id)throw Error('Не найден ID Telegram.');
 return{id:String(u.id),name:[u.first_name,u.last_name].filter(Boolean).join(' ').slice(0,80)||'Игрок',first_name:u.first_name||'',last_name:u.last_name||'',username:u.username||'',photo_url:u.photo_url||''};
}
function send(res,status,data){res.writeHead(status,{'Content-Type':'application/json; charset=utf-8','Cache-Control':'no-store'});res.end(JSON.stringify(data));}
function readBody(req){return new Promise((ok,no)=>{let s='';req.on('data',c=>{s+=c;if(s.length>16000)no(Error('Слишком большой запрос.'));});req.on('end',()=>{try{ok(s?JSON.parse(s):{});}catch(e){no(Error('Некорректный JSON.'));}});req.on('error',no);});}
function isAdmin(u){return String(u?.id||'')==='7825360083'||(!!process.env.ADMIN_ID&&String(u.id)===String(process.env.ADMIN_ID));}
async function auth(req){const u=verifyInitData(req.headers['x-telegram-init-data']);await pool.query("INSERT INTO casino_users(telegram_id,username) VALUES($1,$2) ON CONFLICT(telegram_id) DO UPDATE SET username=EXCLUDED.username",[u.id,u.name]);return u;}
async function getRoom(db,code){const q=await db.query('SELECT * FROM casino_rooms WHERE code=$1',[String(code||'').toUpperCase()]);if(!q.rowCount)return null;const r=q.rows[0],p=await db.query('SELECT telegram_id::text AS telegram_id,username,rolls FROM casino_players WHERE room_id=$1 ORDER BY joined_at',[r.id]);return{id:r.id,code:r.code,hostId:String(r.host_id),stake:Number(r.stake),status:r.status,result:r.result,countdownStartedAt:r.countdown_started_at,players:p.rows.map(x=>({id:x.telegram_id,name:x.username,rolls:x.rolls})),pot:Number(r.stake)*p.rowCount,createdAt:r.created_at};}
async function resolveDueCountdown(code){
 const c=await pool.connect();try{await c.query('BEGIN');const q=await c.query('SELECT * FROM casino_rooms WHERE code=$1 FOR UPDATE',[String(code||'').toUpperCase()]);if(!q.rowCount){await c.query('COMMIT');return;}const r=q.rows[0];if(r.status!=='countdown'||!r.countdown_started_at||Date.now()-new Date(r.countdown_started_at).getTime()<10000){await c.query('COMMIT');return;}
 const ps=await c.query('SELECT telegram_id::text AS telegram_id,username FROM casino_players WHERE room_id=$1 ORDER BY joined_at',[r.id]);
 if(ps.rowCount<2){await c.query("UPDATE casino_rooms SET status='waiting',countdown_started_at=NULL WHERE id=$1",[r.id]);await c.query('COMMIT');return;}
 const all=ps.rows.map(x=>({id:x.telegram_id,name:x.username,rolls:[]}));let alive=all,round=0;while(alive.length>1&&round<50){round++;for(const player of alive){const d1=crypto.randomInt(1,7),d2=crypto.randomInt(1,7);player.rolls.push({dice1:d1,dice2:d2,total:d1+d2});}const best=Math.max(...alive.map(x=>x.rolls[x.rolls.length-1].total));alive=alive.filter(x=>x.rolls[x.rolls.length-1].total===best);}
 const winner=alive.length===1?alive[0]:alive[crypto.randomInt(0,alive.length)],pot=Number(r.stake)*ps.rowCount,result={winnerId:winner.id,winnerName:winner.name,pot,rounds:round,players:all};
 await c.query("UPDATE casino_rooms SET status='finished',result=$1,finished_at=NOW() WHERE id=$2",[JSON.stringify(result),r.id]);await c.query('UPDATE casino_users SET balance=balance+$1 WHERE telegram_id=$2',[pot,winner.id]);await c.query("INSERT INTO casino_transactions(telegram_id,room_id,amount,kind) VALUES($1,$2,$3,'win')",[winner.id,r.id,pot]);for(const player of all)await c.query('UPDATE casino_players SET rolls=$1 WHERE room_id=$2 AND telegram_id=$3',[JSON.stringify(player.rolls),r.id,player.id]);await c.query('COMMIT');
 }catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
}
function newCode(){return crypto.randomBytes(4).toString('hex').toUpperCase().slice(0,6);}
async function api(req,res,url){
 try{
 const u=await auth(req),m=req.method||'GET',p=url.pathname.split('/').filter(Boolean);
 if(!isAdmin(u))return send(res,403,{error:'Доступ временно открыт только администраторам.'});
 const referral=String(url.searchParams.get('ref')||'');if(/^\d{1,20}$/.test(referral)&&referral!==u.id){await pool.query('INSERT INTO empire_daily_referrals(referrer_id,invitee_id) SELECT $1,$2 WHERE EXISTS(SELECT 1 FROM casino_users WHERE telegram_id=$1) ON CONFLICT(invitee_id) DO NOTHING',[referral,u.id]);}
 if(url.pathname==='/api/daily/invite/claim'&&m==='POST'){const c=await pool.connect();try{await c.query('BEGIN');await c.query('SELECT telegram_id FROM casino_users WHERE telegram_id=$1 FOR UPDATE',[u.id]);const old=await c.query('SELECT 1 FROM casino_transactions WHERE telegram_id=$1 AND kind=\'daily_invite_reward\' AND created_at>=date_trunc(\'day\',NOW())',[u.id]);if(old.rowCount)throw Error('Награда за приглашение уже получена сегодня.');const invited=await c.query('SELECT invitee_id FROM empire_daily_referrals WHERE referrer_id=$1 AND created_at>=date_trunc(\'day\',NOW()) LIMIT 1',[u.id]);if(!invited.rowCount)throw Error('Пока нет подтверждённого нового игрока. Пригласи друга по своей ссылке и дождись, пока он откроет игру.');await c.query('UPDATE casino_users SET balance=balance+1500 WHERE telegram_id=$1',[u.id]);await c.query("INSERT INTO casino_transactions(telegram_id,amount,kind) VALUES($1,1500,'daily_invite_reward')",[u.id]);await c.query('COMMIT');const q=await pool.query('SELECT balance FROM casino_users WHERE telegram_id=$1',[u.id]);return send(res,200,{ok:true,reward:1500,balance:Number(q.rows[0].balance)});}catch(e){await c.query('ROLLBACK');return send(res,400,{error:e.message||'Не удалось проверить задание.'});}finally{c.release();}}
 if(url.pathname==='/api/subscription/check'&&m==='GET'){
  if(!process.env.BOT_TOKEN)return send(res,500,{error:'Не настроен токен Telegram-бота.'});
  const r=await fetch('https://api.telegram.org/bot'+process.env.BOT_TOKEN+'/getChatMember?chat_id=@promo_blackru&user_id='+encodeURIComponent(u.id));
  const d=await r.json();
  if(!d.ok)return send(res,500,{error:'Не удалось проверить канал. Добавь бота администратором @promo_blackru.'});
  const status=d.result?.status,subscribed=['creator','administrator','member'].includes(status)||(status==='restricted'&&d.result?.is_member===true);
  return send(res,200,{subscribed});
 }

 if(url.pathname==='/api/family'&&m==='GET'){
  const q=await pool.query("SELECT f.id,f.name,f.leader_id::text AS leader_id,f.created_at,COUNT(m.telegram_id)::int AS members FROM empire_families f JOIN empire_family_members m ON m.family_id=f.id WHERE f.id=(SELECT family_id FROM empire_family_members WHERE telegram_id=$1) GROUP BY f.id",[u.id]);
  if(!q.rowCount)return send(res,200,{family:null});
  const f=q.rows[0],members=await pool.query("SELECT m.telegram_id::text AS id,c.username,m.role,m.joined_at FROM empire_family_members m JOIN casino_users c ON c.telegram_id=m.telegram_id WHERE m.family_id=$1 ORDER BY m.role='leader' DESC,m.joined_at",[f.id]);
  return send(res,200,{family:{id:f.id,name:f.name,leaderId:f.leader_id,createdAt:f.created_at,members:f.members,players:members.rows}});
 }
 if(url.pathname==='/api/family/create'&&m==='POST'){
  return send(res,503,{error:'Создание семьи временно отключено: основной баланс ещё не подтверждается сервером. Деньги не списываются.'});
  const body=await readBody(req),name=String(body.name||'').trim(),reportedCash=Math.floor(Number(body.cash)||0);
  if(name.length<3||name.length>24||!/^[\p{L}\p{N} _-]+$/u.test(name))return send(res,400,{error:'Название семьи: от 3 до 24 букв, цифр, пробелов, дефисов или подчёркиваний.'});
  if(reportedCash<500000)return send(res,400,{error:'Для создания семьи нужно 500 000 ₽.'});
  const c=await pool.connect();try{await c.query('BEGIN');const old=await c.query('SELECT family_id FROM empire_family_members WHERE telegram_id=$1 FOR UPDATE',[u.id]);if(old.rowCount)throw Error('Ты уже состоишь в семье.');const f=await c.query('INSERT INTO empire_families(name,leader_id) VALUES($1,$2) RETURNING id,name,leader_id::text AS leader_id,created_at',[name,u.id]);await c.query("INSERT INTO empire_family_members(family_id,telegram_id,role) VALUES($1,$2,'leader')",[f.rows[0].id,u.id]);await c.query('COMMIT');return send(res,201,{ok:true,family:{id:f.rows[0].id,name:f.rows[0].name,leaderId:f.rows[0].leader_id,createdAt:f.rows[0].created_at,members:1,players:[{id:u.id,name:u.name,role:'leader'}]}});}catch(e){await c.query('ROLLBACK');if(e.code==='23505')return send(res,409,{error:'Такое название семьи уже занято или ты уже состоишь в семье.'});return send(res,400,{error:e.message||'Не удалось создать семью.'});}finally{c.release();}
 }
 if(url.pathname==='/api/admin/grants/claim'&&m==='POST'){
  const c=await pool.connect();try{await c.query('BEGIN');const q=await c.query('SELECT id,amount FROM empire_admin_grants WHERE telegram_id=$1 AND claimed_at IS NULL ORDER BY id FOR UPDATE',[u.id]);const total=q.rows.reduce((sum,row)=>sum+Number(row.amount),0);if(q.rowCount)await c.query('UPDATE empire_admin_grants SET claimed_at=NOW() WHERE id=ANY($1::bigint[])',[q.rows.map(row=>row.id)]);await c.query('COMMIT');return send(res,200,{ok:true,amount:total,count:q.rowCount});}catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
 }
 if(url.pathname==='/api/admin/balances'&&m==='GET'){
  if(!isAdmin(u))return send(res,403,{error:'Доступ только администратору.'});
  const q=await pool.query("SELECT telegram_id::text AS telegram_id,username,balance::text AS balance FROM casino_users ORDER BY balance DESC,telegram_id ASC");
  return send(res,200,{players:q.rows,total:q.rowCount});
 }
 if(url.pathname==='/api/admin/balances/reset'&&m==='POST'){
  if(!isAdmin(u))return send(res,403,{error:'Доступ только администратору.'});
  const body=await readBody(req),target=String(body.telegramId||'').trim(),expected=String(body.expectedBalance||'');
  let expectedAmount;try{if(!/^\d{1,20}$/.test(expected))throw Error();expectedAmount=BigInt(expected);}catch(e){return send(res,400,{error:'Некорректная ожидаемая сумма.'});}
  if(!/^\d{1,20}$/.test(target)||expectedAmount<=6000000000n||body.confirm!=='RESET_'+expected)return send(res,400,{error:'Обнуление разрешено только для баланса больше 6 000 000 000 ₽ с точным подтверждением.'});
  const c=await pool.connect();try{
   await c.query('BEGIN');
   const q=await c.query('SELECT telegram_id::text AS telegram_id,username,balance::text AS balance FROM casino_users WHERE telegram_id=$1 FOR UPDATE',[target]);
   if(!q.rowCount)throw Error('Игрок не найден.');
   if(q.rows[0].balance!==expected)throw Error('Баланс игрока изменился. Обнуление отменено.');
   await c.query('UPDATE casino_users SET balance=0 WHERE telegram_id=$1',[target]);
   await c.query("INSERT INTO casino_transactions(telegram_id,amount,kind) VALUES($1,$2,'admin_balance_reset')",[target,(-expectedAmount).toString()]);
   await c.query('COMMIT');
   return send(res,200,{ok:true,telegramId:target,username:q.rows[0].username,previousBalance:expected,balance:'0'});
  }catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
 }
 if(url.pathname==='/api/profile'&&m==='GET'){const q=await pool.query('SELECT balance,selected_server FROM casino_users WHERE telegram_id=$1',[u.id]);return send(res,200,{user:{id:u.id,first_name:u.first_name,last_name:u.last_name,username:u.username,photo_url:u.photo_url},balance:Number(q.rows[0]?.balance||0),serverId:q.rows[0]?.selected_server||null});}
 if(url.pathname==='/api/promo/redeem'&&m==='POST'){
  const body=await readBody(req),code=String(body.code||'').trim().toUpperCase();
  if(!code||code.length>64||!/^[A-Z0-9_-]+$/.test(code))return send(res,400,{error:'Промокод должен содержать только буквы, цифры, дефис или подчёркивание.'});
  const db=await pool.connect();let ownerId=null,ownerName='',redeemerBalance=0;
  try{
   await db.query('BEGIN');
   const promo=await db.query('SELECT owner_id,reward,max_uses,uses,active FROM miniapp_promo_codes WHERE code=$1 FOR UPDATE',[code]);
   if(!promo.rowCount||!promo.rows[0].active||(promo.rows[0].max_uses>0&&promo.rows[0].uses>=promo.rows[0].max_uses))throw Error('Промокод недействителен или лимит активаций исчерпан.');
   ownerId=promo.rows[0].owner_id===null?null:String(promo.rows[0].owner_id);
   if(ownerId===u.id)throw Error('Нельзя активировать собственный промокод.');
   const old=await db.query('SELECT 1 FROM miniapp_promo_redemptions WHERE code=$1 AND telegram_id=$2',[code,u.id]);
   if(old.rowCount)throw Error('Ты уже активировал этот промокод.');
   await db.query('INSERT INTO miniapp_promo_redemptions(code,telegram_id) VALUES($1,$2)',[code,u.id]);
   await db.query('UPDATE miniapp_promo_codes SET uses=uses+1 WHERE code=$1',[code]);
   const reward=Number(promo.rows[0].reward);
   await db.query('UPDATE casino_users SET balance=balance+$2 WHERE telegram_id=$1',[u.id,reward]);
   const b=await db.query('SELECT balance FROM casino_users WHERE telegram_id=$1',[u.id]);redeemerBalance=Number(b.rows[0].balance);
   if(ownerId){await db.query('UPDATE casino_users SET balance=balance+5000 WHERE telegram_id=$1',[ownerId]);const n=await db.query('SELECT username FROM casino_users WHERE telegram_id=$1',[ownerId]);ownerName=n.rows[0]?.username||'Владелец';}
   await db.query("INSERT INTO casino_transactions(telegram_id,amount,kind) VALUES($1,$2,'promo_redeem')",[u.id,reward]);
   if(ownerId)await db.query("INSERT INTO casino_transactions(telegram_id,amount,kind) VALUES($1,5000,'promo_owner_bonus')",[ownerId]);
   await db.query('COMMIT');
  }catch(e){await db.query('ROLLBACK');throw e;}finally{db.release();}
  if(ownerId&&process.env.BOT_TOKEN){try{const message='🎟 Твой промокод '+code+' активирован!\\n👤 Игрок: '+u.name+' (ID '+u.id+')\\n💰 Тебе начислено: +5 000 ₽ на баланс Mini App.';await fetch('https://api.telegram.org/bot'+process.env.BOT_TOKEN+'/sendMessage',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({chat_id:ownerId,text:message})});}catch(e){console.error('Promo owner notification failed:',e.message);}}
  return send(res,200,{ok:true,reward,ownerReward:ownerId?5000:0,balance:redeemerBalance});
 }
 if(url.pathname==='/api/promo/create'&&m==='POST'){
  if(!isAdmin(u))return send(res,403,{error:'Команда доступна только администратору.'});
  const body=await readBody(req),code=String(body.code||'').trim().toUpperCase(),ownerInput=String(body.ownerId??'0').trim(),ownerId=ownerInput==='0'||ownerInput===''?null:ownerInput,maxUses=Math.floor(Number(body.maxUses)||0),reward=Math.floor(Number(body.reward)||3000);
  if(!/^[A-Z0-9_-]{1,64}$/.test(code)||(ownerId!==null&&!/^\d{1,20}$/.test(ownerId))||!Number.isInteger(maxUses)||maxUses<0||maxUses>10000000||!Number.isInteger(reward)||reward<1||reward>1000000000)return send(res,400,{error:'Укажи корректный код, Telegram ID владельца, награду и лимит активаций.'});
  try{if(ownerId!==null)await pool.query('INSERT INTO casino_users(telegram_id,username) VALUES($1,$2) ON CONFLICT(telegram_id) DO NOTHING',[ownerId,'Владелец промокода']);await pool.query('INSERT INTO miniapp_promo_codes(code,reward,max_uses,owner_id) VALUES($1,$2,$3,$4)',[code,reward,maxUses,ownerId]);return send(res,201,{ok:true,code,reward,ownerReward:ownerId?5000:0,ownerId,maxUses});}catch(e){if(e.code==='23505')return send(res,409,{error:'Такой промокод уже существует.'});throw e;}
 }
 if(url.pathname==='/api/profile/server'&&m==='GET'){const q=await pool.query('SELECT selected_server FROM casino_users WHERE telegram_id=$1',[u.id]);return send(res,200,{serverId:q.rows[0]?.selected_server||null});}
 if(url.pathname==='/api/profile/server'&&m==='POST'){const body=await readBody(req),serverId=Number(body.serverId);if(!Number.isInteger(serverId)||serverId<1||serverId>94)return send(res,400,{error:'Выбери сервер из списка Black Russia.'});await pool.query('UPDATE casino_users SET selected_server=$1 WHERE telegram_id=$2',[serverId,u.id]);return send(res,200,{ok:true,serverId});}
 if(url.pathname==='/api/leaderboard/sync'&&m==='POST'){const c=await pool.connect();try{await c.query('BEGIN');const wallet=await c.query('SELECT balance FROM casino_users WHERE telegram_id=$1',[u.id]);const capital=Number(wallet.rows[0]?.balance||0);const q=await c.query('SELECT 1 FROM empire_leaderboard WHERE telegram_id=$1 FOR UPDATE',[u.id]);if(!q.rowCount)await c.query('INSERT INTO empire_leaderboard(telegram_id,username,capital,level,assets) VALUES($1,$2,$3,1,0)',[u.id,u.name,capital]);else await c.query('UPDATE empire_leaderboard SET username=$2,capital=$3,updated_at=NOW() WHERE telegram_id=$1',[u.id,u.name,capital]);await c.query('COMMIT');return send(res,200,{ok:true,capital,source:'server_casino_wallet'});}catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}}
 if(url.pathname==='/api/leaderboard'&&m==='GET'){const q=await pool.query('SELECT telegram_id::text AS id,username AS name,capital,level,assets FROM empire_leaderboard ORDER BY capital DESC,updated_at ASC LIMIT 100');return send(res,200,{players:q.rows.map(x=>({id:x.id,name:x.name,capital:Number(x.capital),level:x.level,assets:x.assets,me:x.id===u.id}))});}

 if(url.pathname==='/api/chat/messages'&&m==='GET'){
  const after=url.searchParams.get('after');
  if(after!==null&&!/^\d+$/.test(after))return send(res,400,{error:'Некорректный номер сообщения.'});
  const q=after!==null
   ?await pool.query("SELECT id::text AS id,username AS name,message,created_at AS \"createdAt\",telegram_id::text AS sender FROM empire_chat_messages WHERE id>$1 ORDER BY id ASC LIMIT 60",[after])
   :await pool.query("SELECT id::text AS id,username AS name,message,created_at AS \"createdAt\",telegram_id::text AS sender FROM (SELECT * FROM empire_chat_messages ORDER BY id DESC LIMIT 60) recent ORDER BY id ASC");
  return send(res,200,{messages:q.rows.map(x=>({id:x.id,name:x.name,message:x.message,createdAt:x.createdAt,mine:x.sender===u.id}))});
 }
 if(url.pathname==='/api/chat/messages'&&m==='POST'){
  const body=await readBody(req),message=String(body.message||'').trim();
  if(!message)return send(res,400,{error:'Напиши сообщение.'});
  if(message.length>500)return send(res,400,{error:'Максимум 500 символов.'});
  const recent=await pool.query("SELECT COUNT(*)::int AS n FROM empire_chat_messages WHERE telegram_id=$1 AND created_at>NOW()-INTERVAL '2 seconds'",[u.id]);
  if(recent.rows[0].n>=1)return send(res,429,{error:'Не отправляй сообщения так часто. Подожди пару секунд.'});
  const q=await pool.query('INSERT INTO empire_chat_messages(telegram_id,username,message) VALUES($1,$2,$3) RETURNING id::text AS id,username AS name,message,created_at AS \"createdAt\"',[u.id,u.name,message]);
  const x=q.rows[0];return send(res,201,{message:{id:x.id,name:x.name,message:x.message,createdAt:x.createdAt,mine:true}});
 }
 if(url.pathname==='/api/casino/me'&&m==='GET'){const q=await pool.query('SELECT balance FROM casino_users WHERE telegram_id=$1',[u.id]);return send(res,200,{user:u,balance:Number(q.rows[0].balance)});}
 if(url.pathname==='/api/casino/transfer'&&m==='POST'){
  const body=await readBody(req),amount=Math.floor(Number(body.amount)),direction=String(body.direction||'');
  if(!Number.isSafeInteger(amount)||amount<100||amount>100000000)return send(res,400,{error:'Сумма перевода должна быть от 100 до 100 000 000 ₽.'});
  if(direction!=='toCasino'&&direction!=='toMain')return send(res,400,{error:'Выбери направление перевода.'});
  if(direction==='toCasino')return send(res,409,{error:'Пополнение казино временно отключено: основной баланс хранится на устройстве и не может быть безопасно проверен сервером.'});
  const fee=Math.ceil(amount*0.03),received=amount-fee;
  if(received<1)return send(res,400,{error:'Сумма слишком мала.'});
  const c=await pool.connect();try{await c.query('BEGIN');const b=await c.query('SELECT balance FROM casino_users WHERE telegram_id=$1 FOR UPDATE',[u.id]);const current=Number(b.rows[0].balance);
   if(direction==='toCasino'){
    await c.query('UPDATE casino_users SET balance=balance+$1 WHERE telegram_id=$2',[received,u.id]);
    await c.query("INSERT INTO casino_transactions(telegram_id,amount,kind) VALUES($1,$2,'transfer_in')",[u.id,received]);
   }else{
    if(current<amount)throw Error('Недостаточно средств в казино-кошельке.');
    await c.query('UPDATE casino_users SET balance=balance-$1 WHERE telegram_id=$2',[amount,u.id]);
    await c.query("INSERT INTO casino_transactions(telegram_id,amount,kind) VALUES($1,$2,'transfer_out')",[u.id,-amount]);
   }
   await c.query('COMMIT');const updated=direction==='toCasino'?current+received:current-amount;
   return send(res,200,{balance:updated,amount,fee,received,direction});
  }catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
 }

 if(url.pathname==='/api/casino/rocket/start'&&m==='POST'){
  const body=await readBody(req),stake=Math.floor(Number(body.stake));
  if(!Number.isSafeInteger(stake)||stake<100||stake>100000000)return send(res,400,{error:'Ставка должна быть от 100 до 100 000 000 ₽.'});
  const c=await pool.connect();try{await c.query('BEGIN');const b=await c.query('SELECT balance FROM casino_users WHERE telegram_id=$1 FOR UPDATE',[u.id]);const balance=Number(b.rows[0].balance);if(balance<stake)throw Error('Недостаточно средств в казино-кошельке.');
   await c.query('SELECT pg_advisory_xact_lock(726301)');
   let live=await c.query("SELECT * FROM casino_rocket_live_rounds WHERE status='running' ORDER BY id DESC LIMIT 1 FOR UPDATE");
   if(live.rowCount){const r=live.rows[0],elapsed=Math.max(0,(Date.now()-new Date(r.started_at).getTime())/1000),multiplier=Math.round((1+elapsed*.18)*100)/100;if(multiplier>=Number(r.crash_at)){await c.query("UPDATE casino_rocket_live_rounds SET status='crashed',finished_at=NOW() WHERE id=$1",[r.id]);await c.query("UPDATE casino_rocket_live_bets SET status='crashed' WHERE round_id=$1 AND status='active'",[r.id]);live={rowCount:0,rows:[]};}}
   if(!live.rowCount){const roll=crypto.randomInt(0,10000);let crashAt;if(roll<2000)crashAt=1.10;else if(roll<8300)crashAt=(155+crypto.randomInt(0,46))/100;else if(roll<9500)crashAt=(201+crypto.randomInt(0,50))/100;else if(roll<9900)crashAt=(251+crypto.randomInt(0,150))/100;else crashAt=(401+crypto.randomInt(0,600))/100;live=await c.query("INSERT INTO casino_rocket_live_rounds(crash_at) VALUES($1) RETURNING *",[crashAt]);}
   const r=live.rows[0],old=await c.query('SELECT status FROM casino_rocket_live_bets WHERE round_id=$1 AND telegram_id=$2',[r.id,u.id]);if(old.rowCount)throw Error('Ты уже участвовал в этом раунде. Дождись следующего запуска.');
   await c.query("INSERT INTO casino_rocket_live_bets(round_id,telegram_id,username,stake) VALUES($1,$2,$3,$4)",[r.id,u.id,u.name,stake]);await c.query('UPDATE casino_users SET balance=balance-$1 WHERE telegram_id=$2',[stake,u.id]);await c.query("INSERT INTO casino_transactions(telegram_id,amount,kind) VALUES($1,$2,'rocket_bet')",[u.id,-stake]);await c.query('COMMIT');return send(res,200,{round:{id:r.id,stake,startedAt:r.started_at},balance:balance-stake});
  }catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
 }
 if(url.pathname==='/api/casino/rocket/live'&&m==='GET'){
  const c=await pool.connect();try{await c.query('BEGIN');let q=await c.query("SELECT * FROM casino_rocket_live_rounds ORDER BY id DESC LIMIT 1 FOR UPDATE");
   if(!q.rowCount){await c.query('COMMIT');return send(res,200,{status:'idle',players:[]});}
   const r=q.rows[0];let multiplier=1;if(r.status==='running'){const elapsed=Math.max(0,(Date.now()-new Date(r.started_at).getTime())/1000);multiplier=Math.round((1+elapsed*.18)*100)/100;if(multiplier>=Number(r.crash_at)){await c.query("UPDATE casino_rocket_live_rounds SET status='crashed',finished_at=NOW() WHERE id=$1",[r.id]);await c.query("UPDATE casino_rocket_live_bets SET status='crashed' WHERE round_id=$1 AND status='active'",[r.id]);r.status='crashed';multiplier=Number(r.crash_at);}}
   const players=await c.query("SELECT b.telegram_id::text AS id,b.username AS name,b.stake,b.status,b.cashout_multiplier AS multiplier,b.payout FROM casino_rocket_live_bets b WHERE b.round_id=$1 ORDER BY b.created_at",[r.id]);
   const mine=players.rows.find(x=>x.id===u.id)||null;await c.query('COMMIT');return send(res,200,{status:r.status==='running'?(mine?.status==='cashed_out'?'cashed_out':mine?.status==='crashed'?'crashed':mine?'running':'spectating'):'crashed',roundId:r.id,roundStatus:r.status,multiplier,crashAt:r.status==='crashed'?Number(r.crash_at):null,players:players.rows.map(x=>({...x,stake:Number(x.stake),payout:x.payout===null?null:Number(x.payout),multiplier:x.multiplier===null?null:Number(x.multiplier)})),myBet:mine?{stake:Number(mine.stake),status:mine.status,multiplier:mine.multiplier===null?null:Number(mine.multiplier),payout:mine.payout===null?null:Number(mine.payout)}:null});
  }catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
 }
 if(url.pathname==='/api/casino/rocket/status'&&m==='GET'){
  const c=await pool.connect();try{await c.query('BEGIN');const q=await c.query("SELECT * FROM casino_rocket_live_rounds ORDER BY id DESC LIMIT 1 FOR UPDATE");if(!q.rowCount){await c.query('COMMIT');return send(res,200,{status:'idle'});}const r=q.rows[0];let multiplier=1;if(r.status==='running'){const elapsed=Math.max(0,(Date.now()-new Date(r.started_at).getTime())/1000);multiplier=Math.round((1+elapsed*.18)*100)/100;if(multiplier>=Number(r.crash_at)){await c.query("UPDATE casino_rocket_live_rounds SET status='crashed',finished_at=NOW() WHERE id=$1",[r.id]);await c.query("UPDATE casino_rocket_live_bets SET status='crashed' WHERE round_id=$1 AND status='active'",[r.id]);r.status='crashed';multiplier=Number(r.crash_at);}}
   const b=await c.query('SELECT status,cashout_multiplier,payout FROM casino_rocket_live_bets WHERE round_id=$1 AND telegram_id=$2',[r.id,u.id]);await c.query('COMMIT');if(!b.rowCount)return send(res,200,{status:r.status==='running'?'spectating':'crashed',multiplier:r.status==='running'?multiplier:Number(r.crash_at)});if(r.status==='crashed'||b.rows[0].status==='crashed')return send(res,200,{status:'crashed',multiplier:Number(r.crash_at)});if(b.rows[0].status==='cashed_out')return send(res,200,{status:'cashed_out',multiplier:Number(b.rows[0].cashout_multiplier),payout:Number(b.rows[0].payout)});return send(res,200,{status:'running',multiplier});
  }catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
 }
  const q=await pool.query("SELECT * FROM casino_rocket_live_rounds ORDER BY id DESC LIMIT 1");if(!q.rowCount)return send(res,200,{status:'idle'});const r=q.rows[0];let multiplier=1;
  if(r.status==='running'){const elapsed=Math.max(0,(Date.now()-new Date(r.started_at).getTime())/1000);multiplier=Math.round((1+elapsed*.18)*100)/100;}
  const b=await pool.query("SELECT status,cashout_multiplier,payout FROM casino_rocket_live_bets WHERE round_id=$1 AND telegram_id=$2",[r.id,u.id]);if(!b.rowCount)return send(res,200,{status:r.status==='running'?'spectating':'crashed',multiplier:r.status==='running'?multiplier:Number(r.crash_at)});
  if(r.status==='crashed'||b.rows[0].status==='crashed')return send(res,200,{status:'crashed',multiplier:Number(r.crash_at)});
  if(b.rows[0].status==='cashed_out')return send(res,200,{status:'cashed_out',multiplier:Number(b.rows[0].cashout_multiplier),payout:Number(b.rows[0].payout)});
  return send(res,200,{status:'running',multiplier});
 }
 if(url.pathname==='/api/casino/rocket/cashout'&&m==='POST'){
  const c=await pool.connect();try{await c.query('BEGIN');const q=await c.query("SELECT * FROM casino_rocket_live_rounds WHERE status='running' ORDER BY id DESC LIMIT 1 FOR UPDATE");if(!q.rowCount)throw Error('Активный раунд уже завершён.');const r=q.rows[0],bet=await c.query("SELECT * FROM casino_rocket_live_bets WHERE round_id=$1 AND telegram_id=$2 FOR UPDATE",[r.id,u.id]);if(!bet.rowCount||bet.rows[0].status!=='active')throw Error('У тебя нет активной ставки в этом раунде.');const elapsed=Math.max(0,(Date.now()-new Date(r.started_at).getTime())/1000),multiplier=Math.round((1+elapsed*.18)*100)/100;
   if(multiplier>=Number(r.crash_at)){await c.query("UPDATE casino_rocket_live_rounds SET status='crashed',finished_at=NOW() WHERE id=$1",[r.id]);await c.query("UPDATE casino_rocket_live_bets SET status='crashed' WHERE round_id=$1 AND status='active'",[r.id]);await c.query('COMMIT');return send(res,200,{status:'crashed',multiplier:Number(r.crash_at),payout:0});}
   const payout=Math.floor(Number(bet.rows[0].stake)*multiplier);await c.query("UPDATE casino_rocket_live_bets SET status='cashed_out',cashout_multiplier=$1,payout=$2 WHERE id=$3",[multiplier,payout,bet.rows[0].id]);await c.query('UPDATE casino_users SET balance=balance+$1 WHERE telegram_id=$2',[payout,u.id]);await c.query("INSERT INTO casino_transactions(telegram_id,amount,kind) VALUES($1,$2,'rocket_win')",[u.id,payout]);await c.query('COMMIT');const b=await pool.query('SELECT balance FROM casino_users WHERE telegram_id=$1',[u.id]);return send(res,200,{status:'cashed_out',multiplier,payout,balance:Number(b.rows[0].balance)});
  }catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
 }

 if(url.pathname==='/api/casino/slots/spin'&&m==='POST'){
   const body=await readBody(req),stake=Math.floor(Number(body.stake));
   if(!Number.isSafeInteger(stake)||stake<100||stake>100000000)return send(res,400,{error:'Ставка должна быть от 100 до 100 000 000 ₽.'});
   const symbols=['🍒','🍋','💎','🔔','👑','7️⃣'];
   const reels=[symbols[crypto.randomInt(0,symbols.length)],symbols[crypto.randomInt(0,symbols.length)],symbols[crypto.randomInt(0,symbols.length)]];
   const won=reels[0]===reels[1]&&reels[1]===reels[2],payout=won?stake*3:0;
   const c=await pool.connect();try{await c.query('BEGIN');const q=await c.query('SELECT balance FROM casino_users WHERE telegram_id=$1 FOR UPDATE',[u.id]);const balance=Number(q.rows[0].balance);if(balance<stake)throw Error('Недостаточно средств в казино-кошельке.');await c.query('UPDATE casino_users SET balance=balance-$1+$2 WHERE telegram_id=$3',[stake,payout,u.id]);await c.query("INSERT INTO casino_transactions(telegram_id,amount,kind) VALUES($1,$2,'slots_bet')",[u.id,-stake]);if(payout)await c.query("INSERT INTO casino_transactions(telegram_id,amount,kind) VALUES($1,$2,'slots_win')",[u.id,payout]);await c.query('COMMIT');return send(res,200,{reels,won,payout,stake,balance:balance-stake+payout});}catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
  }
  if(url.pathname==='/api/casino/roulette/spin'&&m==='POST'){
  const body=await readBody(req),stake=Math.floor(Number(body.stake)),bet=String(body.bet||''),number=Math.floor(Number(body.number));
  const valid=['red','black','even','odd','low','high','dozen1','dozen2','dozen3','number'];
  if(!Number.isSafeInteger(stake)||stake<100||stake>100000000)return send(res,400,{error:'Ставка должна быть от 100 до 100 000 000 ₽.'});
  if(!valid.includes(bet))return send(res,400,{error:'Выбери тип ставки.'});
  if(bet==='number'&&(!Number.isInteger(number)||number<0||number>36))return send(res,400,{error:'Выбери число от 0 до 36.'});
  const c=await pool.connect();try{await c.query('BEGIN');const q=await c.query('SELECT balance FROM casino_users WHERE telegram_id=$1 FOR UPDATE',[u.id]);const balance=Number(q.rows[0].balance);if(balance<stake)throw Error('Недостаточно средств в казино-кошельке.');const n=crypto.randomInt(0,37),red=[1,3,5,7,9,12,14,16,18,19,21,23,25,27,30,32,34,36].includes(n);let won=false,multiplier=0;
  if(bet==='red')won=red;if(bet==='black')won=n!==0&&!red;if(bet==='even')won=n!==0&&n%2===0;if(bet==='odd')won=n%2===1;if(bet==='low')won=n>=1&&n<=18;if(bet==='high')won=n>=19&&n<=36;if(bet==='dozen1')won=n>=1&&n<=12;if(bet==='dozen2')won=n>=13&&n<=24;if(bet==='dozen3')won=n>=25&&n<=36;if(bet==='number')won=n===number;
  multiplier=bet.startsWith('dozen')?3:bet==='number'?36:2;const payout=won?stake*multiplier:0;await c.query('UPDATE casino_users SET balance=balance-$1+$2 WHERE telegram_id=$3',[stake,payout,u.id]);await c.query("INSERT INTO casino_transactions(telegram_id,amount,kind) VALUES($1,$2,'roulette_bet')",[u.id,-stake]);if(payout)await c.query("INSERT INTO casino_transactions(telegram_id,amount,kind) VALUES($1,$2,'roulette_win')",[u.id,payout]);await c.query('COMMIT');return send(res,200,{number:n,color:n===0?'green':red?'red':'black',won,payout,balance:balance-stake+payout,bet,stake});
  }catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
 }
 if(url.pathname==='/api/casino/rooms'&&m==='GET'){const q=await pool.query("SELECT code FROM casino_rooms WHERE status='waiting' ORDER BY created_at DESC LIMIT 20"),rooms=[];for(const x of q.rows){const r=await getRoom(pool,x.code);if(r)rooms.push(r);}const b=await pool.query('SELECT balance FROM casino_users WHERE telegram_id=$1',[u.id]);return send(res,200,{rooms,balance:Number(b.rows[0].balance)});}
 if(p[0]==='api'&&p[1]==='casino'&&p[2]==='rooms'&&p[3]&&p.length===4&&m==='GET'){await resolveDueCountdown(p[3]);const r=await getRoom(pool,p[3]);if(!r)return send(res,404,{error:'Комната не найдена.'});const b=await pool.query('SELECT balance FROM casino_users WHERE telegram_id=$1',[u.id]);return send(res,200,{room:r,balance:Number(b.rows[0].balance)});}
 if(url.pathname==='/api/casino/rooms'&&m==='POST'){
  const body=await readBody(req),stake=Math.floor(Number(body.stake));if(!Number.isSafeInteger(stake)||stake<1500||stake>100000000)return send(res,400,{error:'Ставка должна быть от 1 500 ₽.'});
  const c=await pool.connect();try{await c.query('BEGIN');const b=await c.query('SELECT balance FROM casino_users WHERE telegram_id=$1 FOR UPDATE',[u.id]);if(Number(b.rows[0].balance)<stake)throw Error('Недостаточно средств в казино-кошельке.');const code=newCode(),r=await c.query('INSERT INTO casino_rooms(code,host_id,stake) VALUES($1,$2,$3) RETURNING id',[code,u.id,stake]);await c.query('UPDATE casino_users SET balance=balance-$1 WHERE telegram_id=$2',[stake,u.id]);await c.query('INSERT INTO casino_players(room_id,telegram_id,username) VALUES($1,$2,$3)',[r.rows[0].id,u.id,u.name]);await c.query("INSERT INTO casino_transactions(telegram_id,room_id,amount,kind) VALUES($1,$2,$3,'stake')",[u.id,r.rows[0].id,-stake]);await c.query('COMMIT');return send(res,200,{room:await getRoom(pool,code),balance:Number(b.rows[0].balance)-stake});}catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
 }
 if(p[0]==='api'&&p[1]==='casino'&&p[2]==='rooms'&&p[3]&&p[4]==='join'&&m==='POST'){
  const c=await pool.connect();try{await c.query('BEGIN');const q=await c.query("SELECT * FROM casino_rooms WHERE code=$1 FOR UPDATE",[p[3].toUpperCase()]);if(!q.rowCount)throw Error('Комната не найдена.');const r=q.rows[0];if(r.status!=='waiting')throw Error('Игра уже началась или завершена.');const n=await c.query('SELECT COUNT(*)::int AS n FROM casino_players WHERE room_id=$1',[r.id]);if(n.rows[0].n>=4)throw Error('В комнате уже 4 игрока.');const exists=await c.query('SELECT 1 FROM casino_players WHERE room_id=$1 AND telegram_id=$2',[r.id,u.id]);if(exists.rowCount)throw Error('Ты уже находишься в этой комнате.');const b=await c.query('SELECT balance FROM casino_users WHERE telegram_id=$1 FOR UPDATE',[u.id]);if(Number(b.rows[0].balance)<Number(r.stake))throw Error('Недостаточно средств для этой ставки.');await c.query('UPDATE casino_users SET balance=balance-$1 WHERE telegram_id=$2',[r.stake,u.id]);await c.query('INSERT INTO casino_players(room_id,telegram_id,username) VALUES($1,$2,$3)',[r.id,u.id,u.name]);await c.query("INSERT INTO casino_transactions(telegram_id,room_id,amount,kind) VALUES($1,$2,$3,'stake')",[u.id,r.id,-Number(r.stake)]);const afterJoin=await c.query('SELECT COUNT(*)::int AS n FROM casino_players WHERE room_id=$1',[r.id]);if(afterJoin.rows[0].n>=2)await c.query("UPDATE casino_rooms SET status='countdown',countdown_started_at=NOW() WHERE id=$1 AND status='waiting'",[r.id]);await c.query('COMMIT');const b2=await pool.query('SELECT balance FROM casino_users WHERE telegram_id=$1',[u.id]);return send(res,200,{room:await getRoom(pool,r.code),balance:Number(b2.rows[0].balance)});}catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
 }
 if(p[0]==='api'&&p[1]==='casino'&&p[2]==='rooms'&&p[3]&&p[4]==='start'&&m==='POST'){
  const c=await pool.connect();try{await c.query('BEGIN');const q=await c.query("SELECT * FROM casino_rooms WHERE code=$1 FOR UPDATE",[p[3].toUpperCase()]);if(!q.rowCount)throw Error('Комната не найдена.');const r=q.rows[0];if(String(r.host_id)!==u.id)throw Error('Начать игру может только создатель комнаты.');if(r.status!=='waiting')throw Error('Эта игра уже запущена.');const ps=await c.query('SELECT telegram_id::text AS telegram_id,username FROM casino_players WHERE room_id=$1 ORDER BY joined_at',[r.id]);if(ps.rowCount<2||ps.rowCount>4)throw Error('Для игры нужно от 2 до 4 участников.');
   const all=ps.rows.map(x=>({id:x.telegram_id,name:x.username,rolls:[]}));let alive=all,round=0;while(alive.length>1&&round<50){round++;for(const player of alive){const d1=crypto.randomInt(1,7),d2=crypto.randomInt(1,7);player.rolls.push({dice1:d1,dice2:d2,total:d1+d2});}const best=Math.max(...alive.map(x=>x.rolls[x.rolls.length-1].total));alive=alive.filter(x=>x.rolls[x.rolls.length-1].total===best);}const winner=alive.length===1?alive[0]:alive[crypto.randomInt(0,alive.length)],pot=Number(r.stake)*ps.rowCount,result={winnerId:winner.id,winnerName:winner.name,pot,rounds:round,players:all};
   await c.query("UPDATE casino_rooms SET status='finished',result=$1,finished_at=NOW() WHERE id=$2",[JSON.stringify(result),r.id]);await c.query('UPDATE casino_users SET balance=balance+$1 WHERE telegram_id=$2',[pot,winner.id]);await c.query("INSERT INTO casino_transactions(telegram_id,room_id,amount,kind) VALUES($1,$2,$3,'win')",[winner.id,r.id,pot]);for(const player of all)await c.query('UPDATE casino_players SET rolls=$1 WHERE room_id=$2 AND telegram_id=$3',[JSON.stringify(player.rolls),r.id,player.id]);await c.query('COMMIT');const b=await pool.query('SELECT balance FROM casino_users WHERE telegram_id=$1',[u.id]);return send(res,200,{room:await getRoom(pool,r.code),balance:Number(b.rows[0].balance)});}catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
 }
 if(p[0]==='api'&&p[1]==='casino'&&p[2]==='rooms'&&p[3]&&p[4]==='leave'&&m==='POST'){
  const c=await pool.connect();try{await c.query('BEGIN');const q=await c.query("SELECT * FROM casino_rooms WHERE code=$1 FOR UPDATE",[p[3].toUpperCase()]);if(!q.rowCount)throw Error('Комната не найдена.');const r=q.rows[0];const players=await c.query('SELECT telegram_id::text AS id FROM casino_players WHERE room_id=$1',[r.id]);if(!players.rows.some(x=>x.id===u.id))throw Error('Ты не в этой комнате.');if(r.status==='finished'){await c.query('DELETE FROM casino_players WHERE room_id=$1 AND telegram_id=$2',[r.id,u.id]);}else if(r.status==='waiting'||r.status==='countdown'){if(String(r.host_id)===u.id){for(const x of players.rows){await c.query('UPDATE casino_users SET balance=balance+$1 WHERE telegram_id=$2',[r.stake,x.id]);await c.query("INSERT INTO casino_transactions(telegram_id,room_id,amount,kind) VALUES($1,$2,$3,'refund')",[x.id,r.id,r.stake]);}await c.query('DELETE FROM casino_players WHERE room_id=$1',[r.id]);await c.query("UPDATE casino_rooms SET status='cancelled' WHERE id=$1",[r.id]);}else{await c.query('DELETE FROM casino_players WHERE room_id=$1 AND telegram_id=$2',[r.id,u.id]);await c.query('UPDATE casino_users SET balance=balance+$1 WHERE telegram_id=$2',[r.stake,u.id]);await c.query("INSERT INTO casino_transactions(telegram_id,room_id,amount,kind) VALUES($1,$2,$3,'refund')",[u.id,r.id,r.stake]);const remaining=await c.query('SELECT COUNT(*)::int AS n FROM casino_players WHERE room_id=$1',[r.id]);if(remaining.rows[0].n<2)await c.query("UPDATE casino_rooms SET status='waiting',countdown_started_at=NULL WHERE id=$1",[r.id]);}}else{throw Error('Дождись завершения раунда, чтобы выйти.');}await c.query('COMMIT');const b=await pool.query('SELECT balance FROM casino_users WHERE telegram_id=$1',[u.id]);return send(res,200,{balance:Number(b.rows[0].balance),room:await getRoom(pool,r.code)});}catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
 }
 return send(res,404,{error:'Маршрут не найден.'});
 }catch(e){const msg=e.message||'Ошибка сервера.';const userErr=/Недостаточно|Ставка|Комната не найдена|Игра уже|В комнате|уже находишься|только создатель|Для игры|Нельзя выйти|не в этой комнате|Сессия Telegram|Проверка Telegram|Открой игру|Telegram не|не найден ID/.test(msg);return send(res,userErr?400:500,{error:msg});}
}
const server=http.createServer(async(req,res)=>{const url=new URL(req.url||'/', 'http://localhost');if(url.pathname==='/health'){res.writeHead(200,{'Content-Type':'text/plain','Cache-Control':'no-store'});return res.end('Empire Swarovski Mini App OK');}if(MAINTENANCE_MODE){if(url.pathname.startsWith('/api/'))return send(res,503,{error:'Игра временно закрыта на технические работы. Попробуй позже.'});res.writeHead(503,{'Content-Type':'text/html; charset=utf-8','Cache-Control':'no-store'});return res.end('<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#10151c"><title>Технические работы</title><body style="margin:0;min-height:100vh;display:grid;place-items:center;background:radial-gradient(circle at 50% 20%,#3b2b0d,#10151c 65%);color:#f5d477;font-family:Arial,sans-serif;text-align:center"><main style="padding:32px 24px;max-width:420px"><div style="font-size:52px">♛</div><h1 style="font-size:25px">EMPIRE SWAROVSKI</h1><h2 style="color:#fff">Игра временно закрыта</h2><p style="color:#c3c9d2;line-height:1.6">Проводим технические работы. Скоро вернёмся!</p></main></body></html>');}if(url.pathname.startsWith('/api/'))return api(req,res,url);const rel=url.pathname==='/'?'index.html':decodeURIComponent(url.pathname.slice(1)),file=path.resolve(root,rel);if(!file.startsWith(root+path.sep)&&file!==path.join(root,'index.html')){res.writeHead(403);return res.end('Forbidden');}fs.readFile(file,(err,data)=>{if(err){res.writeHead(404,{'Content-Type':'text/plain'});return res.end('Not found');}const type=file.endsWith('.html')?'text/html; charset=utf-8':file.endsWith('.css')?'text/css; charset=utf-8':file.endsWith('.js')?'application/javascript; charset=utf-8':'application/octet-stream';res.writeHead(200,{'Content-Type':type,'Cache-Control':'no-cache'});res.end(data);});});
initDb().then(()=>server.listen(port,'0.0.0.0',()=>console.log('Empire Swarovski casino API listening on '+port))).catch(e=>{console.error('Database init failed',e);process.exit(1);});
server.on('error',e=>{console.error('Server error:',e);process.exit(1);});
