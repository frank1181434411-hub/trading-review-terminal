import json
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import keyring

from .store import now, packed

SERVICE = "TradingReviewTerminal"


class DirectEndpoint(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("AI 服务返回重定向，请直接配置最终 HTTPS 地址")


def summarize(config, payload):
    base = config["base"].rstrip("/")
    parts = urlsplit(base)
    if (
        parts.username
        or parts.password
        or parts.query
        or parts.fragment
        or not (
            parts.scheme == "https"
            or (parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"})
        )
    ):
        raise ValueError("请使用 HTTPS 服务地址，或 HTTP 本机服务")
    key = keyring.get_password(SERVICE, base)
    if not key:
        raise ValueError("请在系统设置保存 API Key")
    body = {
        "model": config["model"],
        "messages": [
            {"role": "system", "content": config["system"]},
            {"role": "user", "content": config["prompt"] + "\n" + packed(payload)},
        ],
    }
    request = Request(
        base + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
    )
    with build_opener(DirectEndpoint()).open(request, timeout=float(config["timeout"])) as reply:
        data = json.loads(reply.read())
    return data["choices"][0]["message"]["content"]


def save(store, account, scope, text):
    with store.db.write() as conn:
        conn.execute("INSERT INTO ai_notes VALUES(NULL,?,?,?,?)", (account, scope, now(), text))
