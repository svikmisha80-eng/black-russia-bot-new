const http=require('http'),fs=require('fs'),path=require('path'),crypto=require('crypto');
const {Pool}=require('pg');
const root=path.join(__dirname,'webapp'),port=Number(process.env.PORT||8080);
const pool=new Pool({connectionString:process.env.DATABASE_URL,ssl:process.env.DATABASE_URL?{rejectUnauthorized:false}:undefined,max:10});
async function initDb(){
 await pool.query("CREATE TABLE IF NOT EXISTS casino_users(telegram_id BIGINT PRIMARY KEY,username TEXT NOT NULL DEFAULT 'Игрок',balance BIGINT NOT NULL DEFAULT 1500 CHECK(balance>=0),created_at TIMESTAMPTZ NOT NULL DEFAULT NOW());"+
 "CREATE TABLE IF NOT EXISTS casino_rooms(id BIGSERIAL PRIMARY KEY,code TEXT UNIQUE NOT NULL,host_id BIGINT NOT NULL REFERENCES casino_users(telegram_id),stake BIGINT NOT NULL CHECK(stake>=1500),status TEXT NOT NULL DEFAULT 'waiting',result JSONB,created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),finished_at TIMESTAMPTZ);"+
 "CREATE TABLE IF NOT EXISTS casino_players(room_id BIGINT NOT NULL REFERENCES casino_rooms(id) ON DELETE CASCADE,telegram_id BIGINT NOT NULL REFERENCES casino_users(telegram_id),username TEXT NOT NULL,joined_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),rolls JSONB NOT NULL DEFAULT '[]'::jsonb,PRIMARY KEY(room_id,telegram_id));"+
 "CREATE TABLE IF NOT EXISTS casino_transactions(id BIGSERIAL PRIMARY KEY,telegram_id BIGINT NOT NULL REFERENCES casino_users(telegram_id),room_id BIGINT REFERENCES casino_rooms(id),amount BIGINT NOT NULL,kind TEXT NOT NULL,created_at TIMESTAMPTZ NOT NULL DEFAULT NOW());"+
 "CREATE INDEX IF NOT EXISTS casino_rooms_status_created ON casino_rooms(status,created_at DESC)");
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
 return{id:String(u.id),name:[u.first_name,u.last_name].filter(Boolean).join(' ').slice(0,80)||'Игрок'};
}
function send(res,status,data){res.writeHead(status,{'Content-Type':'application/json; charset=utf-8','Cache-Control':'no-store'});res.end(JSON.stringify(data));}
function readBody(req){return new Promise((ok,no)=>{let s='';req.on('data',c=>{s+=c;if(s.length>16000)no(Error('Слишком большой запрос.'));});req.on('end',()=>{try{ok(s?JSON.parse(s):{});}catch(e){no(Error('Некорректный JSON.'));}});req.on('error',no);});}
async function auth(req){const u=verifyInitData(req.headers['x-telegram-init-data']);await pool.query("INSERT INTO casino_users(telegram_id,username) VALUES($1,$2) ON CONFLICT(telegram_id) DO UPDATE SET username=EXCLUDED.username",[u.id,u.name]);return u;}
async function getRoom(db,code){const q=await db.query('SELECT * FROM casino_rooms WHERE code=$1',[String(code||'').toUpperCase()]);if(!q.rowCount)return null;const r=q.rows[0],p=await db.query('SELECT telegram_id::text AS telegram_id,username,rolls FROM casino_players WHERE room_id=$1 ORDER BY joined_at',[r.id]);return{id:r.id,code:r.code,hostId:String(r.host_id),stake:Number(r.stake),status:r.status,result:r.result,players:p.rows.map(x=>({id:x.telegram_id,name:x.username,rolls:x.rolls})),pot:Number(r.stake)*p.rowCount,createdAt:r.created_at};}
function newCode(){return crypto.randomBytes(4).toString('hex').toUpperCase().slice(0,6);}
async function api(req,res,url){
 try{
 const u=await auth(req),m=req.method||'GET',p=url.pathname.split('/').filter(Boolean);
 if(url.pathname==='/api/casino/me'&&m==='GET'){const q=await pool.query('SELECT balance FROM casino_users WHERE telegram_id=$1',[u.id]);return send(res,200,{user:u,balance:Number(q.rows[0].balance)});}
 if(url.pathname==='/api/casino/transfer'&&m==='POST'){
  const body=await readBody(req),amount=Math.floor(Number(body.amount)),direction=String(body.direction||'');
  if(!Number.isSafeInteger(amount)||amount<100||amount>100000000)return send(res,400,{error:'Сумма перевода должна быть от 100 до 100 000 000 ₽.'});
  if(direction!=='toCasino'&&direction!=='toMain')return send(res,400,{error:'Выбери направление перевода.'});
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
 if(url.pathname==='/api/casino/rooms'&&m==='GET'){const q=await pool.query("SELECT code FROM casino_rooms WHERE status='waiting' ORDER BY created_at DESC LIMIT 20"),rooms=[];for(const x of q.rows){const r=await getRoom(pool,x.code);if(r)rooms.push(r);}const b=await pool.query('SELECT balance FROM casino_users WHERE telegram_id=$1',[u.id]);return send(res,200,{rooms,balance:Number(b.rows[0].balance)});}
 if(p[0]==='api'&&p[1]==='casino'&&p[2]==='rooms'&&p[3]&&p.length===4&&m==='GET'){const r=await getRoom(pool,p[3]);if(!r)return send(res,404,{error:'Комната не найдена.'});const b=await pool.query('SELECT balance FROM casino_users WHERE telegram_id=$1',[u.id]);return send(res,200,{room:r,balance:Number(b.rows[0].balance)});}
 if(url.pathname==='/api/casino/rooms'&&m==='POST'){
  const body=await readBody(req),stake=Math.floor(Number(body.stake));if(!Number.isSafeInteger(stake)||stake<1500||stake>100000000)return send(res,400,{error:'Ставка должна быть от 1 500 ₽.'});
  const c=await pool.connect();try{await c.query('BEGIN');const b=await c.query('SELECT balance FROM casino_users WHERE telegram_id=$1 FOR UPDATE',[u.id]);if(Number(b.rows[0].balance)<stake)throw Error('Недостаточно средств в казино-кошельке.');const code=newCode(),r=await c.query('INSERT INTO casino_rooms(code,host_id,stake) VALUES($1,$2,$3) RETURNING id',[code,u.id,stake]);await c.query('UPDATE casino_users SET balance=balance-$1 WHERE telegram_id=$2',[stake,u.id]);await c.query('INSERT INTO casino_players(room_id,telegram_id,username) VALUES($1,$2,$3)',[r.rows[0].id,u.id,u.name]);await c.query("INSERT INTO casino_transactions(telegram_id,room_id,amount,kind) VALUES($1,$2,$3,'stake')",[u.id,r.rows[0].id,-stake]);await c.query('COMMIT');return send(res,200,{room:await getRoom(pool,code),balance:Number(b.rows[0].balance)-stake});}catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
 }
 if(p[0]==='api'&&p[1]==='casino'&&p[2]==='rooms'&&p[3]&&p[4]==='join'&&m==='POST'){
  const c=await pool.connect();try{await c.query('BEGIN');const q=await c.query("SELECT * FROM casino_rooms WHERE code=$1 FOR UPDATE",[p[3].toUpperCase()]);if(!q.rowCount)throw Error('Комната не найдена.');const r=q.rows[0];if(r.status!=='waiting')throw Error('Игра уже началась или завершена.');const n=await c.query('SELECT COUNT(*)::int AS n FROM casino_players WHERE room_id=$1',[r.id]);if(n.rows[0].n>=4)throw Error('В комнате уже 4 игрока.');const exists=await c.query('SELECT 1 FROM casino_players WHERE room_id=$1 AND telegram_id=$2',[r.id,u.id]);if(exists.rowCount)throw Error('Ты уже находишься в этой комнате.');const b=await c.query('SELECT balance FROM casino_users WHERE telegram_id=$1 FOR UPDATE',[u.id]);if(Number(b.rows[0].balance)<Number(r.stake))throw Error('Недостаточно средств для этой ставки.');await c.query('UPDATE casino_users SET balance=balance-$1 WHERE telegram_id=$2',[r.stake,u.id]);await c.query('INSERT INTO casino_players(room_id,telegram_id,username) VALUES($1,$2,$3)',[r.id,u.id,u.name]);await c.query("INSERT INTO casino_transactions(telegram_id,room_id,amount,kind) VALUES($1,$2,$3,'stake')",[u.id,r.id,-Number(r.stake)]);await c.query('COMMIT');const b2=await pool.query('SELECT balance FROM casino_users WHERE telegram_id=$1',[u.id]);return send(res,200,{room:await getRoom(pool,r.code),balance:Number(b2.rows[0].balance)});}catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
 }
 if(p[0]==='api'&&p[1]==='casino'&&p[2]==='rooms'&&p[3]&&p[4]==='start'&&m==='POST'){
  const c=await pool.connect();try{await c.query('BEGIN');const q=await c.query("SELECT * FROM casino_rooms WHERE code=$1 FOR UPDATE",[p[3].toUpperCase()]);if(!q.rowCount)throw Error('Комната не найдена.');const r=q.rows[0];if(String(r.host_id)!==u.id)throw Error('Начать игру может только создатель комнаты.');if(r.status!=='waiting')throw Error('Эта игра уже запущена.');const ps=await c.query('SELECT telegram_id::text AS telegram_id,username FROM casino_players WHERE room_id=$1 ORDER BY joined_at',[r.id]);if(ps.rowCount<2||ps.rowCount>4)throw Error('Для игры нужно от 2 до 4 участников.');
   const all=ps.rows.map(x=>({id:x.telegram_id,name:x.username,rolls:[]}));let alive=all,round=0;while(alive.length>1&&round<50){round++;for(const player of alive){const d1=crypto.randomInt(1,7),d2=crypto.randomInt(1,7);player.rolls.push({dice1:d1,dice2:d2,total:d1+d2});}const best=Math.max(...alive.map(x=>x.rolls[x.rolls.length-1].total));alive=alive.filter(x=>x.rolls[x.rolls.length-1].total===best);}const winner=alive.length===1?alive[0]:alive[crypto.randomInt(0,alive.length)],pot=Number(r.stake)*ps.rowCount,result={winnerId:winner.id,winnerName:winner.name,pot,rounds:round,players:all};
   await c.query("UPDATE casino_rooms SET status='finished',result=$1,finished_at=NOW() WHERE id=$2",[JSON.stringify(result),r.id]);await c.query('UPDATE casino_users SET balance=balance+$1 WHERE telegram_id=$2',[pot,winner.id]);await c.query("INSERT INTO casino_transactions(telegram_id,room_id,amount,kind) VALUES($1,$2,$3,'win')",[winner.id,r.id,pot]);for(const player of all)await c.query('UPDATE casino_players SET rolls=$1 WHERE room_id=$2 AND telegram_id=$3',[JSON.stringify(player.rolls),r.id,player.id]);await c.query('COMMIT');const b=await pool.query('SELECT balance FROM casino_users WHERE telegram_id=$1',[u.id]);return send(res,200,{room:await getRoom(pool,r.code),balance:Number(b.rows[0].balance)});}catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
 }
 if(p[0]==='api'&&p[1]==='casino'&&p[2]==='rooms'&&p[3]&&p[4]==='leave'&&m==='POST'){
  const c=await pool.connect();try{await c.query('BEGIN');const q=await c.query("SELECT * FROM casino_rooms WHERE code=$1 FOR UPDATE",[p[3].toUpperCase()]);if(!q.rowCount)throw Error('Комната не найдена.');const r=q.rows[0];const players=await c.query('SELECT telegram_id::text AS id FROM casino_players WHERE room_id=$1',[r.id]);if(!players.rows.some(x=>x.id===u.id))throw Error('Ты не в этой комнате.');if(r.status==='finished'){await c.query('DELETE FROM casino_players WHERE room_id=$1 AND telegram_id=$2',[r.id,u.id]);}else if(r.status==='waiting'){if(String(r.host_id)===u.id){for(const x of players.rows){await c.query('UPDATE casino_users SET balance=balance+$1 WHERE telegram_id=$2',[r.stake,x.id]);await c.query("INSERT INTO casino_transactions(telegram_id,room_id,amount,kind) VALUES($1,$2,$3,'refund')",[x.id,r.id,r.stake]);}await c.query('DELETE FROM casino_players WHERE room_id=$1',[r.id]);await c.query("UPDATE casino_rooms SET status='cancelled' WHERE id=$1",[r.id]);}else{await c.query('DELETE FROM casino_players WHERE room_id=$1 AND telegram_id=$2',[r.id,u.id]);await c.query('UPDATE casino_users SET balance=balance+$1 WHERE telegram_id=$2',[r.stake,u.id]);await c.query("INSERT INTO casino_transactions(telegram_id,room_id,amount,kind) VALUES($1,$2,$3,'refund')",[u.id,r.id,r.stake]);}}else{throw Error('Дождись завершения раунда, чтобы выйти.');}await c.query('COMMIT');const b=await pool.query('SELECT balance FROM casino_users WHERE telegram_id=$1',[u.id]);return send(res,200,{balance:Number(b.rows[0].balance),room:await getRoom(pool,r.code)});}catch(e){await c.query('ROLLBACK');throw e;}finally{c.release();}
 }
 return send(res,404,{error:'Маршрут не найден.'});
 }catch(e){const msg=e.message||'Ошибка сервера.';const userErr=/Недостаточно|Ставка|Комната не найдена|Игра уже|В комнате|уже находишься|только создатель|Для игры|Нельзя выйти|не в этой комнате|Сессия Telegram|Проверка Telegram|Открой игру|Telegram не|не найден ID/.test(msg);return send(res,userErr?400:500,{error:msg});}
}
const server=http.createServer(async(req,res)=>{const url=new URL(req.url||'/', 'http://localhost');if(url.pathname.startsWith('/api/'))return api(req,res,url);if(url.pathname==='/health'){res.writeHead(200,{'Content-Type':'text/plain'});return res.end('Empire Swarovski Mini App OK');}const rel=url.pathname==='/'?'index.html':decodeURIComponent(url.pathname.slice(1)),file=path.resolve(root,rel);if(!file.startsWith(root+path.sep)&&file!==path.join(root,'index.html')){res.writeHead(403);return res.end('Forbidden');}fs.readFile(file,(err,data)=>{if(err){res.writeHead(404,{'Content-Type':'text/plain'});return res.end('Not found');}const type=file.endsWith('.html')?'text/html; charset=utf-8':file.endsWith('.css')?'text/css; charset=utf-8':file.endsWith('.js')?'application/javascript; charset=utf-8':'application/octet-stream';res.writeHead(200,{'Content-Type':type,'Cache-Control':'no-cache'});res.end(data);});});
initDb().then(()=>server.listen(port,'0.0.0.0',()=>console.log('Empire Swarovski casino API listening on '+port))).catch(e=>{console.error('Database init failed',e);process.exit(1);});
server.on('error',e=>{console.error('Server error:',e);process.exit(1);});
