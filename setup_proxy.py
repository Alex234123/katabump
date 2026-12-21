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
            return resp.status == 200 and bool(resp.read(64).strip())
    except Exception as e:
        print(f"[proxy] egress check failed: {type(e).__name__}: {e}")
        return False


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


def main():
    link = os.environ.get("NODE_LINK", "").strip()
    out_path = sys.argv[1] if len(sys.argv) > 1 else "mihomo.json"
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
