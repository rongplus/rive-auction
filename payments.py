"""Stripe sandbox only. Network I/O is always outside the auction write lock."""

import json
import logging
import os
import secrets
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing

import accounts

LOG = logging.getLogger(__name__)


def enabled():
    return os.getenv("STRIPE_SECRET_KEY", "").startswith("sk_test_") and os.getenv("RIVE_TEST") != "1"


def api(path, fields=None, key=None):
    if not enabled():
        raise ValueError("仅支持 Stripe 测试环境")
    headers = {"Authorization": "Bearer " + os.environ["STRIPE_SECRET_KEY"]}
    if key:
        headers["Idempotency-Key"] = key
    payload = urllib.parse.urlencode(fields).encode() if fields else None
    request = urllib.request.Request("https://api.stripe.com/v1/" + path, payload, headers)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        detail = json.loads(error.read()).get("error", {})
        if error.code == 402 and isinstance(detail.get("payment_intent"), dict):
            return detail["payment_intent"]
        raise OSError("支付平台请求失败 HTTP " + str(error.code)) from error


def bind(email, data, origin):
    with closing(sqlite3.connect(accounts.DB)) as db, db:
        if data.get("op") == "checkout":
            if data.get("consent") is not True:
                raise ValueError("请确认自动扣款授权")
            row = db.execute("SELECT customer FROM customers WHERE email=?", (email,)).fetchone()
            if row:
                customer = row[0]
            else:
                customer = api("customers", {"email": email}, "customer-" + accounts.key(email).hex())[
                    "id"
                ]
                db.execute("INSERT OR IGNORE INTO customers VALUES(?,?)", (email, customer))
                db.commit()
            session = api(
                "checkout/sessions",
                dict(
                    mode="setup",
                    customer=customer,
                    **{"payment_method_types[0]": "card"},
                    success_url=origin + "/?setup={CHECKOUT_SESSION_ID}",
                    cancel_url=origin + "/#mine",
                ),
            )
            db.execute(
                "INSERT INTO grants VALUES(?,?,?,?,0)", (session["id"], email, customer, time.time())
            )
            return {"url": session["url"]}
        sid = data.get("session")
        if not isinstance(sid, str):
            raise ValueError("无效授权")
        row = db.execute(
            "SELECT customer,consent FROM grants WHERE id=? AND email=? AND used=0", (sid, email)
        ).fetchone()
        if not row:
            raise ValueError("授权已使用或不属于当前账户")
        session = api("checkout/sessions/" + sid + "?expand[]=setup_intent")
        intent = session.get("setup_intent") or {}
        if (
            session.get("customer") != row[0]
            or session.get("mode") != "setup"
            or intent.get("status") != "succeeded"
            or intent.get("customer") != row[0]
            or not intent.get("payment_method", "").startswith("pm_")
        ):
            raise ValueError("支付平台尚未验证该方式")
        if not db.execute("UPDATE grants SET used=1 WHERE id=? AND used=0", (sid,)).rowcount:
            raise ValueError("授权已被使用")
        db.execute(
            """INSERT INTO wallets(email,method,consent) VALUES(?,?,?)
                    ON CONFLICT(email) DO UPDATE SET method=excluded.method,consent=excluded.consent""",
            (email, row[0] + ":" + intent["payment_method"], row[1]),
        )
        return {"verified": True}


def enqueue(db, ident, action, cents, method, stamp):
    db.execute(
        """INSERT INTO transfers(id,lot,action,cents,method,created,retry)
                VALUES(?,?,?,?,?,?,?)""",
        (secrets.token_hex(20), ident, action, cents, method, stamp, stamp),
    )


def dispatch(db, job):
    action = job["action"]
    if job["remote"]:
        path = "payment_intents/" if action == "charge" else "refunds/"
        return api(path + job["remote"])
    if action == "charge":
        customer, method = job["method"].split(":")
        return api(
            "payment_intents",
            dict(
                customer=customer,
                payment_method=method,
                amount=job["cents"],
                currency="cad",
                confirm="true",
                off_session="true",
            ),
            job["id"],
        )
    payment = db.execute(
        "SELECT remote FROM transfers WHERE lot=? AND result='paid'", (job["lot"],)
    ).fetchone()
    if not payment:
        raise ValueError("缺少原始支付单号")
    return api("refunds", dict(payment_intent=payment[0], amount=job["cents"]), job["id"])


def matches(db, job, response):
    """A reply may change a ledger only if it describes the requested transaction."""
    remote = response.get("id")
    charge = job["action"] == "charge"
    if (
        not isinstance(remote, str)
        or not remote.startswith("pi_" if charge else "re_")
        or job["remote"]
        and job["remote"] != remote
        or response.get("amount") != job["cents"]
        or response.get("currency") != "cad"
        or not isinstance(response.get("status"), str)
    ):
        return False
    if charge:
        customer, method = job["method"].split(":")
        # A declined attempt can detach its card. Only a failure may omit that reference.
        detached = (
            response["status"] == "requires_payment_method" and response.get("payment_method") is None
        )
        return response.get("customer") == customer and (
            detached or response.get("payment_method") == method
        )
    original = db.execute(
        "SELECT remote FROM transfers WHERE lot=? AND result='paid'", (job["lot"],)
    ).fetchone()
    return original is not None and response.get("payment_intent") == original[0]


def process(stamp):
    import auction

    if not enabled():
        return
    with closing(sqlite3.connect(accounts.DB)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        job = db.execute(
            "SELECT * FROM transfers WHERE result IS NULL AND retry<=? ORDER BY retry LIMIT 1", (stamp,)
        ).fetchone()
        if not job:
            return
        # After the idempotency retention window, never blindly replay an unknown POST.
        if not job["remote"] and stamp - job["created"] >= 23 * 3600:
            db.execute("UPDATE transfers SET result='review' WHERE id=?", (job["id"],))
            auction.record(db, job["lot"], "review", job["cents"], stamp)
            return
        db.execute("UPDATE transfers SET retry=? WHERE id=?", (stamp + 30, job["id"]))
        db.commit()
        try:
            response = dispatch(db, job)
        except (OSError, ValueError, KeyError) as error:
            LOG.warning("Lot %s: payment reconciliation pending: %s", job["lot"], error)
            return
        if not isinstance(response, dict) or not matches(db, job, response):
            LOG.error("Lot %s: inconsistent payment reference; manual review required", job["lot"])
            if db.execute(
                "UPDATE transfers SET result='review' WHERE id=? AND result IS NULL", (job["id"],)
            ).rowcount:
                auction.record(db, job["lot"], "review", job["cents"], stamp)
            return
        remote, status = response["id"], response["status"]
        if job["action"] == "charge":
            outcome = {
                "succeeded": "paid",
                "requires_payment_method": "failed",
                "canceled": "failed",
                "requires_action": "review",
            }.get(status)
        else:
            outcome = {
                "succeeded": job["action"],
                "failed": "refund_failed",
                "canceled": "refund_failed",
            }.get(status)
        db.execute("BEGIN IMMEDIATE")
        if (
            db.execute(
                "UPDATE transfers SET remote=?,result=? WHERE id=? AND result IS NULL",
                (remote, outcome, job["id"]),
            ).rowcount
            and outcome
        ):
            auction.record(db, job["lot"], outcome, job["cents"], stamp)
