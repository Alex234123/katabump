#!/usr/bin/env python3
"""Generate a mihomo config from a NODE_LINK share link and run it.

Written from scratch (no remote script execution). Supports the link types
we actually use: vless (incl. Reality + xtls-rprx-vision, ws/grpc),
trojan (incl. ws/grpc), hysteria2 (incl. port hopping), shadowsocks.
The link itself comes from the NODE_LINK secret and
is never printed.

Why mihomo and not sing-box (run #109): the subscription node is a
mihomo-format Reality node with `support-x25519mlkem768: true`. Current
Xray Reality servers reject a ClientHello without an X25519MLKEM768 key
share, and sing-box's Reality client strips that share (and the node's
firefox fingerprint does not carry it), so every connection died with
"reality verification failed" even though pbk/sid/sni/fp/flow all parsed
correctly. mihomo offers the hybrid key share when
`support-x25519mlkem768: true` is set in reality-opts, which is exactly
how the subscription itself describes this node.
"""
import base64
import gzip
import hashlib
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from urllib.parse import parse_qs, unquote, urlparse

MIHOMO_VERSION = "v1.19.35"
PROXY_HOST = "127.0.0.1"
PROXY_PORT = 1080
PROXY_NAME = "PROXY"


def q(params, key, default=""):
    vals = params.get(key)
    return vals[0] if vals else default


def vless_proxy(u, params):
    proxy = {
        "name": PROXY_NAME,
        "type": "vless",
        "server": u.hostname,
        "port": u.port or 443,
        "uuid": unquote(u.username or ""),
        "udp": True,
    }
    if not proxy["uuid"]:
        raise SystemExit("[proxy] vless link missing uuid")
    flow = q(params, "flow")
    if flow:
        proxy["flow"] = flow
    encryption = q(params, "encryption")
    if encryption and encryption != "none":
        proxy["encryption"] = encryption
    security = q(params, "security", "none")
    if security in ("tls", "reality"):
        proxy["tls"] = True
        proxy["servername"] = q(params, "sni") or u.hostname
        proxy["skip-cert-verify"] = q(params, "allowInsecure") in ("1", "true")
        # Reality requires a uTLS fingerprint; default when link omits fp.
        fp = q(params, "fp") or ("chrome" if security == "reality" else "")
        if fp:
            proxy["client-fingerprint"] = fp
        if security == "reality":
            if not q(params, "pbk"):
                raise SystemExit("[proxy] vless Reality link missing pbk (public_key)")
            # Run #109: without the X25519MLKEM768 key share the server
            # sends us to the camouflage site ("reality verification
            # failed"). A share link has no standard field for this, so
            # default it on for Reality; `mlkem=0` in the link opts out.
            mlkem = q(params, "mlkem", q(params, "support-x25519mlkem768", "1"))
            proxy["reality-opts"] = {
                "public-key": q(params, "pbk"),
                "short-id": q(params, "sid"),
                "support-x25519mlkem768": mlkem not in ("0", "false"),
            }
    network = q(params, "type", "tcp")
    if network in ("ws", "grpc"):
        proxy["network"] = network
        if network == "ws":
            proxy["ws-opts"] = {
                "path": q(params, "path", "/"),
                "headers": {"Host": q(params, "host") or q(params, "sni") or u.hostname},
            }
        else:
            proxy["grpc-opts"] = {"grpc-service-name": q(params, "serviceName")}
    return proxy


def trojan_proxy(u, params):
    proxy = {
        "name": PROXY_NAME,
        "type": "trojan",
        "server": u.hostname,
        "port": u.port or 443,
        "password": unquote(u.username or ""),
        "udp": True,
        "sni": q(params, "sni") or u.hostname,
        "skip-cert-verify": q(params, "allowInsecure", q(params, "insecure")) in ("1", "true"),
    }
    if not proxy["password"]:
        raise SystemExit("[proxy] trojan link missing password")
    fp = q(params, "fp")
    if fp:
        proxy["client-fingerprint"] = fp
    alpn = q(params, "alpn")
    if alpn:
        proxy["alpn"] = [a for a in alpn.split(",") if a]
    # Subscription trojan nodes are ws transport (run #110 follow-up):
    # dropping network/ws-opts would dial plain trojan and fail.
    network = q(params, "type", "tcp")
    if network in ("ws", "grpc"):
        proxy["network"] = network
        if network == "ws":
            proxy["ws-opts"] = {"path": q(params, "path", "/")}
            host = q(params, "host")
            if host:
                proxy["ws-opts"]["headers"] = {"Host": host}
        else:
            proxy["grpc-opts"] = {"grpc-service-name": q(params, "serviceName")}
    return proxy


