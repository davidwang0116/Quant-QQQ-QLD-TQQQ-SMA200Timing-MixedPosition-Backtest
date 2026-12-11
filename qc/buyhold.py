# region imports
from AlgorithmImports import *
# endregion

from fees import FeeInit
# Buy-and-hold benchmark, same execution settings as the strategy ports.
PARAMS = {"ticker": "QQQ", "start": "2000-01-01", "end": "2026-12-09", "cash": 100000}


class BuyHold(QCAlgorithm):
    def initialize(self):
        p = PARAMS
        s = datetime.strptime(self.get_parameter("start", p["start"]), "%Y-%m-%d")
        e = datetime.strptime(self.get_parameter("end", p["end"]), "%Y-%m-%d")
        self.set_start_date(s.year, s.month, s.day)
        self.set_end_date(e.year, e.month, e.day)
        self.set_cash(p["cash"])
        self.set_brokerage_model(BrokerageName.INTERACTIVE_BROKERS_BROKERAGE, AccountType.MARGIN)  # margin acct: no T+1 settlement lock; weights stay <= 99%
        self.set_security_initializer(FeeInit(self))
        self.sym = self.add_equity(self.get_parameter("ticker", p["ticker"]), Resolution.DAILY).symbol
        self.set_benchmark(self.sym)

    def on_data(self, data):
        if not self.portfolio.invested and data.bars.contains_key(self.sym):
            self.set_holdings(self.sym, 0.99)
