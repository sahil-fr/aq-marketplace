import os, json, sqlite3, time, hmac, hashlib
from urllib.parse import parse_qsl
from pathlib import Path
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from dotenv import load_dotenv
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from wallet_config import WALLET_ADDRESSES

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()}
DB = os.getenv("DATABASE_PATH", "data.sqlite3")
app = FastAPI(title="AQ Marketplace")
app.mount("/static", StaticFiles(directory="static"), name="static")

def conn():
    c=sqlite3.connect(DB); c.row_factory=sqlite3.Row; return c

def init_db():
    with conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS orders(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER,kind TEXT,item TEXT,amount TEXT,network TEXT,txid TEXT,status TEXT,created INTEGER);
        CREATE TABLE IF NOT EXISTS listings(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER,kind TEXT,title TEXT,description TEXT,price TEXT,status TEXT,created INTEGER);
        CREATE TABLE IF NOT EXISTS products(id INTEGER PRIMARY KEY AUTOINCREMENT,category TEXT,title TEXT,description TEXT,price TEXT,active INTEGER DEFAULT 1);
        """)
        n=c.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        if not n:
            c.executemany("INSERT INTO products(category,title,description,price) VALUES(?,?,?,?)",[
                ("premium","Telegram Premium","Choose your preferred subscription duration","Set price"),
                ("stars","Telegram Stars","Purchase Stars for your Telegram account","Set price"),
                ("boosts","Telegram Boosts","Boost a Telegram channel","Set price"),
                ("giveaways","Giveaways","Digital giveaway listings","Set price"),
                ("gram","GRAM","GRAM digital asset orders","Set price")])
init_db()

def validate_init_data(init_data):
    if not TOKEN: return None
    try:
        data=dict(parse_qsl(init_data, keep_blank_values=True))
        received=data.pop("hash")
        check="\n".join(f"{k}={v}" for k,v in sorted(data.items()))
        secret=hmac.new(b"WebAppData",TOKEN.encode(),hashlib.sha256).digest()
        expected=hmac.new(secret,check.encode(),hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected,received): return None
        user=json.loads(data["user"])
        if time.time()-int(data.get("auth_date","0"))>86400: return None
        return user
    except Exception: return None

def get_user(request, payload=None):
    raw=request.headers.get("X-Telegram-Init-Data","")
    user=validate_init_data(raw)
    if user: return user
    # Local preview only. Disable this fallback in production by setting PREVIEW_MODE=0.
    if os.getenv("PREVIEW_MODE","1")=="1":
        return {"id":int((payload or {}).get("user_id",1)),"first_name":"Preview User"}
    raise HTTPException(401,"Open this app inside Telegram.")

@app.get("/health")
def health(): return {"ok":True}

@app.get("/",response_class=HTMLResponse)
def home(): return Path("static/index.html").read_text()

@app.get("/api/bootstrap")
def bootstrap(request:Request):
    user=get_user(request)
    with conn() as c:
        products=[dict(x) for x in c.execute("SELECT * FROM products WHERE active=1")]
        orders=[dict(x) for x in c.execute("SELECT id,kind,item,amount,status,created FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 20",(user["id"],))]
        listings=[dict(x) for x in c.execute("SELECT * FROM listings WHERE user_id=? ORDER BY id DESC",(user["id"],))]
    return {"user":user,"products":products,"orders":orders,"listings":listings}

@app.get("/api/wallets")
def wallets(): return WALLET_ADDRESSES

@app.post("/api/order")
async def create_order(request:Request):
    p=await request.json(); user=get_user(request,p)
    required=("kind","item","amount","network")
    if any(not str(p.get(k,"")).strip() for k in required): raise HTTPException(400,"Missing order details")
    with conn() as c:
        cur=c.execute("INSERT INTO orders(user_id,kind,item,amount,network,status,created) VALUES(?,?,?,?,?,?,?)",
            (user["id"],p["kind"],p["item"],p["amount"],p["network"],"Payment Under Review",int(time.time())))
        oid=cur.lastrowid
    return {"ok":True,"order_id":oid,"status":"Payment Under Review"}

@app.post("/api/txid")
async def add_txid(request:Request):
    p=await request.json(); user=get_user(request,p)
    with conn() as c:
        c.execute("UPDATE orders SET txid=? WHERE id=? AND user_id=? AND status='Payment Under Review'",
                  (p.get("txid",""),p.get("order_id"),user["id"]))
    return {"ok":True}

@app.post("/api/listing")
async def listing(request:Request):
    p=await request.json(); user=get_user(request,p)
    if not all(str(p.get(k,"")).strip() for k in ("kind","title","price")): raise HTTPException(400,"Fill required fields")
    with conn() as c:
        cur=c.execute("INSERT INTO listings(user_id,kind,title,description,price,status,created) VALUES(?,?,?,?,?,?,?)",
            (user["id"],p["kind"],p["title"],p.get("description",""),p["price"],"Pending approval",int(time.time())))
    return {"ok":True,"listing_id":cur.lastrowid}

@app.get("/api/admin/orders")
def admin_orders(request:Request):
    user=get_user(request)
    if user["id"] not in ADMIN_IDS: raise HTTPException(403,"Admin only")
    with conn() as c: return [dict(x) for x in c.execute("SELECT * FROM orders ORDER BY id DESC LIMIT 100")]

@app.post("/api/admin/order-status")
async def order_status(request:Request):
    p=await request.json(); user=get_user(request,p)
    if user["id"] not in ADMIN_IDS: raise HTTPException(403,"Admin only")
    with conn() as c: c.execute("UPDATE orders SET status=? WHERE id=?",(p["status"],p["order_id"]))
    return {"ok":True}

@app.post("/api/admin/product")
async def add_product(request:Request):
    p=await request.json(); user=get_user(request,p)
    if user["id"] not in ADMIN_IDS: raise HTTPException(403,"Admin only")
    with conn() as c:
        c.execute("INSERT INTO products(category,title,description,price) VALUES(?,?,?,?)",(p["category"],p["title"],p.get("description",""),p["price"]))
    return {"ok":True}

@app.post("/api/bot/set-menu")
async def set_menu(request:Request):
    p=await request.json()
    if not TOKEN: raise HTTPException(400,"Set BOT_TOKEN first")
    if not p.get("url","").startswith("https://"): raise HTTPException(400,"HTTPS URL required")
    bot=Bot(TOKEN)
    await bot.set_chat_menu_button(menu_button={"type":"web_app","text":"Open Shop","web_app":WebAppInfo(url=p["url"])})
    return {"ok":True}

@app.post("/api/admin/notify")
async def notify(request:Request):
    p=await request.json()
    if not TOKEN: raise HTTPException(400,"Set BOT_TOKEN first")
    bot=Bot(TOKEN)
    await bot.send_message(chat_id=int(p["user_id"]),text=p["message"])
    return {"ok":True}
