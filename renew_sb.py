#!/usr/bin/env python3
"""KataBump auto-renew, long-term path.

SeleniumBase UC mode (headed under xvfb) + uc_gui_click_captcha() for the
login Turnstile, egress through a local mihomo mixed proxy (NODE_LINK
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
import urllib.error
import urllib.parse
import urllib.request
import uuid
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


# Latest screenshot per account index, filled by screenshot() during this
# run only, so the TG notice always carries that account's own result shot
# (success / not-yet / failure alike) and never a stale file from a prior run.
_LATEST_SHOT = {}


def _tg_error_detail(e):
    # Body carries Telegram's description; it never echoes the token.
    try:
        return e.read().decode("utf-8", "replace")[:300]
    except Exception:
        return ""


def send_telegram(text, photo_path=None):
    token = os.environ.get("TG_BOT_TOKEN")
    chat_id = os.environ.get("TG_CHAT_ID")
    if not token or not chat_id:
        print("[tg] TG_BOT_TOKEN/TG_CHAT_ID not set, skip")
        return
    # No parse_mode: plain text/caption always goes through (Markdown
    # parsing previously rejected masked accounts with HTTP 400).
    if photo_path and os.path.isfile(photo_path) and os.path.getsize(photo_path) > 0:
        try:
            boundary = "----katabump" + uuid.uuid4().hex
            with open(photo_path, "rb") as f:
                photo = f.read()
            parts = []
            for name, value in (("chat_id", chat_id), ("caption", text[:1024])):
                parts.append(
                    f"--{boundary}\r\nContent-Disposition: form-data; "
                    f'name="{name}"\r\n\r\n{value}\r\n'.encode()
                )
            parts.append(
                f"--{boundary}\r\nContent-Disposition: form-data; "
                f'name="photo"; filename="{os.path.basename(photo_path)}"\r\n'
                "Content-Type: image/png\r\n\r\n".encode()
                + photo
                + f"\r\n--{boundary}--\r\n".encode()
            )
            req = urllib.request.Request(
                f"https://api.telegram.org/bot{token}/sendPhoto",
                data=b"".join(parts),
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                print(f"[tg] sent photo {os.path.basename(photo_path)} (HTTP {resp.status})")
            return
        except urllib.error.HTTPError as e:
            print(f"[tg] sendPhoto failed: HTTP {e.code} {_tg_error_detail(e)}, falling back to text")
        except Exception as e:
            print(f"[tg] sendPhoto failed: {e}, falling back to text")
    try:
        data = urllib.parse.urlencode(
            {"chat_id": chat_id, "text": text}
        ).encode()
        with urllib.request.urlopen(
            f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=15
        ) as resp:
            print(f"[tg] sent (HTTP {resp.status})")
    except urllib.error.HTTPError as e:
        print(f"[tg] send failed: HTTP {e.code} {_tg_error_detail(e)}")
    except Exception as e:
        print(f"[tg] send failed: {e}")


def screenshot(sb, label):
    try:
        os.makedirs(SHOT_DIR, exist_ok=True)
        path = os.path.join(SHOT_DIR, label + ".png")
        sb.save_screenshot(path)
        print(f"[shot] saved screenshots/{label}.png")
        m = re.match(r"user_(\d+)_", label)
        if m and os.path.isfile(path) and os.path.getsize(path) > 0:
            _LATEST_SHOT[int(m.group(1))] = path
        return path
    except Exception as e:
        print(f"[shot] {label} failed: {e}")
        return None


def _sanitize(text, user=None):
    text = str(text or "")
    if user:
        for secret in (user.get("username"), user.get("password")):
            if secret:
                text = text.replace(str(secret), "***")
    # Never log a full mailbox that a page might echo back.
    text = re.sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "***@***", text)
    return re.sub(r"\s+", " ", text).strip()


def debug_snapshot(sb, label, user=None):
    """Screenshot + page state for every login/renew failure path.

    The #106 runs died inside wait_for_element() before renew_one() could
    screenshot, so the artifact was empty and we could not tell a slow
    proxy, a Cloudflare interstitial, and a changed login form apart.
    This records enough to distinguish them without logging credentials.
    """
    screenshot(sb, label)
    try:
        url = sb.get_current_url()
    except Exception as e:
        url = f"<unavailable: {e}>"
    try:
        title = sb.get_title()
    except Exception as e:
        title = f"<unavailable: {e}>"
    print(f"[debug:{label}] url={_sanitize(url, user)} title={_sanitize(title, user)!r}")
    try:
        state = sb.execute_script(
            "return {readyState: document.readyState,"
            " inputs: Array.from(document.querySelectorAll('input')).slice(0,20).map(e=>({"
            "   type:e.type||'', name:e.name||'', id:e.id||'',"
            "   placeholder:e.placeholder||'', autocomplete:e.autocomplete||'',"
            "   visible:!!(e.offsetWidth||e.offsetHeight||e.getClientRects().length)})),"
            " buttons: Array.from(document.querySelectorAll('button,input[type=submit]'))"
            "   .slice(0,20).map(e=>(e.innerText||e.value||'').trim()).filter(Boolean),"
            " iframes: Array.from(document.querySelectorAll('iframe')).slice(0,10)"
            "   .map(e=>{try{var u=new URL(e.src);return u.origin+u.pathname}catch(_){return ''}})"
            "};"
        )
        print(f"[debug:{label}] state={json.dumps(state, ensure_ascii=False)[:2000]}")
    except Exception as e:
        print(f"[debug:{label}] state unavailable: {e}")
    try:
        body = _sanitize(sb.get_text("body"), user)
        print(f"[debug:{label}] body={body[:1200]!r}")
    except Exception as e:
        print(f"[debug:{label}] body unavailable: {e}")


def preflight_dashboard(proxy):
    """Check dashboard reachability through the same proxy, no credentials."""
    opener = urllib.request.build_opener()
    if proxy:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": f"http://{proxy}", "https": f"http://{proxy}"})
        )
    req = urllib.request.Request(
        f"{BASE}/auth/login",
        headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"},
    )
    try:
        with opener.open(req, timeout=30) as resp:
            html = resp.read(200000).decode("utf-8", "replace")
            has_password = bool(re.search(r"type\s*=\s*['\"]password['\"]", html, re.I))
            title_m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
            print(
                f"[preflight] GET /auth/login status={resp.status} "
                f"final={resp.geturl()} title={_sanitize(title_m.group(1) if title_m else '')!r} "
                f"password_input_in_html={has_password} bytes={len(html)}"
            )
    except Exception as e:
        print(f"[preflight] GET /auth/login failed via proxy={bool(proxy)}: {type(e).__name__}: {e}")


def turnstile_token_len(sb):
    try:
        return sb.execute_script(
            "var e=document.querySelector('[name=\"cf-turnstile-response\"]');"
            "return e && e.value ? e.value.length : 0;"
        ) or 0
    except Exception:
        return 0


def pass_turnstile(sb, label):
    """Wait for auto token, then click widget with real OS input.

    Repeated rapid clicks reset the widget (screenshot 2026-12-22:
    stuck on "Verifying..." then "Please complete captcha"), so give
    it time first and between clicks."""
    for _ in range(20):
        if turnstile_token_len(sb) > 0:
            print(f"[turnstile:{label}] token present (auto)")
            return True
        sb.sleep(1)
    # One click, long wait: run #142 tried 6 distinct exit IPs
    # (US/BR/JP/SG/NL) and none issued a token, so this is widget
    # interaction, not IP. Clicking a "Verifying..." widget resets
    # it; give a single click time to finish instead.
    # Left-align the widget first: SeleniumBase's captcha click
    # guesses the checkbox at the container's left edge and silently
    # misses centred widgets (KataBump login form is centred).
    try:
        sb.execute_script(
            "document.querySelectorAll('.cf-turnstile, [data-sitekey]')"
            ".forEach(e=>{e.style.textAlign='left';e.style.margin='0';"
            "e.style.display='block';"
            "if(e.parentElement){e.parentElement.style.textAlign='left';}});"
        )
    except Exception as e:
        print(f"[turnstile:{label}] align-left failed: {e}")
    for attempt in range(1, 3):
        print(f"[turnstile:{label}] gui click {attempt}/2")
        try:
            if attempt == 1:
                sb.uc_gui_click_captcha()
            else:
                # Tab+Space keyboard path (solve_captcha is CDP-mode
                # only and does not exist on BaseCase in UC mode).
                sb.uc_gui_handle_captcha()
        except Exception as e:
            print(f"[turnstile:{label}] click error: {e}")
        for _ in range(45):
            sb.sleep(1)
            if turnstile_token_len(sb) > 0:
                print(f"[turnstile:{label}] token generated")
                return True
    print(f"[turnstile:{label}] no token after clicks")
    return turnstile_token_len(sb) > 0


PASSWORD_SEL = (
    "input[type='password'], input[name='password'], input#password, "
    "input[autocomplete='current-password']"
)
EMAIL_SEL = (
    "input[type='email'], input[name='email'], input[name='username'], "
    "input#email, input[autocomplete='email'], input[autocomplete='username']"
)


def _wait_password(sb, idx, attempt, timeout=60):
    """Wait for the login form, logging page state while it loads.

    A bare wait_for_element timeout (the #106 failure) tells us nothing:
    poll instead so the log shows whether we are stuck on a blank page, a
    Cloudflare interstitial, or a form whose inputs changed.
    """
    deadline = time.time() + timeout
    last_log = 0
    while time.time() < deadline:
        try:
            if sb.is_element_visible(PASSWORD_SEL):
                print(f"[login{idx}] password field visible (attempt {attempt})")
                return True
        except Exception:
            pass
        if time.time() - last_log >= 10:
            last_log = time.time()
            try:
                print(
                    f"[login{idx}] waiting for password field "
                    f"url={sb.get_current_url()} title={sb.get_title()!r}"
                )
            except Exception as e:
                print(f"[login{idx}] waiting, page state unavailable: {e}")
        sb.sleep(1)
    return False


def login(sb, user, idx):
    for attempt in range(1, 3):
        try:
            print(f"[login{idx}] opening login page (attempt {attempt}/2)")
            sb.uc_open_with_reconnect(f"{BASE}/auth/login", reconnect_time=5)
            if not _wait_password(sb, idx, attempt):
                debug_snapshot(sb, f"user_{idx}_login_no_password_{attempt}", user)
                continue
            sb.type(EMAIL_SEL, user["username"])
            sb.type(PASSWORD_SEL, user["password"])
            break
        except Exception as e:
            print(f"[login{idx}] attempt {attempt} error: {type(e).__name__}: {e}")
            debug_snapshot(sb, f"user_{idx}_login_error_{attempt}", user)
            if attempt == 2:
                return False
    else:
        return False
    if not pass_turnstile(sb, f"login{idx}"):
        # Submitting without a token only earns "Please complete
        # captcha" and flags the exit IP further. Bail so the caller
        # can rotate to another node and retry this account.
        print(f"[login{idx}] no Turnstile token, not submitting")
        debug_snapshot(sb, f"user_{idx}_login_no_token", user)
        return "captcha"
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
        sb.press_keys(PASSWORD_SEL, "\n")
    for _ in range(25):
        sb.sleep(1)
        url = sb.get_current_url()
        if "/auth/login" not in url:
            print(f"[login{idx}] ok -> {url}")
            return True
        if "error=captcha" in url:
            print(f"[login{idx}] bounced back: error=captcha")
            debug_snapshot(sb, f"user_{idx}_login_captcha_bounce", user)
            return "captcha"
    print(f"[login{idx}] still on login page: {sb.get_current_url()}")
    debug_snapshot(sb, f"user_{idx}_login_stuck", user)
    return False


def renew_one(sb, user, idx, record):
    try:
        return _renew_one(sb, user, idx, record)
    except Exception as e:
        # Any unexpected failure (element timeouts included) must leave a
        # screenshot + page state; previously it propagated to main() and
        # the artifact was empty.
        print(f"[account{idx}] renew error: {type(e).__name__}: {e}")
        debug_snapshot(sb, f"user_{idx}_renew_error", user)
        record["lastResult"] = "failed"
        return False


def _renew_one(sb, user, idx, record):
    login_result = login(sb, user, idx)
    if login_result == "captcha":
        record["captchaFailed"] = True
        return False
    if not login_result:
        debug_snapshot(sb, f"user_{idx}_login_failed", user)
        return False
    sb.uc_open_with_reconnect(f"{BASE}/dashboard", reconnect_time=3)
    try:
        sb.wait_for_element("a[href*='/servers/edit?id=']", timeout=30)
    except Exception:
        debug_snapshot(sb, f"user_{idx}_dashboard_no_server_link", user)
        raise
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


def load_users():
    # USERS_JSON holds the FULL account list. The manager bot keeps the list
    # in its local encrypted store and overwrites this secret wholesale on
    # every add, so no merge/extra secret is needed here.
    raw = os.environ.get("USERS_JSON", "").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except Exception as e:
        print(f"USERS_JSON parse error: {e}")
        return []
    if isinstance(parsed, list):
        return [u for u in parsed if isinstance(u, dict) and u.get("username")]
    return []


# --- node rotation within a run ---
# One flagged exit IP used to fail every account, every run, because
# setup_proxy always picked the same head node. Now a captcha failure
# marks that node failed and rotates mihomo to the next candidate
# (distinct server) before retrying the same account.
_TRIED_HASHES = set()
_FAILED_HASHES = []
_SELECTED_HASH = None


def _init_node_tracking():
    global _SELECTED_HASH
    try:
        with open("proxy_state.json", encoding="utf-8") as f:
            _SELECTED_HASH = (json.load(f) or {}).get("selectedHash")
    except Exception:
        _SELECTED_HASH = None
    if _SELECTED_HASH:
        _TRIED_HASHES.add(_SELECTED_HASH)


def rotate_node():
    """Switch mihomo to the next untried subscription candidate."""
    global _SELECTED_HASH
    sub_url = os.environ.get("SUB_URL", "").strip()
    if not sub_url:
        print("[rotate] SUB_URL not set, cannot rotate")
        return False
    try:
        import setup_proxy as sp
        nodes = sp.parse_subscription(sp.fetch_subscription(sub_url))
        candidates = [p for p in sp.ranked_candidates(nodes, rotate=False)
                      if sp.node_hash(p) not in _TRIED_HASHES]
    except Exception as e:
        print(f"[rotate] candidate fetch failed: {type(e).__name__}: {e}")
        return False
    print(f"[rotate] {len(candidates)} untried candidate(s)")
    sp.kill_mihomo()
    binary = sp.ensure_mihomo()
    for proxy in candidates[:10]:
        h = sp.node_hash(proxy)
        _TRIED_HASHES.add(h)
        print(f"[rotate] trying {proxy.get('name')} ({proxy.get('type')})")
        if sp.try_node(binary, proxy, "mihomo.json"):
            _SELECTED_HASH = h
            print(f"[rotate] now on {proxy.get('name')}")
            return True
    print("[rotate] all candidates failed egress/dashboard check")
    return False


def load_prev_expiry():
    try:
        with open("expiry.json", encoding="utf-8") as f:
            data = json.load(f) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def main():
    users = load_users()
    if not users:
        print("USERS_JSON empty")
        return 1
    print(f"[users] {len(users)} account(s)")
    for u in users:
        if u.get("username"):
            print(f"::add-mask::{u['username']}")
        if u.get("password"):
            print(f"::add-mask::{u['password']}")

    proxy = None
    if os.environ.get("NODE_LINK") or os.environ.get("SUB_URL"):
        proxy = os.environ.get("PROXY_ADDR", "127.0.0.1:1080")
        print(f"[proxy] browser egress via mihomo mixed {proxy}")
    else:
        print("[proxy] no NODE_LINK/SUB_URL, direct egress (Turnstile likely to fail)")
    preflight_dashboard(proxy)
    _init_node_tracking()
    prev = load_prev_expiry()
    prev_servers = prev.get("servers") or []

    from seleniumbase import SB

    records = []
    ok_count = 0
    rotations = 0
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
        for attempt in range(1, 4):
            record.pop("captchaFailed", None)
            try:
                kwargs = {"uc": True, "headless": False, "incognito": True,
                          "window_size": "1280,720"}
                if proxy:
                    kwargs["proxy"] = proxy
                with SB(**kwargs) as sb:
                    if renew_one(sb, user, i, record):
                        ok_count += 1
                        break
            except Exception as e:
                print(f"[account{i}] error: {e}")
            if record.get("captchaFailed") and attempt < 3 and rotations < 6:
                if _SELECTED_HASH and _SELECTED_HASH not in _FAILED_HASHES:
                    _FAILED_HASHES.append(_SELECTED_HASH)
                print(f"[account{i}] captcha failed on current node, rotating")
                rotations += 1
                if rotate_node():
                    continue
            break
        record.pop("captchaFailed", None)
        # Preserve last known values on failure: writing null expiry
        # deadlocked the manager bot and spammed TG hourly. Match the
        # previous record by position + masked account (masks can
        # collide between accounts).
        prev_rec = {}
        if i - 1 < len(prev_servers) and isinstance(prev_servers[i - 1], dict) \
                and prev_servers[i - 1].get("account") == record["account"]:
            prev_rec = prev_servers[i - 1]
        for field in ("name", "expiry", "nextRenewable", "online"):
            if record.get(field) is None and prev_rec.get(field) is not None:
                record[field] = prev_rec[field]
        record["lastCheck"] = now_cst()
        records.append(record)
        photo = _LATEST_SHOT.get(i)
        if record["lastResult"] == "renewed":
            send_telegram(f"✅ 续期成功\n用户: {user.get('username', '')}\n到期: {record['expiry']}", photo)
        elif record["lastResult"] == "not_yet":
            send_telegram(f"⏳ 暂无法续期 (还没到时间)\n用户: {user.get('username', '')}\n到期: {record['expiry']}", photo)
        elif record["lastResult"] == "failed":
            if prev_rec.get("lastResult") == "failed":
                print(f"[tg] account{i} still failing, suppressing repeat notice")
            else:
                send_telegram(f"❌ 续期失败\n用户: {user.get('username', '')}\n请查看 Action 日志/截图", photo)
        if i == 1 and ok_count == 0 and record["lastResult"] == "failed":
            # Same browser + rotated IPs all failed Turnstile; the
            # remaining accounts will fail identically. Preserve their
            # previous records and stop instead of burning 15 minutes
            # and more flagged attempts.
            print("[main] first account failed after rotation, "
                  "preserving remaining records and stopping")
            for j in range(i + 1, len(users) + 1):
                u2 = users[j - 1]
                rec2 = {"account": mask_email(u2.get("username", "")),
                        "name": None, "expiry": None, "nextRenewable": None,
                        "online": None, "lastResult": "failed",
                        "lastCheck": now_cst()}
                if j - 1 < len(prev_servers) and isinstance(prev_servers[j - 1], dict) \
                        and prev_servers[j - 1].get("account") == rec2["account"]:
                    for field in ("name", "expiry", "nextRenewable", "online"):
                        rec2[field] = prev_servers[j - 1].get(field)
                records.append(rec2)
            break

    # Record the final node too if it failed captcha (previously only
    # nodes we rotated away from were recorded, so the last failed
    # node was retried first next run), and merge with previous runs'
    # failures: resetting the list each run meant the same flagged
    # pool variants came back every hour. Cap at 30 so nodes can
    # eventually recover; a node that just succeeded is un-failed.
    if records and records[0].get("lastResult") == "failed" \
            and _SELECTED_HASH and _SELECTED_HASH not in _FAILED_HASHES:
        _FAILED_HASHES.append(_SELECTED_HASH)
    prev_failed = ((prev.get("nodeState") or {}).get("failedNodeHashes")
                   or [])
    merged_failed = list(dict.fromkeys(
        [h for h in prev_failed if h != _SELECTED_HASH or not ok_count]
        + _FAILED_HASHES))[-30:]
    with open("expiry.json", "w", encoding="utf-8") as f:
        json.dump({"updatedAt": now_cst(), "servers": records,
                   "nodeState": {
                       "lastSelectedHash": _SELECTED_HASH,
                       "failedNodeHashes": merged_failed,
                   }}, f, ensure_ascii=False, indent=2)
    print(f"[expiry] wrote expiry.json ({len(records)} records, ok={ok_count})")
    return 0 if ok_count else 1


if __name__ == "__main__":
    sys.exit(main())
