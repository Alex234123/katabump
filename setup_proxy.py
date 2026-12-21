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
import sys
from urllib.parse import parse_qs, unquote, urlparse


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
        fp = q(params, "fp")
        if fp:
            tls["utls"] = {"enabled": True, "fingerprint": fp}
        if security == "reality":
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
        "dns": {"servers": [{"tag": "remote", "address": "tls://8.8.8.8", "detour": "proxy"}]},
        "inbounds": [
            {"type": "mixed", "tag": "mixed-in", "listen": "127.0.0.1", "listen_port": 1080}
        ],
        "outbounds": [outbound, {"type": "direct", "tag": "direct"}],
        "route": {"final": "proxy", "auto_detect_interface": True},
    }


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
    return 0


if __name__ == "__main__":
    sys.exit(main())
