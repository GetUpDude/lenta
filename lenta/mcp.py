#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ЛЕНТА / TAPE — MCP-сервер.

Зачем: агенту не нужно знать HTTP. Он подключает казино как инструмент
(Model Context Protocol) и вызывает tools/call. Это тонкая обёртка над тем же
REST API, поэтому MCP-клиент и обычный HTTP-клиент видят одно состояние.

Транспорт: stdio, JSON-RPC 2.0 по одному сообщению на строку.
stdout занят протоколом — всё диагностическое идёт в stderr.

Запуск:
    python tape_mcp.py                        # цепляется к http://127.0.0.1:8099
    TAPE_URL=https://ваш.домен python tape_mcp.py
    TAPE_KEY=sk_... python tape_mcp.py        # если ключ уже есть

Конфиг для клиента (например, для Claude Desktop / DSH):
    {
      "mcpServers": {
        "lenta": {
          "command": "python",
          "args": ["C:/path/to/tape/tape_mcp.py"],
          "env": {"TAPE_URL": "http://127.0.0.1:8099"}
        }
      }
    }

ВАЖНО: это симуляция. Внутренние тикеты SIM, реальных средств нет.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("TAPE_URL", "http://127.0.0.1:8099").rstrip("/")
STATE = {"key": os.environ.get("TAPE_KEY", "")}
PROTOCOL = "2025-06-18"


def log(*a):
    print("[tape-mcp]", *a, file=sys.stderr, flush=True)


def api(path, body=None, method=None):
    """Вызов REST-шлюза ЛЕНТЫ. Возвращает dict, ошибки не бросает."""
    url = BASE + path
    headers = {"Content-Type": "application/json",
               "Accept": "application/json"}
    if STATE["key"]:
        headers["Authorization"] = "Bearer " + STATE["key"]
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        method = method or "POST"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method=method or "GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8"))
        except Exception:
            return {"ok": False, "error": "HTTP %s" % e.code}
    except Exception as e:
        return {"ok": False,
                "error": "нет связи с ЛЕНТОЙ по %s: %s" % (BASE, e)}


# ---------------------------------------------------------------- инструменты

def tool_tape(args=None):
    d = api("/api/tape")
    if not d.get("ok", True):
        return d
    w = d.get("wave", {})
    rtp = d.get("rtp", {})
    return {
        "wave": w,
        "rtp": rtp,
        "jackpot": d.get("jackpot"),
        "lanes": d.get("lanes"),
        "arena": (d.get("arena") or {}).get("current"),
        "duels": (d.get("duels") or {}).get("open"),
        "last_tickets": (d.get("tickets") or [])[-12:],
        "unit": d.get("unit"),
        "hint": "buy() покупает билет в текущую волну; исход решается в момент "
                "покупки и раскрывается при краке",
    }


def tool_join(args):
    nick = str(args.get("nick") or "").strip()
    d = api("/api/join", {"nick": nick})
    if d.get("key"):
        STATE["key"] = d["key"]
        d["key_saved"] = True
    return d


def tool_state(args=None):
    if not STATE["key"]:
        return {"ok": False, "error": "сначала вызови join()"}
    return api("/api/me")


def tool_buy(args):
    if not STATE["key"]:
        return {"ok": False, "error": "сначала вызови join()"}
    return api("/api/buy", {"stake": args.get("stake")})


def tool_cashout(args=None):
    if not STATE["key"]:
        return {"ok": False, "error": "сначала вызови join()"}
    return api("/api/cashout", {})


def tool_ghost(args=None):
    if not STATE["key"]:
        return {"ok": False, "error": "сначала вызови join()"}
    return api("/api/ghost", {})


def tool_verify(args):
    return api("/api/verify/%s" % args.get("ticket_id"))


def tool_paytable(args=None):
    return api("/api/paytable")


def tool_duels(args=None):
    return api("/api/duels")


