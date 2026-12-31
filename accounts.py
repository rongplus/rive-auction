"""Local account service for the auction UI."""

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import deque
from contextlib import closing
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

import auction
import payments
import qr
import reminders

ROOT = Path(__file__).resolve().parent
DB = Path(os.environ.get("RIVE_DB", ROOT / "accounts.sqlite3"))
TTL = 86400


def init():
    with closing(sqlite3.connect(DB)) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS buyers(
                email TEXT PRIMARY KEY, name TEXT NOT NULL, salt BLOB, digest BLOB);
            CREATE TABLE IF NOT EXISTS sessions(
                id BLOB PRIMARY KEY, email TEXT, expires INTEGER);
            CREATE TABLE IF NOT EXISTS hosts(email TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS admin_setup(
                id INTEGER PRIMARY KEY CHECK(id=1),digest BLOB NOT NULL,expires REAL NOT NULL);
        """)


def key(token):
    return hashlib.sha256(token.encode()).digest()


def create_admin():
    """Provision the reserved account from the local CLI. Only the link can activate it."""
    secret = secrets.token_urlsafe(32)
    with closing(sqlite3.connect(DB)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM buyers WHERE email='admin'").fetchone():
            raise ValueError("管理员已创建，请直接登录")
        if db.execute("SELECT 1 FROM admin_setup WHERE expires>?", (time.time(),)).fetchone():
            raise ValueError("首次设置链接仍有效，请使用原链接")
        db.execute(
            "INSERT OR REPLACE INTO admin_setup VALUES(1,?,?)", (key(secret), time.time() + 86400)
        )
    return secret


def activate_admin(secret, password):
    if not secret or not 12 <= len(password) <= 128:
        raise ValueError("请使用本机设置链接，并输入 12–128 位新密码")
    return authenticate({"password": password}, False, activation=secret)


def authenticate(data, register, *, activation=None):
    email = data.get("email", "").strip().lower()
    password = data.get("password", "")
    name = data.get("name", "").strip()
    if activation:
        email = name = "admin"
    if (email != "admin" or register) and (
        len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)
    ):
        raise ValueError("请填写有效邮箱")
    if not 8 <= len(password) <= 128:
        raise ValueError("密码长度应为 8–128 位")
    if register and not re.fullmatch(r"[\w -]{1,24}", name):
        raise ValueError("昵称限 1–24 个文字、数字、空格、横线或下划线")
    with closing(sqlite3.connect(DB)) as db, db:
        if activation:
            if not db.execute(
                "DELETE FROM admin_setup WHERE digest=? AND expires>?", (key(activation), time.time())
            ).rowcount:
                raise ValueError("设置链接无效、已过期或已使用")
            register = True
        row = db.execute("SELECT salt,digest FROM buyers WHERE email=?", (email,)).fetchone()
        salt = secrets.token_bytes(16) if register or not row else row[0]
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600000)
        if register:
            if not db.execute(
                "INSERT OR IGNORE INTO buyers VALUES(?,?,?,?)", (email, name, salt, digest)
            ).rowcount:
                raise ValueError("该邮箱已注册，请登录")
            if activation:
                db.execute("INSERT INTO hosts VALUES(?)", (email,))
        elif not row or not hmac.compare_digest(digest, row[1]):
            raise ValueError("邮箱或密码不正确")
        token = secrets.token_urlsafe(32)
        db.execute("DELETE FROM sessions WHERE expires<=?", (time.time(),))
        db.execute("INSERT INTO sessions VALUES(?,?,?)", (key(token), email, time.time() + TTL))
        return token


def current(token):
    with closing(sqlite3.connect(DB)) as db:
        row = db.execute(
            """SELECT name,email FROM buyers JOIN sessions USING(email)
                            WHERE id=? AND expires>?""",
            (key(token), time.time()),
        ).fetchone()
        if not row:
            return None
        host = db.execute("SELECT 1 FROM hosts WHERE email=?", (row[1],)).fetchone()
        return dict(name=row[0], email=row[1], host=bool(host))


def logout(token):
    with closing(sqlite3.connect(DB)) as db, db:
        db.execute("DELETE FROM sessions WHERE id=?", (key(token),))


class Handler(BaseHTTPRequestHandler):
    auth_lock = threading.Lock()
    attempts: deque[float] = deque()

    def allow_auth(self):
        # The server listens on loopback. Limit PBKDF2 work across the whole process.
        stamp = time.monotonic()
        with self.auth_lock:
            while self.attempts and stamp - self.attempts[0] > 60:
                self.attempts.popleft()
            if len(self.attempts) >= 60:
                return False
            self.attempts.append(stamp)
            return True

    def reply(self, data, status=200, cookie=None):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        if cookie is not None:
            secure = "; Secure" if os.getenv("RIVE_ORIGIN", "").startswith("https://") else ""
            self.send_header(
                "Set-Cookie",
                f"rive={cookie}; Path=/; HttpOnly; SameSite=Lax; Max-Age={TTL if cookie else 0}{secure}",
            )
        self.end_headers()
        self.wfile.write(body)

    def token(self):
        value = SimpleCookie(self.headers.get("Cookie", "")).get("rive")
        return value.value if value else ""

    def do_GET(self):
        path = self.path.partition("?")[0]
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        if path == "/me":
            return self.reply(current(self.token()))
        if re.fullmatch(r"/qr/[0-9]{1,9}", path):
            origin = os.getenv("RIVE_ORIGIN", f"http://127.0.0.1:{self.server.server_port}")
            raw = qr.svg(origin + "/#lot/" + path[4:])
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml")
            self.end_headers()
            self.wfile.write(raw)
            return
        if path == "/state":
            user = current(self.token())
            snapshot = auction.run(
                user,
                "read",
                {"since": self.headers.get("X-Revision"), "check": self.headers.get("X-Bid-Request")},
            )
            return self.reply(dict(snapshot, user=user))
        if path == "/":
            asset, mime = "index.html", "text/html; charset=utf-8"
        elif path in ("/app.js", "/style.css"):
            asset, mime = path[1:], "text/javascript" if path.endswith("js") else "text/css"
        elif re.fullmatch(r"/image/[0-9]{1,12}", path):
            with closing(sqlite3.connect(DB)) as db:
                reader = current(self.token())
                if not (reader and reader["host"]):
                    visible = db.execute(
                        """SELECT 1 FROM lots, json_each(lots.data,'$.images') image
                                          WHERE image.value=? AND (SELECT stage FROM sale)<>'draft'
                                          UNION ALL
                                          SELECT 1 FROM past_lots p JOIN orders o ON o.lot=p.lot,
                                              json_each(p.data,'$.images') image
                                          WHERE image.value=? AND o.email=?
                                          LIMIT 1""",
                        (path, path, reader["email"] if reader else None),
                    ).fetchone()
                    if not visible:
                        return self.send_error(404)
                row = db.execute(
                    "SELECT mime,content FROM photos WHERE id=?", (int(path[7:]),)
                ).fetchone()
            if not row:
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type", row[0])
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "private, no-cache")
            self.end_headers()
            self.wfile.write(row[1])
            return
        elif path == "/auction-prototype.html" and os.getenv("RIVE_PROTOTYPE") == "1":
            asset, mime = "auction-prototype.html", "text/html; charset=utf-8"
        elif path in ("/DT1945.jpg", "/DT1946.jpg", "/DT1947.jpg"):
            asset, mime = path[1:], "image/jpeg"
        else:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write((ROOT / asset).read_bytes())

    def do_POST(self):
        if self.headers.get("Origin") != os.getenv(
            "RIVE_ORIGIN", f"http://127.0.0.1:{self.server.server_port}"
        ):
            return self.send_error(403)
        if self.path == "/logout":
            logout(self.token())
            return self.reply(None, cookie="")
        if self.path not in ("/register", "/login", "/activate-admin", "/api"):
            return self.send_error(404)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            user = current(self.token())
            limit = 85 * 1024 * 1024 if user and user["host"] and self.path == "/api" else 4096
            if not 0 < size <= limit:
                raise ValueError("请求大小无效")
            data = json.loads(self.rfile.read(size))
            if self.path == "/api":
                if not isinstance(data, dict):
                    raise ValueError("无效请求")
                op = auction.field(data, "op")
                if unquote(self.headers.get("X-Account", "")) != (user["email"] if user else ""):
                    return self.reply({"error": "账号已更换，请核对身份"}, 409)
                if op in ("checkout", "verify"):
                    auction.require(user, "请先登录")
                    return self.reply(payments.bind(user["email"], data, self.headers["Origin"]))
                return self.reply(auction.run(user, op, data))
            if not isinstance(data, dict) or not all(isinstance(x, str) for x in data.values()):
                raise ValueError("账户资料格式错误")
            if not self.allow_auth():
                return self.reply({"error": "请求过多，请一分钟后重试"}, 429)
            if self.path == "/activate-admin":
                token = activate_admin(data.get("secret", ""), data.get("password", ""))
            else:
                token = authenticate(data, self.path == "/register")
        except (OSError, sqlite3.OperationalError):
            logging.exception("服务请求失败")
            return self.reply({"error": "请求未核实，请稍后核对记录"}, 503)
        except ValueError as error:
            return self.reply({"error": str(error)}, 400)
        self.reply(current(token), cookie=token)


def serve(port):
    origin = os.getenv("RIVE_ORIGIN", f"http://127.0.0.1:{port}")
    if not re.fullmatch(r"https?://[a-zA-Z0-9.-]+(:[0-9]{1,5})?", origin) or len(origin) > 61:
        raise ValueError("RIVE_ORIGIN 请填写 61 字符以内的站点地址，末尾不要加斜线")
    if auction.testing() and origin != f"http://127.0.0.1:{port}":
        raise ValueError("本地模拟付款只能在环回地址使用")
    init()
    auction.init()
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)

    def timer():
        while True:
            try:
                with closing(sqlite3.connect(DB)) as db, db:
                    db.row_factory = sqlite3.Row
                    db.execute("BEGIN IMMEDIATE")
                    auction.settle(db, auction.now())
            except sqlite3.Error:
                logging.exception("结算暂时失败，下一轮重试")
            time.sleep(0.25)

    def payment_worker():
        while True:
            try:
                payments.process(auction.now())
            except (sqlite3.Error, ValueError):
                logging.exception("支付状态核对失败")
            time.sleep(0.5)

    if os.getenv("RIVE_SMTP_HOST"):
        threading.Thread(target=reminders.worker, args=(DB,), daemon=True).start()
    threading.Thread(target=timer, daemon=True).start()
    if payments.enabled():
        threading.Thread(target=payment_worker, daemon=True).start()
    print(f"Rive: {origin}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--grant-host")
    modes.add_argument("--create-admin", action="store_true", help="生成本机一次性管理员设置入口")
    args = parser.parse_args()
    if args.create_admin:
        if not 1 <= args.port <= 65535:
            parser.error("无效端口")
        init()
        folder = Path(os.getenv("LOCALAPPDATA") or Path.home()) / "Rive"
        folder.mkdir(exist_ok=True, mode=0o700)
        try:
            secret = create_admin()
        except ValueError as error:
            parser.error(str(error))
        # Keep the first-use credential out of terminal logs and the served directory.
        target = folder / "admin-setup.html"
        url = f"http://127.0.0.1:{args.port}/#activate/{secret}"
        target.write_text(
            '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            "<title>设置管理员 · Rive</title>"
            '<main style="max-width:480px;margin:12vh auto;padding:24px;font:18px/1.75 sans-serif">'
            "<h1>设置管理员密码</h1><p>本机专属入口。请勿分享，24 小时内可用一次。</p>"
            f'<a href="{url}" rel="noreferrer">为 admin 设置密码并进入拍卖品管理 →</a>'
            f'<p>已设置过密码？<a href="http://127.0.0.1:{args.port}/#admin">直接登录</a></p></main></html>',
            encoding="utf-8",
        )
        print(target)
    elif args.grant_host:
        init()
        with closing(sqlite3.connect(DB)) as db, db:
            if not db.execute(
                "SELECT 1 FROM buyers WHERE email=?", (args.grant_host.lower(),)
            ).fetchone():
                parser.error("先注册主办方账户")
            db.execute("DELETE FROM sessions WHERE email=?", (args.grant_host.lower(),))
            db.execute("INSERT OR IGNORE INTO hosts VALUES(?)", (args.grant_host.lower(),))
    else:
        serve(args.port)
