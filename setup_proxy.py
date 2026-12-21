#!/usr/bin/env python3
"""Generate a sing-box config from a NODE_LINK share link.

Written from scratch (no remote script execution). Supports the link types
we actually use: vless (incl. Reality + xtls-rprx-vision, ws/grpc),
trojan, shadowsocks. The link itself comes from the NODE_LINK secret and
is never printed.
"""
import base64
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import urllib.request
from urllib.parse import parse_qs, unquote, urlparse

SINGBOX_VERSION = "1.11.15"
PROXY_HOST = "127.0.0.1"
PROXY_PORT = 1080


def q(params, key, default=""):
    vals = params.get(key)
    return vals[0] if vals else default


def vless_outbound(u, params):
    outbound = {
        "type": "vless",
        "tag": "proxy",
        "server": u.hostname,
        "server_port": u.port or 443,
        "uuid": unquote(u.username or ""),
    }
    flow = q(params, "flow")
    if flow:
        outbound["flow"] = flow
    security = q(params, "security", "none")
    if security in ("tls", "reality"):
        tls = {
            "enabled": True,
            "server_name": q(params, "sni") or u.hostname,
            "insecure": q(params, "allowInsecure") in ("1", "true"),
        }
        # Reality requires a uTLS fingerprint; default when link omits fp.
        fp = q(params, "fp") or ("chrome" if security == "reality" else "")
        if fp:
            tls["utls"] = {"enabled": True, "fingerprint": fp}
        if security == "reality":
            if not q(params, "pbk"):
                raise SystemExit("[proxy] vless Reality link missing pbk (public_key)")
            if not outbound["uuid"]:
                raise SystemExit("[proxy] vless link missing uuid")
            tls["reality"] = {
                "enabled": True,
                "public_key": q(params, "pbk"),
                "short_id": q(params, "sid"),
            }
        outbound["tls"] = tls
    network = q(params, "type", "tcp")
    if network == "ws":
        outbound["transport"] = {
            "type": "ws",
            "path": q(params, "path", "/"),
            "headers": {"Host": q(params, "host") or q(params, "sni") or u.hostname},
        }
    elif network == "grpc":
        outbound["transport"] = {
            "type": "grpc",
            "service_name": q(params, "serviceName"),
        }
    return outbound


def trojan_outbound(u, params):
    return {
        "type": "trojan",
        "tag": "proxy",
        "server": u.hostname,
        "server_port": u.port or 443,
        "password": unquote(u.username or ""),
        "tls": {
            "enabled": True,
            "server_name": q(params, "sni") or u.hostname,
            "insecure": q(params, "allowInsecure") in ("1", "true"),
        },
    }


def ss_outbound(link):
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
        "type": "shadowsocks",
        "tag": "proxy",
        "server": host,
        "server_port": int(port),
        "method": method,
        "password": password,
    }