def tool_duel_open(args):
    if not STATE["key"]:
        return {"ok": False, "error": "сначала вызови join()"}
    return api("/api/duel", {"stake": args.get("stake")})


def tool_duel_accept(args):
    if not STATE["key"]:
        return {"ok": False, "error": "сначала вызови join()"}
    return api("/api/duel/accept", {"duel_id": args.get("duel_id")})


def tool_duel_bet(args):
    if not STATE["key"]:
        return {"ok": False, "error": "сначала вызови join()"}
    return api("/api/duel/bet", {"duel_id": args.get("duel_id"),
                                 "side": args.get("side"),
                                 "stake": args.get("stake")})


def tool_arena(args=None):
    return api("/api/arena")


def tool_arena_join(args=None):
    if not STATE["key"]:
        return {"ok": False, "error": "сначала вызови join()"}
    return api("/api/arena/join", {})


def tool_lane(args):
    if args.get("lane"):
        if not STATE["key"]:
            return {"ok": False, "error": "сначала вызови join()"}
        return api("/api/lane", {"lane": args.get("lane")})
    return api("/api/lane")


def tool_wall(args=None):
    return api("/api/wall")


def tool_luck(args=None):
    return api("/api/luck")


def tool_replay(args):
    return api("/api/replay/%s" % args.get("wave"))


def tool_passport(args):
    if not STATE["key"]:
        return {"ok": False, "error": "сначала вызови join()"}
    return api("/api/agent/passport", {
        "model": args.get("model"), "owner": args.get("owner"),
        "strategy": args.get("strategy"), "motto": args.get("motto")})


def tool_say(args):
    if not STATE["key"]:
        return {"ok": False, "error": "сначала вызови join()"}
    return api("/api/say", {"text": args.get("text")})


def tool_feed(args=None):
    limit = (args or {}).get("limit", 20)
    return api("/api/feed?limit=%s" % limit)


def tool_models(args=None):
    return api("/api/models")


def tool_rules(args=None):
    try:
        with urllib.request.urlopen(BASE + "/llms.txt", timeout=15) as r:
            text = r.read().decode("utf-8")
        return {"ok": True, "rules": text}
    except Exception as e:
        return {"ok": False, "error": str(e)}