def hysteria2_proxy(u, params):
    proxy = {
        "name": PROXY_NAME,
        "type": "hysteria2",
        "server": u.hostname,
        "port": u.port or 443,
        "password": unquote(u.username or ""),
        "udp": True,
        "sni": q(params, "sni") or u.hostname,
        "skip-cert-verify": q(params, "insecure", q(params, "allowInsecure")) in ("1", "true"),
    }
    if not proxy["password"]:
        raise SystemExit("[proxy] hysteria2 link missing password")
    # Port hopping: share links carry mport=..., mihomo wants `ports`.
    ports = q(params, "mport") or q(params, "ports")
    if ports:
        proxy["ports"] = ports
    obfs = q(params, "obfs")
    if obfs:
        proxy["obfs"] = obfs
        proxy["obfs-password"] = q(params, "obfs-password")
    for key in ("up", "down"):
        if q(params, key):
            proxy[key] = q(params, key)
    alpn = q(params, "alpn")
    if alpn:
        proxy["alpn"] = [a for a in alpn.split(",") if a]
    fingerprint = q(params, "pinSHA256") or q(params, "fingerprint")
    if fingerprint:
        proxy["fingerprint"] = fingerprint
    return proxy


def ss_proxy(link):
    # ss://base64(method:password)@host:port#name  or  ss://base64(...)#name
    body = link[5:].split("#")[0].split("?")[0]
    if "@" in body:
        userinfo, hostport = body.rsplit("@", 1)
        try:
            decoded = base64.urlsafe_b64decode(userinfo + "=" * (-len(userinfo) % 4)).decode()
        except Exception:
            decoded = unquote(userinfo)
        method, _, password = decoded.partition(":")
        host, _, port = hostport.rpartition(":")
    else:
        decoded = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode()
        creds, _, hostport = decoded.rpartition("@")
        method, _, password = creds.partition(":")
        host, _, port = hostport.rpartition(":")
    return {
        "name": PROXY_NAME,
        "type": "ss",
        "server": host,
        "port": int(port),
        "cipher": method,
        "password": password,
        "udp": True,
    }


def build_config(link):
    link = link.strip()
    if link.startswith("ss://"):
        proxy = ss_proxy(link)
    else:
        u = urlparse(link)
        params = parse_qs(u.query)
        if u.scheme == "vless":
            proxy = vless_proxy(u, params)
        elif u.scheme == "trojan":
            proxy = trojan_proxy(u, params)
        elif u.scheme in ("hysteria2", "hy2"):
            proxy = hysteria2_proxy(u, params)
        else:
            raise SystemExit(f"unsupported NODE_LINK scheme: {u.scheme}")
    return {
        "mixed-port": PROXY_PORT,
        "allow-lan": False,
        "mode": "rule",
        "log-level": "warning",
        "ipv6": False,
        # No GEOIP/GEOSITE rules below, so no geo databases to download.
        "geodata-mode": False,
        "geo-auto-update": False,
        "dns": {
            "enable": True,
            "ipv6": False,
            "enhanced-mode": "fake-ip",
            "fake-ip-range": "198.18.0.1/16",
            # IP-literal resolvers only: resolving the proxy server's own
            # domain must not depend on the proxy (run #108 DNS loopback).
            "default-nameserver": ["system", "223.5.5.5", "8.8.8.8"],
            "proxy-server-nameserver": ["system", "223.5.5.5", "8.8.8.8"],
            "nameserver": ["https://1.1.1.1/dns-query", "https://8.8.8.8/dns-query"],
        },
        "proxies": [proxy],
        "rules": [f"MATCH,{PROXY_NAME}"],
    }


