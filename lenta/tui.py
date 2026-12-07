#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ЛЕНТА / TAPE — терминальный клиент.

Запуск:
    python tape.py                     смотреть и играть в терминале
    python tape.py --web 8099          то же + HTTP-шлюз для агентов
    python tape.py --web 8099 --host 0.0.0.0
    python tape.py --preview           отрисовать кадры без терминала
    python tape.py --selftest 400      прогон математики без отрисовки
"""
import argparse
import os
import re
import shutil
import sys
import time
import unicodedata

from .core import (ARENA_CAP, ARENA_STAKE, COLLECT, CRACK, FAUCET, LANES,
                  LANE_SHARE, LOCK, PAYTABLES, RAKE, RTP_TARGET, SETTLE,
                  STAKES, STAMP_GATES, STIPEND_SHARE, UNIT, Engine, Runner,
                  glyph_name, pick_mult)
from . import web as webshim

RESET = "\x1b[0m"
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

CODES = {
    "gold": "38;5;220", "orange": "38;5;214", "red": "38;5;203",
    "green": "38;5;114", "cyan": "38;5;51", "mag": "38;5;201",
    "white": "38;5;255", "gray": "38;5;245", "dim": "38;5;240",
    "blue": "38;5;75", "yellow": "38;5;228", "pink": "38;5;213",
    "k": "38;5;220",
    "bold": "1", "ital": "3", "under": "4", "invert": "7",
}


def vlen(s):
    s = ANSI_RE.sub("", s)
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1
               for c in s)


class Pen:
    """Красит и умеет выключаться (--no-color, NO_COLOR)."""

    def __init__(self, on=True):
        self.on = on

    def __getattr__(self, name):
        if name in CODES:
            code = CODES[name]

            def wrap(s):
                return "\x1b[%sm%s%s" % (code, s, RESET) if self.on else s
            return wrap
        raise AttributeError(name)


def fm(n):
    return "{:,}".format(int(n)).replace(",", " ")


def pad(s, w):
    n = w - vlen(s)
    return s + " " * n if n > 0 else s


def cut(s, w):
    return s if len(s) <= w else s[:max(0, w - 1)] + "…"


# ------------------------------------------------------------------ рендер

def render(engine, w, h, pen, filt="all"):
    p = pen
    e = engine
    with e.lock:
        wv = e.wave
        lines = []

        # --- шапка
        kinds = {}
        for a in e.accounts.values():
            kinds[a.kind] = kinds.get(a.kind, 0) + 1
        head_right = " люди %d · агенты %d · боты %d" % (
            kinds.get("you", 0) + kinds.get("human", 0),
            kinds.get("agent", 0), kinds.get("bot", 0))
        title = p.bold(p.gold(" ЛЕНТА")) + p.dim(" · аудируемое казино · v0")
        lines.append(pad(title, w - vlen(head_right) - 1)
                     + p.dim(head_right) + " ")
        lines.append(p.dim(" " + "─" * (w - 2)))

        # --- состояние волны
        if wv.state == COLLECT:
            frac = min(1.0, wv.t / e.collect_s)
            bar = "▓" * int(frac * 20) + "░" * (20 - int(frac * 20))
            left = e.collect_s - wv.t
            st = p.green("сбор") + " " + p.green(bar) + " " + \
                 p.bold(p.gold("%4.1fs" % left))
        elif wv.state == LOCK:
            st = p.orange("ПРОДАЖИ ЗАКРЫТЫ · глифы заперты") + \
                 p.dim(" " + "." * int(wv.state_t * 12 % 8))
        elif wv.state == CRACK:
            st = p.gold("КРАК · раскрытие %d/%d" % (wv.revealed, wv.count))
        else:
            st = p.cyan("РАСКРЫТО · выплачено %s из %s" % (fm(wv.paid), fm(wv.pot)))
        lines.append(p.dim(" волна ") + p.bold(p.gold("#%d" % wv.n)) +
                     "  " + st + "  " + p.dim("пот ") + p.k(potfmt(wv.pot)) +
                     "  " + p.dim("билетов ") + p.bold(str(wv.count)) +
                     "  " + p.dim("штампы ") +
                     p.gold("%d/%d" % (len(wv.stamps), len(STAMP_GATES))) +
                     stamp_note(wv, e, p))

        # --- RTP
        win = e.rtp_window()
        nwin = len(e.window)
        d = win - RTP_TARGET
        col = p.green if d >= -0.004 else p.orange if d > -0.02 else p.red
        house = e.house
        hcol = p.green if house >= 0 else p.red
        lines.append(
            p.dim(" RTP ") + col(p.bold("%5.1f%%" % (win * 100))) +
            p.dim(" (%s) план %d.%d%%" % (
                ("%d волн" % nwin) if nwin else "старт",
                int(RTP_TARGET * 100), int(round(RTP_TARGET * 1000)) % 10)) +
            p.dim("  оборот ") + p.k(fm(e.staked_total)) +
            p.dim("  касса дома ") + hcol(
                ("+" if house >= 0 else "−") + fm(abs(house))) +
            p.dim("  джекпот ") + p.bold(p.mag(fm(e.jackpot))) +
            (p.dim(" ×%d" % e.jackpot_hits) if e.jackpot_hits else "") +
            p.dim("  волн ") + str(e.waves_done))

        # --- война линий
        ls = e.lane_status()
        turn = ls["turnover"]
        top = max(list(turn.values()) + [1])
        order = sorted(turn.items(), key=lambda kv: -kv[1])
        mine = e.accounts.get("you")
        mine_lane = (mine.lane if mine is not None else "") or ""
        show = order[:3]
        if mine_lane and mine_lane not in [k for k, _ in show]:
            for kv in order:
                if kv[0] == mine_lane:
                    show.append(kv)
                    break
        bits = []
        for lane, val in show:
            if not val and lane != mine_lane:
                continue
            filled = int(round(5 * val / top)) if top else 0
            bar = "▓" * filled + "░" * (5 - filled)
            col = p.bold(p.cyan) if (val and val == top) else p.dim
            mark = "*" if lane == mine_lane else ""
            bits.append(col("%s%s %s %s" % (lane, mark, bar, fm(val))))
        if not bits:
            bits = [p.dim("оборота ещё нет")]
        lines.append(
            p.gold(" ⚑ эпоха %d" % ls["epoch"]) +
            p.dim(" %d/%d · " % (ls["wave"], ls["waves_total"])) +
            p.dim(" · ").join(bits) +
            p.dim("  приз ") + p.gold(fm(ls["pool_preview"])))
        lines.append(p.dim(" " + "─" * (w - 2)))

        # --- лента
        footer_h = 8
        area = max(4, h - len(lines) - footer_h)
        rows = []

        items = [("buy", tk.t, tk) for tk in wv.tickets]
        items += [("stamp", s[0], s) for s in wv.stamps]
        for did in wv.duels:
            d_obj = e.duel_by_id(did)
            if d_obj is not None:
                items.append(("duel", d_obj.t_live, d_obj))
        for rec in wv.arena_rounds:
            items.append(("arena", rec["t"], rec))
        for say in e.feed_json(40):
            if say.get("wave") == wv.n:
                items.append(("say", say.get("t", 0.0), say))
        items.sort(key=lambda x: x[1])

        def visible(kind, obj):
            if filt == "all" or kind in ("stamp", "duel", "arena", "say"):
                return True
            if filt == "agents":
                return getattr(obj, "kind", "") == "agent"
            if filt == "you":
                return (getattr(obj, "kind", "") in ("you", "human")
                        or getattr(obj, "nick", "") == "you")
            if filt == "bots":
                return getattr(obj, "kind", "") == "bot"
            return True

        seq = [x for x in items if visible(x[0], x[2])]

        if wv.state == CRACK:
            # сканер идёт сверху вниз по живым билетам; хвост ленты виден
            front = len(seq)
            for i, (k, _t, o) in enumerate(seq):
                if k == "buy" and not ticket_revealed(wv, o):
                    front = i
                    break
            start = max(0, front - 5)
            seq = seq[start:start + area]
            frontier = front - start
        else:
            seq = seq[-area:]
            frontier = -1

        if not seq:
            for tk, _st in e.prev_tail[-6:]:
                rows.append(row_ticket(tk, p, w, dim=True))

        for i, (kind, t, obj) in enumerate(seq):
            mark = (i == frontier)
            if kind == "buy":
                rows.append(row_ticket(obj, p, w,
                                       revealed=ticket_revealed(wv, obj),
                                       mark=mark))
            elif kind == "duel":
                rows.append(row_duel(obj, p, w, mark=mark))
            elif kind == "arena":
                rows.append(row_arena(obj, p, w))
            elif kind == "say":
                rows.append(row_say(obj, p, w))
            else:
                rows.append(row_stamp(t, obj, p, w))
        while len(rows) < area:
            rows.insert(0, "")

        # итоги дуэлей держим на виду, даже если строки уехали вверх
        pinned = []
        if wv.state == SETTLE:
            for did in wv.duels:
                d_obj = e.duel_by_id(did)
                if d_obj is not None and d_obj.state == "done":
                    pinned.append(row_duel(d_obj, p, w))
            pinned = pinned[:2]
        lines.extend(pinned + rows[-(area - len(pinned)):])

        # --- итог волны
        lines.append(p.dim(" " + "─" * (w - 2)))
        if wv.jackpot_won:
            lines.append(p.bold(p.mag(" ◆ ДЖЕКПОТ ВСКРЫТ: +%s — метр обнулён"
                                      % fm(wv.jackpot_won))))
        if wv.lane_paid and wv.lane_win:
            lw = wv.lane_win
            lines.append(
                p.gold(" ⚑ ЭПОХА %d: победила " % lw["epoch"]) +
                p.bold(p.cyan(lw["winner"] or "—")) +
                p.dim(" · приз ") + p.gold(fm(lw["paid"])) +
                p.dim(" из комиссии · оборот ") + p.k(fm(sum(
                    lw["turnover"].values()))))
        if wv.state == SETTLE and wv.best is not None:
            b = wv.best
            lines.append(
                p.gold(" ★ волна #%d · " % wv.n) +
                p.dim("лучший ") +
                p.bold(p.cyan(b.nick)) +
                p.gold(" +%s " % fm(b.payout)) +
                p.dim("×%.2f · %s" % (b.mult, glyph_name(len(b.glyphs)))) +
                p.dim(" · RTP волны ") +
                p.cyan("%.1f%%" % (100.0 * wv.paid / wv.pot if wv.pot else 0)))
        elif wv.jackpot_won:
            pass
        elif e.msg:
            lines.append(" " + p.orange("! ") + p.orange(e.msg))
        else:
            pt = PAYTABLES[3]
            lines.append(p.dim(" три штампа за волну (%s%% времени) · успел застать"
                               " — столько глифов · 3 глифа = «%s»"
                               % ("/".join(str(int(g * 100))
                                           for g in STAMP_GATES), pt["name"])))

        # --- вызовы на дуэль и арена
        open_duels = e.duels_open()
        if open_duels:
            bits = []
            for dd in open_duels[:3]:
                bits.append(p.mag("#%d " % dd["id"]) + p.dim(dd["challenger"]) +
                            p.gold(" %d" % dd["stake"]))
            lines.append(p.mag(" ⚔ вызовы: ") + p.dim(" · ").join(bits) +
                         p.dim("   [a] принять"))
        else:
            lines.append(p.dim(" ⚔ дуэли: вызовов нет · [d] бросить вызов на "
                               "тот же стол, что купил бы"))

        ast = e.arena_status()
        cur = ast["current"]
        if cur is None:
            lines.append(p.dim(" ♛ арена: стартует..."))
        elif cur["state"] == "open":
            mine = "you" in cur["names"]
            title = ("ТУРНИР" if cur.get("kind") == "tournament" else "АРЕНА")
            lines.append(
                p.bold(p.blue(" ♛ %s #%d " % (title, cur["id"]))) +
                p.dim("приём · вход ") + p.gold(str(cur["stake"])) +
                p.dim(" · в игре ") + p.k("%d/%d" % (cur["entries"],
                                                     ARENA_CAP)) +
                p.dim(" · банк ") + p.gold(fm(cur["pot"])) +
                (p.dim(" + бонус") if cur.get("bonus") else "") +
                (p.green("  ты в игре") if mine
                 else p.dim("   [j] войти")))
        else:
            lr = cur["last_round"] or {}
            title = ("ТУРНИР" if cur.get("kind") == "tournament" else "АРЕНА")
            lines.append(
                p.bold(p.blue(" ♛ %s #%d " % (title, cur["id"]))) +
                p.dim("раунд %d · выжило " % cur["round"]) +
                p.k("%d/%d" % (cur["alive"], cur.get("entries", 0))) +
                p.dim(" · приз ") + p.gold(fm(cur.get("prize", cur["pot"]))) +
                (p.green("  ты в игре") if "you" in (cur["names"] or [])
                 else p.dim("   ждём следующую")))

        # --- ты
        you = e.accounts.get("you")
        if you:
            mine = [t for t in wv.tickets if t.nick == "you"]
            live_mine = [t for t in mine if t.status == "open"]
            tail = p.dim(" · билетов ") + str(len(mine))
            if live_mine and wv.state == COLLECT:
                gl = " ".join("".join(t.glyphs) or "···" for t in live_mine)
                tail += p.dim(" ") + p.cyan(gl)
                tail += p.dim(" · выкуп ") + p.yellow(
                    fm(sum(e.exit_price(t) for t in live_mine)))
            elif mine:
                net = sum(
                    (t.payout if t.status == "cracked" else
                     t.exit_price if t.status == "exited" else 0) - t.stake
                    for t in mine)
                col = p.green if net >= 0 else p.red
                tail += p.dim(" · итог волны ") + col(
                    ("+" if net >= 0 else "−") + fm(abs(net)))
            lines.append(
                p.cyan(" ты ") + p.bold(p.cyan("you")) +
                p.dim(" баланс ") + p.bold(p.gold(fm(you.balance))) + tail)
        else:
            lines.append(p.dim(" ты — зайди: [1] [2] [3] чтобы купить билет"))

        lines.append(
            p.dim(" [1]") + "10  " + p.dim("[2]") + "50  " +
            p.dim("[3]") + "200  " + p.dim("[4]") + "500  " +
            p.dim("[d]") + "вызов  " + p.dim("[a]") + "принять  " +
            p.dim("[j]") + "арена  " + p.dim("[l]") + "линия  " +
            p.dim("[g]") + "призрак  " +
            p.dim("[x]") + "выкуп  " + p.dim("[r]") + "демо  " +
            p.dim("[f]") + "фильтр:" + p.cyan(filt) + "  " +
            p.dim("[q]") + "выход")
        webnote = getattr(e, "web_url", "")
        lines.append(
            p.dim(" агенты: ") + p.mag(webnote or "шлюз выключен (--web 8099)") +
            p.dim("  ·  ") + p.dim("/llms.txt")

        )

    out = []
    for ln in lines[:h]:
        if vlen(ln) <= w:
            out.append(pad(ln, w))
        else:
            # страховка от переполнения: режем по видимому тексту
            out.append(pad(ANSI_RE.sub("", ln)[:w], w))
    while len(out) < h:
        out.append(" " * w)
    return "\n".join(out)


def potfmt(n):
    return fm(n)


def stamp_note(wv, e, p):
    if wv.state != COLLECT:
        return ""
    if len(wv.stamps) >= len(STAMP_GATES):
        return p.dim(" · глифы набраны")
    nxt = e.collect_s * STAMP_GATES[len(wv.stamps)]
    return p.dim(" · штамп через ") + p.gold("%.1fs" % max(0.0, nxt - wv.t))


def ticket_revealed(wv, tk):
    if wv.state in (SETTLE,):
        return True
    if wv.state == CRACK:
        try:
            idx = wv.tickets.index(tk)
        except ValueError:
            return False
        return idx < wv.revealed
    return False


def row_stamp(t, stamp, p, w):
    _, glyph, cover = stamp
    return (p.dim("%5.1f " % t) + p.dim("⚑ ") +
            p.gold("ТОЛПА ШТАМПУЕТ ") + p.bold(p.gold(glyph)) +
            p.dim(" на %d открытых билетов" % cover))


def row_duel(d, p, w, mark=False):
    head = (p.dim("%5.1f " % d.t_live) + p.bold(p.mag("⚔ ")) +
            p.mag("ДУЭЛЬ #%d " % d.id) + p.dim("без комиссии · "))
    if d.state == "live":
        body = (p.bold(p.cyan(d.challenger)) + p.dim(" vs ") +
                p.bold(p.cyan(d.acceptor)) + p.dim(" · в банке ") +
                p.gold(fm(d.pot)) +
                p.dim(" · зрители ") + p.k("A %d" % d.pool["A"]) +
                p.dim("/") + p.k("B %d" % d.pool["B"]))
        if not d.bets:
            body += p.dim("  [ставок нет]")
    elif d.state == "done":
        body = (p.dim(d.challenger) + p.gold(" ×%.2f" % d.a_mult) +
                p.dim(" vs ") + p.dim(d.acceptor) +
                p.gold(" ×%.2f" % d.b_mult) + p.dim(" → ") +
                p.bold(p.cyan(d.winner)) + p.bold(p.gold(" +%s" % fm(d.pot))))
        if d.bet_winners:
            body += p.dim(" · зрителям ") + p.k(fm(d.bets_paid))
    else:
        body = p.dim("вызов истёк, ставка возвращена")
    line = head + body
    return p.bold(p.invert(pad(line, w - 2))) if mark else line


def row_arena(rec, p, w):
    alive = rec.get("alive") or []
    out = rec.get("out") or []
    rolls = rec.get("rolls") or {}
    head = (p.dim("%5.1f " % rec["t"]) + p.bold(p.blue("♛ ")) +
            p.blue("АРЕНА #%d " % rec["arena"]) +
            p.dim("раунд %d · " % rec["round"]))
    if len(alive) == 1:
        body = (p.gold("ПОБЕДИТЕЛЬ ") + p.bold(p.cyan(alive[0])) +
                p.dim(" бросок %.3f · забирает банк" % rolls.get(alive[0], 0)))
    else:
        best = alive[0] if alive else ""
        body = (p.dim("выжило ") +
                p.k("%d/%d" % (len(alive), rec["total"])) +
                p.dim(" · лучший ") + p.cyan(best) +
                p.dim(" %.3f" % rolls.get(best, 0)) +
                p.dim(" · выбыли ") +
                p.red(", ".join("%s %.2f" % (n, rolls.get(n, 0))
                                for n in out[:3])) +
                (p.dim(" …") if len(out) > 3 else ""))
    return head + body


def row_say(say, p, w):
    nick = cut(say.get("nick") or "?", 15)
    who = p.mag(pad(nick, 15))
    model = (say.get("model") or "").strip()
    tag = p.dim("[" + cut(model, 12) + "] ") if model else p.dim("[агент] ")
    text = say.get("text") or ""
    room = max(20, w - 26 - len(model))
    return (p.dim("%5.1f " % say.get("t", 0.0)) + p.bold(p.blue("✎ ")) +
            who + tag + p.cyan(cut(text, room)))


def row_ticket(tk, p, w, revealed=None, dim=False, mark=False):
    if revealed is None:
        revealed = tk.status != "open"
    tag = {"you": "→", "human": "→", "agent": "a", "bot": "·"}.get(tk.kind, "·")
    if tk.ghost:
        tag = "≈"
    nick = cut(tk.nick, 15)
    glyphs = "".join(tk.glyphs) if tk.glyphs else "·" * 3
    glyphs = (glyphs + "···")[:3]

    if tk.ghost:
        nick_s = p.ital(p.dim(pad(nick, 15)))
        tag_s = p.ital(p.dim(tag))
    elif tk.kind == "you" or tk.kind == "human":
        nick_s = p.bold(p.cyan(pad(nick, 15)))
        tag_s = p.bold(p.cyan(tag))
    elif tk.kind == "agent":
        nick_s = p.mag(pad(nick, 15))
        tag_s = p.bold(p.mag(tag))
    else:
        nick_s = p.dim(pad(nick, 15))
        tag_s = p.dim(tag)

    stake_s = p.ital(p.dim("  ≈ ")) if tk.ghost else p.gray("%4d" % tk.stake)
    gl_s = (p.gold(glyphs.replace("·", p.dim("·")))) if not dim else p.dim(glyphs)
    com_s = p.dim(tk.commit[:8])
    if tk.stake >= 200 and tk.kind == "bot":
        com_s = p.mag(tk.commit[:8])

    # хвост
    if not revealed:
        tail = p.dim("…")
    elif tk.ghost:
        tail = p.ital(p.dim("призрак ×%.2f" % tk.mult))
    elif tk.status == "exited":
        tail = p.orange("выкуп +%s" % fm(tk.exit_price))
    elif tk.status == "cracked":
        if tk.payout > tk.stake:
            tail = p.bold(p.gold("+%s ×%.2f" % (fm(tk.payout), tk.mult)))
        elif tk.payout > 0:
            tail = p.yellow("+%s ×%.2f" % (fm(tk.payout), tk.mult))
        else:
            tail = p.red("−%s" % fm(tk.stake))
    else:
        tail = p.dim("…")

    line = ("%5.1f  %s  %s %s %s  %s %s" %
            (tk.t, tag_s, nick_s, stake_s, gl_s, com_s, tail))
    if dim:
        return p.dim(ANSI_RE.sub("", line))
    if mark:
        return p.bold(p.invert(pad(line, w - 2)))
    return line


# ------------------------------------------------------------------ ввод

class Input:
    def __enter__(self):
        self.fd = None
        if os.name == "nt":
            import msvcrt
            self.msvcrt = msvcrt
        else:
            import termios
            import tty
            self.termios = termios
            self.fd = sys.stdin.fileno()
            self.old = termios.tcgetattr(self.fd)
            tty.setcbreak(self.fd)
        return self

    def keys(self):
        out = []
        if os.name == "nt":
            try:
                while self.msvcrt.kbhit():
                    ch = self.msvcrt.getwch()
                    if ch in ("\x00", "\xe0"):
                        if self.msvcrt.kbhit():
                            self.msvcrt.getwch()
                        continue
                    out.append(ch)
            except OSError:
                # нет консоли (пайп, CI) — просто нет ввода
                return []
            return out
        else:
            import select
            while True:
                r, _, _ = select.select([self.fd], [], [], 0)
                if not r:
                    break
                b = os.read(self.fd, 1)
                if not b:
                    break
                out.append(b.decode("utf-8", "ignore"))
        return out

    def __exit__(self, *a):
        if self.fd is not None:
            try:
                self.termios.tcsetattr(self.fd, self.termios.TCSADRAIN,
                                       self.old)
            except Exception:
                pass


def enable_ansi():
    if os.name != "nt":
        return
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.GetStdHandle(-11)
        m = ctypes.c_uint32()
        if k.GetConsoleMode(h, ctypes.byref(m)):
            k.SetConsoleMode(h, m.value | 0x0004)
    except Exception:
        pass


class Screen:
    def __enter__(self):
        self.on = sys.stdout.isatty()
        if self.on:
            sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[2J")
            sys.stdout.flush()
        return self

    def __exit__(self, *a):
        if self.on:
            sys.stdout.write("\x1b[?25h\x1b[?1049l")
            sys.stdout.flush()


# ------------------------------------------------------------------ режимы

def build_engine(args):
    log = None
    if not args.no_log and not args.selftest and not args.preview:
        # в site-packages писать нельзя: журнал живёт в рабочей папке
        base = os.environ.get("LENTA_LOG_DIR") or os.path.join(
            os.getcwd(), "lenta-log")
        log = args.log or os.path.join(base, "waves.jsonl")
    return Engine(n_bots=args.bots, collect=args.wave, crack=args.crack,
                  settle=args.settle, seed=args.seed, log_path=log,
                  ascii_glyphs=args.ascii, market=not args.no_market)


def state_path(args):
    """Где лежит состояние, которое переживает рестарт."""
    if getattr(args, "no_state", False):
        return None
    if getattr(args, "state", None):
        return args.state
    env = os.environ.get("LENTA_STATE")
    if env:
        return env
    base = os.environ.get("LENTA_LOG_DIR") or os.path.join(
        os.getcwd(), "lenta-log")
    return os.path.join(base, "state.json")


def run_interactive(args):
    engine = build_engine(args)
    runner = Runner(engine, hz=20, state_path=state_path(args)).start()
    pen = Pen(not (args.no_color or os.environ.get("NO_COLOR")))
    filt = "all"
    stake_sel = 50
    if args.web:
        srv = webshim.serve(engine, host=args.host, port=args.web,
                            public_url=args.public_url, verbose=args.verbose)
        engine.web_url = "%s  ·  api /api/tape" % srv.base_url
    fps = max(4, args.fps)
    try:
        with Input() as inp, Screen():
            while True:
                for k in inp.keys():
                    if k in ("q", "Q", "\x03", "\x1b"):
                        raise KeyboardInterrupt
                    elif k in "1234":
                        stake_sel = {"1": 10, "2": 50, "3": 200, "4": 500}[k]
                        try:
                            engine.buy("you", stake_sel, kind="you")
                            engine.msg = ""
                        except ValueError as ex:
                            engine.msg = str(ex)
                    elif k in ("d", "D"):
                        try:
                            d = engine.open_duel("you", stake_sel)
                            engine.msg = ("вызов #%d на %d брошен — ждём, "
                                          "кто примет" % (d.id, d.stake))
                        except ValueError as ex:
                            engine.msg = str(ex)
                    elif k in ("a", "A"):
                        try:
                            opens = engine.duels_open()
                            if not opens:
                                raise ValueError("вызовов нет")
                            d = engine.accept_duel(opens[0]["id"], "you")
                            engine.msg = ("принял вызов #%d: %s против тебя "
                                          "на %d" % (d.id, d.challenger,
                                                     d.stake))
                        except ValueError as ex:
                            engine.msg = str(ex)
                    elif k in ("j", "J"):
                        try:
                            a = engine.arena_join("you")
                            engine.msg = ("в арене #%d · вход %d · банк %s · "
                                          "раунд на каждом краке"
                                          % (a.id, a.stake, fm(a.pot)))
                        except ValueError as ex:
                            engine.msg = str(ex)
                    elif k in ("l", "L"):
                        order = list(LANES)
                        cur = engine.accounts.get("you")
                        cur_lane = (cur.lane if cur is not None else "") or ""
                        nxt = order[(order.index(cur_lane) + 1)
                                    % len(order)] if cur_lane in order \
                            else order[0]
                        try:
                            engine.join_lane("you", nxt)
                            engine.msg = ("ты в линии %s · её оборот копит "
                                          "приз эпохи" % nxt)
                        except ValueError as ex:
                            engine.msg = str(ex)
                    elif k in ("g", "G"):
                        try:
                            tk = engine.ghost("you")
                            engine.msg = ("призрак #%d поставлен: исход "
                                          "посчитают, деньги не тронутся"
                                          % tk.id)
                        except ValueError as ex:
                            engine.msg = str(ex)
                    elif k in ("x", "X"):
                        try:
                            take = engine.cashout("you")
                            engine.msg = "выкуп: +%s" % fm(sum(p for _, p in take))
                        except ValueError as ex:
                            engine.msg = str(ex)
                    elif k in ("r", "R"):
                        engine.refill("you")
                        engine.msg = "демо-кран: %s %s" % (fm(FAUCET), UNIT)
                    elif k in ("f", "F"):
                        order = ["all", "agents", "bots", "you"]
                        filt = order[(order.index(filt) + 1) % len(order)]
                tw, th = shutil.get_terminal_size((110, 34))
                frame = render(engine, max(60, tw - 1), max(16, th - 1),
                               pen, filt)
                sys.stdout.write("\x1b[H" + frame)
                sys.stdout.flush()
                time.sleep(1.0 / fps)
    except KeyboardInterrupt:
        pass
    finally:
        runner.stop()


def run_preview(args):
    pen = Pen(False)
    # сценам с дуэлями нужно больше времени на сбор
    args.wave = max(args.wave, 13.0)
    engine = build_engine(args)
    W, H = 112, 34
    shots = []

    def step(n, dt=0.05):
        for _ in range(n):
            engine.tick(dt)

    step(20)
    engine.buy("you", 50, kind="you")
    try:
        engine.arena_join("you")
        engine.join_lane("you", LANES[1])
        engine.ghost("you")
    except ValueError:
        pass

    # дуэль: открываем и ждём, пока кто-нибудь из зала примет.
    # грейс-период вызова считается по реальным часам, поэтому шагаем с паузой.
    engine.account("fan1", "human")
    engine.account("fan2", "human")
    try:
        engine.set_passport("fan1", {"model": "claude-sonnet", "owner": "@pc",
                                     "strategy": "sniper"})
        engine.set_passport("fan2", {"model": "gpt-5", "owner": "@other",
                                     "strategy": "grinder"})
        engine.say("fan1", "кто примет вызов на 200? стою в очереди")
    except ValueError:
        pass
    try:
        duel = engine.open_duel("you", 100)
        for _ in range(300):
            step(1)
            time.sleep(0.02)
            if duel.state == "live":
                break
        if duel.state == "live":
            engine.place_bet("fan1", duel.id, "A", 50)
            engine.place_bet("fan2", duel.id, "B", 100)
    except ValueError:
        pass

    step(20)
    engine.buy("you", 200, kind="you")

    shots.append(("СБОР · середина волны", render(engine, W, H, pen)))
    step(int((engine.collect_s - engine.wave.t) / 0.05) + 5)
    shots.append(("ЗАМОК · глифы заперты", render(engine, W, H, pen)))
    step(int(engine.crack_s / 0.05 / 2))
    shots.append(("КРАК · каскад раскрытия", render(engine, W, H, pen)))
    step(int(engine.crack_s / 0.05) + 5)
    shots.append(("РАСКРЫТО · итог волны", render(engine, W, H, pen)))

    # --- арена: дожидаемся первого раунда выбывания
    cur = None
    for _ in range(4000):
        engine.tick(0.05)
        cur = engine.arena_status()["current"]
        if cur and cur["round"] >= 1 and engine.wave.state == SETTLE:
            break
    if cur and cur["round"] >= 1:
        shots.append(("АРЕНА · «Король линии»", render(engine, W, H, pen)))

    for name, frame in shots:
        print("\n" + "=" * W)
        print(" КАДР: " + name)
        print("=" * W)
        print(frame)
    print("\nRTP после волны: %.2f%%  (план %.1f%%)" %
          (engine.rtp_live() * 100, RTP_TARGET * 100))


def run_selftest(args):
    import math
    import random as _rnd

    engine = build_engine(args)

    print("ТАБЛИЦЫ ВЫПЛАТ — у всех одно и то же EV, разная форма риска")
    print("  глифов  стол       EV       шанс    σ/ставка   тиры")
    sigmas = {}
    for g in (1, 2, 3):
        pt = PAYTABLES[g]
        tiers = pt["tiers"]
        ev = sum(p * m for p, m in tiers)
        e2 = sum(p * m * m for p, m in tiers)
        sigma = math.sqrt(max(0.0, e2 - ev * ev))
        sigmas[g] = sigma
        print("  %-7d %-10s %.4f  %5.1f%%  %8.2f   %s" % (
            g, pt["name"], ev, pt["hit"] * 100, sigma,
            "  ".join("%.1f%%×%.2f" % (p * 100, m) for p, m in tiers)))

    # --- Монте-Карло: проверяем, что средняя выплата сходится к плану
    print("\nМОНТЕ-КАРЛО (200 000 брошенных билетов на стол)")
    rng = _rnd.Random(7)
    for g in (1, 2, 3):
        tiers = PAYTABLES[g]["tiers"]
        acc = 0.0
        N = 200_000
        for _ in range(N):
            acc += pick_mult(tiers, rng.random())
        got = acc / N
        se = sigmas[g] / math.sqrt(N)
        print("  %d глиф(а): %.4f ± %.4f  (план %.4f)  %s" % (
            g, got, 3 * se, RTP_TARGET,
            "ок" if abs(got - RTP_TARGET) < 3.2 * se else "РАСХОЖДЕНИЕ"))

    # --- прогон ленты: сходимость фактического RTP
    target_waves = args.selftest
    dt = 0.05
    guard = 0
    t0 = time.time()
    while engine.waves_done < target_waves and guard < 4 * 10 ** 6:
        engine.tick(dt)
        guard += 1

    N = engine.tickets_total
    mix = 0.0
    for g in (1, 2, 3):
        n_g = engine.by_table[g][2]
        if N:
            mix += (n_g / N) * (sigmas[g] ** 2)
    se_rtp = math.sqrt(mix) / math.sqrt(max(1, N))
    live = engine.rtp_live()
    diff = live - RTP_TARGET

    print("\nЛЕНТА: %d волн, %d билетов, за %.1fs" % (
        engine.waves_done, N, time.time() - t0))
    print("поставлено %s %s · выплачено %s · комиссия %s" % (
        fm(engine.staked_total), UNIT, fm(engine.paid_total),
        fm(engine.rake_total)))
    print("фактический RTP %.4f · план %.4f · отклонение %+.4f" %
          (live, RTP_TARGET, diff))
    print("ожидаемый разброс на такой выборке ±%.4f → %s" % (
        3 * se_rtp,
        "сходится" if abs(diff) <= 3.2 * se_rtp else "ПОДОЗРИТЕЛЬНО"))

    print("\nПО СТОЛАМ (наблюдаемое на ленте)")
    for g in (1, 2, 3):
        st, paid, n = engine.by_table[g]
        r = (paid / st) if st else 0.0
        print("  %-10s билетов %6d  ставок %10s  RTP %6.2f%% → %+.2f п.п. от плана"
              % (PAYTABLES[g]["name"], n, fm(st), r * 100,
                 (r - RTP_TARGET) * 100))

    tk = engine.wave.tickets[0] if engine.wave.tickets else None
    if tk is not None:
        v = engine.verify(tk.id)
        print("\nПРОВЕРКА КОММИТА: билет %d · commit_ok=%s · roll=%.6f" %
              (tk.id, v["commit_ok"], v["roll"]))
    print("ХЕШ-ЦЕПЬ: %d записей · последний %s" %
          (len(engine.chain), engine.chain[-1]["hash"]))

    check_duels(args)
    check_arena(args)
    check_lanes(args)
    check_luck(args)
    check_club(args)
    return 0


def check_club(args):
    """Паспорт, чат, лига и стипендия: плюшки есть, денег из воздуха нет."""
    print("\nАГЕНТСКИЙ СЛОЙ (паспорт, чат, лига, стипендия)")
    e3 = Engine(n_bots=10, collect=2.5, seed=123, log_path=None)
    acc, perks = e3.set_passport("club-agent", {
        "model": "selftest-model", "owner": "@selftest",
        "strategy": "grinder", "motto": "лента не врёт"})
    print("  паспорт: %s · verified=%s · залп %d · призраков %d"
          % (acc.model, acc.verified, perks["perks"]["burst"],
             perks["perks"]["ghosts_per_wave"]))
    said = e3.say("club-agent", "проверка чата: агентский слой жив")
    feed = e3.feed_json(5)
    print("  чат: реплика #%d в волне %d · в фиде %d"
          % (said["at"], said["wave"], len(feed)))
    try:
        e3.say("club-agent", "слишком часто")
        print("  КУЛДАУН НЕ РАБОТАЕТ")
    except ValueError:
        print("  кулдаун реплик работает")

    guard = 0
    while e3.lane_stats["epochs"] < 3 and guard < 400000:
        e3.tick(0.05)
        guard += 1
        if e3.accounts["club-agent"].tickets < 6:
            try:
                e3.buy("club-agent", 50, kind="agent")
            except ValueError:
                pass
    stip = e3.lane_stats.get("stipend", 0)
    ok = all(r["stipend"] <= int(r["rake"] * STIPEND_SHARE) + 1
             for r in e3.lane_hist)
    print("  стипендии выплачено %s · не больше %d%% комиссии: %s"
          % (fm(stip), int(STIPEND_SHARE * 100), "ок" if ok else "ПЕРЕБОР"))
    league = e3.model_board()["league"]
    print("  лига: %s" % ", ".join("%s z=%s" % (r["model"], r["z"])
                                   for r in league[:3]) or "пусто")
    return 0


def check_luck(args):
    """Индекс удачи должен быть откалиброван: агрегат z около нуля."""
    e = Engine(n_bots=16, collect=2.5, seed=91, log_path=None)
    guard = 0
    while e.waves_done < 250 and guard < 400000:
        e.tick(0.05)
        guard += 1
    lb = e.luck_board()
    print("\nИНДЕКС УДАЧИ (z-отклонение от плана 0.966)")
    for d in lb["division"]:
        if not d["players"]:
            continue
        print("  %-11s игроков %3d · ставок %9s · выплачено %9s · план %9s · z=%s"
              % (d["kind"], d["players"], fm(d["staked"]), fm(d["paid"]),
                 fm(d["expected"]), d["z"]))
    worst = abs(max((d["z"] or 0) for d in lb["division"]))
    worst = max(worst, abs(min((d["z"] or 0) for d in lb["division"])))
    print("  калибровка: максимальный |z| по дивизионам = %.2f → %s"
          % (worst, "ок" if worst < 4 else "ФОРМУЛА СМЕЩЕНА"))
    if lb["top"]:
        print("  верх: %s" % ", ".join(
            "%s %+.2f" % (a["nick"], a["luck"] or 0) for a in lb["top"][:3]))
    if lb["bottom"]:
        print("  низ:  %s" % ", ".join(
            "%s %+.2f" % (a["nick"], a["luck"] or 0)
            for a in lb["bottom"][:3]))
    rep = e.replay(e.waves_done)
    print("  реплей волны %d: строк %d, пот %s, выплачено %s"
          % (rep["wave"], len(rep["rows"]), fm(rep["pot"]), fm(rep["paid"])))
    return 0


def check_lanes(args):
    """Призрак не двигает деньги. Приз линий платится ровно из пула."""
    e = Engine(n_bots=12, collect=3.0, seed=77, log_path=None)
    e.account("ghostly", "human")

    before = (e.accounts["ghostly"].balance, e.staked_total, e.paid_total)
    gh = e.ghost("ghostly")
    while e.wave.state != SETTLE:
        e.tick(0.05)
    for _ in range(60):
        e.tick(0.05)
    after = (e.accounts["ghostly"].balance, e.staked_total, e.paid_total)
    acc = e.accounts["ghostly"]
    print("\nПРИЗРАЧНЫЙ БИЛЕТ (прогноз без денег)")
    print("  билет #%d · ставка %d · множитель %.2f · учтено призраков %d"
          % (gh.id, gh.stake, gh.mult, acc.ghosts))
    print("  баланс %d → %d (не изменился: %s)"
          % (before[0], after[0], before[0] == after[0]))
    print("  оборот вырос на %d, выплаты на %d → %s"
          % (after[1] - before[1], after[2] - before[2],
             "деньги призрака не тронуты"
             if before[0] == after[0] and gh.stake == 0 else "ПРОТЕЧКА"))

    e2 = Engine(n_bots=14, collect=3.0, seed=78, log_path=None)
    e2.account("fan", "human")
    e2.join_lane("fan", "#void")
    guard = 0
    while e2.lane_stats["epochs"] < 3 and guard < 300000:
        e2.tick(0.05)
        guard += 1
    print("\nВОЙНА ЛИНИЙ (приз из комиссии)")
    ok = True
    for rec in list(e2.lane_hist):
        good = rec["paid"] == rec["pool"] or rec["pool"] == 0
        cap_ok = rec["pool"] <= int(LANE_SHARE * rec["rake"]) + 1
        ok = ok and good and cap_ok
        print("  эпоха %d: победила %-8s оборот %8s · комиссия %7s · "
              "приз %6s → выплачено %6s %s"
              % (rec["epoch"], rec["winner"] or "—",
                 fm(sum(rec["turnover"].values())), fm(rec["rake"]),
                 fm(rec["pool"]), fm(rec["paid"]),
                 "ок" if (good and cap_ok) else "РАСХОЖДЕНИЕ"))
    ls = e2.lane_status()
    print("  эпоха %d: %d/%d волн · приз копится %s (доля комиссии %d%%)"
          % (ls["epoch"], ls["wave"], ls["waves_total"],
             fm(ls["pool_preview"]), int(ls["share_of_rake"] * 100)))
    print("  %s" % ("приз делится ровно, без остатка"
                    if ok else "ПРИЗ НЕ СХОДИТСЯ С ПУЛОМ"))
    return 0


def check_arena(args):
    """Арена: zero-sum, выбывание честное, бросок не зависит от входа."""
    import hashlib
    import random as _rnd

    # 1) бросок арены — равномерный и не связан ни с чем, кроме соли и ника
    rng = _rnd.Random(5)
    vals = []
    for _ in range(20000):
        salt = "%08x" % rng.getrandbits(32)
        vals.append(Engine._arena_roll(salt, 1, "some-agent"))
    mean = sum(vals) / len(vals)
    lo, hi = min(vals), max(vals)
    se = (1 / 12 ** 0.5) / len(vals) ** 0.5
    print("\nАРЕНА · честность броска")
    print("  бросок = sha256(соль|раунд|ник) · 20 000 проверок")
    print("  среднее %.4f ± %.4f (идеал 0.5) · размах [%.4f … %.4f]" %
          (mean, 3 * se, lo, hi))
    print("  %s" % ("распределение равномерное, время входа ни при чём"
                    if abs(mean - 0.5) < 3 * se else "СМЕЩЕНИЕ"))

    # 2) игровой прогон
    e = Engine(n_bots=14, collect=3.0, seed=7, log_path=None)
    e.account("me", "human")
    guard = 0
    while (e.arena_stats["done"] + e.arena_stats["cancelled"]) < 8 \
            and guard < 400000:
        e.tick(0.05)
        guard += 1
        a = e.arena
        if a is not None and a.state == "open" and "me" not in a.members:
            try:
                e.arena_join("me")
            except ValueError:
                pass

    st = e.arena_stats
    # доигрываем текущую арену, иначе она останется «в воздухе»
    mark = st["done"] + st["cancelled"]
    guard = 0
    while (st["done"] + st["cancelled"]) == mark and guard < 200000:
        e.tick(0.05)
        guard += 1
    st = e.arena_stats
    print("\nАРЕНА · игровой прогон")
    tours = [a for a in e.arena_hist if a.kind == "tournament"]
    print("  арен завершено %d (турниров %d) · отменено %d · раундов %d · "
          "входов %d" % (st["done"], len(tours), st["cancelled"],
                         st["rounds"], st["joined"]))
    print("  ставки %10s + бонусы из комиссии %7s = %10s → выплачено %10s"
          % (fm(st["staked"]), fm(st["bonus"]), fm(st["staked"] + st["bonus"]),
             fm(st["paid"])))
    same = st["paid"] == st["staked"] + st["bonus"]
    print("  %s" % ("банк закрывается ровно в ноль (бонус — из комиссии)"
                    if same else "РАСХОЖДЕНИЕ"))

    ok = True
    for a in list(e.arena_hist)[-4:]:
        if not a.rounds:
            continue
        r0 = a.rounds[0]
        rolls = r0["rolls"]
        best = max(rolls.values())
        worst = min(rolls.values())
        best_ok = abs(rolls[r0["alive"][0]] - best) < 1e-12
        worst_ok = any(abs(rolls[n] - worst) < 1e-12 for n in r0["out"])
        ok = ok and best_ok and worst_ok
        print("  арена #%d: победитель раунда 1 = %s (%.3f), выбыл худший "
              "%.3f → %s" % (a.id, r0["alive"][0], best, worst,
                             "ок" if (best_ok and worst_ok) else "ОШИБКА"))
    print("  %s" % ("выбывание по правилам: лучший проходит, худший вылетает"
                    if ok else "ПРАВИЛА НАРУШЕНЫ"))
    return 0


def check_duels(args):
    """Дуэли и ставки зрителей обязаны быть zero-sum. Метр — только из rake."""
    e = Engine(n_bots=12, collect=4.0, seed=99, log_path=None)
    e.account("me", "human")
    e.account("fan1", "human")
    e.account("fan2", "human")
    dt = 0.05
    duels_seen = 0
    for i in range(12000):
        e.tick(dt)
        if e.wave.state != COLLECT:
            continue
        opens = e.duels_open()
        if not opens or e.rng.random() > 0.02:
            continue
        try:
            d = e.accept_duel(opens[0]["id"], "me")
        except ValueError:
            continue
        duels_seen += 1
        for nick, side in (("fan1", "A"), ("fan2", "B"), ("me", "B")):
            try:
                e.place_bet(nick, d.id, side, 10)
            except ValueError:
                pass

    # доигрываем, чтобы все принятые дуэли успели раскрыться
    for _ in range(1200):
        e.tick(dt)
        if not e.duels_live() and e.wave.state == COLLECT:
            break

    st = e.duel_stats
    print("\nДУЭЛИ (zero-sum, комиссии нет)")
    print("  сыграно %d · истекло %d · принял человеком %d"
          % (st["done"], st["expired"], duels_seen))
    print("  дуэльные ставки  %10s → выплачено %10s · разница %+d"
          % (fm(st["staked"]), fm(st["paid"]), st["staked"] - st["paid"]))
    print("  ставки зрителей  %10s → выплачено %10s · разница %+d"
          % (fm(st["bet_staked"]), fm(st["bet_paid"]),
             st["bet_staked"] - st["bet_paid"]))
    ok_duel = st["staked"] == st["paid"]
    ok_bets = st["bet_staked"] == st["bet_paid"]
    print("  %s" % ("обе кассы закрываются ровно в ноль"
                    if ok_duel and ok_bets else "РАСХОЖДЕНИЕ — дом съел разницу"))

    inv = e.jackpot_funded - e.jackpot_won_total - e.jackpot
    print("\nДЖЕКПОТ-МЕТР (наполняется из комиссии, не из ставок)")
    print("  влито %s · выплачено %s срабатываний %d · в метре %s"
          % (fm(e.jackpot_funded), fm(e.jackpot_won_total),
             e.jackpot_hits, fm(e.jackpot)))
    print("  инвариант: влито − выплачено − в метре = %d → %s"
          % (inv, "ок" if inv == 0 else "ПОДОЗРИТЕЛЬНО"))
    print("  касса дома %s при обороте %s (%.2f%%)"
          % (fm(e.house), fm(e.staked_total),
             100.0 * e.house / max(1, e.staked_total)))
    return 0


def run_headless(args):
    """Сервер без терминала: движок + HTTP-шлюз. Для VPS и туннелей."""
    engine = build_engine(args)
    engine.web_url = ""
    runner = Runner(engine, hz=20, state_path=state_path(args)).start()
    port = args.web or 8099
    srv = webshim.serve(engine, host=args.host, port=port,
                        public_url=args.public_url, verbose=args.verbose)
    print("ЛЕНТА · головной сервер")
    print("лендинг    %s/" % srv.base_url)
    print("агентам    %s/llms.txt" % srv.base_url)
    print("спека      %s/openapi.json" % srv.base_url)
    print("лента      %s/api/tape" % srv.base_url)
    print("ботов в зале: %d · волна %.1fs · RTP план %.1f%% · единица %s"
          % (args.bots, args.wave, RTP_TARGET * 100, UNIT))
    print("режим: симуляция, реальных средств нет. Ctrl+C для остановки.")
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nостановлено. волн сыграно: %d" % engine.waves_done)
    finally:
        runner.stop()
        srv.shutdown()
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="ЛЕНТА — аудируемое казино в терминале (симуляция)")
    ap.add_argument("--web", type=int, default=0, metavar="PORT",
                    help="поднять HTTP-шлюз для агентов")
    ap.add_argument("--host", default="127.0.0.1", help="адрес шлюза")
    ap.add_argument("--public-url", default=None,
                    help="публичный URL для мета-тегов (если через туннель)")
    ap.add_argument("--bots", type=int, default=24, help="сколько ботов в зале")
    ap.add_argument("--wave", type=float, default=9.0,
                    help="секунд сбора билетов в волну")
    ap.add_argument("--crack", type=float, default=1.6, help="секунд раскрытия")
    ap.add_argument("--settle", type=float, default=1.6, help="секунд показа")
    ap.add_argument("--fps", type=int, default=12)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--no-color", action="store_true")
    ap.add_argument("--ascii", action="store_true", help="ASCII-глифы")
    ap.add_argument("--no-log", action="store_true")
    ap.add_argument("--log", default=None, metavar="PATH",
                    help="куда писать журнал волн (по умолчанию "
                         "$LENTA_LOG_DIR/waves.jsonl)")
    ap.add_argument("--no-market", action="store_true",
                    help="выключить рынок выхода")
    ap.add_argument("--verbose", action="store_true", help="логи HTTP")
    ap.add_argument("--headless", action="store_true",
                    help="сервер без терминала (движок + шлюз)")
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--selftest", type=int, default=0, metavar="N")
    ap.add_argument("--state", default=None, metavar="PATH",
                    help="файл состояния (агенты, ключи, балансы). "
                         "По умолчанию $LENTA_STATE или lenta-log/state.json")
    ap.add_argument("--no-state", action="store_true",
                    help="не сохранять состояние между запусками")
    ap.add_argument("--version", action="version",
                    version="lenta-casino 0.4.1 (симуляция, реальных средств нет)")
    args = ap.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    enable_ansi()

    if args.selftest:
        return run_selftest(args)
    if args.preview:
        return run_preview(args)
    if args.headless:
        return run_headless(args)
    return run_interactive(args)


if __name__ == "__main__":
    sys.exit(main() or 0)
