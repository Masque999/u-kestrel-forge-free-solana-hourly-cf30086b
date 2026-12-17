#!/usr/bin/env python3
"""Breadth-scaled trend bot for hourly Solana bars (agent-fun/bars-replay/v1).

Idea: a 72-hour forward window is mostly regime.  When most of the universe
trades above its own 24-bar EMA with the fast EMA on top, be broadly long
the strongest names; when breadth collapses, shrink total exposure with
breadth**1.5 so a falling tape is mostly sat out in cash, which is how this
bot tries to finish ahead of a fully-invested buy-and-hold baseline.
Orders are decided on a batch and fill at the next bar open, so every
decision below uses only bars already received.  Deterministic: no clock,
no randomness, no files, stdout carries protocol replies only.
"""
import json
import math
import sys

REBALANCE_EVERY = 4        # trading bars between target-weight resets
TOP_K = 5                  # strongest names considered for holding
MAX_WEIGHT = 0.235         # per-symbol cap, safely under the 25% harness cap
FULL_EXPOSURE = 0.96       # total exposure when breadth is 100%
BREADTH_POWER = 1.5        # exposure = FULL_EXPOSURE * breadth**this
PROBE_EXPOSURE = 0.04      # tiny book when nothing qualifies (keeps trading)
BUY_DRIFT = 0.03           # only top up when underweight by more than this
TRIM_DRIFT = 0.07          # only trim when overweight by more than this
STOP_EMA = 12              # hourly exit: close under this EMA by STOP_GAP
STOP_GAP = 0.985
MAX_SLIPPAGE_BPS = 500


def ema(values, span):
    """Exponential moving average of a non-empty list, oldest first."""
    k = 2.0 / (span + 1.0)
    acc = float(values[0])
    for v in values[1:]:
        acc = v * k + acc * (1.0 - k)
    return acc