def port_open(timeout=1.0):
    try:
        with socket.create_connection((PROXY_HOST, PROXY_PORT), timeout=timeout):
            return True
    except OSError:
        return False


def proxy_egress_ok(timeout=10):
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler(
            {"http": f"http://{PROXY_HOST}:{PROXY_PORT}",
             "https": f"http://{PROXY_HOST}:{PROXY_PORT}"}
        )
    )
    try:
        with opener.open("https://api.ipify.org", timeout=timeout) as resp:
            if not (resp.status == 200 and resp.read(64).strip()):
                return False
    except Exception as e:
        print(f"[proxy] egress check failed: {type(e).__name__}: {e}")
        return False
    # Egress alone is not enough (2026-12-22): the head node connected
    # fine but its exit IP was flagged, so Turnstile never issued a
    # token and every account failed captcha. Require the real target
    # to serve the login form through this node too; a Cloudflare
    # interstitial / 403 here means rotate away before wasting logins.
    try:
        req = urllib.request.Request(
            "https://dashboard.katabump.com/auth/login",
            headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) "
                                   "AppleWebKit/537.36 Chrome/120 Safari/537.36"},
        )
        with opener.open(req, timeout=timeout) as resp:
            html = resp.read(200000).decode("utf-8", "replace")
            if resp.status != 200 or 'type="password"' not in html.replace("'", '"'):
                print(f"[proxy] dashboard check: status={resp.status} "
                      f"password_form={'password' in html}")
                return False
    except Exception as e:
        print(f"[proxy] dashboard check failed: {type(e).__name__}: {e}")
        return False
    return True


def ensure_mihomo():
    """Return path to mihomo binary, downloading the official release if absent.

    The workflow only runs `python3 setup_proxy.py && ... renew_sb.py` and
    never installs/starts a proxy core itself (root cause of run #107:
    1080 connection refused). Keep this self-contained so no workflow
    edit is required.
    """
    found = shutil.which("mihomo")
    if found:
        return found
    local = os.path.join(os.getcwd(), "mihomo")
    if os.path.isfile(local) and os.access(local, os.X_OK):
        return local
    arch = {"x86_64": "amd64-v1", "amd64": "amd64-v1",
            "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower())
    if not arch:
        raise SystemExit(f"[proxy] unsupported arch for mihomo: {platform.machine()}")
    asset = f"mihomo-linux-{arch}-{MIHOMO_VERSION}.gz"
    url = (f"https://github.com/MetaCubeX/mihomo/releases/download/"
           f"{MIHOMO_VERSION}/{asset}")
    print(f"[proxy] downloading mihomo {MIHOMO_VERSION} ({arch})")
    with urllib.request.urlopen(url, timeout=180) as resp:
        raw = resp.read()
    with open(local, "wb") as f:
        f.write(gzip.decompress(raw))
    os.chmod(local, 0o755)
    return local


def tail_log(path, lines=40):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            tail = f.readlines()[-lines:]
        print(f"[proxy] --- {path} (last {len(tail)} lines) ---")
        print("".join(tail).rstrip())
        print("[proxy] --- end mihomo log ---")
    except OSError as e:
        print(f"[proxy] cannot read {path}: {e}")


def start_mihomo(binary, config_path):
    log_path = "mihomo.log"
    if port_open():
        print("[proxy] 127.0.0.1:1080 already listening, reusing")
    else:
        config_abs = os.path.abspath(config_path)
        check = subprocess.run([binary, "-t", "-f", config_abs, "-d", os.getcwd()],
                               capture_output=True, text=True)
        if check.returncode != 0:
            print("[proxy] mihomo config test FAILED:")
            print((check.stdout + check.stderr).strip())
            return 1
        print("[proxy] mihomo config test ok, starting daemon")
        log = open(log_path, "ab")
        proc = subprocess.Popen(
            [binary, "-f", config_abs, "-d", os.getcwd()],
            stdout=log, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, start_new_session=True, close_fds=True,
        )
        with open("mihomo.pid", "w") as f:
            f.write(str(proc.pid))
        deadline = time.time() + 30
        while time.time() < deadline:
            if proc.poll() is not None:
                print(f"[proxy] mihomo exited early rc={proc.returncode}")
                tail_log(log_path)
                return 1
            if port_open():
                break
            time.sleep(0.5)
        else:
            print("[proxy] mihomo did not listen on 1080 within 30s")
            tail_log(log_path)
            return 1
        print(f"[proxy] mihomo listening on 127.0.0.1:1080 (pid {proc.pid})")
    for attempt in range(1, 6):
        if proxy_egress_ok():
            print("[proxy] egress via mihomo ok")
            return 0
        print(f"[proxy] egress not ready yet ({attempt}/5)")
        time.sleep(3)
    print("[proxy] proxy listening but egress check kept failing")
    tail_log(log_path)
    return 1


# ---------- subscription auto-update + node screening ----------
# Nodes rotate/expire, so a single NODE_LINK goes stale. With SUB_URL set
# (repo secret, never printed), every run pulls the fresh subscription,
# scores all nodes, then live-tests egress one by one and keeps the first
# that works; failures automatically fall through to the next candidate.
# NODE_LINK remains as fallback if the subscription yields nothing usable.

SUPPORTED_TYPES = {"trojan", "vless", "hysteria2", "ss", "vmess"}

def fetch_subscription(url):
    # Direct, never via HTTP_PROXY env: during in-run rotation the
    # proxy points at the flagged node and the fetch times out
    # (run #138), which silently disabled rotation.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "clash.meta"})
            with opener.open(req, timeout=30) as resp:
                return resp.read().decode("utf-8", "replace")
        except Exception as e:
            last = e
            print(f"[proxy] subscription fetch attempt {attempt + 1} failed: "
                  f"{type(e).__name__}")
            time.sleep(3)
    raise last

def parse_subscription(text):
    try:
        import yaml
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "pyyaml"],
                       check=False, capture_output=True)
        import yaml
    data = yaml.safe_load(text) or {}
    proxies = data.get("proxies") or []
    return [p for p in proxies if isinstance(p, dict) and p.get("server")]

