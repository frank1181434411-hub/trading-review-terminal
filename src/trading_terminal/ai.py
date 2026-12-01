import json
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import keyring

from .store import packed
from .timebase import utc_ms

SERVICE = "TradingReviewTerminal"


class DirectEndpoint(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("AI 服务返回重定向，请直接配置最终 HTTPS 地址")


def prepare(config, payload):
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
    return Request(
        base + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
    )


def decode(data):
    try:
        result = json.loads(data)["choices"][0]["message"]["content"]
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        raise ValueError("AI 服务没有返回可用的文本") from exc
    if not isinstance(result, str):
        raise ValueError("AI 服务没有返回文本")
    return result


def summarize(config, payload):
    request = prepare(config, payload)
    with build_opener(DirectEndpoint()).open(request, timeout=float(config["timeout"])) as reply:
        return decode(reply.read())


def save(store, account, scope, text):
    with store.db.write() as conn:
        created = store.timestamp()
        conn.execute(
            """INSERT INTO ai_notes(account_id,scope,created,analysis,created_utc_ms)
                       VALUES(?,?,?,?,?)""",
            (account, scope, created, text, utc_ms(created)),
        )
