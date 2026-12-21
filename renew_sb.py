#!/usr/bin/env python3
"""KataBump auto-renew, long-term path.

SeleniumBase UC mode (headed under xvfb) + uc_gui_click_captcha() for the
login Turnstile, egress through a local sing-box mixed proxy (NODE_LINK
secret, see setup_proxy.py) so the exit IP is a clean residential node
instead of the GitHub runner range Cloudflare flags. Loops over every
account in USERS_JSON and writes expiry.json in the same schema the
manager bot already reads.

No cookie needed: email + password from USERS_JSON, same as before.
"""
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = "https://dashboard.katabump.com"
SHOT_DIR = os.path.join(os.getcwd(), "screenshots")
CST = timezone(timedelta(hours=8))


def mask_email(email):
    if not email or "@" not in email:
        return "***"
    name, domain = email.split("@", 1)
    return (name[:1] + "***@" + domain) if name else "***@" + domain


def now_cst():
    return datetime.now(CST).isoformat(timespec="milliseconds")


def normalize_date(text):
    if not text:
        return None
    text = str(text).strip()
    m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", text)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", text)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = re.search(
        r"(\d{1,2})\s+(January|February|March|April|May|June|July|August|"
        r"September|October|November|December)\s+(\d{4})",
        text,
        re.I,
    )
    if m:
        months = {n: i + 1 for i, n in enumerate(
            ["january", "february", "march", "april", "may", "june", "july",
             "august", "september", "october", "november", "december"])}
        return f"{int(m.group(3)):04d}-{months[m.group(2).lower()]:02d}-{int(m.group(1)):02d}"
    return None


def extract_expiry(page_text):
    for kw in ("expir", "renew", "到期", "过期", "续期", "有效期"):
        for m in re.finditer(kw, page_text, re.I):
            window = page_text[m.start():m.start() + 160]
            date = normalize_date(window)
            if date:
                return date
    return None


def send_telegram(text):
    token = os.environ.get("TG_BOT_TOKEN")
    chat_id = os.environ.get("TG_CHAT_ID")
    if not token or not chat_id:
        return
    try:
        data = urllib.parse.urlencode(
            {"chat_id": chat_id, "text": text, "parse_mode": "Markdown"}
        ).encode()
        urllib.request.urlopen(
            f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=15
        )
    except Exception as e:
        print(f"[tg] send failed: {e}")


def screenshot(sb, label):
    try:
        os.makedirs(SHOT_DIR, exist_ok=True)
        sb.save_screenshot(os.path.join(SHOT_DIR, label + ".png"))
    except Exception as e:
        print(f"[shot] {label} failed: {e}")


def turnstile_token_len(sb):
    try:
        return sb.execute_script(
            "var e=document.querySelector('[name=\"cf-turnstile-response\"]');"
            "return e && e.value ? e.value.length : 0;"
        ) or 0
    except Exception:
        return 0


def pass_turnstile(sb, label):
    """Click the widget with real OS input until a token exists."""
    for attempt in range(1, 7):
        if turnstile_token_len(sb) > 0:
            print(f"[turnstile:{label}] token present")
            return True
        print(f"[turnstile:{label}] gui click {attempt}/6")
        try:
            sb.uc_gui_click_captcha()
        except Exception as e:
            print(f"[turnstile:{label}] click error: {e}")
        for _ in range(10):
            sb.sleep(1)
            if turnstile_token_len(sb) > 0:
                print(f"[turnstile:{label}] token generated")
                return True
    print(f"[turnstile:{label}] no token after 6 clicks")
    return turnstile_token_len(sb) > 0


def login(sb, user, idx):
    sb.uc_open_with_reconnect(f"{BASE}/auth/login", reconnect_time=5)
    sb.wait_for_element("input[type='password']", timeout=30)
    email_sel = "input[type='email'], input[name='email'], input[name='username']"
    sb.type(email_sel, user["username"])
    sb.type("input[type='password']", user["password"])
    pass_turnstile(sb, f"login{idx}")
    # Submit: prefer a real button click, fall back to Enter in password field.
    clicked = False
    for sel in (
        "button[type='submit']",
        "button:contains('Login')",
        "button:contains('登录')",
        "input[type='submit']",
    ):
        try:
            if sb.is_element_visible(sel):
                sb.click(sel)
                clicked = True
                break
        except Exception:
            continue
    if not clicked:
        sb.press_keys("input[type='password']", "\n")
    for _ in range(25):
        sb.sleep(1)
        url = sb.get_current_url()
        if "/auth/login" not in url:
            print(f"[login{idx}] ok -> {url}")
            return True
        if "error=captcha" in url:
            print(f"[login{idx}] bounced back: error=captcha")
            return False
    print(f"[login{idx}] still on login page: {sb.get_current_url()}")
    return False