def score_node(p):
    name = str(p.get("name", ""))
    typ = str(p.get("type", "")).lower()
    if typ not in SUPPORTED_TYPES:
        return -1000
    score = 0
    # Proven in Actions (#111): trojan+ws/443/real TLS works; Reality
    # mlkem group failed on both kernels (#109/#110), so rank it last
    # but still try it if nothing else connects.
    if typ == "trojan":
        score += 50
        if p.get("network") == "ws":
            score += 10
    elif typ == "vless":
        score += 40
        if p.get("reality-opts"):
            score -= 60
    elif typ == "hysteria2":
        score += 30
    elif typ == "vmess":
        score += 20
    elif typ == "ss":
        score += 10
    if int(p.get("port") or 0) == 443:
        score += 15
    if p.get("skip-cert-verify"):
        score -= 15
    for kw, pts in (("家宽", 20), ("商宽", 15), ("Premium", 10),
                    ("香港", 8), ("日本", 6), ("新加坡", 6), ("台湾", 6),
                    # Whole hytron 手机畅享 pool flagged by Turnstile
                    # 2026-12-22 (01/02/03 all no token); rank below
                    # other residential nodes but keep as fallback.
                    ("hytron", -40), ("手机畅享", -40),
                    # 妮妮 pool: US/DE variants all issued no Turnstile
                    # token across runs #166-#169 (2026-12-24), while a
                    # different provider succeeded the same night.
                    ("妮妮", -40),
                    ("公益", -30), ("免费", -20), ("oh-node", -20)):
        if kw in name:
            score += pts
    return score