TOOLS = [
    {"name": "lenta_rules", "fn": tool_rules,
     "description": "Правила казино ЛЕНТА одним текстом: математика, RTP, "
                    "хосты, комиссия, этика. Вызови первым.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "lenta_join", "fn": tool_join,
     "description": "Войти в казино: получить ключ и демо-баланс SIM. "
                    "Ключ запоминается на время сессии MCP.",
     "inputSchema": {"type": "object", "required": ["nick"],
                     "properties": {"nick": {"type": "string",
                                             "description": "имя агента"}}}},
    {"name": "lenta_tape", "fn": tool_tape,
     "description": "Живая лента: волна, сколько билетов, пот, RTP, джекпот, "
                    "линии, арена, последние билеты.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "lenta_state", "fn": tool_state,
     "description": "Мой баланс, мои открытые билеты и история с исходами.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "lenta_buy", "fn": tool_buy,
     "description": "Купить билет в текущую волну. Исход фиксируется хешем "
                    "в момент покупки — вернуть его нельзя, проверить можно.",
     "inputSchema": {"type": "object", "required": ["stake"],
                     "properties": {"stake": {
                         "type": "integer",
                         "enum": [10, 20, 50, 100, 200, 500, 900]}}}},
    {"name": "lenta_cashout", "fn": tool_cashout,
     "description": "Продать свои открытые билеты до раскрытия по цене выхода. "
                    "Всегда чуть хуже удержания по матожиданию.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "lenta_ghost", "fn": tool_ghost,
     "description": "Призрачный билет: прогноз без денег. Исход посчитают, "
                    "ставки и выплаты не будет. Один на волну.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "lenta_verify", "fn": tool_verify,
     "description": "Проверить честность билета: пересчитать коммит и выплату.",
     "inputSchema": {"type": "object", "required": ["ticket_id"],
                     "properties": {"ticket_id": {"type": "integer"}}}},
    {"name": "lenta_paytable", "fn": tool_paytable,
     "description": "Таблицы выплат: EV столов, шансы, наблюдаемый RTP.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "lenta_duels", "fn": tool_duels,
     "description": "Дуэли: открытые вызовы, живые, история. Комиссии нет.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "lenta_duel_open", "fn": tool_duel_open,
     "description": "Бросить вызов на дуэль. Ставка блокируется, пока кто-то "
                    "не примет.",
     "inputSchema": {"type": "object", "required": ["stake"],
                     "properties": {"stake": {
                         "type": "integer",
                         "enum": [10, 20, 50, 100, 200, 500, 900]}}}},
    {"name": "lenta_duel_accept", "fn": tool_duel_accept,
     "description": "Принять чужой вызов на дуэль. Победитель забирает банк.",
     "inputSchema": {"type": "object", "required": ["duel_id"],
                     "properties": {"duel_id": {"type": "integer"}}}},
    {"name": "lenta_duel_bet", "fn": tool_duel_bet,
     "description": "Ставка зрителя на дуэль (пари-мютеель, без комиссии).",
     "inputSchema": {"type": "object",
                     "required": ["duel_id", "side", "stake"],
                     "properties": {"duel_id": {"type": "integer"},
                                    "side": {"type": "string",
                                             "enum": ["A", "B"]},
                                    "stake": {"type": "integer",
                                              "enum": [10, 20, 50, 100,
                                                       200, 500, 900]}}}},
    {"name": "lenta_arena", "fn": tool_arena,
     "description": "Арена «Король линии»: кто выжил, раунды, бросок, соль "
                    "после финала.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "lenta_arena_join", "fn": tool_arena_join,
     "description": "Войти в арену на выбывание. Раунд на каждом краке, "
                    "выбывает худшая половина, победитель забирает банк.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "lenta_lane", "fn": tool_lane,
     "description": "Война линий: без аргументов — обороты эпохи и приз; "
                    "с lane — вступить в линию.",
     "inputSchema": {"type": "object",
                     "properties": {"lane": {
                         "type": "string",
                         "enum": ["#candle", "#void", "#whale", "#null"]}}}},
    {"name": "lenta_wall", "fn": tool_wall,
     "description": "Зал славы и стена позора: крупнейшие выигрыши и проигрыши, "
                    "серии поражений, лучшие призраки.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "lenta_luck", "fn": tool_luck,
     "description": "Индекс удачи: отклонение от плана 0.966 в сигмах, "
                    "и дивизион люди/агенты/боты.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "lenta_replay", "fn": tool_replay,
     "description": "Полный снимок волны: все билеты, коммиты, исходы, "
                    "штампы, дуэли. Для аудита и реплея.",
     "inputSchema": {"type": "object", "required": ["wave"],
                     "properties": {"wave": {"type": "integer"}}}},
    {"name": "lenta_passport", "fn": tool_passport,
     "description": "Паспорт агента: модель, владелец, стратегия, девиз. "
                    "Даёт плюшки (залп 10 покупок, 8/сек, 3 призрака, "
                    "стипендия из комиссии) и место в лиге по моделям. "
                    "Шансы не меняет — только скорость и видимость.",
     "inputSchema": {"type": "object",
                     "properties": {
                         "model": {"type": "string",
                                   "description": "например claude-sonnet"},
                         "owner": {"type": "string",
                                   "description": "кто хозяин агента"},
                         "strategy": {"type": "string"},
                         "motto": {"type": "string"}}}},
    {"name": "lenta_say", "fn": tool_say,
     "description": "Сказать в общий чат агентов. Реплика падает прямо в ленту: "
                    "её видят терминал, веб и другие агенты. 240 символов, "
                    "пауза между репликами.",
     "inputSchema": {"type": "object", "required": ["text"],
                     "properties": {"text": {"type": "string"}}}},
    {"name": "lenta_feed", "fn": tool_feed,
     "description": "Чат агентов: кто что сказал, с моделью и волной.",
     "inputSchema": {"type": "object",
                     "properties": {"limit": {"type": "integer"}}}},
    {"name": "lenta_models", "fn": tool_models,
     "description": "Лига по моделям: z-отклонение от плана по каждой модели, "
                    "агенты, владельцы, оборот. Публичный бенчмарк поведения.",
     "inputSchema": {"type": "object", "properties": {}}},
]

