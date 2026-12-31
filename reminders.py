"""Optional auction alerts. SMTP calls run outside the auction transaction."""

import logging
import os
import smtplib
import sqlite3
import ssl
import time
from contextlib import closing
from email.message import EmailMessage


def allowed(email):
    # Accounts currently have no email verification. Only accept verified addresses.
    recipients = os.getenv("RIVE_ALERT_RECIPIENTS", "").split(",")
    return bool(email and email in {x.strip().lower() for x in recipients}
                and all(os.getenv(k) for k in ("RIVE_SMTP_HOST", "RIVE_SMTP_USER", "RIVE_SMTP_PASSWORD")))


def deliver(email, name, events):
    message = EmailMessage()
    message["From"] = os.environ["RIVE_SMTP_USER"]
    message["To"] = email
    message["Subject"] = "Rive · " + " · ".join(events)
    message.set_content(f"《{name}》{'，'.join(events)}。请登录画廊核对最新状态。邮件可能延迟，请以现场倒计时为准。")
    with smtplib.SMTP_SSL(os.environ["RIVE_SMTP_HOST"], 465, timeout=10,
                          context=ssl.create_default_context()) as smtp:
        smtp.login(os.environ["RIVE_SMTP_USER"], os.environ["RIVE_SMTP_PASSWORD"])
        smtp.send_message(message)


def process(path, stamp):
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""
            SELECT a.*, l.leader,l.status,l.end,json_extract(l.data,'$.name') AS name
            FROM alerts a JOIN lots l ON l.id=a.lot JOIN sale s ON s.id=1
            WHERE s.stage IN ('preview','live','ended') AND a.retry<=?
        """, (stamp,)).fetchall()
        for row in rows:
            email, ident = row["email"], row["lot"]
            if not allowed(email):
                continue
            live = row["status"] == "live" and row["end"] > stamp
            leading = int(live and row["leader"] == email)
            closing_soon = live and row["end"] - stamp <= 30
            events = []
            if row["previous"] == "unsold" and row["status"] in ("preview", "live"):
                events.append("作品已重新上架")
            if live and row["leading"] and not leading:
                events.append("你的出价已被超过")
            if closing_soon and row["warned"] != row["end"]:
                events.append("距离截拍不足 30 秒")
            warned = row["end"] if closing_soon else None
            if (leading, row["status"], warned) == (row["leading"], row["previous"], row["warned"]):
                continue
            if events:
                try:
                    deliver(email, row["name"], events)
                except (OSError, ValueError, smtplib.SMTPException):
                    logging.warning("作品 %s 提醒邮件发送失败，稍后重试", ident)
                    with db:
                        db.execute("UPDATE alerts SET retry=? WHERE email=? AND lot=?", (stamp + 60, email, ident))
                    continue
            with db:
                db.execute("""UPDATE alerts SET leading=?,previous=?,warned=?,retry=0
                              WHERE email=? AND lot=? AND leading=? AND previous=?""",
                           (leading, row["status"], warned, email, ident, row["leading"], row["previous"]))


def worker(path):
    while True:
        try:
            process(path, time.time())
        except sqlite3.Error:
            logging.exception("读取竞价提醒失败")
        time.sleep(3)