class Bot:
    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.price_scale = {s["symbol"]: s["price_scale"] for s in hello["symbols"]}
        self.qty_scale = {s["symbol"]: s["qty_scale"] for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup = int(hello.get("warmup_bars", 0))
        self.max_orders = int(hello["caps"]["max_orders_per_bar"])
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.closes = {s: [] for s in self.symbols}
        self.last_price = {}
        self.filled_trades = 0
        self.order_counter = 0

    # -- market state -----------------------------------------------------
    def features(self, symbol):
        """Trend/momentum features from received closes, or None if short."""
        c = self.closes[symbol]
        if len(c) < 50:
            return None
        r6 = math.log(c[-1] / c[-7])
        r24 = math.log(c[-1] / c[-25])
        rets = [math.log(c[j] / c[j - 1]) for j in range(len(c) - 24, len(c))]
        vol = math.sqrt(sum(x * x for x in rets) / len(rets)) or 0.01
        fast = ema(c[-36:], 6)
        slow = ema(c[-72:], 24)
        return {
            "r6": r6,
            "r24": r24,
            "above": c[-1] / slow - 1.0,
            "cross": fast / slow - 1.0,
            "score": (0.6 * r6 + 0.4 * r24) / (vol * 4.0),
        }

    def position_value_units(self, symbol, qty_units):
        """Mark a position to the last close, in quote units (float)."""
        price = self.last_price.get(symbol)
        if not price or not qty_units:
            return 0.0
        qty = qty_units / (10 ** self.qty_scale[symbol])
        px = price / (10 ** self.price_scale[symbol])
        return qty * px * (10 ** self.quote_scale)

    # -- order helpers ----------------------------------------------------
    def next_id(self, seq, symbol):
        self.order_counter += 1
        return "o%d-%s-%d" % (seq, symbol, self.order_counter)

    def buy_order(self, seq, symbol, notional_units):
        return {
            "side": "buy",
            "client_id": self.next_id(seq, symbol),
            "symbol": symbol,
            "notional_quote_units": str(int(notional_units)),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def sell_order(self, seq, symbol, qty_units):
        return {
            "side": "sell",
            "client_id": self.next_id(seq, symbol),
            "symbol": symbol,
            "qty": str(int(qty_units)),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    # -- main decision ----------------------------------------------------
    def decide(self, batch):
        seq = int(batch["seq"])
        for bar in batch["bars"]:
            sym = bar["symbol"]
            if sym in self.closes:
                self.closes[sym].append(int(bar["c"]))
                self.last_price[sym] = int(bar["c"])
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled":
                self.filled_trades += 1
        if seq < self.warmup:
            return []
        trading_bar = seq - self.warmup
        account = batch["account"]
        cash = int(account["cash_quote_units"])
        equity = int(account["equity_quote_units"]) or cash or 1
        held = {p["symbol"]: int(p["qty"]) for p in account["positions"]}
        orders = []
        exiting = set()

        # Hourly risk exit: a held name that breaks under its 12-bar EMA
        # while its 6-bar momentum is negative is sold in full, whatever
        # the rebalance clock says.
        for sym in self.symbols:
            if held.get(sym, 0) <= 0 or len(self.closes[sym]) < 36:
                continue
            f = self.features(sym)
            if f is None:
                continue
            line = ema(self.closes[sym][-36:], STOP_EMA) * STOP_GAP
            if self.closes[sym][-1] < line and f["r6"] < 0:
                orders.append(self.sell_order(seq, sym, held[sym]))
                exiting.add(sym)

        if trading_bar % REBALANCE_EVERY != 0:
            orders.extend(self.trade_count_fallback(seq, trading_bar, held, cash, equity, exiting))
            return orders[: self.max_orders]

        feats = {s: self.features(s) for s in self.symbols}
        if any(f is None for f in feats.values()):
            return orders[: self.max_orders]
        ranked = sorted(self.symbols, key=lambda s: -feats[s]["score"])
        in_trend = [s for s in self.symbols
                    if feats[s]["above"] > 0 and feats[s]["cross"] > 0]
        breadth = len(in_trend) / len(self.symbols)
        chosen = [s for s in ranked[:TOP_K]
                  if feats[s]["above"] > 0 and feats[s]["cross"] > 0
                  and feats[s]["r24"] > -0.005]
        target = {s: 0.0 for s in self.symbols}
        exposure = FULL_EXPOSURE * (breadth ** BREADTH_POWER)
        if chosen and exposure > 0.02:
            weight = min(MAX_WEIGHT, exposure / len(chosen))
            for sym in chosen:
                target[sym] = weight
        else:
            # Nothing qualifies: keep a 4% probe book in the least-weak
            # names so the entry still trades and can re-risk quickly if
            # the tape turns, instead of sitting frozen for 72 hours.
            for sym in ranked[:4]:
                target[sym] = PROBE_EXPOSURE / 4.0

        # Sells and trims first, then buys sized only from cash on hand
        # (pending sell proceeds are not spent before they exist).
        buy_budget = cash * 0.99
        planned_buys = []
        for sym in self.symbols:
            if sym in exiting:
                continue
            qty = held.get(sym, 0)
            current = self.position_value_units(sym, qty) / equity
            if target[sym] <= 0.0 and qty > 0:
                orders.append(self.sell_order(seq, sym, qty))
            elif target[sym] > current + BUY_DRIFT:
                planned_buys.append((sym, (target[sym] - current) * equity))
            elif qty > 0 and current > target[sym] + TRIM_DRIFT:
                sell_frac = (current - target[sym]) / current
                orders.append(self.sell_order(seq, sym, int(qty * sell_frac)))
        for sym, notional in planned_buys:
            notional = min(notional, buy_budget)
            if notional >= max(self.min_notional, 1):
                orders.append(self.buy_order(seq, sym, notional))
                buy_budget -= notional
        return orders[: self.max_orders]

    def trade_count_fallback(self, seq, trading_bar, held, cash, equity, exiting):
        """Guardrail insurance: the contest wants at least 8 trades.

        Normal rebalancing clears that easily, but a frozen tape with a
        probe book already in place might not.  From trading bar 56, if
        fewer than 8 fills have landed, buy a 1%-of-equity slice of each
        unheld name (strongest first) until the count is safely met; the
        slices are small enough that fees cannot move the result.
        """
        if trading_bar < 56 or self.filled_trades >= 8:
            return []
        feats = {s: self.features(s) for s in self.symbols}
        ranked = sorted(
            self.symbols,
            key=lambda s: -(feats[s]["score"] if feats[s] else -9.0),
        )
        extra = []
        need = 8 - self.filled_trades
        budget = cash * 0.99
        for sym in ranked:
            if need <= 0:
                break
            if held.get(sym, 0) > 0 or sym in exiting:
                continue
            notional = min(equity * 0.01, budget)
            if notional >= max(self.min_notional, 1):
                extra.append(self.buy_order(seq, sym, notional))
                budget -= notional
                need -= 1
        return extra


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            orders = bot.decide(msg) if bot is not None else []
            reply = {"type": "reply", "seq": msg["seq"], "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
