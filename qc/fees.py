# region imports
from AlgorithmImports import *
# endregion

class BpsFee(FeeModel):
    """Commission + spread proxy: 2 bp of traded value. Avoids IB per-share fees being
    blown up by split/dividend-adjusted prices (early TQQQ trades at cents when adjusted)."""

    def __init__(self, bps=2.0):
        super().__init__()
        self.rate = bps / 10000.0

    def get_order_fee(self, parameters):
        value = abs(parameters.order.quantity) * parameters.security.price
        return OrderFee(CashAmount(self.rate * value, "USD"))


class FeeInit(BrokerageModelSecurityInitializer):
    """Keep the IB cash-account models, swap only the fee model."""

    def __init__(self, algo):
        super().__init__(algo.brokerage_model, FuncSecuritySeeder(algo.get_last_known_prices))

    def initialize(self, security):
        super().initialize(security)
        security.set_fee_model(BpsFee())