def build_config(link):
    link = link.strip()
    if link.startswith("ss://"):
        outbound = ss_outbound(link)
    else:
        u = urlparse(link)
        params = parse_qs(u.query)
        if u.scheme == "vless":
            outbound = vless_outbound(u, params)
        elif u.scheme == "trojan":
            outbound = trojan_outbound(u, params)
        else:
            raise SystemExit(f"unsupported NODE_LINK scheme: {u.scheme}")
    return {
        "log": {"level": "warn"},
        # DNS must not loop (run #108: "DNS query loopback in
        # transport[remote]"). The proxy server is a domain name; if the
        # only DNS server detours through the proxy, resolving that domain
        # needs the proxy, which needs the domain resolved. So: outbound
        # server domains resolve via a direct IP-literal DNS server
        # ("local"), everything else via remote DoT through the proxy.
        # Both servers are IP literals, so neither needs DNS to reach.
        "dns": {
            "servers": [
                {"tag": "remote", "address": "tls://8.8.8.8", "detour": "proxy"},
                {"tag": "local", "address": "1.1.1.1", "detour": "direct"},
            ],
            "rules": [{"outbound": ["proxy"], "server": "local"}],
            "final": "remote",
            "strategy": "ipv4_only",
        },
        "inbounds": [
            {"type": "mixed", "tag": "mixed-in", "listen": "127.0.0.1", "listen_port": 1080}
        ],
        "outbounds": [outbound, {"type": "direct", "tag": "direct"}],
        "route": {"final": "proxy", "auto_detect_interface": True},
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


def ensure_singbox():
    """Return path to sing-box binary, downloading the official release if absent.

    The workflow only runs `python3 setup_proxy.py && ... renew_sb.py` and
    never installs/starts sing-box itself (root cause of run #107:
    1080 connection refused). Keep this self-contained so no workflow
    edit is required.
    """
    found = shutil.which("sing-box")
    if found:
        return found
    local = os.path.join(os.getcwd(), "sing-box")
    if os.path.isfile(local) and os.access(local, os.X_OK):
        return local
    arch = {"x86_64": "amd64", "amd64": "amd64",
            "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower())
    if not arch:
        raise SystemExit(f"[proxy] unsupported arch for sing-box: {platform.machine()}")
    name = f"sing-box-{SINGBOX_VERSION}-linux-{arch}"
    url = (f"https://github.com/SagerNet/sing-box/releases/download/"
           f"v{SINGBOX_VERSION}/{name}.tar.gz")
    print(f"[proxy] downloading sing-box v{SINGBOX_VERSION} ({arch})")
    tar_path = "sing-box.tar.gz"
    urllib.request.urlretrieve(url, tar_path)
    with tarfile.open(tar_path) as tf:
        member = next((m for m in tf.getmembers()
                       if m.name == f"{name}/sing-box"), None)
        if member is None:
            raise SystemExit("[proxy] sing-box binary not found in release tarball")
        src = tf.extractfile(member)
        with open(local, "wb") as f:
            shutil.copyfileobj(src, f)
    os.chmod(local, 0o755)
    os.remove(tar_path)
    return local


def tail_log(path, lines=40):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            tail = f.readlines()[-lines:]
        print(f"[proxy] --- {path} (last {len(tail)} lines) ---")
        print("".join(tail).rstrip())
        print("[proxy] --- end sing-box log ---")
    except OSError as e:
        print(f"[proxy] cannot read {path}: {e}")


def start_singbox(binary, config_path):
    log_path = "singbox.log"
    if port_open():
        print("[proxy] 127.0.0.1:1080 already listening, reusing")
    else:
        check = subprocess.run([binary, "check", "-c", config_path],
                               capture_output=True, text=True)
        if check.returncode != 0:
            print("[proxy] sing-box check FAILED:")
            print((check.stdout + check.stderr).strip())
            return 1
        print("[proxy] sing-box check ok, starting daemon")
        log = open(log_path, "ab")
        proc = subprocess.Popen(
            [binary, "run", "-c", config_path],
            stdout=log, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, start_new_session=True, close_fds=True,
        )
        with open("singbox.pid", "w") as f:
            f.write(str(proc.pid))
        deadline = time.time() + 30
        while time.time() < deadline:
            if proc.poll() is not None:
                print(f"[proxy] sing-box exited early rc={proc.returncode}")
                tail_log(log_path)
                return 1
            if port_open():
                break
            time.sleep(0.5)
        else:
            print("[proxy] sing-box did not listen on 1080 within 30s")
            tail_log(log_path)
            return 1
        print(f"[proxy] sing-box listening on 127.0.0.1:1080 (pid {proc.pid})")
    for attempt in range(1, 6):
        if proxy_egress_ok():
            print("[proxy] egress via sing-box ok")
            return 0
        print(f"[proxy] egress not ready yet ({attempt}/5)")
        time.sleep(3)
    print("[proxy] proxy listening but egress check kept failing")
    tail_log(log_path)
    return 1


def main():
    link = os.environ.get("NODE_LINK", "").strip()
    out_path = sys.argv[1] if len(sys.argv) > 1 else "singbox.json"
    if not link:
        print("[proxy] NODE_LINK empty, skipping sing-box config")
        return 0
    config = build_config(link)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(config, f)
    os.chmod(out_path, 0o600)
    print(f"[proxy] sing-box config written to {out_path} (mixed 127.0.0.1:1080)")
    if os.environ.get("SETUP_PROXY_CONFIG_ONLY") == "1":
        return 0
    return start_singbox(ensure_singbox(), out_path)


if __name__ == "__main__":
    sys.exit(main())