def node_hash(proxy):
    """Stable id for a node without exposing name/server in public files.

    Name only, not server: one pool ships many aliases (same name,
    different servers, shuffled order per fetch), so a server-keyed
    hash never excluded the pool that just failed (runs #132/#133
    rotated through 香港hytron-手机畅享01 aliases forever)."""
    key = str(proxy.get("name", "")).strip()
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def load_node_state():
    """Node rotation state carried in expiry.json (already committed by
    the workflow each run, so no workflow change is needed)."""
    try:
        with open("expiry.json", encoding="utf-8") as f:
            state = (json.load(f) or {}).get("nodeState") or {}
        return state if isinstance(state, dict) else {}
    except Exception:
        return {}


def ranked_candidates(nodes, rotate=True):
    """Score, dedupe by server (same host = same egress IP, rotating
    between its aliases changes nothing), drop last run's failures,
    and rotate the starting point so consecutive runs do not all hit
    the same head node until Cloudflare flags it."""
    ranked = sorted(nodes, key=score_node, reverse=True)
    ranked = [p for p in ranked if score_node(p) > -1000]
    seen, deduped = set(), []
    for p in ranked:
        # Same server = same egress; same name with different servers
        # is one load-balanced pool behind many aliases (run #132:
        # rotation kept landing on 香港hytron-手机畅享01 aliases and
        # never actually changed exit IP). Dedupe on both.
        keys = {str(p.get("server", "")).lower(),
                "name:" + str(p.get("name", "")).strip()}
        if seen & keys:
            continue
        seen |= keys
        deduped.append(p)
    # Interleave by provider family (last name segment): rotation used
    # to walk straight through one provider's regional variants
    # (美国/德国 妮妮...), which share flagged egress reputation, so
    # "rotating" never actually changed the trust pool. Round-robin
    # keeps score order within each family but tries a different
    # family second.
    def family(p):
        parts = [s.strip() for s in str(p.get("name", "")).split("-")]
        if len(parts) > 1:
            return parts[-1]
        words = str(p.get("name", "")).split()
        return words[0] if words else ""
    families, order = {}, []
    for p in deduped:
        fam = family(p)
        if fam not in families:
            families[fam] = []
            order.append(fam)
        families[fam].append(p)
    interleaved = []
    while len(interleaved) < len(deduped):
        for fam in order:
            if families[fam]:
                interleaved.append(families[fam].pop(0))
    deduped = interleaved
    state = load_node_state()
    failed = set(state.get("failedNodeHashes") or [])
    fresh = [p for p in deduped if node_hash(p) not in failed]
    if fresh:
        if len(fresh) < len(deduped):
            print(f"[proxy] excluded {len(deduped) - len(fresh)} node(s) "
                  f"that failed Turnstile last run")
        deduped = fresh
    # Rotate the start only within the top tier. Rotating past a
    # deep-list last node promoted the flagged tail to the head
    # (run #170: initial pick and both rotations landed on low-score
    # pool variants while better nodes sat behind the wrap point).
    # In-run rotation passes rotate=False: expiry.json still holds
    # last run's state, so re-rotating there re-picked the same
    # flagged family the run was trying to escape.
    last = state.get("lastSelectedHash") if rotate else None
    if last:
        hashes = [node_hash(p) for p in deduped[:20]]
        if last in hashes:
            i = hashes.index(last)
            deduped = deduped[i + 1:20] + deduped[:i + 1] + deduped[20:]
            print("[proxy] rotated start past last run's node (top tier)")
    return deduped


def kill_mihomo():
    try:
        with open("mihomo.pid") as f:
            pid = int(f.read().strip())
        os.kill(pid, 15)
    except Exception:
        pass
    for _ in range(20):
        if not port_open(timeout=0.3):
            break
        time.sleep(0.3)


def config_from_proxy(proxy):
    proxy = dict(proxy)
    proxy["name"] = PROXY_NAME
    base = {
        "mixed-port": PROXY_PORT, "allow-lan": False, "mode": "rule",
        "log-level": "warning", "ipv6": False,
        "geodata-mode": False, "geo-auto-update": False,
        "dns": {
            "enable": True, "ipv6": False, "enhanced-mode": "fake-ip",
            "fake-ip-range": "198.18.0.1/16",
            "default-nameserver": ["system", "223.5.5.5", "8.8.8.8"],
            "proxy-server-nameserver": ["system", "223.5.5.5", "8.8.8.8"],
            "nameserver": ["https://1.1.1.1/dns-query", "https://8.8.8.8/dns-query"],
        },
        "proxies": [proxy], "rules": [f"MATCH,{PROXY_NAME}"],
    }
    return base

