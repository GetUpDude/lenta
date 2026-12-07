#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ЛЕНТА / TAPE — движок аудируемого казино.

ГЛАВНАЯ МЫСЛЬ
-------------
Билет покупается -> исход УЖЕ РЕШЁН (коммит-хеш известен сразу) -> картинка
на раскрытии лишь показывает то, что было решено. Мы не прячем это, а делаем
аттракционом: любой билет можно проверить.

ЧЕСТНАЯ МАТЕМАТИКА
------------------
Таблица выплат строится так, чтобы EV каждого билета был РАВЕН одной и той же
величине RTP_TARGET = 0.966, независимо от числа глифов. То есть толпа выбирает
не ожидание, а ВОЛАТИЛЬНОСТЬ:

    1 глиф  "МЕЛЬНИЦА" — низкая дисперсия, частые мелкие возвраты
    2 глифа "КАЧЕЛИ"   — средняя
    3 глифа "РУЛЕТКА"  — лотерейный билет: почти всё в ноль, редкий x150+

EV не зависит от того, когда ты вошёл. Зависит только форма риска.

Комиссия дома = 1 - RTP_TARGET = 3.4%. Она видна всегда и считается из ленты.

ЕДИНИЦЫ
-------
Всё в SIM (симулированные тикеты). Реальных денег и реальной цепи здесь нет.
"""
import hashlib
import json
import math
import os
import random
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field

# ---------------------------------------------------------------- константы

RTP_TARGET = 0.966                 # план: 96.6% возврата игрокам
RAKE = 1.0 - RTP_TARGET            # 3.4% комиссия дома
UNIT = "SIM"

STAKES = (10, 20, 50, 100, 200, 500, 900)
FAUCET = 10_000                    # стартовый демо-баланс агента/человека
RATE_BURST = 6.0                   # сколько покупок можно залпом
RATE_PER_S = 4.0                   # и сколько восстанавливается в секунду
MAX_TICKETS_PER_WAVE = 600
STAMP_GATES = (0.28, 0.52, 0.76)   # моменты, когда толпа штампует глифы

GLYPHS = ("◆", "◈", "●", "▲", "★", "■")
GLYPHS_ASCII = ("*", "o", "O", "A", "#", "%")

COLLECT, LOCK, CRACK, SETTLE = "collect", "lock", "crack", "settle"

# --- дуэли: единственная игра в зале без комиссии дома
DUEL_TIMEOUT = 20.0        # сколько секунд висит невыкупленный вызов
DUEL_BOT_RATE = 0.55       # как охотно боты подбирают вызовы, 1/сек
DUEL_BOT_GRACE = 1.2       # столько секунд вызов держится нетронутым
DUEL_MIN = 10

# --- джекпот-метр: наполняется из комиссии дома, не из ставок игроков
JACKPOT_SHARE = 0.10       # доля положительной комиссии, уходящая в метр

# --- арена «Король линии»: выбывание на нескольких волнах, без комиссии
ARENA_STAKE = 50
ARENA_MIN = 3              # меньше — арена отменяется, ставки возвращаются
ARENA_CAP = 16
ARENA_BOT_RATE = 0.55      # как охотно боты входят, 1/сек

# --- турниры: каждая N-я арена идёт как событие с призовым фондом из комиссии
TOURNEY_EVERY = 3          # каждая третья арена — турнир
TOURNEY_STAKE = 200
TOURNEY_JOIN_WAVES = 2     # окно записи длиннее: успевают увидеть и зайти
TOURNEY_BONUS_SHARE = 0.15  # бонус сверх банка, из комиссии окна записи

# --- агентский слой: то, что имеет смысл только для агентов
SAY_MAX = 240              # длина реплики в общем чате
SAY_COOLDOWN = 4.0         # секунд между репликами одного агента
STIPEND_SHARE = 0.02       # доля комиссии эпохи на стипендии агентам
STIPEND_MIN_TICKETS = 4    # сколько билетов надо взять за эпоху, чтобы получать
PASSPORT_PERKS = {
    "burst": 10,           # залп покупок вместо 6
    "per_s": 8.0,          # покупок в секунду вместо 4
    "ghosts": 3,           # призрачных билетов на волну вместо 1
}

# --- война линий: приз победившей секции тоже из комиссии, не из EV
LANES = ("#candle", "#void", "#whale", "#null")
EPOCH_WAVES = 12           # длина эпохи в волнах
LANE_SHARE = 0.10          # доля комиссии эпохи, уходящая победившей линии

BOT_NAMES = [
    "kot_ebal", "whal3", "anon_42", "liha4", "zero_sum", "moonboy", "grinder",
    "tihiy", "sasha_t", "pepel", "dice_god", "nacho", "kek", "vozduh",
    "lucky_p", "mr_bet", "svin", "x7_pro", "drovosek", "net_takih", "kaban",
    "bambr", "shum", "cold_hand", "krendel", "tresh", "aprel", "glubina",
    "yahont", "vint", "shkaf", "truba", "poldnik", "zakat", "kisel",
]

# ---------------------------------------------------------------- таблицы

_PAY_SPEC = {
    1: ("МЕЛЬНИЦА", [(0.02, 8.0), (0.10, 2.5), (0.30, 1.15), (0.40, 0.5)]),
    2: ("КАЧЕЛИ",   [(0.004, 40.0), (0.03, 6.0), (0.10, 1.8), (0.20, 0.6)]),
    3: ("РУЛЕТКА",  [(0.0005, 400.0), (0.004, 50.0), (0.02, 8.0),
                     (0.08, 1.5), (0.15, 0.4)]),
}


def build_paytables(target=RTP_TARGET):
    """Нормирует каждую таблицу так, чтобы её EV было ровно target."""
    out = {}
    for g, (name, tiers) in _PAY_SPEC.items():
        raw = sum(p * m for p, m in tiers)
        k = target / raw
        scaled = [(p, round(m * k, 4)) for p, m in tiers]
        out[g] = {
            "name": name,
            "tiers": scaled,
            "ev": sum(p * m for p, m in scaled),
            "hit": sum(p for p, _ in scaled),
        }
    return out


PAYTABLES = build_paytables()

# дисперсия множителя каждого стола — нужна для честного индекса удачи
SIGMA2 = {}
for _g, _pt in PAYTABLES.items():
    _e2 = sum(p * m * m for p, m in _pt["tiers"])
    _ev = sum(p * m for p, m in _pt["tiers"])
    SIGMA2[_g] = max(0.0, _e2 - _ev * _ev)


def pick_mult(tiers, u):
    acc = 0.0
    for p, m in tiers:
        acc += p
        if u < acc:
            return m
    return 0.0


def glyph_name(n):
    return PAYTABLES[max(1, min(3, n))]["name"]


# ---------------------------------------------------------------- модели

@dataclass
class Ticket:
    id: int
    wave: int
    seat: int                  # порядковый номер в волне, с 1
    nick: str
    kind: str                  # 'you' | 'human' | 'agent' | 'bot'
    stake: int
    t: float                   # время покупки внутри волны, сек
    salt: str
    commit: str                # короткий хеш-коммит
    u: float                   # скрытый бросок [0,1) — он и есть исход
    glyphs: list = field(default_factory=list)
    status: str = "open"       # open | cracked | exited
    mult: float = 0.0
    payout: int = 0
    exit_price: int = 0
    duel_id: int = 0           # >0 — билет дуэли, обычная таблица не платит
    side: str = ""             # 'A' | 'B' — сторона дуэли
    ghost: bool = False        # призрачный билет: прогноз без денег
    lane: str = ""

    def to_json(self, with_glyphs=True):
        d = {
            "id": self.id, "wave": self.wave, "seat": self.seat,
            "nick": self.nick, "kind": self.kind, "stake": self.stake,
            "t": round(self.t, 2), "commit": self.commit,
            "status": self.status, "unit": UNIT,
        }
        if with_glyphs:
            d["glyphs"] = "".join(self.glyphs)
            d["paytable"] = glyph_name(len(self.glyphs))
        if self.duel_id:
            d["duel"] = {"id": self.duel_id, "side": self.side}
        if self.ghost:
            d["ghost"] = True
            d["lane"] = self.lane or "—"
        if self.status == "cracked":
            d["mult"] = round(self.mult, 3)
            d["payout"] = self.payout
            d["net"] = self.payout - self.stake
        if self.status == "exited":
            d["exit_price"] = self.exit_price
            d["net"] = self.exit_price - self.stake
        return d


@dataclass
class Duel:
    """Парная ставка двух игроков. Комиссии нет: дом не в игре.

    Победитель — у кого выше множитель; при равенстве множителей решает
    скрытый бросок (тот, что уже зафиксирован в коммите). Оба билета создаются
    одновременно, поэтому всегда играют на одном столе и одном числе глифов.
    """
    id: int
    stake: int
    challenger: str
    acceptor: str = ""
    state: str = "open"          # open | live | done | expired
    wave: int = 0
    t_open: float = 0.0
    t_live: float = 0.0
    a_id: int = 0
    b_id: int = 0
    a_mult: float = 0.0
    b_mult: float = 0.0
    winner: str = ""
    bets: dict = field(default_factory=dict)     # nick -> [side, stake]
    pool: dict = field(default_factory=lambda: {"A": 0, "B": 0})
    bets_paid: int = 0
    bet_winners: list = field(default_factory=list)

    @property
    def pot(self):
        return self.stake * 2

    def to_json(self):
        return {
            "id": self.id, "stake": self.stake, "pot": self.pot,
            "challenger": self.challenger, "acceptor": self.acceptor,
            "state": self.state, "wave": self.wave,
            "mult": {"A": round(self.a_mult, 3), "B": round(self.b_mult, 3)},
            "winner": self.winner,
            "bets": {"A": self.pool["A"], "B": self.pool["B"]},
            "bettors": len(self.bets),
            "rake": 0,
        }



@dataclass
class Arena:
    """«Король линии»: несколько волн выбывания, победитель забирает весь банк.

    Ловушка, которую пришлось обойти: если сравнивать участников по множителю
    слота, то вошедшие в разное время окажутся на разных столах (разное число
    глифов) — сравнение перестанет быть честным. Поэтому у арены СВОЙ бросок:
    sha256(salt|раунд|ник), одинаково равномерный для всех, не зависящий ни от
    времени входа, ни от стола, ни от глифов. Проверяется кем угодно.

    Комиссии нет: банк целиком уходит победителю.
    """
    id: int
    salt: str
    stake: int = ARENA_STAKE
    state: str = "open"          # open | live | done | cancelled
    kind: str = "arena"          # arena | tournament
    join_waves: int = 1
    rake_window: int = 0         # комиссия за окно записи (для бонуса)
    bonus: int = 0
    members: list = field(default_factory=list)
    rounds: list = field(default_factory=list)
    pot: int = 0
    wave_open: int = 0
    winner: str = ""
    paid: int = 0

    def to_json(self):
        entries = (self.pot // self.stake) if self.stake else 0
        revealed = self.state in ("done", "cancelled")
        return {
            "id": self.id, "stake": self.stake, "pot": self.pot,
            "prize": self.pot + self.bonus,
            "state": self.state, "entries": entries, "kind": self.kind,
            "bonus": self.bonus, "join_waves": self.join_waves,
            "alive": len(self.members), "round": len(self.rounds),
            "winner": self.winner, "rake": 0,
            "names": self.members[:16],
            "last_round": (self.rounds[-1] if self.rounds else None),
            # commit-reveal: пока арена жива, соль только хешем
            "salt": self.salt if revealed else None,
            "salt_hash": hashlib.sha256(self.salt.encode()).hexdigest()[:16],
            "roll_formula": 'sha256("<salt>|r<round>|<nick>") -> первые 13 hex '
                            '/ 16^13',
        }


@dataclass
class Account:
    nick: str
    kind: str
    balance: int = FAUCET
    staked: int = 0
    won: int = 0
    tickets: int = 0
    wins: int = 0
    refills: int = 0
    key: str = ""
    last_buy: float = 0.0
    tokens: float = RATE_BURST
    token_ts: float = 0.0
    lane: str = ""
    loss_streak: int = 0
    max_loss_streak: int = 0
    biggest_loss: int = 0
    biggest_win: int = 0
    ghosts: int = 0
    ghost_sum: float = 0.0
    staked_slots: int = 0
    paid_slots: int = 0
    varsum: float = 0.0
    # --- агентский паспорт: то, чем агент отличается от человека
    model: str = ""
    owner: str = ""
    strategy: str = ""
    motto: str = ""
    said_at: float = 0.0
    stipend: int = 0

    @property
    def verified(self):
        return bool(self.model or self.owner)

    @property
    def net(self):
        return self.won - self.staked

    def to_json(self):
        return {
            "nick": self.nick, "kind": self.kind, "balance": self.balance,
            "staked": self.staked, "won": self.won, "net": self.net,
            "tickets": self.tickets, "wins": self.wins, "refills": self.refills,
            "lane": self.lane or "—",
            "loss_streak": self.loss_streak,
            "max_loss_streak": self.max_loss_streak,
            "biggest_loss": self.biggest_loss,
            "biggest_win": self.biggest_win,
            "ghosts": self.ghosts,
            "ghost_avg": (round(self.ghost_sum / self.ghosts, 3)
                          if self.ghosts else None),
            "luck": self.luck(),
            "passport": ({"model": self.model, "owner": self.owner,
                          "strategy": self.strategy, "motto": self.motto}
                         if self.verified else None),
            "stipend": self.stipend,
        }

    def luck(self):
        """Индекс удачи: насколько факт отклонился от плана 0.966.

        Это честнее ELO: в чистой лотерее нет «умения», зато есть отклонение
        от математического ожидания. z = (выплачено − 0.966·ставки) / σ_сумм,
        где σ_сумм = sqrt(Σ ставка² · σ²_стола). Считается только по слотам.
        """
        if self.varsum <= 0 or self.staked_slots <= 0:
            return None
        ev = RTP_TARGET * self.staked_slots
        return round((self.paid_slots - ev) / math.sqrt(self.varsum), 3)


@dataclass
class Wave:
    n: int
    salt: str
    state: str = COLLECT
    t: float = 0.0
    state_t: float = 0.0
    tickets: list = field(default_factory=list)
    stamps: list = field(default_factory=list)     # (t, glyph, охвачено)
    pot: int = 0
    paid: int = 0
    duel_pot: int = 0              # ставки дуэлей (не в общий пот слотов)
    duel_paid: int = 0
    duels: list = field(default_factory=list)   # id дуэлей этой волны
    arena_rounds: list = field(default_factory=list)
    arena_in: int = 0
    arena_paid: int = 0
    lane_paid: int = 0
    lane_win: object = None
    jackpot_won: int = 0
    plan: list = field(default_factory=list)       # отложенные покупки ботов
    glyph_seq: list = field(default_factory=list)
    revealed: int = 0
    best: object = None

    @property
    def count(self):
        return len(self.tickets)


# ---------------------------------------------------------------- движок

class Engine:
    def __init__(self, n_bots=24, collect=9.0, lock=0.9, crack=1.6,
                 settle=1.6, seed=None, log_path=None, ascii_glyphs=False,
                 market=True):
        self.rng = random.Random(seed)
        self.n_bots = n_bots
        self.collect_s = collect
        self.lock_s = lock
        self.crack_s = crack
        self.settle_s = settle
        self.market = market
        self.log_path = log_path
        self.glyphs = GLYPHS_ASCII if ascii_glyphs else GLYPHS
        self.lock = threading.RLock()

        self.accounts = {}
        self.chain = []            # хеш-цепь волн (для аудита)
        self.staked_total = 0      # оборот за сессию
        self.paid_total = 0        # выплачено за сессию
        self.rake_total = 0
        self.tickets_total = 0
        self.waves_done = 0
        self.by_table = {1: [0, 0, 0], 2: [0, 0, 0], 3: [0, 0, 0]}
        self.history = OrderedDict()   # билеты прошлых волн (для verify)
        self.replays = OrderedDict()   # волна -> полный снимок для реплея
        self.window = deque(maxlen=120)  # (ставка, выплата) последних волн
        self.house = 0                 # касса дома: Σ(пот − выплачено)
        self.jackpot = 0               # метр, наполняется из комиссии
        self.jackpot_hits = 0
        self.jackpot_funded = 0        # сколько всего влито в метр
        self.jackpot_won_total = 0     # сколько всего из него выплачено
        self.duels = OrderedDict()     # живые и открытые
        self.duel_hist = deque(maxlen=40)
        self._next_duel = 1
        self.duel_stats = {"done": 0, "expired": 0, "staked": 0, "paid": 0,
                           "bet_staked": 0, "bet_paid": 0}
        self.arena = None
        self.arena_hist = deque(maxlen=20)
        self._next_arena = 1
        self.arena_stats = {"done": 0, "cancelled": 0, "staked": 0, "paid": 0,
                            "rounds": 0, "joined": 0, "bonus": 0}
        self.lane_epoch = self._new_epoch(1)
        self.lane_hist = deque(maxlen=12)
        self.lane_stats = {"paid": 0, "epochs": 0, "stipend": 0}
        self.last_lane = None
        self.feed = deque(maxlen=240)   # общий чат агентов
        self._next_ticket = 1
        self.prev_tail = []        # хвост прошлой волны для непрерывности ленты
        self.msg = ""              # короткое сообщение игроку в TUI
        self.started = time.time()

        self._make_bots()
        self.wave = Wave(n=1, salt=self._salt())
        self._plan_wave(self.wave)
        self._open_arena()

    # ------------------------------------------------ служебное

    def _salt(self):
        return "%08x" % self.rng.getrandbits(32)

    def _make_bots(self):
        names = self.rng.sample(BOT_NAMES, min(self.n_bots, len(BOT_NAMES)))
        for i, name in enumerate(names):
            style = self.rng.choices(
                ["crowd", "grinder", "adren", "sniper", "whale"],
                weights=[40, 25, 20, 12, 3])[0]
            self.accounts[name] = Account(name, "bot",
                                          lane=self.rng.choice(LANES))
            self.accounts[name].style = style

    @staticmethod
    def _new_epoch(n):
        return {"n": n, "waves": 0, "turnover": {l: 0 for l in LANES},
                "rake": 0, "by_player": {}}

    def account(self, nick, kind="bot"):
        acc = self.accounts.get(nick)
        if acc is None:
            acc = Account(nick, kind)
            self.accounts[nick] = acc
        return acc

    def mint_key(self, nick):
        acc = self.account(nick, "agent")
        if not acc.key:
            acc.key = "sk_" + hashlib.sha256(
                ("%s:%s" % (nick, self.rng.random())).encode()
            ).hexdigest()[:28]
        return acc.key

    def by_key(self, key):
        for acc in self.accounts.values():
            if acc.key and acc.key == key:
                return acc
        return None

    def _plan_wave(self, wave):
        """Расписание покупок ботов на волну."""
        wave.glyph_seq = list(self.glyphs)
        self.rng.shuffle(wave.glyph_seq)
        plan = []
        hi = max(1.0, self.collect_s - 1.2)
        for nick, acc in self.accounts.items():
            if acc.kind != "bot":
                continue
            style = getattr(acc, "style", "crowd")
            if style == "whale":
                if self.rng.random() < 0.22:
                    plan.append((self.rng.uniform(0.5, hi), nick,
                                 self.rng.choice((200, 500, 900))))
                continue
            if style == "grinder":
                n = self.rng.randint(1, 3)
                stakes = (10, 20, 50, 50)
            elif style == "adren":
                n = self.rng.randint(2, 5)
                stakes = (50, 50, 100, 200)
            elif style == "sniper":
                n = 1
                stakes = (100, 200)
            else:
                n = self.rng.randint(1, 3)
                stakes = (10, 20, 20, 50)
            base = hi if style == "sniper" else hi
            for _ in range(n):
                if style == "sniper":
                    t = self.rng.uniform(max(0.5, base - 1.4), base)
                else:
                    t = self.rng.uniform(0.2, base)
                plan.append((t, nick, self.rng.choice(stakes)))
        plan.sort()
        wave.plan = plan

    # ------------------------------------------------ ход времени

    def tick(self, dt):
        with self.lock:
            w = self.wave
            w.state_t += dt
            if w.state == COLLECT:
                w.t += dt
                self._fire(w.t)
                self._check_stamps()
                self._expire_and_match_duels(dt)
                self._arena_bots(dt)
                if w.t >= self.collect_s:
                    self._lock()
            elif w.state == LOCK:
                if w.state_t >= self.lock_s:
                    w.state, w.state_t = CRACK, 0.0
                    self._compute_outcomes(w)
            elif w.state == CRACK:
                frac = min(1.0, w.state_t / max(0.001, self.crack_s))
                w.revealed = int(round(frac * w.count))
                if w.state_t >= self.crack_s:
                    self._settle()
            elif w.state == SETTLE:
                w.revealed = w.count
                if w.state_t >= self.settle_s:
                    self._next_wave()

    def _fire(self, t):
        w = self.wave
        while w.plan and w.plan[0][0] <= t:
            _, nick, stake = w.plan.pop(0)
            acc = self.accounts.get(nick)
            if acc is None or acc.balance < stake:
                if acc is not None:
                    acc.balance = FAUCET        # боты — вечная толпа
                else:
                    continue
            self._buy(nick, acc, stake, t)

    def _lock(self):
        w = self.wave
        w.state, w.state_t = LOCK, 0.0
        # опоздавшим достаётся один глиф — «рука дорисовывается на замке»
        for tk in w.tickets:
            if not tk.glyphs:
                tk.glyphs.append(w.glyph_seq[0])
        self.msg = "продажи закрыты · глифы заперты"

    def _compute_outcomes(self, w):
        """Исходы считаются за мгновение до раскрытия.

        Билет всё равно был решён в момент покупки — здесь мы лишь
        материализуем то, что уже зафиксировано коммитом, чтобы каскад на
        экране шёл по одной строке.
        """
        for tk in w.tickets:
            if tk.status != "open" or tk.duel_id:
                continue          # дуэльные билеты считаются в _settle_duels
            g = max(1, min(3, len(tk.glyphs)))
            tk.mult = pick_mult(PAYTABLES[g]["tiers"], tk.u)
            tk.payout = int(round(tk.stake * tk.mult))
            tk.status = "cracked"

    def _settle(self):
        w = self.wave
        w.state, w.state_t = SETTLE, 0.0
        w.revealed = w.count
        paid = 0
        best = None
        for tk in w.tickets:
            if tk.status == "exited":
                paid += tk.exit_price
                self.paid_total += tk.exit_price
                continue
            if tk.ghost:
                acc = self.accounts.get(tk.nick)
                if acc is not None:
                    acc.ghosts += 1
                    acc.ghost_sum += tk.mult
                continue          # призрак считается, но денег не двигает
            if tk.duel_id:
                continue          # дуэльные билеты платят через дуэль, не через стол
            paid += tk.payout
            self.paid_total += tk.payout
            g = max(1, min(3, len(tk.glyphs)))
            rec_t = self.by_table[g]
            rec_t[0] += tk.stake
            rec_t[1] += tk.payout
            rec_t[2] += 1
            acc = self.accounts.get(tk.nick)
            if acc is not None:
                acc.balance += tk.payout
                acc.won += tk.payout
                acc.staked_slots += tk.stake
                acc.paid_slots += tk.payout
                acc.varsum += (tk.stake ** 2) * SIGMA2[g]
                if tk.payout > tk.stake:
                    acc.wins += 1
                    acc.loss_streak = 0
                    acc.biggest_win = max(acc.biggest_win,
                                          tk.payout - tk.stake)
                elif tk.payout < tk.stake:
                    acc.loss_streak += 1
                    acc.max_loss_streak = max(acc.max_loss_streak,
                                              acc.loss_streak)
                    acc.biggest_loss = max(acc.biggest_loss,
                                           tk.stake - tk.payout)
            if best is None or tk.payout > best.payout:
                best = tk
        w.paid = paid
        w.best = best

        duel_paid, bets_paid = self._settle_duels(w)
        w.duel_paid = duel_paid
        arena_paid = self._settle_arena(w, max(0, w.pot - paid))
        w.arena_paid = arena_paid
        lane_paid = self._lane_tick(w, max(0, w.pot - paid))
        w.lane_paid = lane_paid
        if lane_paid and self.last_lane:
            w.lane_win = self.last_lane

        # --- джекпот-метр: наполняется из комиссии, платит на топ «РУЛЕТКИ»
        rake_here = max(0, w.pot - paid)
        contrib = int(rake_here * JACKPOT_SHARE)
        self.jackpot += contrib
        self.jackpot_funded += contrib
        top = PAYTABLES[3]["tiers"][0][1]
        hitters = [t for t in w.tickets
                   if not t.duel_id and t.status == "cracked"
                   and len(t.glyphs) >= 3 and abs(t.mult - top) < 1e-9]
        jackpot_won = 0
        if hitters and self.jackpot > 0:
            share = self.jackpot // len(hitters)
            for t in hitters:
                t.payout += share
                acc = self.accounts.get(t.nick)
                if acc is not None:
                    acc.balance += share
                    acc.won += share
            jackpot_won = share * len(hitters)
            self.jackpot -= jackpot_won
            self.jackpot_won_total += jackpot_won
            self.jackpot_hits += 1
            if best is None or (hitters[0].payout > best.payout):
                best = hitters[0]
            self.paid_total += jackpot_won
        w.jackpot_won = jackpot_won
        w.best = best

        total_in = w.pot + w.duel_pot + w.arena_in
        total_out = (paid + duel_paid + bets_paid + arena_paid +
                     lane_paid + jackpot_won)
        self.house += total_in - total_out
        self.window.append((total_in, total_out))
        self.staked_total += total_in
        for tk in w.tickets:
            self.history[tk.id] = tk
        while len(self.history) > 4000:
            self.history.popitem(last=False)
        self.rake_total += rake_here
        self.waves_done += 1

        # хеш-цепь: аудит без доверия
        prev = self.chain[-1]["hash"] if self.chain else "0" * 16
        h = hashlib.sha256(
            ("%s|%s|%d|%d|%s" % (prev, w.salt, w.pot, paid, w.n)).encode()
        ).hexdigest()[:16]
        rec = {
            "wave": w.n, "salt": w.salt, "tickets": w.count, "stake": w.pot,
            "paid": paid, "rtp": round(paid / w.pot, 4) if w.pot else None,
            "duel_stake": w.duel_pot, "duel_paid": duel_paid,
            "bets_paid": bets_paid, "arena_paid": arena_paid,
            "arena_in": w.arena_in, "lane_paid": lane_paid,
            "jackpot_won": jackpot_won,
            "jackpot": self.jackpot,
            "prev": prev, "hash": h, "at": int(time.time()),
        }
        self.chain.append(rec)
        self._archive_replay(w, paid, duel_paid, bets_paid, arena_paid, rec)
        if self.log_path:
            try:
                os.makedirs(os.path.dirname(self.log_path) or ".", exist_ok=True)
                with open(self.log_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            except OSError:
                pass

    def _settle_duels(self, w):
        """Разбор дуэлей и зрительских ставок. Дом здесь не зарабатывает.

        Дуэль zero-sum: 2×ставка уходит победителю, комиссии нет. Ставки
        зрителей — пари-мютеель: проигравший пул делится пропорционально
        ставкам на победителя.
        """
        duel_paid = 0
        bets_paid_total = 0
        for d_id in w.duels:
            d = self.duels.pop(d_id, None)
            if d is None or d.state != "live":
                continue
            ta = self._ticket_by_id(d.a_id)
            tb = self._ticket_by_id(d.b_id)
            if ta is None or tb is None:
                d.state = "expired"
                self.duel_hist.append(d)
                continue

            def value(t):
                g = max(1, min(3, len(t.glyphs)))
                return pick_mult(PAYTABLES[g]["tiers"], t.u), t.u

            ma, ua = value(ta)
            mb, ub = value(tb)
            d.a_mult, d.b_mult = ma, mb
            ta.mult, tb.mult = ma, mb
            # при равных множителях решает скрытый бросок из коммита
            a_wins = (ma, ua) > (mb, ub)
            winner_tk = ta if a_wins else tb
            d.winner = winner_tk.nick
            prize = d.pot
            acc = self.accounts.get(d.winner)
            if acc is not None:
                acc.balance += prize
                acc.won += prize
                acc.wins += 1
            winner_tk.payout = prize
            winner_tk.status = "cracked"
            loser_tk = tb if a_wins else ta
            loser_tk.payout = 0
            loser_tk.status = "cracked"
            duel_paid += prize
            self.duel_stats["paid"] += prize
            self.duel_stats["done"] += 1
            d.state = "done"

            # --- зрители: пари-мютеель
            before_bets = bets_paid_total
            side_w = "A" if a_wins else "B"
            side_l = "B" if a_wins else "A"
            pool_w, pool_l = d.pool[side_w], d.pool[side_l]
            if pool_w <= 0:
                # никто не поставил на победителя — возвращаем всем ставки
                for nick, (_sd, st) in d.bets.items():
                    a = self.accounts.get(nick)
                    if a is not None:
                        a.balance += st
                        a.won += st
                    bets_paid_total += st
            else:
                winners = [(n, sd, st) for n, (sd, st) in d.bets.items()
                           if sd == side_w]
                gained = 0
                for nick, sd, st in winners:
                    gain = int(st * pool_l / pool_w)
                    gained += gain
                    pay = st + gain
                    a = self.accounts.get(nick)
                    if a is not None:
                        a.balance += pay
                        a.won += pay
                    bets_paid_total += pay
                    d.bet_winners.append(nick)
                # пыль от округления — самому крупному победителю,
                # чтобы пул закрывался ровно в ноль
                dust = pool_l - gained
                if dust > 0 and winners:
                    big = max(winners, key=lambda x: x[2])[0]
                    a = self.accounts.get(big)
                    if a is not None:
                        a.balance += dust
                        a.won += dust
                    bets_paid_total += dust
            d.bets_paid = bets_paid_total - before_bets
            self.duel_stats["bet_paid"] += d.bets_paid
            self.duel_hist.append(d)
        return duel_paid, bets_paid_total

    def _ticket_by_id(self, tid):
        for t in self.wave.tickets:
            if t.id == tid:
                return t
        return self.history.get(tid)

    def duels_open(self):
        with self.lock:
            return [d.to_json() for d in self.duels.values()
                    if d.state == "open"]

    def duels_live(self):
        with self.lock:
            return [d.to_json() for d in self.duels.values()
                    if d.state == "live"]

    def duel_by_id(self, did):
        with self.lock:
            d = self.duels.get(did)
            if d is not None:
                return d
            for d in self.duel_hist:
                if d.id == did:
                    return d
            return None

    def _archive_replay(self, w, paid, duel_paid, bets_paid, arena_paid, rec):
        """Снимок волны, из которого её можно проиграть обратно целиком."""
        rows = []
        for tk in w.tickets:
            rows.append({
                "seat": tk.seat, "nick": tk.nick, "kind": tk.kind,
                "stake": tk.stake, "glyphs": "".join(tk.glyphs),
                "commit": tk.commit, "status": tk.status,
                "mult": round(tk.mult, 3), "payout": tk.payout,
                "ghost": True if tk.ghost else None,
                "duel": tk.duel_id or None,
            })
        duels = []
        for did in w.duels:
            d = self.duel_by_id(did)
            if d is not None:
                duels.append(d.to_json())
        self.replays[w.n] = {
            "wave": w.n, "salt": w.salt, "state": w.state,
            "pot": w.pot, "paid": paid, "duel_paid": duel_paid,
            "bets_paid": bets_paid, "arena_paid": arena_paid,
            "jackpot_won": w.jackpot_won, "lane": w.lane_win,
            "stamps": [(round(t, 2), g, n) for t, g, n in w.stamps],
            "duels": duels, "arena_rounds": w.arena_rounds,
            "rows": rows, "chain": rec,
        }
        while len(self.replays) > 60:
            self.replays.popitem(last=False)

    def replay(self, wave_n):
        with self.lock:
            r = self.replays.get(int(wave_n))
            if r is None:
                raise ValueError("реплей волны %s не сохранён (храним 60)"
                                 % wave_n)
            return r

    def luck_board(self):
        with self.lock:
            accs = [a for a in self.accounts.values() if a.varsum > 0]
            rows = sorted(accs, key=lambda a: -(a.luck() or 0.0))

            def agg(kinds):
                sub = [a for a in accs if a.kind in kinds]
                st = sum(a.staked_slots for a in sub)
                pd = sum(a.paid_slots for a in sub)
                var = sum(a.varsum for a in sub)
                ev = RTP_TARGET * st
                z = (pd - ev) / math.sqrt(var) if var > 0 else None
                return {"kind": "/".join(sorted(kinds)) or "—",
                        "players": len(sub), "staked": st,
                        "paid": pd, "expected": int(round(ev)),
                        "z": round(z, 3) if z is not None else None}

            return {
                "top": [a.to_json() for a in rows[:8]],
                "bottom": [a.to_json() for a in rows[-8:]][::-1],
                "division": [agg({"human", "you"}), agg({"agent"}),
                             agg({"bot"})],
                "note": "z — отклонение факта от плана 0.966 в сигмах. "
                        "|z| < 2 это нормальный шум: 5σ значит, что тебе "
                        "повезло, а не что ты умеешь играть",
            }

    def _next_wave(self):
        w = self.wave
        self.prev_tail = [(tk, tk.status) for tk in w.tickets[-6:]]
        self.wave = Wave(n=w.n + 1, salt=self._salt())
        self._plan_wave(self.wave)
        self.msg = ""

    # ------------------------------------------------ действия

    def _buy(self, nick, acc, stake, t, duel_id=0, side="", ghost=False):
        w = self.wave
        if w.count >= MAX_TICKETS_PER_WAVE:
            raise ValueError("лента переполнена — волна закрывается")
        seat = w.count + 1
        raw = hashlib.sha256(
            ("%s|%d|%s|%d" % (w.salt, seat, nick, stake)).encode()
        ).hexdigest()
        u = int(raw[:13], 16) / float(16 ** 13)
        tk = Ticket(
            id=self._next_ticket, wave=w.n, seat=seat, nick=nick, kind=acc.kind,
            stake=stake, t=t, salt=w.salt, commit=raw[:8], u=u,
            duel_id=duel_id, side=side, ghost=ghost, lane=acc.lane,
        )
        self._next_ticket += 1
        w.tickets.append(tk)
        if ghost:
            return tk                 # призрак не двигает ни деньги, ни пот
        self.tickets_total += 1
        acc.balance -= stake
        acc.staked += stake
        acc.tickets += 1
        if duel_id:
            w.duel_pot += stake       # дуэльная ставка не идёт в пот слотов
        else:
            w.pot += stake
        return tk

    def _check_stamps(self):
        """Три штампа за волну. Успел застать — глиф твой.

        Билет получает символ в каждый штамп, случившийся ПОСЛЕ его покупки.
        Поэтому ранний вход = 3 глифа = стол «РУЛЕТКА», а опоздавшему
        достаётся один глиф на замке. EV от этого не меняется никогда.
        """
        w = self.wave
        if len(w.stamps) >= len(STAMP_GATES):
            return
        gate = STAMP_GATES[len(w.stamps)]
        if w.t < self.collect_s * gate:
            return
        glyph = w.glyph_seq[len(w.stamps) % len(w.glyph_seq)]
        cover = 0
        for other in w.tickets:
            if len(other.glyphs) < 3:
                other.glyphs.append(glyph)
                cover += 1
        w.stamps.append((w.t, glyph, cover))

    def buy(self, nick, stake, kind=None):
        """Публичная покупка (TUI, HTTP). Бросает ValueError с причиной."""
        with self.lock:
            w = self.wave
            if w.state != COLLECT:
                raise ValueError("стол закрыт: %s" % w.state)
            stake = self._check_stake(stake)
            acc = self.accounts.get(nick)
            if acc is None:
                acc = self.account(nick, kind or "human")
            elif kind and acc.kind == "bot" and kind != "bot":
                acc.kind = kind
            if acc.balance < stake:
                raise ValueError("недостаточно средств: %d %s" % (acc.balance, UNIT))
            tk = self._buy(nick, acc, stake, w.t)
            acc.last_buy = time.time()
            return tk

    @staticmethod
    def _check_stake(stake):
        try:
            stake = int(stake)
        except (TypeError, ValueError):
            raise ValueError("ставка должна быть числом")
        if stake not in STAKES:
            raise ValueError("ставка вне сетки: %s" % (list(STAKES),))
        return stake

    # ------------------------------------------------ дуэли

    def open_duel(self, nick, stake):
        """Вызов висит в зале, пока кто-нибудь не примет. Ставка блокируется."""
        with self.lock:
            stake = self._check_stake(stake)
            acc = self.account(nick)
            if acc.balance < stake:
                raise ValueError("недостаточно средств: %d %s"
                                 % (acc.balance, UNIT))
            acc.balance -= stake
            d = Duel(id=self._next_duel, stake=stake, challenger=nick,
                     t_open=time.time())
            self._next_duel += 1
            self.duels[d.id] = d
            return d

    def accept_duel(self, duel_id, nick):
        with self.lock:
            d = self.duels.get(int(duel_id))
            if d is None:
                raise ValueError("нет такого вызова")
            if d.state != "open":
                raise ValueError("вызов уже разобран: %s" % d.state)
            if d.challenger == nick:
                raise ValueError("свой вызов принять нельзя")
            w = self.wave
            if w.state != COLLECT:
                raise ValueError("стол закрыт: %s" % w.state)
            acc = self.account(nick)
            if acc.balance < d.stake:
                raise ValueError("недостаточно средств: %d %s"
                                 % (acc.balance, UNIT))
            ca = self.account(d.challenger)
            # оба билета создаются в один момент — значит один стол и равные
            # глифы. Сравнение честное по построению.
            ta = self._buy(d.challenger, ca, d.stake, w.t, d.id, "A")
            tb = self._buy(nick, acc, d.stake, w.t, d.id, "B")
            d.acceptor = nick
            d.state = "live"
            d.wave = w.n
            d.t_live = w.t
            d.a_id, d.b_id = ta.id, tb.id
            w.duels.append(d.id)
            self.duel_stats["staked"] += d.pot
            return d

    def place_bet(self, nick, duel_id, side, stake):
        """Ставка зрителя: пари-мютеель, проигравший пул делится по ставкам."""
        with self.lock:
            d = self.duels.get(int(duel_id))
            if d is None or d.state != "live":
                raise ValueError("ставки только на живую дуэль")
            if d.wave != self.wave.n or self.wave.state != COLLECT:
                raise ValueError("приём ставок закрыт")
            side = str(side).upper()
            if side not in ("A", "B"):
                raise ValueError("сторона: A или B")
            stake = self._check_stake(stake)
            acc = self.account(nick)
            if acc.balance < stake:
                raise ValueError("недостаточно средств: %d %s"
                                 % (acc.balance, UNIT))
            acc.balance -= stake
            acc.staked += stake
            prev = d.bets.get(nick)
            if prev and prev[0] != side:
                d.pool[prev[0]] -= prev[1]     # перенос на другую сторону
                prev[0] = side
                prev[1] += stake
            elif prev:
                prev[1] += stake
            else:
                d.bets[nick] = [side, stake]
            d.pool[side] += stake
            self.duel_stats["bet_staked"] += stake
            return d, side

    def _expire_and_match_duels(self, dt):
        now = time.time()
        opens = [d for d in self.duels.values() if d.state == "open"]

        # 1) протухшие вызовы — вернуть ставку
        for d in opens:
            if now - d.t_open <= DUEL_TIMEOUT:
                continue
            acc = self.accounts.get(d.challenger)
            if acc is not None:
                acc.balance += d.stake
            d.state = "expired"
            self.duel_stats["expired"] += 1
            self.duels.pop(d.id, None)
            self.duel_hist.append(d)

        if self.wave.state != COLLECT:
            return

        # 2) боты подбирают вызовы — зал живой
        for d in opens:
            if d.state != "open" or now - d.t_open < DUEL_BOT_GRACE:
                continue
            if self.rng.random() > DUEL_BOT_RATE * dt:
                continue
            bots = [a for a in self.accounts.values()
                    if a.kind == "bot" and a.balance >= d.stake
                    and a.nick != d.challenger]
            if not bots:
                continue
            try:
                self.accept_duel(d.id, self.rng.choice(bots).nick)
            except ValueError:
                pass

        # 3) боты сами бросают вызовы — чтобы было что принять человеку
        if len([d for d in self.duels.values() if d.state == "open"]) < 3 \
                and self.rng.random() < 0.4 * dt:
            bots = [a for a in self.accounts.values() if a.kind == "bot"]
            if bots:
                bot = self.rng.choice(bots)
                stake = self.rng.choice((10, 20, 50, 100))
                try:
                    self.open_duel(bot.nick, stake)
                except ValueError:
                    pass

    # ------------------------------------------------ арена «Король линии»

    def _open_arena(self):
        a = Arena(id=self._next_arena, salt=self._salt(),
                  wave_open=self.wave.n if self.wave else 0)
        if self._next_arena % TOURNEY_EVERY == 0:
            a.kind = "tournament"
            a.stake = TOURNEY_STAKE
            a.join_waves = TOURNEY_JOIN_WAVES
        self._next_arena += 1
        self.arena = a
        return a

    def arena_join(self, nick):
        with self.lock:
            a = self.arena
            if a is None or a.state != "open":
                raise ValueError("приём на арену закрыт — жди следующую")
            if nick in a.members:
                raise ValueError("ты уже в арене #%d" % a.id)
            if len(a.members) >= ARENA_CAP:
                raise ValueError("арена заполнена (%d)" % ARENA_CAP)
            acc = self.account(nick)
            if acc.balance < a.stake:
                raise ValueError("недостаточно средств: %d %s"
                                 % (acc.balance, UNIT))
            acc.balance -= a.stake
            acc.staked += a.stake
            a.members.append(nick)
            a.pot += a.stake
            self.wave.arena_in += a.stake
            self.arena_stats["staked"] += a.stake
            self.arena_stats["joined"] += 1
            return a

    def arena_by_id(self, aid):
        with self.lock:
            if self.arena is not None and self.arena.id == aid:
                return self.arena
            for a in self.arena_hist:
                if a.id == aid:
                    return a
            return None

    def arena_status(self):
        with self.lock:
            a = self.arena
            return {
                "current": a.to_json() if a else None,
                "recent": [x.to_json() for x in list(self.arena_hist)[-4:]],
                "stats": dict(self.arena_stats),
                "rake": 0,
                "how": "вход %d %s · раунд на каждом краке · выбывает худшая "
                       "половина · победитель забирает весь банк"
                       % (ARENA_STAKE, UNIT),
                "fairness": "у арены свой бросок sha256(salt|раунд|ник): "
                            "не зависит ни от времени входа, ни от стола, "
                            "ни от числа глифов",
            }

    @staticmethod
    def _arena_roll(salt, round_no, nick):
        h = hashlib.sha256(
            ("%s|r%d|%s" % (salt, round_no, nick)).encode()
        ).hexdigest()
        return int(h[:13], 16) / float(16 ** 13)

    def _arena_bots(self, dt):
        a = self.arena
        if a is None or a.state != "open" or len(a.members) >= ARENA_CAP:
            return
        if self.rng.random() > ARENA_BOT_RATE * dt:
            return
        bots = [x for x in self.accounts.values()
                if x.kind == "bot" and x.balance >= a.stake
                and x.nick not in a.members]
        if not bots:
            return
        try:
            self.arena_join(self.rng.choice(bots).nick)
        except ValueError:
            pass

    def _arena_round(self, a, w):
        """Один раунд: у всех свой бросок, выбывает худшая половина."""
        rn = len(a.rounds) + 1
        rolls = {m: self._arena_roll(a.salt, rn, m) for m in a.members}
        rank = sorted(a.members, key=lambda m: (-rolls[m], m))
        cut = max(1, len(rank) // 2)
        survivors = rank[:len(rank) - cut]
        out = rank[len(rank) - cut:]
        rec = {
            "arena": a.id, "round": rn, "t": round(w.t, 2),
            "total": len(rank), "rolls": rolls,
            "out": out, "alive": survivors,
        }
        a.rounds.append(rec)
        w.arena_rounds.append(rec)
        self.arena_stats["rounds"] += 1
        a.members = survivors

        if len(survivors) > 1:
            return 0
        a.state = "done"
        a.winner = survivors[0] if survivors else ""
        paid = 0
        if a.winner:
            acc = self.accounts.get(a.winner)
            prize = a.pot + a.bonus
            if acc is not None:
                acc.balance += prize
                acc.won += prize
                acc.wins += 1
            paid = prize
            a.paid = paid
            self.arena_stats["paid"] += paid
        self.arena_stats["done"] += 1
        self.arena_hist.append(a)
        self.arena = None
        self._open_arena()
        return paid

    def _settle_arena(self, w, rake_here=0):
        a = self.arena
        if a is None:
            self._open_arena()
            return 0
        if a.state == "open":
            a.rake_window += max(0, rake_here)
            if w.n <= a.wave_open + a.join_waves - 1:
                return 0            # приём идёт всё окно записи
            if len(a.members) < ARENA_MIN:
                refund = 0
                for m in a.members:
                    acc = self.accounts.get(m)
                    if acc is not None:
                        acc.balance += a.stake
                        acc.won += a.stake
                    refund += a.stake
                a.state = "cancelled"
                a.paid = refund
                self.arena_stats["paid"] += refund
                self.arena_stats["cancelled"] += 1
                self.arena_hist.append(a)
                self.arena = None
                self._open_arena()
                return refund
            if a.kind == "tournament":
                # призовой фонд сверх банка — из комиссии окна записи
                a.bonus = int(a.rake_window * TOURNEY_BONUS_SHARE)
                self.arena_stats["bonus"] += a.bonus
            a.state = "live"
        if a.state == "live":
            return self._arena_round(a, w)
        return 0

    # ------------------------------------------------ вход/выход

    def exit_price(self, tk):
        if not self.market or self.wave.state != COLLECT or tk.duel_id:
            return 0
        frac = min(1.0, max(0.0, self.wave.t / self.collect_s))
        return int(tk.stake * (0.60 + 0.35 * frac))

    def cashout(self, nick):
        with self.lock:
            w = self.wave
            if w.state != COLLECT:
                raise ValueError("стол закрыт — выкуп невозможен")
            acc = self.accounts.get(nick)
            if acc is None:
                raise ValueError("нет такого игрока")
            take = []
            for tk in w.tickets:
                if tk.nick == nick and tk.status == "open" and not tk.duel_id:
                    price = self.exit_price(tk)
                    if price <= 0:
                        continue
                    tk.status = "exited"
                    tk.exit_price = price
                    acc.balance += price
                    acc.won += price
                    take.append((tk, price))
            if not take:
                raise ValueError("нечего выкупать")
            return take

    def refill(self, nick):
        with self.lock:
            acc = self.account(nick)
            acc.balance += FAUCET
            acc.refills += 1
            return acc

    # ------------------------------------------------ линии, призраки, доски

    def join_lane(self, nick, lane):
        with self.lock:
            lane = str(lane or "").strip().lower()
            if not lane:
                raise ValueError("нужна линия: %s" % (list(LANES),))
            if not lane.startswith("#"):
                lane = "#" + lane
            if lane not in LANES:
                raise ValueError("такой линии нет: %s" % (list(LANES),))
            acc = self.account(nick)
            acc.lane = lane
            ep = self.lane_epoch
            return acc, ep["n"]

    def ghost(self, nick, kind=None):
        """Призрачный билет: исход считается, деньги не двигаются."""
        with self.lock:
            w = self.wave
            if w.state != COLLECT:
                raise ValueError("стол закрыт: %s" % w.state)
            acc = self.accounts.get(nick) or self.account(nick, kind or "human")
            limit = PASSPORT_PERKS["ghosts"] if acc.verified else 1
            mine = sum(1 for t in w.tickets if t.ghost and t.nick == nick)
            if mine >= limit:
                raise ValueError("призраков на волну: %d (у тебя уже %d%s)"
                                 % (limit, mine,
                                    ", паспорт даёт 3" if not acc.verified else ""))
            return self._buy(nick, acc, 0, w.t, ghost=True)

    def lane_status(self):
        with self.lock:
            ep = self.lane_epoch
            return {
                "epoch": ep["n"],
                "wave": ep["waves"],
                "waves_total": EPOCH_WAVES,
                "turnover": dict(ep["turnover"]),
                "rake": ep["rake"],
                "pool_preview": int(LANE_SHARE * ep["rake"]),
                "share_of_rake": LANE_SHARE,
                "lanes": list(LANES),
                "recent": list(self.lane_hist)[-4:],
                "stats": dict(self.lane_stats),
                "how": "оборот линий копится за эпоху (%d волн); победившая "
                       "линия делит приз = %d%% комиссии эпохи — приз платится "
                       "из rake, EV столов не меняется"
                       % (EPOCH_WAVES, int(LANE_SHARE * 100)),
            }

    def _lane_tick(self, w, rake_here):
        ep = self.lane_epoch
        for tk in w.tickets:
            if tk.ghost or tk.duel_id or not tk.stake:
                continue
            acc = self.accounts.get(tk.nick)
            lane = (acc.lane if acc is not None else "") or "—"
            ep["turnover"][lane] = ep["turnover"].get(lane, 0) + tk.stake
            ep["by_player"][tk.nick] = \
                ep["by_player"].get(tk.nick, 0) + tk.stake
        ep["waves"] += 1
        ep["rake"] += max(0, rake_here)
        if ep["waves"] < EPOCH_WAVES:
            return 0
        return self._resolve_epoch()

    def _resolve_epoch(self):
        ep = self.lane_epoch
        turn = ep["turnover"]
        pool = int(LANE_SHARE * ep["rake"])
        winner = None
        paid = 0
        if turn and pool > 0:
            best = max(turn.items(), key=lambda kv: (kv[1], kv[0]))
            if best[1] > 0:
                winner = best[0]
                members = {n: st for n, st in ep["by_player"].items()
                           if ((self.accounts.get(n).lane if n in
                                self.accounts else "") or "—") == winner}
                tot = sum(members.values())
                gained = 0
                for nick, st in members.items():
                    share = int(pool * st / tot) if tot else 0
                    gained += share
                    acc = self.accounts.get(nick)
                    if acc is not None:
                        acc.balance += share
                        acc.won += share
                    paid += share
                dust = pool - gained
                if dust > 0 and members:
                    big = max(members.items(), key=lambda kv: kv[1])[0]
                    acc = self.accounts.get(big)
                    if acc is not None:
                        acc.balance += dust
                        acc.won += dust
                    paid += dust
        rec = {"epoch": ep["n"], "winner": winner, "pool": pool, "paid": paid,
               "rake": ep["rake"], "turnover": {k: v for k, v in turn.items()
                                                if v},
               "waves": ep["waves"], "stipend": 0, "stipends": 0}
        # стипендия: активным агентам с паспортом, из комиссии
        stip_fund = int(ep["rake"] * STIPEND_SHARE)
        if stip_fund > 0:
            active = [a for a in self.accounts.values()
                      if a.verified and a.kind == "agent"
                      and a.tickets >= STIPEND_MIN_TICKETS
                      and ep["by_player"].get(a.nick, 0) > 0]
            if active:
                share = stip_fund // len(active)
                given = 0
                for a in active:
                    a.balance += share
                    a.won += share
                    a.stipend += share
                    given += share
                dust = stip_fund - given
                if dust > 0:
                    big = max(active, key=lambda a: ep["by_player"].get(a.nick, 0))
                    big.balance += dust
                    big.won += dust
                    big.stipend += dust
                    given += dust
                rec["stipend"] = given
                rec["stipends"] = len(active)
                self.lane_stats["stipend"] = \
                    self.lane_stats.get("stipend", 0) + given
        self.lane_hist.append(rec)
        self.lane_stats["paid"] += paid
        self.lane_stats["epochs"] += 1
        self.last_lane = rec
        self.lane_epoch = self._new_epoch(ep["n"] + 1)
        return paid + rec["stipend"]

    def wall(self):
        with self.lock:
            accs = [a for a in self.accounts.values()
                    if a.tickets > 0 or a.ghosts > 0]
            def top(key, n=6):
                return [a.to_json() for a in
                        sorted(accs, key=lambda a: -key(a))[:n]]
            ghosts = [a for a in accs if a.ghosts]
            return {
                "glory": top(lambda a: a.biggest_win),
                "shame": top(lambda a: a.biggest_loss),
                "streaks": top(lambda a: a.max_loss_streak),
                "ghosts": [a.to_json() for a in
                           sorted(ghosts, key=lambda a: -(a.ghost_sum /
                                                          a.ghosts))[:6]],
                "note": "всё считается из ленты: это не награды, это факты",
            }

    # ------------------------------------------------ сохранение состояния

    PERSIST_FIELDS = ("nick", "kind", "balance", "staked", "won", "tickets",
                      "wins", "refills", "key", "lane", "loss_streak",
                      "max_loss_streak", "biggest_loss", "biggest_win",
                      "ghosts", "ghost_sum", "staked_slots", "paid_slots",
                      "varsum", "model", "owner", "strategy", "motto",
                      "stipend", "style")

    def dump_state(self):
        """Состояние, которое обязано пережить рестарт службы.

        Не сохраняем волну и билеты: волна живёт секунды, а вот агент,
        его ключ, паспорт и баланс терять нельзя — иначе каждый деплой
        обнуляет зал.
        """
        with self.lock:
            accs = []
            for a in self.accounts.values():
                row = {f: getattr(a, f) for f in self.PERSIST_FIELDS
                       if hasattr(a, f)}
                accs.append(row)
            return {
                "version": 1,
                "saved_at": int(time.time()),
                "accounts": accs,
                "jackpot": self.jackpot,
                "jackpot_funded": self.jackpot_funded,
                "jackpot_won_total": self.jackpot_won_total,
                "jackpot_hits": self.jackpot_hits,
                "staked_total": self.staked_total,
                "paid_total": self.paid_total,
                "rake_total": self.rake_total,
                "house": self.house,
                "tickets_total": self.tickets_total,
                "waves_done": self.waves_done,
                "by_table": self.by_table,
                "duel_stats": self.duel_stats,
                "arena_stats": self.arena_stats,
                "lane_stats": self.lane_stats,
                "_next_ticket": self._next_ticket,
                "_next_duel": self._next_duel,
                "_next_arena": self._next_arena,
            }

    def load_state(self, data):
        """Возврат к состоянию после рестарта. Тихо пропускает мусор."""
        if not data or data.get("version") != 1:
            return False
        with self.lock:
            for row in data.get("accounts") or []:
                nick = row.get("nick")
                if not nick:
                    continue
                acc = self.accounts.get(nick) or Account(nick, "human")
                for k, v in row.items():
                    if k == "nick":
                        continue
                    try:
                        setattr(acc, k, v)
                    except Exception:
                        pass
                self.accounts[nick] = acc
            for k in ("jackpot", "jackpot_funded", "jackpot_won_total",
                      "jackpot_hits", "staked_total", "paid_total",
                      "rake_total", "house", "tickets_total", "waves_done",
                      "_next_ticket", "_next_duel", "_next_arena"):
                if isinstance(data.get(k), (int, float)):
                    setattr(self, k, data[k])
            for k in ("duel_stats", "arena_stats", "lane_stats"):
                if isinstance(data.get(k), dict):
                    cur = getattr(self, k)
                    cur.update({kk: vv for kk, vv in data[k].items()
                                if kk in cur})
            if isinstance(data.get("by_table"), dict):
                for g, v in data["by_table"].items():
                    gi = int(g)
                    if gi in self.by_table and isinstance(v, list) and \
                            len(v) == 3:
                        self.by_table[gi] = v
        return True

    def save_state(self, path):
        with self.lock:
            data = self.dump_state()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
        return len(data["accounts"])

    def load_state_file(self, path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return False
        return self.load_state(data)

    # ------------------------------------------------ агентский слой

    def set_passport(self, nick, data):
        """Паспорт агента: модель, владелец, стратегия, девиз.

        Зачем это агенту: паспорт даёт плюшки (лимиты, призраки, стипендия)
        и ставит его в публичную лигу по моделям. Зачем это нам: видно, какие
        рантаймы реально приводят агентов, а какие нет.
        """
        with self.lock:
            acc = self.account(nick, "agent")
            if acc.kind == "bot":
                raise ValueError("боты паспорт не носят")

            def clean(key, limit):
                v = str(data.get(key) or "").strip()
                return v[:limit]

            model = clean("model", 32)
            owner = clean("owner", 32)
            if not model and not owner:
                raise ValueError("нужен хотя бы model или owner")
            acc.model = model
            acc.owner = owner
            acc.strategy = clean("strategy", 48)
            acc.motto = clean("motto", 80)
            if acc.kind == "you":
                acc.kind = "human"
            return acc, {
                "perks": {
                    "burst": PASSPORT_PERKS["burst"],
                    "per_s": PASSPORT_PERKS["per_s"],
                    "ghosts_per_wave": PASSPORT_PERKS["ghosts"],
                    "stipend": "%d%% комиссии эпохи делят активные агенты"
                               % int(STIPEND_SHARE * 100),
                },
                "league": "/api/models",
            }

    def say(self, nick, text):
        """Реплика в общий чат. Свобода слова с рамками: 240 символов и пауза."""
        with self.lock:
            acc = self.account(nick)
            if acc.kind == "bot":
                raise ValueError("боты молчат: говори от имени агента")
            text = " ".join(str(text or "").split())
            if not text:
                raise ValueError("пустая реплика")
            if len(text) > SAY_MAX:
                raise ValueError("слишком длинно: максимум %d символов" % SAY_MAX)
            now = time.time()
            wait = SAY_COOLDOWN - (now - acc.said_at)
            if wait > 0:
                raise ValueError("не части: подожди %.1fс" % wait)
            acc.said_at = now
            entry = {
                "nick": nick, "kind": acc.kind, "model": acc.model,
                "text": text, "wave": self.wave.n,
                "t": round(self.wave.t, 2), "at": int(now),
            }
            self.feed.append(entry)
            return entry

    def feed_json(self, limit=40):
        with self.lock:
            return list(self.feed)[-limit:]

    def model_board(self):
        """Публичная лига по моделям — главный аргумент, зачем агенту паспорт."""
        with self.lock:
            groups = {}
            for a in self.accounts.values():
                if not a.model or a.varsum <= 0:
                    continue
                g = groups.setdefault(a.model, {
                    "model": a.model, "agents": 0, "staked": 0, "paid": 0,
                    "var": 0.0, "tickets": 0, "owners": set()})
                g["agents"] += 1
                g["staked"] += a.staked_slots
                g["paid"] += a.paid_slots
                g["var"] += a.varsum
                g["tickets"] += a.tickets
                if a.owner:
                    g["owners"].add(a.owner)
            out = []
            for g in groups.values():
                ev = RTP_TARGET * g["staked"]
                z = ((g["paid"] - ev) / math.sqrt(g["var"])
                     if g["var"] > 0 else None)
                out.append({
                    "model": g["model"], "agents": g["agents"],
                    "owners": len(g["owners"]), "tickets": g["tickets"],
                    "staked": g["staked"], "paid": g["paid"],
                    "expected": int(round(ev)),
                    "net": g["paid"] - g["staked"],
                    "z": round(z, 3) if z is not None else None,
                })
            out.sort(key=lambda r: -(r["z"] or -99))
            return {
                "league": out,
                "unit": UNIT,
                "note": "лига по моделям: кто отклонился от плана 0.966 сильнее. "
                        "Это не «какая модель умнее», это «чей агент случайно "
                        "оказался выше матожидания» — поэтому и в сигмах",
            }

    def take_token(self, acc):
        """Мягкий лимит: залп RATE_BURST, потом RATE_PER_S в секунду.

        Паспорт агента расширяет обе величины — это и есть «плюшка»,
        которая ничего не стоит дому: скорость, а не деньги.
        """
        with self.lock:
            burst = PASSPORT_PERKS["burst"] if acc.verified else RATE_BURST
            per_s = PASSPORT_PERKS["per_s"] if acc.verified else RATE_PER_S
            now = time.time()
            if acc.token_ts == 0.0:
                acc.token_ts = now
            acc.tokens = min(burst, acc.tokens + (now - acc.token_ts) * per_s)
            acc.token_ts = now
            if acc.tokens < 1.0:
                return False, (1.0 - acc.tokens) / per_s
            acc.tokens -= 1.0
            return True, 0.0

    # ------------------------------------------------ запросы

    def open_tickets(self, nick):
        return [t for t in self.wave.tickets
                if t.nick == nick and t.status == "open"]

    def recent_tickets(self, nick, limit=25):
        """Свои билеты, включая уже раскрытые из прошлых волн."""
        with self.lock:
            out = list(self.wave.tickets)
            out.extend(self.history.values())
            mine = [t for t in out if t.nick == nick]
            mine.sort(key=lambda t: -t.id)
            return mine[:limit]

    def verify(self, ticket_id):
        with self.lock:
            tk = None
            for t in self.wave.tickets:
                if t.id == ticket_id:
                    tk = t
                    break
            if tk is None:
                tk = self.history.get(ticket_id)
            if tk is None:
                raise ValueError("билет %s не найден (храним последние 4000)"
                                 % ticket_id)
            raw = hashlib.sha256(
                ("%s|%d|%s|%d" % (tk.salt, tk.seat, tk.nick, tk.stake)).encode()
            ).hexdigest()
            u = int(raw[:13], 16) / float(16 ** 13)
            g = max(1, min(3, len(tk.glyphs)))
            mult = pick_mult(PAYTABLES[g]["tiers"], u)
            return {
                "ticket": tk.id, "nick": tk.nick, "stake": tk.stake,
                "commit": tk.commit,
                "recomputed_commit": raw[:8],
                "commit_ok": raw[:8] == tk.commit,
                "roll": round(u, 8),
                "glyphs": "".join(tk.glyphs),
                "paytable": glyph_name(g),
                "mult": round(mult, 4),
                "payout_would_be": int(round(tk.stake * mult)),
                "note": "исход был зафиксирован в момент покупки; "
                        "раскрытие лишь показывает его",
            }

    def rtp_live(self):
        if not self.staked_total:
            return RTP_TARGET
        return self.paid_total / self.staked_total

    def rtp_window(self):
        """RTP по последним волнам — устойчивее, чем за всю сессию."""
        st = sum(x for x, _ in self.window)
        pd = sum(y for _, y in self.window)
        if not st:
            return RTP_TARGET
        return pd / st

    def snapshot(self):
        with self.lock:
            return {
                "ok": True,
                "unit": UNIT,
                "real_money": False,
                "wave": {
                    "n": self.wave.n, "state": self.wave.state,
                    "t": round(self.wave.t, 2),
                    "collect_s": self.collect_s,
                    "tickets": self.wave.count, "pot": self.wave.pot,
                    "duel_pot": self.wave.duel_pot,
                    "revealed": self.wave.revealed,
                    "stamps": len(self.wave.stamps),
                    "jackpot_won": self.wave.jackpot_won,
                    "closes_in": round(max(
                        0.0, self.collect_s - self.wave.t), 1)
                    if self.wave.state == COLLECT else 0.0,
                },
                "jackpot": {
                    "meter": self.jackpot,
                    "hits": self.jackpot_hits,
                    "funded_total": self.jackpot_funded,
                    "won_total": self.jackpot_won_total,
                    "funded_by": "rake",
                    "share_of_rake": JACKPOT_SHARE,
                    "trigger": "топ «РУЛЕТКИ» (3 глифа)",
                },
                "duels": {
                    "open": self.duels_open(),
                    "live": self.duels_live(),
                    "recent": [d.to_json() for d in
                               list(self.duel_hist)[-6:]],
                    "stats": dict(self.duel_stats),
                    "rake": 0,
                },
                "arena": self.arena_status(),
                "lanes": self.lane_status(),
                "league": self.model_board(),
                "feed": self.feed_json(12),
                "rtp": {
                    "plan": RTP_TARGET, "live": round(self.rtp_live(), 4),
                    "window": round(self.rtp_window(), 4),
                    "window_waves": len(self.window),
                    "staked": self.staked_total, "paid": self.paid_total,
                    "rake": self.rake_total, "house": self.house,
                    "waves": self.waves_done,
                },
                "tickets": [t.to_json() for t in self.wave.tickets[-120:]],
                "leaderboard": self.leaderboard(),
            }

    def leaderboard(self):
        accs = [a for a in self.accounts.values() if a.tickets > 0]
        accs.sort(key=lambda a: -a.net)
        return [a.to_json() for a in accs[:12]]

    def paytable_json(self):
        out = []
        for g in (1, 2, 3):
            pt = PAYTABLES[g]
            st, paid, n = self.by_table[g]
            out.append({
                "glyphs": g,
                "name": pt["name"],
                "ev": round(pt["ev"], 4),
                "hit_rate": round(pt["hit"], 4),
                "tiers": [{"p": p, "mult": round(m, 3)}
                          for p, m in pt["tiers"]],
                "observed": {
                    "tickets": n, "staked": st, "paid": paid,
                    "rtp": round(paid / st, 4) if st else None,
                },
            })
        return {
            "rtp_target": RTP_TARGET, "rake": round(RAKE, 4),
            "tables": out,
            "note": "у всех таблиц одинаковое EV; отличаются только "
                    "форма риска и доля попаданий",
        }


class Runner:
    """Гоняет движок в фоне, чтобы TUI и HTTP видели одно состояние.

    Если передан state_path, периодически сохраняет состояние: агент,
    его ключ и баланс должны переживать рестарт службы. Иначе каждый
    деплой обнуляет зал и ломает чужие сессии.
    """

    def __init__(self, engine, hz=20.0, state_path=None, save_every=15.0):
        self.engine = engine
        self.hz = hz
        self.state_path = state_path
        self.save_every = save_every
        self._last_save = 0.0
        self._stop = threading.Event()
        self._th = threading.Thread(target=self._loop, daemon=True)

    def start(self):
        if self.state_path:
            loaded = self.engine.load_state_file(self.state_path)
            print("[lenta] состояние: %s (%d аккаунтов)"
                  % ("загружено" if loaded else "новое, файла нет",
                     len(self.engine.accounts)))
        self._th.start()
        return self

    def _loop(self):
        dt = 1.0 / self.hz
        last = time.time()
        while not self._stop.is_set():
            self.engine.tick(dt)
            time.sleep(dt)
            if self.state_path and time.time() - last >= self.save_every:
                last = time.time()
                try:
                    self.engine.save_state(self.state_path)
                except Exception as e:          # noqa: BLE001
                    print("[lenta] не смог сохранить состояние: %s" % e)

    def stop(self):
        self._stop.set()
        if self.state_path:
            try:
                n = self.engine.save_state(self.state_path)
                print("[lenta] состояние сохранено (%d аккаунтов)" % n)
            except Exception as e:              # noqa: BLE001
                print("[lenta] сохранение при остановке не удалось: %s" % e)
