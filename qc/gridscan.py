# region imports
from AlgorithmImports import *
import numpy as np
import pandas as pd
import itertools
# endregion
# Parameter scan for the GitHub strategy ports, run inside QuantConnect on QC daily data.
# Fast vectorised/loop simulators: signal on the close, position changes at the next open,
# 2 bp cost per unit of turnover. Parameters are chosen on the in-sample window only
# (by Sharpe), then reported out of sample. Final picks are re-validated with real LEAN backtests.

COST = 0.0002


def stats(r):
    r = r.dropna()
    if len(r) < 20:
        return (np.nan, np.nan, np.nan)
    eq = (1 + r).cumprod()
    yrs = (r.index[-1] - r.index[0]).days / 365.25
    cagr = eq.iloc[-1] ** (1 / yrs) - 1
    mdd = (eq / eq.cummax() - 1).min()
    sh = r.mean() / r.std() * np.sqrt(252) if r.std() > 0 else 0
    return (cagr, mdd, sh)


class GridScan(QCAlgorithm):
    def initialize(self):
        self.set_start_date(2026, 12, 1)
        self.set_end_date(2026, 12, 2)
        which = self.get_parameter("which", "vacation")
        syms = {t: self.add_equity(t, Resolution.DAILY).symbol for t in ["QQQ", "QLD", "TQQQ"]}
        start = datetime(1999, 1, 1) if which == "vacation" else datetime(2009, 1, 1)
        h = self.history(list(syms.values()), start, datetime(2026, 12, 10), Resolution.DAILY)
        lv = set(h.index.get_level_values(0))
        o = pd.DataFrame({t: h.loc[s]["open"] for t, s in syms.items() if s in lv})
        c = pd.DataFrame({t: h.loc[s]["close"] for t, s in syms.items() if s in lv})
        o.index = pd.to_datetime(o.index).normalize()
        c.index = pd.to_datetime(c.index).normalize()
        self.o, self.c = o, c
        rows = getattr(self, "scan_" + which)()
        df = pd.DataFrame(rows)
        self.object_store.save(f"gridscan_{which}.csv", df.to_csv(index=False))
        self.log(f"ROWS {len(df)}")
        df = df.round(4)
        ranked = df.sort_values("is_sharpe", ascending=False)
        if "mode" in df:
            ranked = ranked.groupby("mode", sort=False).head(8).sort_values(["mode", "is_sharpe"], ascending=[True, False])
        for line in ranked.head(32).to_csv(index=False).splitlines():
            self.log("TOP," + line)
        for line in df[df["default"] >= 1].to_csv(index=False).splitlines():
            self.log("DEF," + line)

    # position series w_t (decided on close t, per asset) -> daily returns with next-open execution
    def run_weights(self, W):
        o, c = self.o[W.columns], self.c[W.columns]
        prev_c = c.shift(1)
        held = W.shift(1).fillna(0)      # position decided at close t-1 ...
        before = W.shift(2).fillna(0)    # ... traded at open t; before that the old position
        gap = (o / prev_c - 1).fillna(0)
        intra = (c / o - 1).fillna(0)
        r = ((1 + (before * gap).sum(axis=1)) * (1 + (held * intra).sum(axis=1)) - 1)
        turn = (held - before).abs().sum(axis=1)
        return r - turn * COST

    def split(self, r, is_end, oos_start, full_start):
        r = r[r.index >= full_start]
        a = stats(r[r.index <= is_end])
        b = stats(r[r.index >= oos_start])
        f = stats(r)
        return dict(is_cagr=a[0], is_mdd=a[1], is_sharpe=a[2], oos_cagr=b[0], oos_mdd=b[1],
                    oos_sharpe=b[2], full_cagr=f[0], full_mdd=f[1], full_sharpe=f[2])

    def scan_vacation(self):
        q = self.c["QQQ"].dropna()
        rows = []
        for ma, k in itertools.product([150, 200, 250], np.round(np.arange(0.75, 1.051, 0.01), 2)):
            sig = (q >= q.rolling(ma).mean() * k).astype(float)
            W = pd.DataFrame({"QQQ": sig}).reindex(self.c.index).fillna(0)
            d = self.split(self.run_weights(W), "2012-12-31", "2013-01-01", "2000-01-03")
            d.update(ma=ma, k=k, cash_pct=1 - sig[sig.index >= "2000-01-03"].mean(),
                     default=int(ma == 200 and k == 0.83))
            rows.append(d)
        bh = pd.DataFrame({"QQQ": pd.Series(1.0, index=self.c.index)})
        d = self.split(self.run_weights(bh), "2012-12-31", "2013-01-01", "2000-01-03")
        d.update(ma=0, k=0, cash_pct=0, default=2)
        rows.append(d)
        return rows

    def scan_trend(self):
        q = self.c["QQQ"].dropna()
        rows = []
        for ml, mm, th in itertools.product([100, 150, 200, 250], [20, 30, 50, 100],
                                            [0.80, 0.83, 0.86, 0.90, 0.94, 0.97, 1.00]):
            if mm >= ml:
                continue
            L, M = q.rolling(ml).mean(), q.rolling(mm).mean()
            st = np.where(q <= L * th, 0, np.where(q <= L, 1, np.where(q <= M, 2, 3)))
            st = pd.Series(st, index=q.index)
            W = pd.DataFrame({"QQQ": (st == 1) * 1.0, "QLD": (st == 2) * 1.0, "TQQQ": (st == 3) * 1.0})
            W = W.reindex(self.c.index).fillna(0)
            d = self.split(self.run_weights(W), "2018-12-31", "2019-01-01", "2010-03-01")
            d.update(ma_long=ml, ma_mid=mm, thresh=th, default=int(ml == 200 and mm == 50 and th == 0.83))
            rows.append(d)
        return rows

    def sim_dca(self, asset, buy, sell, dip, ntr, ma=200):
        q = self.c["QQQ"]
        m = q.rolling(ma).mean()
        ret = q.pct_change()
        px_o, px_c = self.o[asset].values, self.c[asset].values
        qv, mv, rv = q.values, m.values, ret.values
        idx, first = q.index, pd.Timestamp("2010-03-01")
        cash, sh, tr = 1.0, 0.0, 0
        pend = 0.0          # shares to trade at the next open (+ buy, - sell)
        nav = np.full(len(qv), np.nan)
        for i in range(len(qv)):
            if pend != 0 and not np.isnan(px_o[i]):
                cash -= pend * px_o[i] + abs(pend * px_o[i]) * COST
                sh += pend
                pend = 0.0
            if np.isnan(px_c[i]):
                continue
            nav[i] = cash + sh * px_c[i]
            if np.isnan(mv[i]) or idx[i] < first:
                continue
            if qv[i] < mv[i] * sell:
                if sh > 0:
                    pend = -sh
                tr = 0
            elif qv[i] > mv[i] * buy and rv[i] <= dip and tr < ntr and cash > 1e-9:
                tr += 1
                spend = cash if tr == ntr else min(nav[i] / ntr, cash)
                pend = spend * 0.997 / px_c[i]
        return pd.Series(nav, index=q.index).pct_change()

    def scan_mix(self):
        rows = []
        grid = itertools.product([1.00, 1.01, 1.03, 1.05], [0.80, 0.83, 0.86, 0.90, 0.95, 0.97, 1.00],
                                 [-0.005, -0.01, -0.02], [1, 3, 5])
        bh = self.c["QQQ"].pct_change()
        for buy, sell, dip, ntr in grid:
            if sell >= buy:
                continue
            r_qld = self.sim_dca("QLD", buy, sell, dip, ntr)
            r_tq = self.sim_dca("TQQQ", buy, sell, dip, ntr)
            r_qqq = self.sim_dca("QQQ", buy, sell, dip, ntr)
            for name, r in (("QQQ", r_qqq), ("QLD", r_qld), ("TQQQ", r_tq)):
                d = self.split(r, "2018-12-31", "2019-01-01", "2010-03-01")
                d.update(mode=name, buy=buy, sell=sell, dip=dip, tranches=ntr,
                         default=int(buy == 1.03 and sell == 0.83 and dip == -0.01 and ntr == 5))
                rows.append(d)
            # combo: unrebalanced sleeves -> build NAV from sleeve NAVs
            sub = {}
            for nm, r in (("bh", bh), ("qld", r_qld), ("tq", r_tq)):
                rr = r[r.index >= "2010-03-01"].fillna(0)
                sub[nm] = (1 + rr).cumprod()
            rc = (0.6 * sub["bh"] + 0.3 * sub["qld"] + 0.1 * sub["tq"]).pct_change()
            # IS / OOS for combo restart sleeves at the OOS start to stay honest
            d = self.split(rc, "2018-12-31", "2019-01-01", "2010-03-01")
            oos = {}
            for nm, r in (("bh", bh), ("qld", r_qld), ("tq", r_tq)):
                rr = r[r.index >= "2019-01-01"].fillna(0)
                oos[nm] = (1 + rr).cumprod()
            s = stats((0.6 * oos["bh"] + 0.3 * oos["qld"] + 0.1 * oos["tq"]).pct_change())
            d.update(oos_cagr=s[0], oos_mdd=s[1], oos_sharpe=s[2])
            d.update(mode="COMBO", buy=buy, sell=sell, dip=dip, tranches=ntr,
                     default=int(buy == 1.03 and sell == 0.83 and dip == -0.01 and ntr == 5))
            rows.append(d)
        return rows