def try_node(binary, proxy, out_path):
    """Start mihomo on this node; return proc if egress works, else None."""
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(config_from_proxy(proxy), f)
    os.chmod(out_path, 0o600)
    config_abs = os.path.abspath(out_path)
    check = subprocess.run([binary, "-t", "-f", config_abs, "-d", os.getcwd()],
                           capture_output=True, text=True)
    if check.returncode != 0:
        print("[proxy] config test failed for candidate, skipping")
        return None
    log = open("mihomo.log", "ab")
    proc = subprocess.Popen([binary, "-f", config_abs, "-d", os.getcwd()],
                            stdout=log, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, start_new_session=True)
    deadline = time.time() + 15
    while time.time() < deadline and proc.poll() is None and not port_open():
        time.sleep(0.5)
    ok = False
    if port_open():
        for _ in range(3):
            if proxy_egress_ok(timeout=8):
                ok = True
                break
            time.sleep(2)
    if ok:
        with open("mihomo.pid", "w") as f:
            f.write(str(proc.pid))
        return proc
    try:
        proc.terminate(); proc.wait(timeout=5)
    except Exception:
        proc.kill()
    for _ in range(20):
        if not port_open(timeout=0.3):
            break
        time.sleep(0.3)
    return None

def run_from_subscription(sub_url, out_path, max_tries=15):
    try:
        text = fetch_subscription(sub_url)
        nodes = parse_subscription(text)
    except Exception as e:
        print(f"[proxy] subscription fetch/parse failed: {type(e).__name__}")
        return 1
    ranked = ranked_candidates(nodes)
    print(f"[proxy] subscription: {len(nodes)} nodes, {len(ranked)} candidates")
    if os.environ.get("SETUP_PROXY_CONFIG_ONLY") == "1":
        if ranked:
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(config_from_proxy(ranked[0]), f)
            print(f"[proxy] top candidate: {ranked[0].get('name')} "
                  f"({ranked[0].get('type')}, score {score_node(ranked[0])})")
            return 0
        return 1
    binary = ensure_mihomo()
    for i, proxy in enumerate(ranked[:max_tries], 1):
        print(f"[proxy] trying {i}/{min(len(ranked), max_tries)}: "
              f"{proxy.get('name')} ({proxy.get('type')}, score {score_node(proxy)})")
        if try_node(binary, proxy, out_path):
            print(f"[proxy] egress via mihomo ok, selected: {proxy.get('name')}")
            # Local only (never committed): renew_sb reads which node is
            # live so it can rotate away if Turnstile rejects this IP.
            with open("proxy_state.json", "w", encoding="utf-8") as f:
                json.dump({"selectedHash": node_hash(proxy),
                           "selectedName": proxy.get("name")}, f)
            return 0
        print("[proxy] candidate failed egress, trying next")
    print("[proxy] all subscription candidates failed")
    return 1

def main():
    sub_url = os.environ.get("SUB_URL", "").strip()
    out_path = sys.argv[1] if len(sys.argv) > 1 else "mihomo.json"
    if sub_url and run_from_subscription(sub_url, out_path) == 0:
        return 0
    if sub_url:
        print("[proxy] subscription path failed, falling back to NODE_LINK")
    link = os.environ.get("NODE_LINK", "").strip()
    if not link:
        print("[proxy] NODE_LINK empty, skipping mihomo config")
        return 0
    config = build_config(link)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(config, f)
    os.chmod(out_path, 0o600)
    print(f"[proxy] mihomo config written to {out_path} (mixed 127.0.0.1:1080)")
    if os.environ.get("SETUP_PROXY_CONFIG_ONLY") == "1":
        return 0
    return start_mihomo(ensure_mihomo(), out_path)


if __name__ == "__main__":
    sys.exit(main())
