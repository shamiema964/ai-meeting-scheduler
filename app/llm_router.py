"""LLM router: several LLMs in a chain. When one runs out of its token budget or hits a
rate limit, the bot automatically switches to the next LLM."""
import os
import re
import time
import datetime as dt

import requests

from . import config, db


class AllBusy(Exception):
    pass


def _load():
    providers = []
    for i in range(1, 6):
        key = os.getenv(f"LLM{i}_API_KEY", "").strip()
        model = os.getenv(f"LLM{i}_MODEL", "").strip()
        base = os.getenv(f"LLM{i}_BASE_URL", "").strip()
        if key and model and base:
            providers.append({
                "name": os.getenv(f"LLM{i}_NAME", "").strip() or model,
                "key": key,
                "model": model,
                "base": base.rstrip("/"),
                "budget": int(os.getenv(f"LLM{i}_TOKEN_BUDGET", "0") or 0),
            })
    if not providers:  # old single-LLM settings still work
        providers.append({
            "name": config.LLM_MODEL,
            "key": os.getenv("LLM_API_KEY", ""),
            "model": config.LLM_MODEL,
            "base": os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/"),
            "budget": 0,
        })
    return providers


PROVIDERS = _load()
COOLDOWN: dict[str, float] = {}
last_used = ""
_ready = False


def _ensure():
    global _ready
    if _ready:
        return
    with db.conn() as c:
        c.execute(
            "CREATE TABLE IF NOT EXISTS llm_usage("
            "day TEXT NOT NULL, name TEXT NOT NULL, "
            "tokens INTEGER NOT NULL DEFAULT 0, calls INTEGER NOT NULL DEFAULT 0, "
            "PRIMARY KEY(day, name))"
        )
    _ready = True


def _today() -> str:
    return dt.date.today().isoformat()


def used_today(name: str) -> int:
    _ensure()
    with db.conn() as c:
        row = c.execute("SELECT tokens FROM llm_usage WHERE day=? AND name=?", (_today(), name)).fetchone()
    return row["tokens"] if row else 0


def _add_usage(name: str, tokens: int):
    _ensure()
    with db.conn() as c:
        c.execute(
            "INSERT INTO llm_usage(day,name,tokens,calls) VALUES(?,?,?,1) "
            "ON CONFLICT(day,name) DO UPDATE SET tokens = tokens + excluded.tokens, calls = calls + 1",
            (_today(), name, tokens),
        )


def _exhausted(p) -> bool:
    return bool(p["budget"]) and used_today(p["name"]) >= p["budget"]


def _retry_after(r) -> float:
    try:
        h = r.headers.get("retry-after")
        if h:
            return float(h)
    except Exception:
        pass
    m = re.search(r"try again in (?:(\d+)m)?\s*([\d.]+)s", r.text or "")
    if m:
        return int(m.group(1) or 0) * 60 + float(m.group(2))
    return 5.0


def _payload(p, messages, tools):
    body = {
        "model": p["model"],
        "messages": messages,
        "tools": tools,
        "tool_choice": "auto",
        "max_tokens": max(config.MAX_OUTPUT_TOKENS, 1200),
        "temperature": 0.3,
    }
    if "gpt-oss" in p["model"].lower():
        body["reasoning_effort"] = "low"  # less hidden thinking = more room for the answer
    return body


def call(messages: list, tools: list):
    """Returns (response_json, llm_name). Tries each LLM in order, skipping any that is used up."""
    global last_used
    for attempt in range(2):
        for p in PROVIDERS:
            name = p["name"]
            if _exhausted(p):
                continue
            if COOLDOWN.get(name, 0) > time.time():
                continue
            try:
                r = requests.post(
                    f"{p['base']}/chat/completions",
                    headers={"Authorization": f"Bearer {p['key']}", "Content-Type": "application/json"},
                    json=_payload(p, messages, tools),
                    timeout=60,
                )
            except requests.RequestException as e:
                COOLDOWN[name] = time.time() + 30
                print(f"[LLM] {name} unreachable ({e.__class__.__name__}) -> trying next LLM")
                continue

            if r.status_code == 429:
                COOLDOWN[name] = time.time() + min(_retry_after(r) + 1, 120)
                print(f"[LLM] {name} rate limit -> trying next LLM")
                continue
            if r.status_code in (401, 403, 404) or r.status_code >= 500:
                COOLDOWN[name] = time.time() + 300
                print(f"[LLM] {name} error {r.status_code} -> trying next LLM")
                continue
            if r.status_code != 200:
                try:
                    err = r.json().get("error", {})
                    msg = err.get("message", r.text) if isinstance(err, dict) else r.text
                except Exception:
                    msg = r.text
                raise RuntimeError(f"LLM error {r.status_code}: {msg}")

            data = r.json()
            tokens = (data.get("usage") or {}).get("total_tokens", 0)
            _add_usage(name, tokens)
            if last_used and last_used != name:
                print(f"[LLM] SWITCHED: {last_used} -> {name}")
            last_used = name
            print(f"[LLM] answered by {name} ({tokens} tokens)")
            return data, name

        # every LLM is busy: if one frees up within a few seconds, wait once and retry
        waits = [COOLDOWN.get(p["name"], 0) - time.time() for p in PROVIDERS if not _exhausted(p)]
        waits = [w for w in waits if w > 0]
        if attempt == 0 and waits and min(waits) <= 10:
            time.sleep(min(waits) + 0.5)
            continue
        break
    raise AllBusy()


def status():
    out = []
    for p in PROVIDERS:
        cd = int(COOLDOWN.get(p["name"], 0) - time.time())
        if _exhausted(p):
            state = "token budget used up (switched to next LLM)"
        elif cd > 0:
            state = f"cooling down {cd}s"
        else:
            state = "ready"
        out.append({
            "name": p["name"],
            "model": p["model"],
            "tokens_used_today": used_today(p["name"]),
            "token_budget": p["budget"] or "unlimited",
            "state": state,
        })
    return {"current_llm": last_used or "(none yet)", "chain": out}