def renew_one(sb, user, idx, record):
    if not login(sb, user, idx):
        screenshot(sb, f"user_{idx}_login_failed")
        return False
    sb.uc_open_with_reconnect(f"{BASE}/dashboard", reconnect_time=3)
    sb.wait_for_element("a[href*='/servers/edit?id=']", timeout=30)
    # Server name from the table row, skipping action/status words.
    try:
        row_text = sb.execute_script(
            "var a=document.querySelector(\"a[href*='/servers/edit?id=']\");"
            "var tr=a.closest('tr'); return tr ? tr.innerText : '';"
        ) or ""
        skip = re.compile(
            r"^(see|renew|manage|online|offline|free|start|stop|restart|"
            r"查看|续期|续费|管理|在线|离线|免费|启动|停止|重启)$", re.I)
        for token in re.split(r"[\s|]+", row_text):
            if token and not skip.match(token) and not token.isdigit():
                record["name"] = token
                break
    except Exception:
        pass
    sb.click("a[href*='/servers/edit?id=']")
    sb.sleep(3)
    record["expiry"] = extract_expiry(sb.get_text("body")) or record["expiry"]

    # Open the renew modal.
    opened = False
    for sel in ("button:contains('Renew')", "button:contains('续期')",
                "button:contains('续费')", "button:contains('延长')"):
        try:
            if sb.is_element_visible(sel):
                sb.click(sel)
                opened = True
                break
        except Exception:
            continue
    if not opened:
        print(f"[renew{idx}] no Renew button (already renewed?)")
        record["lastResult"] = "not_yet" if record["expiry"] else "failed"
        screenshot(sb, f"user_{idx}_no_renew_btn")
        return bool(record["expiry"])
    sb.wait_for_element("#renew-modal", timeout=10)
    sb.sleep(2)  # let the Altcha PoW widget compute

    for attempt in range(1, 4):
        clicked = False
        for sel in ("#renew-modal button[type='submit']",
                    "#renew-modal button:contains('Renew')",
                    "#renew-modal button:contains('续期')",
                    "#renew-modal button:contains('确认')"):
            try:
                if sb.is_element_visible(sel):
                    sb.click(sel)
                    clicked = True
                    break
            except Exception:
                continue
        if not clicked:
            print(f"[renew{idx}] modal confirm button not found")
            break
        for _ in range(15):
            sb.sleep(1)
            url = sb.get_current_url()
            text = sb.get_text("body")
            if "renew=success" in url:
                record["lastResult"] = "renewed"
                sb.sleep(2)
                record["expiry"] = extract_expiry(sb.get_text("body")) or record["expiry"]
                print(f"[renew{idx}] success, expiry={record['expiry']}")
                screenshot(sb, f"user_{idx}_success")
                return True
            if "renew-error" in url or re.search(
                    r"can't renew your server yet|还不能续|无法续期|未到.*续期|暂无法续", text):
                m = re.search(r"as of\s+([^(\n\r&]+)", urllib.parse.unquote(url.replace("+", " ")), re.I)
                if m:
                    record["nextRenewable"] = normalize_date(m.group(1))
                record["lastResult"] = "not_yet"
                print(f"[renew{idx}] not yet, next={record['nextRenewable']}")
                screenshot(sb, f"user_{idx}_not_yet")
                return True
            if re.search(r"complete the captcha|完成.*验证", text, re.I):
                print(f"[renew{idx}] captcha error, waiting for Altcha and retrying")
                break
        sb.sleep(3)
    record["lastResult"] = "failed"
    screenshot(sb, f"user_{idx}_renew_failed")
    return False


def main():
    raw = os.environ.get("USERS_JSON", "")
    try:
        users = json.loads(raw)
    except Exception as e:
        print(f"USERS_JSON parse error: {e}")
        return 1
    if not users:
        print("USERS_JSON empty")
        return 1
    for u in users:
        if u.get("username"):
            print(f"::add-mask::{u['username']}")
        if u.get("password"):
            print(f"::add-mask::{u['password']}")

    proxy = None
    if os.environ.get("NODE_LINK"):
        proxy = os.environ.get("PROXY_ADDR", "127.0.0.1:1080")
        print(f"[proxy] browser egress via sing-box mixed {proxy}")
    else:
        print("[proxy] NODE_LINK not set, direct egress (Turnstile likely to fail)")

    from seleniumbase import SB

    records = []
    ok_count = 0
    for i, user in enumerate(users, 1):
        record = {
            "account": mask_email(user.get("username", "")),
            "name": None,
            "expiry": None,
            "nextRenewable": None,
            "online": None,
            "lastResult": "failed",
            "lastCheck": now_cst(),
        }
        print(f"\n=== account {i}/{len(users)} {record['account']} ===")
        try:
            kwargs = {"uc": True, "headless": False, "incognito": True}
            if proxy:
                kwargs["proxy"] = proxy
            with SB(**kwargs) as sb:
                if renew_one(sb, user, i, record):
                    ok_count += 1
        except Exception as e:
            print(f"[account{i}] error: {e}")
        record["lastCheck"] = now_cst()
        records.append(record)
        if record["lastResult"] == "renewed":
            send_telegram(f"✅ *续期成功*\n用户: {record['account']}\n到期: {record['expiry']}")
        elif record["lastResult"] == "failed":
            send_telegram(f"❌ *续期失败*\n用户: {record['account']}\n请查看 Action 日志/截图")

    with open("expiry.json", "w", encoding="utf-8") as f:
        json.dump({"updatedAt": now_cst(), "servers": records}, f,
                  ensure_ascii=False, indent=2)
    print(f"[expiry] wrote expiry.json ({len(records)} records, ok={ok_count})")
    return 0 if ok_count else 1


if __name__ == "__main__":
    sys.exit(main())
