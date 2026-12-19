"""alpaca-py adapter exposing the old alpaca-trade-api REST surface this repo uses.

Migration (Dec 2026): alpaca-trade-api 3.0.2 no longer installs on Python 3.12.
Call sites keep their old method names/attributes; this module translates them
to the current alpaca-py SDK. Paper trading is the hardcoded default: the
client is paper unless ALPACA_BASE_URL explicitly points at the live endpoint.
"""
import os
from datetime import datetime, timezone

import pandas as pd
from alpaca.data.historical import CryptoHistoricalDataClient, StockHistoricalDataClient
from alpaca.data.requests import (
    CryptoBarsRequest,
    CryptoLatestTradeRequest,
    StockBarsRequest,
    StockLatestQuoteRequest,
    StockLatestTradeRequest,
)
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import OrderClass, OrderSide, OrderType, TimeInForce
from alpaca.trading.requests import (
    LimitOrderRequest,
    MarketOrderRequest,
    StopLossRequest,
    TakeProfitRequest,
)

_TIMEFRAMES = {
    "1Min": TimeFrame(1, TimeFrameUnit.Minute),
    "1Hour": TimeFrame(1, TimeFrameUnit.Hour),
    "1Day": TimeFrame(1, TimeFrameUnit.Day),
    "1Week": TimeFrame(1, TimeFrameUnit.Week),
    "1Month": TimeFrame(1, TimeFrameUnit.Month),
}


def _parse_dt(value):
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


class _Bar:
    """Old-style bar attributes: S, t, o, h, l, c, v."""

    def __init__(self, symbol, bar):
        self.S = symbol
        self.t = bar.timestamp
        self.o, self.h, self.l, self.c, self.v = (
            float(bar.open), float(bar.high), float(bar.low),
            float(bar.close), float(bar.volume),
        )


class _BarSet:
    """Iterable of _Bar with a .df like the old SDK (MultiIndex symbol/timestamp)."""

    def __init__(self, bars_by_symbol):
        self._bars = [_Bar(sym, b) for sym, bars in bars_by_symbol.items() for b in bars]

    def __iter__(self):
        return iter(self._bars)

    @property
    def df(self):
        if not self._bars:
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        rows = [{
            "symbol": b.S, "timestamp": b.t, "open": b.o, "high": b.h,
            "low": b.l, "close": b.c, "volume": b.v,
        } for b in self._bars]
        return pd.DataFrame(rows).set_index(["symbol", "timestamp"]).sort_index()


class REST:
    """Drop-in replacement for alpaca_trade_api.REST (subset used by this repo)."""

    def __init__(self, key_id=None, secret_key=None, base_url=None, api_version="v2"):
        self._key = key_id or os.getenv("ALPACA_API_KEY")
        self._secret = secret_key or os.getenv("ALPACA_SECRET_KEY")
        url = base_url or os.getenv("ALPACA_BASE_URL", "https://paper-api.alpaca.markets")
        # Paper unless the URL explicitly names the live endpoint.
        self._paper = "paper" in url
        self._clients = {}

    def _client(self, name, cls, **kw):
        # Lazy: importing a module must not require keys; first real call does.
        if name not in self._clients:
            if not self._key or not self._secret:
                raise RuntimeError(
                    "Alpaca keys missing: set ALPACA_API_KEY / ALPACA_SECRET_KEY "
                    "(paper keys from alpaca.markets) in .env")
            self._clients[name] = cls(self._key, self._secret, **kw)
        return self._clients[name]

    @property
    def _trading(self):
        return self._client("trading", TradingClient, paper=self._paper)

    @property
    def _stocks(self):
        return self._client("stocks", StockHistoricalDataClient)

    @property
    def _crypto(self):
        return self._client("crypto", CryptoHistoricalDataClient)

    # --- account / clock / positions ---
    def get_account(self):
        return self._trading.get_account()

    def get_clock(self):
        return self._trading.get_clock()

    def list_positions(self):
        return self._trading.get_all_positions()

    def close_all_positions(self, cancel_orders=True):
        return self._trading.close_all_positions(cancel_orders=cancel_orders)

    def cancel_all_orders(self):
        return self._trading.cancel_orders()

    # --- market data ---
    def get_latest_trade(self, symbol):
        req = StockLatestTradeRequest(symbol_or_symbols=symbol)
        return self._stocks.get_stock_latest_trade(req)[symbol]

    def get_latest_quote(self, symbol):
        req = StockLatestQuoteRequest(symbol_or_symbols=symbol)
        return self._stocks.get_stock_latest_quote(req)[symbol]

    def get_bars(self, symbol_or_symbols, timeframe, start=None, end=None,
                 limit=None, adjustment=None, feed=None, **_kw):
        symbols = [symbol_or_symbols] if isinstance(symbol_or_symbols, str) else list(symbol_or_symbols)
        kwargs = dict(
            symbol_or_symbols=symbols,
            timeframe=_TIMEFRAMES[timeframe],
            start=_parse_dt(start) or datetime(2016, 1, 1, tzinfo=timezone.utc),
            end=_parse_dt(end),
            limit=limit,
        )
        if adjustment:
            kwargs["adjustment"] = adjustment
        if feed:
            kwargs["feed"] = feed
        data = self._stocks.get_stock_bars(StockBarsRequest(**kwargs)).data
        return _BarSet(data)

    def get_crypto_bars(self, symbols, timeframe, start=None, end=None, limit=None, **_kw):
        req = CryptoBarsRequest(
            symbol_or_symbols=list(symbols),
            timeframe=_TIMEFRAMES[timeframe],
            start=_parse_dt(start) or datetime(2016, 1, 1, tzinfo=timezone.utc),
            end=_parse_dt(end),
            limit=limit,
        )
        return _BarSet(self._crypto.get_crypto_bars(req).data)

    def get_latest_crypto_trades(self, symbols):
        req = CryptoLatestTradeRequest(symbol_or_symbols=list(symbols))
        return self._crypto.get_crypto_latest_trade(req)

    # --- orders ---
    def submit_order(self, symbol, qty=None, notional=None, side="buy",
                     type="market", time_in_force="day", limit_price=None,
                     extended_hours=False, order_class=None,
                     stop_loss=None, take_profit=None, **_kw):
        common = dict(
            symbol=symbol,
            qty=qty,
            notional=notional,
            side=OrderSide(side),
            time_in_force=TimeInForce(time_in_force),
            extended_hours=extended_hours,
        )
        if order_class:
            common["order_class"] = OrderClass(order_class)
        if stop_loss:
            common["stop_loss"] = StopLossRequest(stop_price=stop_loss["stop_price"])
        if take_profit:
            common["take_profit"] = TakeProfitRequest(limit_price=take_profit["limit_price"])
        if OrderType(type) == OrderType.LIMIT:
            req = LimitOrderRequest(limit_price=limit_price, **common)
        else:
            req = MarketOrderRequest(**common)
        return self._trading.submit_order(req)
