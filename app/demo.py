"""Internal-only demo trading ledger; no exchange order APIs are used."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from datetime import datetime, timezone
from typing import Optional
from uuid import uuid4


class Side(str, Enum):
    LONG = "LONG"
    SHORT = "SHORT"


@dataclass
class DemoPosition:
    symbol: str
    side: Side
    entry: float
    stop: float
    initial_stop: float
    quantity_initial: float
    quantity_remaining: float
    tp1: float
    tp2: float
    tp3: float
    tp1_done: bool = False
    tp2_done: bool = False
    tp3_done: bool = False
    closed: bool = False
    realized_pnl: float = 0.0
    opened_at: str | None = None
    # None means a legacy position that reserved the full configured margin.
    margin_allocated: float | None = None
    legs: list[dict] = field(default_factory=list)
    single_target: bool = False
    trade_id: str = field(default_factory=lambda: uuid4().hex)
    method: str = "ORDER_BLOCK"
    signal_sources: tuple[str, ...] = ()
    # Per-position staged exits; legacy/HOKAS positions retain 33% / 33% / remainder.
    tp1_fraction: float = 0.33
    tp2_fraction: float = 0.33

    @property
    def risk_distance(self) -> float:
        return abs(self.entry - self.initial_stop)


class PositionBook(dict):
    """Trade-ID keyed ledger with legacy symbol lookup compatibility."""

    def _by_symbol(self, symbol: str):
        matches = [p for p in self.values() if p.symbol == symbol]
        if not matches:
            raise KeyError(symbol)
        active = [p for p in matches if not p.closed]
        return (active or matches)[-1]

    def __getitem__(self, key):
        try:
            return super().__getitem__(key)
        except KeyError:
            if isinstance(key, str):
                return self._by_symbol(key)
            raise

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default


@dataclass
class DemoAccount:
    initial_balance: float = 100.0
    margin_per_trade: float = 5.0
    leverage: float = 5.0
    fee_rate: float = 0.0005
    balance: Optional[float] = None
    positions: dict[str, DemoPosition] = field(default_factory=PositionBook)

    def __post_init__(self) -> None:
        if self.balance is None:
            self.balance = self.initial_balance
        if self.initial_balance <= 0 or self.margin_per_trade <= 0 or self.leverage <= 0:
            raise ValueError("Demo balance, margin and leverage must be positive.")
        if self.fee_rate < 0:
            raise ValueError("Fee rate cannot be negative.")
        if not isinstance(self.positions, PositionBook):
            self.positions = PositionBook(self.positions)

    def positions_for_symbol(self, symbol: str, *, open_only: bool = False) -> list[DemoPosition]:
        return [
            p for p in self.positions.values()
            if p.symbol == symbol and (not open_only or not p.closed)
        ]

    @staticmethod
    def _source_keys(method: str, signal_sources=()) -> set[str]:
        if signal_sources:
            return {str(source).upper() for source in signal_sources}
        method = str(method).upper()
        if method in {"ORDER_BLOCK", "ORDER_BLOCK_SWEEP", "OB"}:
            return {"OB"}
        if method in {"TRENDLINE", "TL"}:
            return {"TL"}
        if method in {"RSI_BOLLINGER", "RSI"}:
            return {"RSI"}
        return {method}

    def can_open_signal(self, symbol: str, side: Side, method: str, signal_sources=()) -> bool:
        sources = self._source_keys(method, signal_sources)
        active = self.positions_for_symbol(symbol, open_only=True)
        if any(position.side is not side for position in active):
            return False
        for position in active:
            occupied = self._source_keys(position.method, position.signal_sources)
            if sources & occupied:
                return False
        return True

    @property
    def notional(self) -> float:
        return self.margin_per_trade * self.leverage

    @property
    def position(self) -> Optional[DemoPosition]:
        """Compatibility accessor for the most recently opened position."""
        return next(reversed(self.positions.values()), None) if self.positions else None

    @property
    def open_positions(self) -> list[DemoPosition]:
        return [p for p in self.positions.values() if not p.closed]

    @property
    def margin_used(self) -> float:
        return sum(self.margin_per_trade if p.margin_allocated is None else p.margin_allocated for p in self.open_positions)

    @property
    def free_margin(self) -> float:
        assert self.balance is not None
        return max(0.0, self.balance - self.margin_used)

    def open_position(self, symbol: str, side: Side, entry: float, stop: float,
                      opened_at: str | None = None, risk_percent: float | None = None,
                      risk_reward: float | None = None, method: str = "ORDER_BLOCK",
                      signal_sources=(), tp1_fraction: float = 0.33,
                      tp2_fraction: float = 0.33) -> DemoPosition:
        """Open either a legacy fixed-margin position or a Pine-style risk-sized position."""
        if not self.can_open_signal(symbol, side, method, signal_sources):
            raise ValueError(f"An open same-source or opposite-direction trade already exists for {symbol}.")
        if entry <= 0 or stop <= 0:
            raise ValueError("Entry and stop must be positive.")
        if side is Side.LONG and stop >= entry:
            raise ValueError("Long stop must be below entry.")
        if side is Side.SHORT and stop <= entry:
            raise ValueError("Short stop must be above entry.")

        if not (0 < tp1_fraction < 1 and 0 < tp2_fraction < 1 and tp1_fraction + tp2_fraction < 1):
            raise ValueError("Take-profit fractions must be positive and leave a positive TP3 remainder.")
        risk = abs(entry - stop)
        assert self.balance is not None
        if risk_percent is None and risk_reward is None:
            # Keep the old public API stable for legacy positions and existing
            # ledger records. The Pine signal path passes both values explicitly.
            if self.free_margin < self.margin_per_trade:
                raise ValueError("Insufficient free demo margin.")
            qty = self.notional / entry
            notional = self.notional
            margin = self.margin_per_trade
            fee = notional * self.fee_rate
            direction = 1.0 if side is Side.LONG else -1.0
            targets = (
                entry + direction * risk,
                entry + direction * risk * 2.0,
                entry + direction * risk * 2.5,
            )
            single_target = False
        else:
            if (risk_percent is None or risk_reward is None or not 0 < risk_percent <= 100
                    or not 0.5 <= risk_reward <= 10.0):
                raise ValueError("Pine demo mode requires positive risk percent and RR between 0.5 and 10.0.")
            risk_cash = self.balance * risk_percent / 100.0
            qty = risk_cash / risk
            notional = qty * entry
            margin = notional / self.leverage
            if self.free_margin < margin:
                raise ValueError("Insufficient free demo margin for the Pine risk-based position size.")
            fee = notional * self.fee_rate
            direction = 1.0 if side is Side.LONG else -1.0
            # All demo positions use staged management; fractions are stored per position.
            targets = (
                entry + direction * risk,
                entry + direction * risk * 2.0,
                entry + direction * risk * risk_reward,
            )
            single_target = False

        self.balance -= fee
        position = DemoPosition(
            symbol=symbol, side=side, entry=entry, stop=stop, initial_stop=stop,
            quantity_initial=qty, quantity_remaining=qty,
            tp1=targets[0], tp2=targets[1], tp3=targets[2],
            opened_at=opened_at or datetime.now(timezone.utc).isoformat(),
            margin_allocated=margin, single_target=single_target,
            method=method, signal_sources=tuple(signal_sources),
            tp1_fraction=tp1_fraction, tp2_fraction=tp2_fraction,
        )
        self.positions[position.trade_id] = position
        return position
    def add_limit_fill(self, symbol: str, side: Side, entry: float, stop: float, opened_at: str | None = None, leg_number: int = 1, risk_reward: float = 3.0) -> DemoPosition:
        """Add one configured-margin simulated fill to a single aggregated position."""
        if entry <= 0 or stop <= 0:
            raise ValueError("Entry and stop must be positive.")
        if side is Side.LONG and stop >= entry:
            raise ValueError("Long stop must be below entry.")
        if side is Side.SHORT and stop <= entry:
            raise ValueError("Short stop must be above entry.")
        if risk_reward < 2.0:
            raise ValueError("Three-target demo mode requires a final RR of at least 2.0.")
        margin = self.margin_per_trade
        position = self.get_open_position(symbol, "ORDER_BLOCK")
        if position is not None and not position.closed:
            allocated = self.margin_per_trade if position.margin_allocated is None else position.margin_allocated
            if position.side is not side or abs(position.initial_stop - stop) > max(entry, stop) * 1e-10:
                raise ValueError("A pending fill conflicts with the existing demo position.")
            if not position.legs and (position.tp1_done or position.tp2_done or position.tp3_done):
                raise ValueError("Cannot add a limit fill to a legacy position after a profit target has triggered.")
            if allocated + margin > (2.0 * self.margin_per_trade) + 1e-9:
                raise ValueError("The demo position has already used its allocated margin.")
            if self.free_margin < margin:
                raise ValueError("Insufficient free demo margin.")
            new_qty = margin * self.leverage / entry
            old_qty = position.quantity_initial
            total_qty = old_qty + new_qty
            position.entry = (position.entry * old_qty + entry * new_qty) / total_qty
            position.quantity_initial = total_qty
            position.quantity_remaining += new_qty
            position.margin_allocated = allocated + margin
            risk = abs(entry - stop)
            direction = 1.0 if side is Side.LONG else -1.0
            targets_for_leg = (
                entry + direction * risk,
                entry + direction * risk * 2.0,
                entry + direction * risk * risk_reward,
            )
            position.legs.append({
                "number": leg_number, "entry": entry, "stop": stop,
                "quantity_initial": new_qty, "quantity_remaining": new_qty,
                "tp1": targets_for_leg[0], "tp2": targets_for_leg[1], "tp3": targets_for_leg[2],
                "tp1_done": False, "tp2_done": False, "tp3_done": False,
            })
            aggregate_risk = abs(position.entry - position.initial_stop)
            targets = (
                position.entry + direction * aggregate_risk,
                position.entry + direction * aggregate_risk * 2.0,
                position.entry + direction * aggregate_risk * risk_reward,
            )
            position.tp1, position.tp2, position.tp3 = targets
            assert self.balance is not None
            self.balance -= margin * self.leverage * self.fee_rate
            return position
        if self.free_margin < margin:
            raise ValueError("Insufficient free demo margin.")
        qty = margin * self.leverage / entry
        risk = abs(entry - stop)
        direction = 1.0 if side is Side.LONG else -1.0
        targets = (
            entry + direction * risk,
            entry + direction * risk * 2.0,
            entry + direction * risk * risk_reward,
        )
        assert self.balance is not None
        self.balance -= margin * self.leverage * self.fee_rate
        position = DemoPosition(
            symbol=symbol, side=side, entry=entry, stop=stop, initial_stop=stop,
            quantity_initial=qty, quantity_remaining=qty,
            tp1=targets[0], tp2=targets[1], tp3=targets[2],
            opened_at=opened_at or datetime.now(timezone.utc).isoformat(),
            margin_allocated=margin,
            legs=[{
                "number": leg_number, "entry": entry, "stop": stop,
                "quantity_initial": qty, "quantity_remaining": qty,
                "tp1": targets[0], "tp2": targets[1], "tp3": targets[2],
                "tp1_done": False, "tp2_done": False, "tp3_done": False,
            }],
        )
        self.positions[position.trade_id] = position
        return position
    def get_open_position(self, symbol: str, method: str | None = None) -> Optional[DemoPosition]:
        candidates = self.positions_for_symbol(symbol, open_only=True)
        if method is not None:
            wanted = self._source_keys(method)
            candidates = [
                p for p in candidates
                if wanted & self._source_keys(p.method, p.signal_sources)
            ]
        return candidates[-1] if candidates else None

    def _close_fraction(self, pos: DemoPosition, fraction: float, price: float) -> float:
        qty = min(pos.quantity_initial * fraction, pos.quantity_remaining)
        if qty <= 0:
            return 0.0
        direction = 1.0 if pos.side is Side.LONG else -1.0
        gross = (price - pos.entry) * qty * direction
        fee = price * qty * self.fee_rate
        net = gross - fee
        previous_remaining = pos.quantity_remaining
        pos.quantity_remaining = max(0.0, previous_remaining - qty)
        if pos.legs and previous_remaining > 0:
            remaining_ratio = pos.quantity_remaining / previous_remaining
            for leg in pos.legs:
                leg["quantity_remaining"] = max(0.0, leg["quantity_remaining"] * remaining_ratio)
        pos.realized_pnl += net
        assert self.balance is not None
        self.balance += gross - fee
        return net

    def _close_leg_fraction(self, pos: DemoPosition, leg: dict, fraction: float, price: float) -> None:
        qty = min(leg["quantity_initial"] * fraction, leg["quantity_remaining"])
        if qty <= 0:
            return
        direction = 1.0 if pos.side is Side.LONG else -1.0
        gross = (price - leg["entry"]) * qty * direction
        fee = price * qty * self.fee_rate
        leg["quantity_remaining"] = max(0.0, leg["quantity_remaining"] - qty)
        pos.realized_pnl += gross - fee
        assert self.balance is not None
        self.balance += gross - fee

    def _process_limit_legs(self, pos: DemoPosition, high: float, low: float, *, allow_targets: bool = True) -> list[dict[str, float | str]]:
        """Legacy multi-leg positions use the same virtual 1R/2R/2.5R stages."""
        events: list[dict[str, float | str]] = []
        long_side = pos.side is Side.LONG
        stop_hit = low <= pos.stop if long_side else high >= pos.stop
        if stop_hit:
            price = pos.stop
            self._close_fraction(pos, 1.0, price)
            pos.closed = True
            if pos.tp2_done:
                stop_event = "TP1_TRAILING_STOP"
            elif pos.tp1_done and abs(pos.stop - pos.entry) <= max(pos.entry, 1.0) * 1e-10:
                stop_event = "BREAK_EVEN_STOP"
            else:
                stop_event = "STOP"
            events.append({"type": stop_event, "price": price})
            return events

        if not allow_targets:
            return events

        def target_hit(target: float) -> bool:
            return high >= target if long_side else low <= target

        # One stage per completed candle. Each partial closes 33% of the
        # original quantity; the final target closes whatever remains.
        if not pos.tp1_done and target_hit(pos.tp1):
            self._close_fraction(pos, pos.tp1_fraction, pos.tp1)
            pos.tp1_done = True
            pos.stop = pos.entry
            events.append({"type": "TP1", "price": pos.tp1})
            moved_stop_hit = low <= pos.stop if long_side else high >= pos.stop
            if moved_stop_hit:
                self._close_fraction(pos, 1.0, pos.stop)
                pos.closed = True
                events.append({"type": "BREAK_EVEN_STOP", "price": pos.stop})
                return events

        elif pos.tp1_done and not pos.tp2_done and target_hit(pos.tp2):
            self._close_fraction(pos, pos.tp2_fraction, pos.tp2)
            pos.tp2_done = True
            pos.stop = pos.tp1
            events.append({"type": "TP2", "price": pos.tp2})
            moved_stop_hit = low <= pos.stop if long_side else high >= pos.stop
            if moved_stop_hit:
                self._close_fraction(pos, 1.0, pos.stop)
                pos.closed = True
                events.append({"type": "TP1_TRAILING_STOP", "price": pos.stop})
                return events

        elif pos.tp2_done and not pos.tp3_done and target_hit(pos.tp3):
            self._close_fraction(pos, 1.0, pos.tp3)
            pos.tp3_done = True
            pos.closed = True
            events.append({"type": "TP3", "price": pos.tp3})
        return events

    def process_candle(self, high: float, low: float, symbol: Optional[str] = None, *,
                       trade_id: str | None = None,
                       allow_targets: bool = True) -> list[dict[str, float | str]]:
        """Process a completed OHLC range; stops win ambiguous bars.

        Disable targets on a candle with a new limit fill because OHLC cannot
        establish whether its high/low occurred before or after the entry.
        """
        if high < low:
            raise ValueError("Candle high cannot be below low.")
        if symbol is None:
            active = self.open_positions
            if len(active) != 1:
                raise ValueError("Pass symbol when zero or multiple demo positions are open.")
            pos = active[0]
        elif trade_id is not None:
            pos = self.positions.get(trade_id)
        else:
            matches = self.positions_for_symbol(symbol, open_only=True)
            if len(matches) > 1:
                raise ValueError("Pass trade_id when multiple positions are open for this symbol.")
            pos = matches[0] if matches else None
        if pos is None or pos.closed:
            return []
        if pos.method == "SP2L" and pos.single_target:
            long_side = pos.side is Side.LONG
            stop_hit = low <= pos.stop if long_side else high >= pos.stop
            if stop_hit:
                exit_price = pos.stop
                self._close_fraction(pos, 1.0, exit_price)
                pos.closed = True
                return [{"type": "STOP", "price": exit_price}]
            if allow_targets:
                target_hit = high >= pos.tp3 if long_side else low <= pos.tp3
                if target_hit:
                    exit_price = pos.tp3
                    self._close_fraction(pos, 1.0, exit_price)
                    pos.tp1_done = pos.tp2_done = pos.tp3_done = True
                    pos.closed = True
                    return [{"type": "TP", "price": exit_price}]
            return []

        if pos.legs:
            return self._process_limit_legs(pos, high, low, allow_targets=allow_targets)

        events: list[dict[str, float | str]] = []
        long_side = pos.side is Side.LONG
        stop_hit = low <= pos.stop if long_side else high >= pos.stop
        if stop_hit:
            exit_price = pos.stop
            self._close_fraction(pos, 1.0, exit_price)
            pos.closed = True
            if pos.tp2_done:
                exit_type = "TP1_TRAILING_STOP"
            elif pos.tp1_done and abs(pos.stop - pos.entry) <= max(pos.entry, 1.0) * 1e-10:
                exit_type = "BREAK_EVEN_STOP"
            else:
                exit_type = "STOP"
            events.append({"type": exit_type, "price": exit_price})
            return events

        if not allow_targets:
            return events

        def target_hit(target: float) -> bool:
            return high >= target if long_side else low <= target

        # All entries, including Pine risk-sized entries, use three executable
        # targets. Only one stage may advance per completed candle.
        if not pos.tp1_done and target_hit(pos.tp1):
            self._close_fraction(pos, pos.tp1_fraction, pos.tp1)
            pos.tp1_done = True
            pos.stop = pos.entry
            events.append({"type": "TP1", "price": pos.tp1})
            moved_stop_hit = low <= pos.stop if long_side else high >= pos.stop
            if moved_stop_hit:
                self._close_fraction(pos, 1.0, pos.stop)
                pos.closed = True
                events.append({"type": "BREAK_EVEN_STOP", "price": pos.stop})
                return events
        elif pos.tp1_done and not pos.tp2_done and target_hit(pos.tp2):
            self._close_fraction(pos, pos.tp2_fraction, pos.tp2)
            pos.tp2_done = True
            pos.stop = pos.tp1
            events.append({"type": "TP2", "price": pos.tp2})
            moved_stop_hit = low <= pos.stop if long_side else high >= pos.stop
            if moved_stop_hit:
                self._close_fraction(pos, 1.0, pos.stop)
                pos.closed = True
                events.append({"type": "TP1_TRAILING_STOP", "price": pos.stop})
                return events
        elif pos.tp2_done and not pos.tp3_done and target_hit(pos.tp3):
            self._close_fraction(pos, 1.0, pos.tp3)
            pos.tp3_done = True
            pos.closed = True
            events.append({"type": "TP3", "price": pos.tp3})
        return events

    def unrealized_pnl(self, mark_price: float, symbol: Optional[str] = None) -> float:
        if symbol is not None:
            selected = self.positions_for_symbol(symbol)
        else:
            selected = self.open_positions
            if len(selected) > 1:
                raise ValueError("Pass symbol when valuing multiple open positions.")
        total = 0.0
        for pos in selected:
            if pos.closed:
                continue
            direction = 1.0 if pos.side is Side.LONG else -1.0
            total += (mark_price - pos.entry) * pos.quantity_remaining * direction
        return total

    def equity(self, mark_prices: Optional[dict[str, float]] = None) -> float:
        assert self.balance is not None
        unrealized = 0.0
        if mark_prices:
            for symbol, mark in mark_prices.items():
                unrealized += self.unrealized_pnl(mark, symbol)
        return self.balance + unrealized
