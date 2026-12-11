# region imports
from AlgorithmImports import *
# endregion

from fees import FeeInit
# QQQ SMA200 timing + dip DCA (QQQ / QLD / TQQQ) and Combo 60/30/10 -- QuantConnect LEAN port
#   Bull zone : QQQ close > SMA200 * buy_thr  and QQQ daily return <= dip  -> buy one tranche
#   Bear exit : QQQ close < SMA200 * sell_thr                               -> sell the whole sleeve
#   Tranche   : sleeve value / max_tranches (last tranche = all remaining sleeve cash)
# mode: "QQQ" | "QLD" | "TQQQ" | "COMBO" (60% QQQ buy-hold + 30% QLD timing + 10% TQQQ timing,
# sleeves are never rebalanced against each other, as in the original engine).
# Signals on the daily close; orders fill at the next open (the original filled on the same close).

PARAMS = {"mode": "COMBO", "buy_thr": 1.03, "sell_thr": 0.83, "dip": -0.01, "tranches": 5,
          "ma": 200, "start": "2010-03-01", "end": "2026-12-09", "cash": 100000}


class Sleeve:
    def __init__(self, name, symbol, cash, timing):
        self.name, self.symbol, self.cash, self.timing = name, symbol, cash, timing
        self.shares = 0
        self.tranches = 0


class SMA200Mix(QCAlgorithm):
    def initialize(self):
        p = PARAMS
        g = self.get_parameter
        self.mode = g("mode", p["mode"])
        self.buy_thr = float(g("buy_thr", p["buy_thr"]))
        self.sell_thr = float(g("sell_thr", p["sell_thr"]))
        self.dip = float(g("dip", p["dip"]))
        self.max_tr = int(g("tranches", p["tranches"]))
        ma = int(g("ma", p["ma"]))
        s = datetime.strptime(g("start", p["start"]), "%Y-%m-%d")
        e = datetime.strptime(g("end", p["end"]), "%Y-%m-%d")
        self.set_start_date(s.year, s.month, s.day)
        self.set_end_date(e.year, e.month, e.day)
        cash = p["cash"]
        self.set_cash(cash)
        self.set_brokerage_model(BrokerageName.INTERACTIVE_BROKERS_BROKERAGE, AccountType.MARGIN)  # margin acct: no T+1 settlement lock; weights stay <= 99%
        self.set_security_initializer(FeeInit(self))
        self.qqq = self.add_equity("QQQ", Resolution.DAILY).symbol
        self.qld = self.add_equity("QLD", Resolution.DAILY).symbol
        self.tqqq = self.add_equity("TQQQ", Resolution.DAILY).symbol
        self.ma = self.sma(self.qqq, ma, Resolution.DAILY)
        self.set_benchmark(self.qqq)
        self.set_warm_up(ma + 5, Resolution.DAILY)
        usable = cash * 0.995  # small buffer for fees
        if self.mode == "COMBO":
            self.sleeves = [Sleeve("BH", self.qqq, usable * 0.6, False),
                            Sleeve("QLD", self.qld, usable * 0.3, True),
                            Sleeve("TQQQ", self.tqqq, usable * 0.1, True)]
        else:
            sym = {"QQQ": self.qqq, "QLD": self.qld, "TQQQ": self.tqqq}[self.mode]
            self.sleeves = [Sleeve(self.mode, sym, usable, True)]
        self.by_tag = {s.name: s for s in self.sleeves}
        self.prev_close = None
        self.days = 0
        self.days_in = 0

    def _order(self, sleeve, qty, why):
        if qty != 0:
            self.market_order(sleeve.symbol, qty, tag=sleeve.name + "|" + why)

    def on_order_event(self, ev):
        if ev.status != OrderStatus.FILLED and ev.status != OrderStatus.PARTIALLY_FILLED:
            return
        order = self.transactions.get_order_by_id(ev.order_id)
        sl = self.by_tag.get((order.tag or "").split("|")[0])
        if sl is None:
            return
        sl.shares += ev.fill_quantity
        sl.cash -= ev.fill_quantity * ev.fill_price + ev.order_fee.value.amount

    def on_data(self, data):
        if not data.bars.contains_key(self.qqq):
            return
        qp = data.bars[self.qqq].close
        ret = None if self.prev_close is None else qp / self.prev_close - 1
        self.prev_close = qp
        if self.is_warming_up or not self.ma.is_ready:
            return
        ma = self.ma.current.value
        self.days += 1
        for sl in self.sleeves:
            if not data.bars.contains_key(sl.symbol):
                continue
            price = data.bars[sl.symbol].close
            if not sl.timing:
                if sl.shares == 0 and sl.tranches == 0:
                    sl.tranches = 1
                    self._order(sl, int(sl.cash / price), "BH")
                continue
            if qp < ma * self.sell_thr:
                if sl.shares > 0:
                    self._order(sl, -sl.shares, "BEAR")
                sl.tranches = 0
            elif (qp > ma * self.buy_thr and ret is not None and ret <= self.dip
                  and sl.tranches < self.max_tr and sl.cash > price):
                sl.tranches += 1
                value = sl.cash + sl.shares * price
                spend = sl.cash if sl.tranches == self.max_tr else min(value / self.max_tr, sl.cash)
                # leave 0.3% headroom for an adverse open gap and commission
                self._order(sl, int(spend * 0.997 / price), f"DIP{sl.tranches}")
        if any(sl.timing and sl.shares > 0 for sl in self.sleeves):
            self.days_in += 1

    def on_end_of_algorithm(self):
        self.set_runtime_statistic("InMarket%", f"{100*self.days_in/max(self.days,1):.1f}")