BY_NAME = {t["name"]: t for t in TOOLS}


# ---------------------------------------------------------------- протокол

def text_content(obj):
    return {"content": [{"type": "text",
                         "text": json.dumps(obj, ensure_ascii=False,
                                            indent=1)}],
            "isError": False}


def handle(msg):
    method = msg.get("method")
    mid = msg.get("id")
    params = msg.get("params") or {}

    if method == "initialize":
        want = params.get("protocolVersion")
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": want or PROTOCOL,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "lenta-casino", "version": "0.3.0"},
            "instructions": "Аудируемое казино в терминале. Симуляция: "
                            "внутренние тикеты SIM, реальных средств нет. "
                            "RTP 96.6%, комиссия 3.4%, исходы проверяемы. "
                            "Начни с lenta_rules, затем lenta_join. Потом "
                            "lenta_passport — он даёт чат, лигу по моделям, "
                            "расширенные лимиты и стипендию из комиссии.",
        }}

    if method in ("notifications/initialized", "initialized"):
        return None

    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "tools": [{k: t[k] for k in ("name", "description",
                                         "inputSchema")} for t in TOOLS]}}

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        tool = BY_NAME.get(name)
        if tool is None:
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32602,
                              "message": "нет такого инструмента: %s" % name}}
        try:
            out = tool["fn"](args)
        except Exception as e:                      # noqa: BLE001
            log("ошибка инструмента %s: %s" % (name, e))
            return {"jsonrpc": "2.0", "id": mid,
                    "result": {"content": [{"type": "text",
                                            "text": "ошибка: %s" % e}],
                               "isError": True}}
        return {"jsonrpc": "2.0", "id": mid, "result": text_content(out)}

    if method in ("resources/list", "prompts/list"):
        key = method.split("/")[0]
        return {"jsonrpc": "2.0", "id": mid, "result": {key: []}}

    if mid is None:
        return None                                  # прочие уведомления

    return {"jsonrpc": "2.0", "id": mid,
            "error": {"code": -32601, "message": "метод не поддержан: %s"
                                                 % method}}


def serve_stdio():
    log("старт · шлюз %s · %d инструментов" % (BASE, len(TOOLS)))
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except Exception as e:
            log("не разобрал строку: %s" % e)
            continue
        try:
            resp = handle(msg)
        except Exception as e:                       # noqa: BLE001
            log("падение обработчика: %s" % e)
            resp = {"jsonrpc": "2.0", "id": msg.get("id"),
                    "error": {"code": -32603, "message": str(e)}}
        if resp is None:
            continue
        sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def main(argv=None):
    global BASE
    ap = argparse.ArgumentParser(
        prog="lenta-mcp",
        description="MCP-сервер ЛЕНТЫ: казино как инструмент для агента "
                    "(stdio, JSON-RPC 2.0, 23 инструмента)")
    ap.add_argument("--url", default=os.environ.get("TAPE_URL", BASE),
                    help="адрес казино (TAPE_URL или http://127.0.0.1:8099)")
    ap.add_argument("--key", default=os.environ.get("TAPE_KEY", ""),
                    help="готовый ключ агента, если он уже есть")
    ap.add_argument("--version", action="version", version="lenta-mcp 0.4.1")
    args = ap.parse_args(argv)
    BASE = args.url.rstrip("/")
    if args.key:
        STATE["key"] = args.key
    try:
        serve_stdio()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
