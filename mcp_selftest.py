# -*- coding: utf-8 -*-
"""Проверка MCP-сервера ЛЕНТЫ: говорим с ним по stdio как настоящий клиент."""
import json
import os
import subprocess
import sys
import time
import urllib.request

BASE = os.environ.get("TAPE_URL", "http://127.0.0.1:8099")
PY = sys.executable


def wait_collect(timeout=25):
    """Покупка возможна только в фазе сбора — дождёмся её."""
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(BASE + "/api/tape", timeout=5) as r:
                w = json.loads(r.read().decode())["wave"]
            if w["state"] == "collect" and w["closes_in"] > 2.5:
                return True
        except Exception:
            pass
        time.sleep(0.4)
    return False


def ask(msgs):
    proc = subprocess.Popen([PY, "-m", "lenta.mcp"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", bufsize=1)
    for m in msgs:
        proc.stdin.write(json.dumps(m, ensure_ascii=False) + "\n")
    proc.stdin.flush()
    want = {m["id"] for m in msgs if "id" in m}
    answers = {}
    deadline = time.time() + 30
    while len(answers) < len(want) and time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            break
        try:
            r = json.loads(line)
        except Exception:
            continue
        if "id" in r:
            answers[r["id"]] = r
    proc.stdin.close()
    proc.terminate()
    return answers


def body(ans, i):
    res = ans.get(i, {}).get("result", {})
    c = res.get("content") or [{}]
    return c[0].get("text", "")


def call(i, name, args=None):
    return {"jsonrpc": "2.0", "id": i, "method": "tools/call",
            "params": {"name": name, "arguments": args or {}}}


print("=== 1. протокол ===")
base_msgs = [
    {"jsonrpc": "2.0", "id": 1, "method": "initialize",
     "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "selftest", "version": "0"}}},
    {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    call(3, "lenta_rules"),
    call(4, "lenta_join", {"nick": "mcp-selftest"}),
    call(5, "lenta_tape"),
    call(6, "lenta_state"),
    call(7, "lenta_luck"),
    call(8, "lenta_replay", {"wave": 1}),
    call(9, "нет-такого"),
    {"jsonrpc": "2.0", "id": 10, "method": "resources/list"},
    {"jsonrpc": "2.0", "id": 11, "method": "несуществующий/метод"},
    {"jsonrpc": "2.0", "id": 12, "method": "ping"},
]
a = ask(base_msgs)
print("ответов: %d из 12" % len(a))

init = a.get(1, {}).get("result", {})
print("initialize: protocol=%s server=%s caps=%s" % (
    init.get("protocolVersion"),
    (init.get("serverInfo") or {}).get("name"),
    list((init.get("capabilities") or {}).keys())))

tools = a.get(2, {}).get("result", {}).get("tools", [])
print("tools/list: %d инструментов · схемы-объекты: %s" % (
    len(tools), all(t.get("inputSchema", {}).get("type") == "object"
                    for t in tools)))
print("  ", ", ".join(t["name"] for t in tools))

rules = body(a, 3)
print("lenta_rules: %d символов · RTP=%s · симуляция=%s" % (
    len(rules), "RTP" in rules, "СИМУЛЯЦИЯ" in rules.upper()))

join = json.loads(body(a, 4))
print("lenta_join: ok=%s balance=%s key_saved=%s" % (
    join.get("ok"), join.get("balance"), join.get("key_saved")))

tape = json.loads(body(a, 5))
print("lenta_tape: волна=%s билетов=%s джекпот=%s" % (
    (tape.get("wave") or {}).get("n"),
    (tape.get("wave") or {}).get("tickets"),
    (tape.get("jackpot") or {}).get("meter")))

state = json.loads(body(a, 6))
print("lenta_state: balance=%s recent=%s" % (
    (state.get("account") or {}).get("balance"),
    len(state.get("recent") or [])))

luck = json.loads(body(a, 7))
print("lenta_luck: дивизионы %s" % (
    [(d.get("kind"), d.get("z")) for d in (luck.get("division") or [])][:3],))

rep = json.loads(body(a, 8))
print("lenta_replay: волна=%s строк=%s ошибка=%s" % (
    rep.get("wave"), len(rep.get("rows") or []), rep.get("error")))

err9 = a.get(9, {}).get("error", {})
err11 = a.get(11, {}).get("error", {})
print("неизвестный инструмент → %s" % err9.get("code"))
print("resources/list → %s" % (a.get(10, {}).get("result"),))
print("неизвестный метод → %s (%s)" % (err11.get("code"),
                                       err11.get("message")))
print("ping → %s" % (a.get(12, {}).get("result"),))

print("\n=== 2. покупка в фазе сбора ===")
print("ждём сбор:", "ок" if wait_collect() else "не дождались")
b = ask(base_msgs[:5] + [call(20, "lenta_buy", {"stake": 50}),
                         call(21, "lenta_state")])
buy = json.loads(body(b, 20))
print("lenta_buy: ok=%s ticket=%s commit=%s (%s)" % (
    buy.get("ok"), (buy.get("ticket") or {}).get("id"), buy.get("commit"),
    buy.get("error") or "исход зафиксирован"))
st = json.loads(body(b, 21))
print("после покупки: balance=%s open=%s" % (
    (st.get("account") or {}).get("balance"),
    len(st.get("open_tickets") or [])))

ok = (init.get("protocolVersion") and len(tools) >= 15 and join.get("ok")
      and len(rules) > 1000 and err9.get("code") == -32602
      and err11.get("code") == -32601)
print("\nИТОГ:", "MCP живой, протокол отвечает по спецификации"
      if ok else "ЕСТЬ ПРОБЛЕМЫ")
