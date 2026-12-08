"""Shared helpers for the cloud scripts: Taipei time, HTTP JSON, Gmail sending (stdlib only, no pandas)."""
import json
import os
import smtplib
import ssl
import time
import urllib.request
from datetime import timedelta, timezone
import html as _html
import re as _re
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

TPE = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0"}


def get_json(url, timeout=60):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def check_secrets(user, pw, to):
    """Print only the SHAPE of the secrets (never their values) so a typo can be spotted in the log."""
    clean = "".join(pw.split())
    print("secret check:",
          f"GMAIL_USER has @gmail.com={user.strip().lower().endswith('@gmail.com')}, extra spaces={user != user.strip()};",
          f"GMAIL_APP_PASSWORD length={len(clean)} (should be 16), only a-z={clean.isascii() and clean.isalpha() and clean.islower()};",
          f"MAIL_TO has @={'@' in to}")
    return user.strip(), clean, to.strip()


def send(subject, body):
    user, pw, to = check_secrets(os.environ["GMAIL_USER"], os.environ["GMAIL_APP_PASSWORD"], os.environ["MAIL_TO"])
    msg = MIMEText(body, "plain", "utf-8")
    if "**" in body:                                   # **重點** -> 粗體（HTML 信），純文字版去掉星號
        msg = MIMEMultipart("alternative")
        msg.attach(MIMEText(body.replace("**", ""), "plain", "utf-8"))
        h = _re.sub(r"\*\*(.+?)\*\*", lambda m: "<b>" + m.group(1) + "</b>", _html.escape(body))
        msg.attach(MIMEText('<div style="font-family:sans-serif;font-size:15px;line-height:1.6;white-space:pre-wrap">'
                            + h + "</div>", "html", "utf-8"))
    msg["Subject"], msg["From"], msg["To"] = subject, user, to
    last = None
    for attempt, port in enumerate((587, 465, 587)):
        try:
            if port == 465:
                srv = smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30, context=ssl.create_default_context())
            else:
                srv = smtplib.SMTP("smtp.gmail.com", 587, timeout=30)
                srv.ehlo()
                srv.starttls(context=ssl.create_default_context())
                srv.ehlo()
            with srv:
                srv.login(user, pw)
                srv.sendmail(user, [to], msg.as_string())
            return
        except smtplib.SMTPAuthenticationError as e:
            raise SystemExit(f"Gmail 拒絕登入（{e.smtp_code}）：GMAIL_USER 或 GMAIL_APP_PASSWORD 不正確") from e
        except (smtplib.SMTPServerDisconnected, OSError) as e:
            last = e
            print(f"寄信第 {attempt + 1} 次失敗（port {port}）：{e}")
            time.sleep(5)
    raise SystemExit(f"寄信失敗：{last}（多半是密碼不正確，或 Google 擋下新地點登入）")
