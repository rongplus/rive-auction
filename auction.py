"""Single auction. Prices in CAD dollars, payment ledger in cents."""

import base64
import binascii
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from urllib.parse import urlsplit

import accounts
import payments
import reminders

DAY = 86400
DELIVERY_ACTIONS = {"ready", "pickup", "address", "ship", "receive"}
IMAGES = ("DT1945.jpg", "DT1946.jpg", "DT1947.jpg")
HOST_ACTIONS = {"save", "archive", "prepare", "append", "withdraw", "start", "stop", "display", "pickup", "refund"}


def now():
    return time.time()


def testing():
    return os.getenv("RIVE_TEST") == "1"


def init():
    with closing(sqlite3.connect(accounts.DB)) as db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS revisions(id INTEGER PRIMARY KEY,rev TEXT);
            INSERT OR IGNORE INTO revisions VALUES(1,hex(randomblob(16)));
            CREATE TABLE IF NOT EXISTS customers(email TEXT PRIMARY KEY,customer TEXT);
            CREATE TABLE IF NOT EXISTS grants(id TEXT PRIMARY KEY,email TEXT,customer TEXT,consent REAL,used INTEGER);
            CREATE TABLE IF NOT EXISTS transfers(id TEXT PRIMARY KEY,lot INTEGER,action TEXT,cents INTEGER,
                method TEXT,created REAL,retry REAL,remote TEXT,result TEXT);
            CREATE TABLE IF NOT EXISTS artworks(id INTEGER PRIMARY KEY, data TEXT, archived INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS photos(id INTEGER PRIMARY KEY, mime TEXT, content BLOB);
            CREATE TABLE IF NOT EXISTS sale(id INTEGER PRIMARY KEY, title TEXT, duration INTEGER,
                stage TEXT, version INTEGER, screen TEXT, changed REAL);
            INSERT OR IGNORE INTO sale VALUES(1,'油画专场',3,'draft',0,'{}',0);
            CREATE TABLE IF NOT EXISTS alerts(
                email TEXT, lot INTEGER, previous TEXT, leading INTEGER,
                warned REAL, retry REAL DEFAULT 0, PRIMARY KEY(email,lot));
            CREATE TABLE IF NOT EXISTS lots(id INTEGER PRIMARY KEY, data TEXT, pos INTEGER,
                end REAL, status TEXT, price INTEGER, leader TEXT);
            CREATE TABLE IF NOT EXISTS past_lots(round INTEGER, lot INTEGER, data TEXT,
                status TEXT, PRIMARY KEY(round,lot));
            CREATE TABLE IF NOT EXISTS bids(id INTEGER PRIMARY KEY, lot INTEGER, email TEXT,
                amount INTEGER, stamp REAL, request TEXT, UNIQUE(email,request));
            CREATE INDEX IF NOT EXISTS bid_history ON bids(lot,id);
            CREATE INDEX IF NOT EXISTS personal_history ON bids(lot,email,id);
            CREATE TABLE IF NOT EXISTS wallets(email TEXT PRIMARY KEY, method TEXT,
                consent REAL, streak INTEGER DEFAULT 0, until REAL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS orders(lot INTEGER PRIMARY KEY, email TEXT, amount INTEGER,
                closed REAL, method TEXT, status TEXT, refund INTEGER DEFAULT 0, fee INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, lot INTEGER,
                status TEXT, cents INTEGER, stamp REAL);
            CREATE TABLE IF NOT EXISTS delivery(
                lot INTEGER PRIMARY KEY REFERENCES orders(lot), state TEXT NOT NULL,
                place TEXT, window TEXT, code TEXT, actor TEXT, changed REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS shipments(
                lot INTEGER PRIMARY KEY REFERENCES orders(lot),recipient TEXT,address TEXT,
                phone TEXT,version TEXT,carrier TEXT,tracking TEXT);
        """)
        # Mutation markers include asynchronous settlement, consent and refund updates.
        for table in ("sale", "wallets", "orders", "artworks", "delivery"):
            for operation in ("INSERT", "UPDATE"):
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS track_{table}_{operation}
                        AFTER {operation} ON {table} BEGIN
                        UPDATE revisions SET rev=hex(randomblob(16)) WHERE id=1; END""")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def number(n):
    require(type(n) is int and 0 < n <= 999999999, "请输入正整数，最多 9 位")
    return n


def suggest(current, step):
    return max(current + step, (current * 11 + 9) // 10)


def field(data, key, limit=120, required=True):
    value = data.get(key, "")
    require(
        isinstance(value, str) and len(value) <= limit and (not required or value.strip()),
        f"请检查字段 {key}，最多 {limit} 字符",
    )
    return value.strip()


def one(db, sql, *args):
    row = db.execute(sql, args).fetchone()
    require(row is not None, "未找到对应记录")
    return row


def photo(db, src):
    require(isinstance(src, str), "图片无效")
    if src in IMAGES:
        return src
    if re.fullmatch(r"/image/[0-9]{1,12}", src):
        one(db, "SELECT id FROM photos WHERE id=?", int(src[7:]))
        return src
    header, _, encoded = src.partition(",")
    mime = header[5:-7]
    require(
        header == f"data:{mime};base64" and mime in ("image/jpeg", "image/png", "image/webp"),
        "仅支持 JPG、PNG、WebP",
    )
    try:
        raw = base64.b64decode(encoded, validate=True)
    except binascii.Error as error:
        raise ValueError("图片编码错误") from error
    require(12 <= len(raw) <= 10 * 1024 * 1024, "图片大小不合规")
    require(
        {
            "image/jpeg": raw.startswith(b"\xff\xd8\xff"),
            "image/png": raw.startswith(b"\x89PNG\r\n\x1a\n"),
            "image/webp": raw.startswith(b"RIFF") and raw[8:12] == b"WEBP",
        }[mime],
        "图片格式不符",
    )
    return "/image/" + str(
        db.execute("INSERT INTO photos(mime,content) VALUES(?,?)", (mime, raw)).lastrowid
    )


def save(db, data, stage):
    art = {k: field(data, k) for k in ("name", "artist")}
    for k in ("width", "height", "price", "step"):
        art[k] = number(data.get(k))
    for k in ("frame", "signature", "condition", "pickup", "video", "year", "material", "profile", "bio", "link", "description"):
        art[k] = field(data, k, 2000, False)
    require(art["price"] + art["step"] <= 999999999, "请降低起拍价或加价幅度")
    if art["video"]:
        video = urlsplit(art["video"])
        require(video.scheme == "https" and video.hostname, "视频链接必须使用 HTTPS")
    if art["link"]:
        url = urlsplit(art["link"])
        require(url.scheme in ("https", "http") and url.hostname, "画家网址必须是 HTTP 或 HTTPS")
    images = data.get("images")
    require(isinstance(images, list) and 1 <= len(images) <= 6, "请选择 1–6 张图片")
    art["images"] = [photo(db, x) for x in images]
    ident = data.get("id")
    if ident is None:
        db.execute("INSERT INTO artworks(data) VALUES(?)", (json.dumps(art),))
        return
    old = json.loads(one(db, "SELECT data FROM artworks WHERE id=?", number(ident))[0])
    db.execute("UPDATE artworks SET data=? WHERE id=?", (json.dumps(art), ident))
    if stage in ("draft", "preview"):
        for r in db.execute("SELECT id,data FROM lots").fetchall():
            prev = json.loads(r["data"])
            if r["id"] == ident:
                replacement = art | {k: prev[k] for k in ("price", "step") if prev[k] != old[k]}
            elif (prev["artist"], prev["profile"]) == (art["artist"], art["profile"]):
                replacement = prev | dict(bio=art["bio"], link=art["link"])
            else:
                continue
            db.execute("UPDATE lots SET data=? WHERE id=?", (json.dumps(replacement), r["id"]))
    for r in db.execute("SELECT id,data FROM artworks WHERE id<>?", (ident,)).fetchall():
        entry = json.loads(r["data"])
        if (entry["artist"], entry["profile"]) == (art["artist"], art["profile"]):
            entry.update(bio=art["bio"], link=art["link"])
            db.execute("UPDATE artworks SET data=? WHERE id=?", (json.dumps(entry), r["id"]))


def available_art(db, ident):
    require(not db.execute("SELECT 1 FROM orders WHERE lot=?", (ident,)).fetchone(),
            "已成交作品不能重新上架")
    return json.loads(one(db, "SELECT data FROM artworks WHERE id=? AND archived=0", ident)[0])


def prepare(db, data):
    items = data.get("items")
    duration = data.get("duration")
    require(isinstance(items, list) and type(duration) is int and duration in (3, 5, 10), "场次设置错误")
    title = field(data, "title")
    db.execute("UPDATE alerts SET previous='unsold',leading=0,warned=NULL WHERE lot IN (SELECT id FROM lots WHERE status='unsold')")
    db.execute("DELETE FROM lots")
    for pos, item in enumerate(items):
        ident = number(item.get("id") if isinstance(item, dict) else item)
        art = available_art(db, ident)
        if isinstance(item, dict):
            art.update(price=number(item.get("price")), step=number(item.get("step")))
        require(
            db.execute(
                "INSERT OR IGNORE INTO lots(id,data,pos,status) VALUES(?,?,?,'preview')",
                (ident, json.dumps(art), pos),
            ).rowcount,
            "作品重复",
        )
    stage = "preview" if items and data.get("public", True) else "draft"
    db.execute("UPDATE sale SET title=?,duration=?,stage=?,screen='{}'", (title, duration, stage))


def record(db, ident, status, cents, stamp):
    db.execute(
        "INSERT INTO events(lot,status,cents,stamp) VALUES(?,?,?,?)", (ident, status, cents, stamp)
    )
    db.execute("UPDATE orders SET status=? WHERE lot=?", (status, ident))


def settle(db, stamp, force=False):
    if one(db, "SELECT stage FROM sale")[0] == "live":
        rows = db.execute(
            "SELECT * FROM lots WHERE status='live' AND (end<=? OR ?)", (stamp, force)
        ).fetchall()
        for r in rows:
            ident, email = r["id"], r["leader"]
            end = min(stamp, r["end"])
            db.execute(
                "UPDATE lots SET status=?,end=? WHERE id=?", ("sold" if email else "unsold", end, ident)
            )
            if email:
                method = one(db, "SELECT method FROM wallets WHERE email=?", email)[0]
                cents = r["price"] * 100
                db.execute(
                    "INSERT INTO orders(lot,email,amount,closed,method,status) VALUES(?,?,?,?,?,?)",
                    (ident, email, cents, end, method, "pending"),
                )
                record(db, ident, "pending", cents, stamp)
                if testing() and method in ("ok", "fail"):
                    record(db, ident, "paid" if method == "ok" else "failed", cents, stamp)
                elif payments.enabled() and method.startswith("cus_"):
                    payments.enqueue(db, ident, "charge", cents, method, stamp)
        if rows or not db.execute("SELECT 1 FROM lots WHERE status='live'").fetchone():
            db.execute(
                "UPDATE sale SET version=version+1, stage=CASE WHEN EXISTS(SELECT 1 FROM lots WHERE status='live') THEN 'live' ELSE 'ended' END"
            )
    for r in db.execute(
        "SELECT * FROM orders WHERE status='failed' AND closed<=?", (stamp - DAY,)
    ).fetchall():
        fee = r["amount"] // 10
        db.execute("UPDATE orders SET fee=? WHERE lot=?", (fee, r["lot"]))
        record(db, r["lot"], "late", fee, stamp)


def bid(db, email, data, stamp):
    ident, amount = number(data.get("lot")), number(data.get("amount"))
    req = field(data, "request")
    old = db.execute("SELECT lot,amount FROM bids WHERE email=? AND request=?", (email, req)).fetchone()
    if old:
        require(tuple(old) == (ident, amount), "重复请求内容不一致")
        return
    wallet = one(db, "SELECT * FROM wallets WHERE email=?", email)
    require(
        (testing() and wallet["method"] in ("ok", "fail"))
        or (payments.enabled() and wallet["method"].startswith("cus_")),
        "付款方式未验证",
    )
    require(wallet["until"] <= stamp, "竞拍资格暂停中")
    require(
        not db.execute(
            "SELECT 1 FROM orders WHERE email=? AND status IN ('failed','late')", (email,)
        ).fetchone(),
        "请先核对欠款",
    )
    lot = one(db, "SELECT * FROM lots WHERE id=?", ident)
    require(lot["status"] == "live" and stamp < lot["end"], "不在出价时段")
    require(lot["leader"] != email, "你已经领先")
    art = json.loads(lot["data"])
    minimum = lot["price"] + art["step"] if lot["price"] else art["price"]
    if "expectedCount" in data:
        count = db.execute("SELECT count(*) FROM bids WHERE lot=?", (ident,)).fetchone()[0]
        require(data["expectedCount"] == count,
            "已有新出价，请核对价格并重新确认")
    require(amount >= minimum, f"价格已更新，最低 CA${minimum}")
    db.execute("UPDATE alerts SET leading=1 WHERE lot=? AND email=?", (ident, email))
    db.execute(
        "INSERT INTO bids(lot,email,amount,stamp,request) VALUES(?,?,?,?,?)",
        (ident, email, amount, stamp, req),
    )
    db.execute(
        "UPDATE lots SET price=?,leader=?,end=max(end,?) WHERE id=?", (amount, email, stamp + 180, ident)
    )


def handle_delivery(db, r, email, op, data, stamp):
    ident = r["lot"]
    require(r["status"] == "paid", "仅已付款且未退款的订单可以交付")
    previous = db.execute("SELECT * FROM delivery WHERE lot=?", (ident,)).fetchone()
    status = previous["state"] if previous else None
    if op in ("address", "receive"):
        require(email == r["email"], "仅中标买家可操作")
    if op == "address":
        require(os.getenv("RIVE_SHIPPING") == "1" and status in (None, "address"), "当前不能登记寄送")
        db.execute(
            """INSERT OR REPLACE INTO shipments(lot,recipient,address,phone,version)
                      VALUES(?,?,?,?,?)""",
            (
                ident,
                field(data, "recipient", 70),
                field(data, "address", 300),
                field(data, "phone", 40),
                secrets.token_hex(12),
            ),
        )
        db.execute(
            "INSERT OR REPLACE INTO delivery(lot,state,actor,changed) VALUES(?,'address',?,?)",
            (ident, email, stamp),
        )
        return
    if op == "ship":
        require(status == "address" and stamp >= r["closed"] + DAY, "请先确认地址，并等待成交满 24 小时")
        require(
            db.execute(
                """UPDATE shipments SET carrier=?,tracking=?
                              WHERE lot=? AND version=?""",
                (field(data, "carrier"), field(data, "tracking"), ident, field(data, "version")),
            ).rowcount,
            "地址已修改，请重新核对后发货",
        )
        db.execute(
            "UPDATE delivery SET state='shipped',actor=?,changed=? WHERE lot=?", (email, stamp, ident)
        )
        return
    if op == "receive":
        require(status == "shipped", "请先核对发货状态")
        db.execute("UPDATE shipments SET recipient=NULL,address=NULL,phone=NULL WHERE lot=?", (ident,))
        db.execute(
            "UPDATE delivery SET state='delivered',actor=?,changed=? WHERE lot=?", (email, stamp, ident)
        )
        record(db, ident, "delivered", 0, stamp)
        db.execute("UPDATE wallets SET streak=0 WHERE email=?", (email,))
        return
    if op == "ready":
        require(not previous or previous["state"] == "ready", "请先核对交付进度")
        place, window = field(data, "place", 250), field(data, "window")
        db.execute(
            """INSERT INTO delivery(lot,state,place,window,code,actor,changed)
               VALUES(?,'ready',?,?,?,?,?) ON CONFLICT(lot) DO UPDATE SET
               place=excluded.place,window=excluded.window,code=excluded.code,
               actor=excluded.actor,changed=excluded.changed""",
            (ident, place, window, secrets.token_hex(5).upper(), email, stamp),
        )
        return
    require(previous and previous["state"] == "ready", "请先登记取画地点和时段")
    code = field(data, "code", 16).upper()
    require(
        code.isascii() and secrets.compare_digest(code, previous["code"]),
        "取画码无效，请核对作品与买家最新订单",
    )
    db.execute(
        "UPDATE delivery SET state='picked',code=NULL,actor=?,changed=? WHERE lot=?",
        (email, stamp, ident),
    )
    record(db, ident, "picked", 0, stamp)
    db.execute("UPDATE wallets SET streak=0 WHERE email=?", (r["email"],))


def order_action(db, email, op, data, stamp):
    ident = number(data.get("lot"))
    r = one(db, "SELECT * FROM orders WHERE lot=?", ident)
    if op in DELIVERY_ACTIONS:
        return handle_delivery(db, r, email, op, data, stamp)
    require(op == "refund" or email == r["email"], "无权访问订单")
    external = payments.enabled() and r["method"].startswith("cus_")
    require(external or (testing() and r["method"] in ("ok", "fail")), "真实订单必须经过支付平台")
    amount = r["amount"]
    if op == "pay":
        require(r["status"] == "failed" and stamp < r["closed"] + DAY, "无法补款")
        method = one(db, "SELECT method FROM wallets WHERE email=?", email)[0]
        if external:
            require(method.startswith("cus_"), "请验证新的付款方式")
            db.execute("UPDATE orders SET method=? WHERE lot=?", (method, ident))
            record(db, ident, "pending", amount, stamp)
            payments.enqueue(db, ident, "charge", amount, method, stamp)
            return
        require(method == "ok", "补款失败，请更换付款方式")
        db.execute("UPDATE orders SET method=? WHERE lot=?", (method, ident))
        record(db, ident, "paid", amount, stamp)
        return
    require(r["status"] == "paid", "请核对最新订单状态")
    require(
        not db.execute("SELECT 1 FROM delivery WHERE lot=? AND state='shipped'", (ident,)).fetchone(),
        "作品已寄出，请先核实交付",
    )
    db.execute("DELETE FROM shipments WHERE lot=?", (ident,))
    db.execute("UPDATE delivery SET state='void',code=NULL,changed=? WHERE lot=?", (stamp, ident))
    fee = 0
    if op == "cancel":
        require(stamp < r["closed"] + DAY, "已过取消期限")
        streak = one(db, "SELECT streak FROM wallets WHERE email=?", email)[0] + 1
        require(
            data.get("acknowledged") is True and data.get("streak", streak) == streak,
            "请重新确认取消及停拍提示",
        )
        db.execute(
            "UPDATE wallets SET streak=?,until=CASE WHEN ?>=3 THEN ? ELSE until END WHERE email=?",
            (streak, streak, stamp + 7 * DAY, email),
        )
        fee = amount // 10
    else:
        require(data.get("reason") in ("无法交付", "描述不符"), "请选择退款原因")
    db.execute("UPDATE orders SET refund=?,fee=? WHERE lot=?", (amount - fee, fee, ident))
    final = "cancelled" if fee else "refunded"
    if external:
        payments.enqueue(db, ident, final, amount - fee, r["method"], stamp)
        record(db, ident, "refunding", amount - fee, stamp)
    else:
        record(db, ident, final, amount - fee, stamp)


def history(db, email, data, limit=50):
    ident = number(data.get("lot"))
    personal = data.get("personal", False)
    require(type(personal) is bool and (not personal or email), "请先登录查看个人记录")
    require(one(db, "SELECT stage FROM sale")[0] != "draft", "本场尚未公开")
    one(db, "SELECT id FROM lots WHERE id=?", ident)
    filters, args = ["b.lot=?"], [ident]
    if personal:
        filters.append("b.email=?")
        args.append(email)
    if "before" in data:
        filters.append("b.id<?")
        args.append(number(data["before"]))
    rows = db.execute(
        """SELECT b.id,coalesce(name,'藏家') AS name,amount,stamp
           FROM bids b LEFT JOIN buyers USING(email) WHERE """
        + " AND ".join(filters)
        + " ORDER BY b.id DESC LIMIT ?",
        (*args, limit + 1),
    ).fetchall()
    return dict(
        rows=[dict(r) for r in rows[:limit]], before=rows[limit - 1]["id"] if len(rows) > limit else None
    )


def view(db, email, host, stamp, since=None, check=None):
    revision = (
        one(db, "SELECT rev FROM revisions")[0]
        + ":"
        + ("host" if host else "buyer")
        + ":"
        + (email or "")
    )
    revision = hashlib.sha256(revision.encode()).hexdigest()
    if since == revision and not check:
        return dict(now=stamp, unchanged=True)
    sale = dict(one(db, "SELECT * FROM sale"))
    state = dict(
        sale,
        now=stamp,
        revision=revision,
        host=host,
        test=testing(),
        lots=[],
        orders=[],
        until=0,
        streak=0,
        method="",
    )
    if email and check:
        require(isinstance(check, str) and len(check) <= 120, "出价编号无效")
        row = db.execute(
            "SELECT lot,amount FROM bids WHERE email=? AND request=?", (email, check)
        ).fetchone()
        state["receipt"] = dict(row) if row else None
    state["sandbox"] = payments.enabled()
    state["mailReady"] = bool(email and not host and reminders.allowed(email))
    state["subscriptions"] = [r[0] for r in db.execute("SELECT lot FROM alerts WHERE email=?", (email,))]
    state["shipping"] = os.getenv("RIVE_SHIPPING") == "1"
    state["screen"] = json.loads(sale["screen"])
    if sale["stage"] == "draft" and not host:
        state.update(title="油画专场", screen={})
    if host:
        state["library"] = [
            json.loads(r["data"]) | dict(id=r["id"], archived=r["archived"])
            for r in db.execute("SELECT * FROM artworks")
        ]
    if sale["stage"] != "draft" or host:
        # Keep the live snapshot bounded. Full records use the separate history cursor.
        rows = db.execute(
            """
            SELECT lots.*,
                (SELECT count(*) FROM bids WHERE lot=lots.id) AS total,
                (SELECT json_group_array(json_object('name',coalesce(name,'藏家'),
                        'amount',amount,'stamp',stamp))
                 FROM (SELECT name,amount,stamp FROM bids b LEFT JOIN buyers USING(email)
                       WHERE b.lot=lots.id ORDER BY b.id DESC LIMIT 3)) AS recent,
                (SELECT json_object('amount',amount,'stamp',stamp)
                 FROM bids WHERE lot=lots.id AND email=? ORDER BY id DESC LIMIT 1) AS own
            FROM lots ORDER BY pos
        """,
            (email,),
        )
        for r in rows:
            lot = json.loads(r["data"]) | dict(
                id=r["id"],
                end=r["end"],
                status=r["status"],
                count=r["total"],
                mine=[json.loads(r["own"])] if r["own"] else [],
                bids=json.loads(r["recent"]),
            )
            lot["leading"] = bool(email and r["leader"] == email)
            lot["current"] = r["price"] or lot["price"]
            lot["minimum"] = r["price"] + lot["step"] if r["price"] else lot["price"]
            lot["suggested"] = suggest(r["price"], lot["step"]) if r["price"] else lot["price"]
            state["lots"].append(lot)
    if email:
        wallet = db.execute("SELECT * FROM wallets WHERE email=?", (email,)).fetchone()
        if wallet:
            state.update(
                method="已验证" if wallet["method"].startswith("cus_") else wallet["method"],
                streak=wallet["streak"],
                until=wallet["until"],
            )
        for r in db.execute("SELECT * FROM orders WHERE email=? OR ? ORDER BY lot", (email, host)):
            events = [
                dict(e)
                for e in db.execute(
                    "SELECT status,cents,stamp FROM events WHERE lot=? ORDER BY id", (r["lot"],)
                )
            ]
            order = dict(r)
            previous = db.execute("SELECT data FROM past_lots WHERE lot=? AND status='sold'", (r["lot"],)).fetchone()
            if previous:
                order["artwork"] = json.loads(previous[0]) | dict(id=r["lot"], status="sold")
            order.pop("method")
            delivery = db.execute("SELECT * FROM delivery WHERE lot=?", (r["lot"],)).fetchone()
            if delivery and delivery["state"] != "void":
                details = dict(delivery)
                if details["state"] in ("address", "shipped", "delivered"):
                    parcel = one(db, "SELECT * FROM shipments WHERE lot=?", r["lot"])
                    details.update({k: v for k, v in dict(parcel).items() if v is not None})
                if host or r["status"] != "paid":
                    details.pop("code")
                if not host:
                    details.pop("actor")
                order["delivery"] = details
            state["orders"].append(order | dict(events=events))
    return state


def run(user, op, data):
    email = user["email"] if user else None
    host = bool(user and user.get("host"))
    require(isinstance(data, dict) and isinstance(op, str), "无效请求")
    require(op in ("read", "history") or email, "请先登录")
    require(not host or op not in ("bind", "bid"), "主办方不可参与竞价")
    require(op not in HOST_ACTIONS | {"ready", "ship"} or host, "仅主办方可操作")
    with closing(sqlite3.connect(accounts.DB, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        if op == "history":
            db.execute("BEGIN")
            return history(db, email, data)
        if op == "read":
            db.execute("BEGIN")
            stamp = now()
            due = db.execute(
                """SELECT 1 FROM lots WHERE status='live' AND end<=?
                            UNION ALL SELECT 1 FROM orders WHERE status='failed' AND closed<=?
                            UNION ALL SELECT 1 FROM wallets WHERE until>0 AND until<=? LIMIT 1""",
                (stamp, stamp - DAY, stamp),
            ).fetchone()
            if not due:
                return view(db, email, host, stamp, data.get("since"), data.get("check"))
            db.rollback()
        db.execute("BEGIN IMMEDIATE")
        stamp = now()
        settle(db, stamp)
        db.execute("UPDATE wallets SET streak=0,until=0 WHERE until>0 AND until<=?", (stamp,))
        sale = one(db, "SELECT * FROM sale")
        stage = sale["stage"]
        if op in ("save", "prepare", "withdraw", "start", "archive"):
            require(
                data.get("version", sale["version"]) == sale["version"], "场次已更新，请重载后核对再操作"
            )
        if op in ("start", "append") or (op == "prepare" and data.get("start") is True):
            require(testing() or payments.enabled(), "付款验证未配置，请先开放预览。")
        if op == "start":
            require(db.execute("SELECT 1 FROM lots").fetchone(), "请至少选择一幅作品")
        if op == "subscribe":
            ident = number(data.get("lot"))
            require(not host and type(data.get("enabled")) is bool, "请使用买家账号选择提醒")
            if data["enabled"]:
                require(reminders.allowed(email), "邮箱尚未获准接收提醒")
                require(stage != "draft", "作品未公开")
                current = one(db, "SELECT status,leader FROM lots WHERE id=?", ident)
                db.execute(
                    "INSERT OR IGNORE INTO alerts(email,lot,previous,leading) VALUES(?,?,?,?)",
                    (email, ident, current["status"], int(current["leader"] == email)),
                )
            else:
                db.execute("DELETE FROM alerts WHERE email=? AND lot=?", (email, ident))
            db.execute("UPDATE revisions SET rev=hex(randomblob(16)) WHERE id=1")
            return view(db, email, host, stamp)
        if op == "save":
            save(db, data, stage)
        elif op == "archive":
            ident = number(data.get("id"))
            require(not db.execute("SELECT 1 FROM lots WHERE id=?", (ident,)).fetchone(), "请先移出本场")
            require(
                db.execute(
                    "UPDATE artworks SET archived=? WHERE id=?", (bool(data.get("archived")), ident)
                ).rowcount,
                "作品不存在",
            )
        elif op == "append":
            require(stage == "live" and data.get("version") == sale["version"], "本场已变化，请刷新后重新确认")
            ident = number(data.get("id"))
            art = available_art(db, ident)
            require(not db.execute("SELECT 1 FROM lots WHERE id=?", (ident,)).fetchone(), "作品已在本场")
            db.execute(
                """INSERT INTO lots(id,data,pos,status,end)
                   SELECT ?,?,coalesce(max(pos),-1)+1,'live',? FROM lots""",
                (ident, json.dumps(art), stamp + sale["duration"] * 60),
            )
        elif op == "prepare":
            if stage == "ended" and data.get("relist") is True:
                require(data.get("version") == sale["version"], "场次已更新")
                require(isinstance(data.get("items"), list) and data["items"], "请选择新作品或流拍作品")
                db.execute("INSERT INTO past_lots SELECT ?,id,data,status FROM lots", (sale["version"],))
                stage = "draft"
            require(stage in ("draft", "preview"), "本场已冻结")
            prepare(db, data)
            if data.get("start") is True:
                require(data["items"] and data.get("public") is True, "请选择作品后开拍")
                db.execute("UPDATE sale SET stage='live'")
                db.execute("UPDATE lots SET status='live',end=?", (stamp + data["duration"] * 60,))
        elif op == "withdraw":
            require(stage == "preview", "当前未预览")
            db.execute("UPDATE sale SET stage='draft'")
        elif op == "start":
            require(stage in ("draft", "preview"), "请勿重复开拍")
            db.execute("UPDATE sale SET stage='live'")
            db.execute("UPDATE lots SET status='live',end=?", (stamp + sale["duration"] * 60,))
            settle(db, stamp)
        elif op == "display":
            item = data.get("item")
            require(type(item) is int and item >= 0, "无效投屏作品")
            if item:
                images = json.loads(one(db, "SELECT data FROM lots WHERE id=?", number(item))[0])[
                    "images"
                ]
                require(number(data.get("image", 1)) <= len(images), "细节图不存在")
            screen = dict(
                item=item,
                image=number(data.get("image", 1)),
                page=number(data.get("page", 1)),
                paused=bool(data.get("paused")),
                since=stamp,
            )
            db.execute("UPDATE sale SET screen=?", (json.dumps(screen),))
        elif op == "stop":
            require(stage == "live" and data.get("version") == sale["version"], "竞价已变化，请重新确认")
            settle(db, stamp, True)
        elif op == "bind":
            require(
                testing() and data.get("method") in ("ok", "fail") and data.get("consent") is True,
                "请验证付款方式并同意授权",
            )
            db.execute(
                """INSERT INTO wallets(email,method,consent) VALUES(?,?,?)
                       ON CONFLICT(email) DO UPDATE SET method=excluded.method,consent=excluded.consent""",
                (email, data["method"], stamp),
            )
        elif op == "bid":
            bid(db, email, data, stamp)
        elif op in DELIVERY_ACTIONS or op in ("cancel", "refund", "pay"):
            order_action(db, email, op, data, stamp)
        elif op != "read":
            raise ValueError("不支持的操作")
        if op not in DELIVERY_ACTIONS and op not in (
            "read",
            "display",
            "bind",
            "pay",
            "cancel",
            "refund",
        ):
            db.execute("UPDATE sale SET version=version+1,changed=?", (stamp,))
        return view(db, email, host, stamp, check=data.get("check"))
