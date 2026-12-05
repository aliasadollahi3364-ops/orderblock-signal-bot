"""Python port of WEEX_OrderBlock_Trendline_Improved_v6.pine.
Closed 4H/15m candles only; independent OB and trendline entry routes.
"""
from __future__ import annotations
from collections import deque
from dataclasses import dataclass, replace
from typing import Deque, Optional
from app.rsi_bollinger import RSIBollingerEngine

@dataclass(frozen=True)
class Candle:
    timestamp: int
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    def __post_init__(self):
        if self.high < max(self.open,self.close,self.low) or self.low > min(self.open,self.close,self.high):
            raise ValueError("Candle high/low is inconsistent with OHLC.")
        if min(self.open,self.high,self.low,self.close) <= 0 or self.volume < 0:
            raise ValueError("OHLC prices must be positive and volume non-negative.")

@dataclass
class StrategyConfig:
    pivot4:int=3; body_len:int=10; ob_search:int=12; max_stored_ob:int=200
    ob_atr_len:int=14; min_bos_body_atr:float=.65; min_bos_body_avg:float=1.20
    min_break_atr:float=.10; max_ob_candle_range_atr:float=2.50
    min_ob_score:int=70; ob_volume_length:int=20
    pivot15:int=3; max_wait:int=17; atr_len:int=7
    use_trend_filter:bool=True; require_ob_touch:bool=True; use_touch_freshness:bool=True
    max_bars_since_touch:int=14; use_choch_strength:bool=True; min_choch_body_atr:float=.85
    retest_atr:float=.15; use_confirm_strength:bool=True; min_confirm_body_atr:float=.20
    enable_trendline_signals:bool=True; use_sma200_trendline_filter:bool=True
    trendline_ob_distance_atr:float=.75
    trendline_max_pivot_gap_bars:int=48
    trendline_max_pivot_age_bars:int=64
    # Legacy persisted tolerance retained for backward compatibility; two confirmed pivots define trendlines.
    trendline_touch_tolerance_atr:float=.35; trendline_retest_atr:float=.15
    trendline_pullback_max_wait:int=12; trendline_ob_touch_tolerance_atr:float=.35
    require_trendline_pullback:bool=True
    risk_percent:float=1.; risk_reward:float=2.5; sl_buffer_atr:float=2.
    use_ob_boundary_sl:bool=True; use_trailing_stop:bool=False; trailing_atr_mult:float=1.5
    sma_length:int=200; use_sma200_filter:bool=True; min_tick:float=1e-8
    enable_rsi_divergence:bool=True; rsi_length:int=14
    divergence_pivot_length:int=5; rsi_divergence_lookback:int=20; max_divergence_lines:int=30
    enable_rsi_engine:bool=True; rsi_engine_length:int=14
    rsi_smooth_mode:str="EMA"; rsi_smooth_length:int=5
    rsi_signal_mode:str="EMA"; rsi_signal_length:int=9; rsi_bb_length:int=20
    rsi_extreme_high:int=69; rsi_extreme_low:int=23
    rsi_require_ob:bool=True; rsi_ob_distance_atr:float=.75
    rsi_require_trend_alignment:bool=False
    rsi_sl_mode:str="ATR"; rsi_atr_length:int=7
    rsi_atr_multiplier:float=1.5; rsi_fixed_sl_percent:float=.50
    rsi_risk_reward:float=2.5
    entry_mode:str="ANY"
    confluence_window:int=12
    full_confluence_risk_mult:float=1.0
    def __post_init__(self):
        for key in ("pivot4","body_len","ob_search","max_stored_ob","ob_atr_len","ob_volume_length",
                    "pivot15","max_wait","atr_len","max_bars_since_touch","trendline_pullback_max_wait",
                    "trendline_max_pivot_gap_bars","trendline_max_pivot_age_bars",
                    "sma_length","rsi_length","divergence_pivot_length","rsi_divergence_lookback","max_divergence_lines",
                    "rsi_engine_length","rsi_smooth_length","rsi_signal_length","rsi_bb_length","rsi_atr_length",
                    "confluence_window"):
            if getattr(self,key)<1: raise ValueError(f"{key} must be positive")
        if self.min_tick<=0: raise ValueError("min_tick must be positive")
        if self.rsi_smooth_mode not in {"NONE","EMA","SMA","RMA"}: raise ValueError("Invalid RSI smoothing mode")
        if self.rsi_signal_mode not in {"EMA","SMA","RMA"}: raise ValueError("Invalid RSI signal mode")
        if self.rsi_sl_mode not in {"SIGNAL_CANDLE","ATR","FIXED_PERCENT"}: raise ValueError("Invalid RSI stop mode")
        if not 0<=self.rsi_extreme_low<self.rsi_extreme_high<=100: raise ValueError("Invalid RSI extreme levels")
        if self.rsi_ob_distance_atr<0 or self.rsi_atr_multiplier<=0 or self.rsi_fixed_sl_percent<=0: raise ValueError("Invalid RSI risk settings")
        if not 0.1<=self.rsi_risk_reward<=10.0: raise ValueError("rsi_risk_reward must be between 0.1 and 10")
        if self.entry_mode not in {"ANY","TWO","ALL"}: raise ValueError("entry_mode must be ANY, TWO, or ALL")
        if not 0.5<=self.full_confluence_risk_mult<=3.0: raise ValueError("full_confluence_risk_mult must be between 0.5 and 3.0")

@dataclass
class OrderBlock:
    direction:int; top:float; bottom:float; origin_time:int; score:float
    active:bool=True; used:bool=False; touched:bool=False; touch_bar:Optional[int]=None
    has_choch:bool=False; choch_level:Optional[float]=None; choch_bar:Optional[int]=None
    retest_bar:Optional[int]=None; sweep_bar:Optional[int]=None
    sweep_extreme:Optional[float]=None; sweep_confirm_level:Optional[float]=None

@dataclass(frozen=True)
class EarlyWarning:
    symbol:str; side:str; timestamp:int; break_price:float
    trendline_level:Optional[float]; stop:float
    ob_top:Optional[float]; ob_bottom:Optional[float]
    kind:str="CONFIRMED_ENTRY"; risk_reward:float=2.5
    rsi_divergence:str="NONE"; rsi_value:Optional[float]=None

@dataclass(frozen=True)
class Signal:
    symbol:str; side:str; timestamp:int; entry:float; stop:float; atr:float
    ob_time:Optional[int]; ob_top:Optional[float]; ob_bottom:Optional[float]
    trend4h:int; sma200:Optional[float]; method:str="ORDER_BLOCK"
    risk_reward:float=2.5; volume_weighted_price:Optional[float]=None
    rsi_divergence:str="NONE"; rsi_value:Optional[float]=None; ob_score:Optional[float]=None
    divergence_lines:tuple[tuple[int,float,int,float,str], ...]=()
    signal_count:int=1
    risk_multiplier:float=1.0
    signal_sources:tuple[str,...]=()
    @property
    def risk_distance(self): return abs(self.entry-self.stop)
    @property
    def target(self): return self.entry+self.risk_distance*self.risk_reward*(1 if self.side=="BUY" else -1)

def _sma(values:list[float],length:int)->Optional[float]:
    return sum(values[-length:])/length if len(values)>=length else None
def _tr(c:Candle,previous:Optional[float])->float:
    return c.high-c.low if previous is None else max(c.high-c.low,abs(c.high-previous),abs(c.low-previous))
def _atr(values:list[float],length:int)->Optional[float]:
    if len(values)<length:return None
    result=sum(values[:length])/length
    for value in values[length:]:result=(result*(length-1)+value)/length
    return result

class OrderBlockStrategy:
    """Confirmed-candle Python port of the user's improved Pine v6 strategy."""
    def __init__(self,symbol:str,config:Optional[StrategyConfig]=None):
        self.symbol=symbol; self.cfg=config or StrategyConfig()
        self.candles4:list[Candle]=[]; self.candles15:list[Candle]=[]
        self.order_blocks:list[OrderBlock]=[]; self.trend4h=0
        self.last_ph4=self.last_pl4=None
        self.last_ph15=self.last_pl15=self.prev_ph15=self.prev_pl15=None
        self.last_ph15_bar=self.last_pl15_bar=self.prev_ph15_bar=self.prev_pl15_bar=None
        self._last_4h_timestamp=self._last_15m_timestamp=None
        self._tr4=[]; self._tr15=[]; self._atr4_value=self._atr15_value=None
        self._body4:Deque[float]=deque(maxlen=self.cfg.body_len)
        self._sma4:Deque[float]=deque(maxlen=self.cfg.sma_length)
        self._volume4:Deque[float]=deque(maxlen=self.cfg.ob_volume_length)
        self.sma200_4h=None
        self._long_pending=self._short_pending=False
        self._long_level=self._short_level=self._long_sl=self._short_sl=None
        self._long_break_bar=self._short_break_bar=None
        self._long_ob=self._short_ob=None
        self.last_early_warning=None
        self._rsi_previous_close=None; self._rsi_seed_gains=[]; self._rsi_seed_losses=[]
        self._rsi_avg_gain=self._rsi_avg_loss=None; self._rsi_values=[]
        self._previous_rsi_pivot_low=self._previous_rsi_pivot_high=None
        self._previous_divergence_price_low=self._previous_divergence_price_high=None
        self._previous_divergence_low_time=self._previous_divergence_high_time=None
        self._divergence_lines=[]
        self._bullish_divergence_bar=self._bearish_divergence_bar=None
        self.rsi_engine=RSIBollingerEngine(self.cfg)
        self._confluence_events={"BUY":{},"SELL":{}}

    @staticmethod
    def _pivot_high(bars,candidate,left,right):
        if candidate-left<0 or candidate+right>=len(bars):return False
        return bars[candidate].high==max(b.high for b in bars[candidate-left:candidate+right+1])
    @staticmethod
    def _pivot_low(bars,candidate,left,right):
        if candidate-left<0 or candidate+right>=len(bars):return False
        return bars[candidate].low==min(b.low for b in bars[candidate-left:candidate+right+1])
    @staticmethod
    def _line_value(p1,b1,p2,b2,at):
        return p1+(p2-p1)*(at-b1)/(b2-b1)

    def on_4h_close(self,candle:Candle)->list[OrderBlock]:
        if self._last_4h_timestamp is not None and candle.timestamp<=self._last_4h_timestamp:
            raise ValueError("4H candles must be strictly chronological.")
        bars=self.candles4; previous=bars[-1].close if bars else None
        for ob in self.order_blocks:
            if ob.active and ((ob.direction==1 and candle.close<ob.bottom) or (ob.direction==-1 and candle.close>ob.top)):
                ob.active=False
        self._tr4.append(_tr(candle,previous))
        if len(self._tr4)==self.cfg.ob_atr_len:self._atr4_value=sum(self._tr4)/self.cfg.ob_atr_len
        elif len(self._tr4)>self.cfg.ob_atr_len and self._atr4_value is not None:
            self._atr4_value=(self._atr4_value*(self.cfg.ob_atr_len-1)+self._tr4[-1])/self.cfg.ob_atr_len
        atr4=self._atr4_value; bars.append(candle); idx=len(bars)-1
        candidate=idx-self.cfg.pivot4
        if candidate>=0:
            if self._pivot_high(bars,candidate,self.cfg.pivot4,self.cfg.pivot4):self.last_ph4=bars[candidate].high
            if self._pivot_low(bars,candidate,self.cfg.pivot4,self.cfg.pivot4):self.last_pl4=bars[candidate].low
        body=abs(candle.close-candle.open)
        avg_body=sum(self._body4)/len(self._body4) if len(self._body4)==self.cfg.body_len else None
        strong=avg_body is not None and atr4 is not None and body>=avg_body*self.cfg.min_bos_body_avg and body>=atr4*self.cfg.min_bos_body_atr
        bull_bos=self.last_ph4 is not None and previous is not None and candle.close>self.last_ph4 and previous<=self.last_ph4
        bear_bos=self.last_pl4 is not None and previous is not None and candle.close<self.last_pl4 and previous>=self.last_pl4
        avg_vol=_sma(list(self._volume4)+[candle.volume],self.cfg.ob_volume_length)
        vol_score=15. if avg_vol is not None and candle.volume>=avg_vol*1.5 else 10. if avg_vol is not None and candle.volume>=avg_vol*1.2 else 5. if avg_vol is not None and candle.volume>=avg_vol else 0.
        bull_fvg=idx>=2 and candle.low>bars[idx-2].high
        bear_fvg=idx>=2 and candle.high<bars[idx-2].low
        sma_now=_sma(list(self._sma4)+[candle.close],self.cfg.sma_length)
        made=[]
        if strong and atr4 is not None and bull_bos and candle.close>candle.open and candle.close-self.last_ph4>=atr4*self.cfg.min_break_atr:
            self.trend4h=1
            found=next((j for j in range(idx-1,max(-1,idx-self.cfg.ob_search-1),-1) if bars[j].close<bars[j].open),None)
            if found is not None:
                src=bars[found]; src_atr=_atr(self._tr4[:found+1],self.cfg.ob_atr_len)
                if src_atr is not None and 0<src.high-src.low<=src_atr*self.cfg.max_ob_candle_range_atr:
                    score=60.+vol_score+(10. if bull_fvg else 0.)+(15. if sma_now is not None and candle.close>sma_now else 0.)
                    made.append(OrderBlock(1,src.high,src.low,src.timestamp,score))
        if strong and atr4 is not None and bear_bos and candle.close<candle.open and self.last_pl4-candle.close>=atr4*self.cfg.min_break_atr:
            self.trend4h=-1
            found=next((j for j in range(idx-1,max(-1,idx-self.cfg.ob_search-1),-1) if bars[j].close>bars[j].open),None)
            if found is not None:
                src=bars[found]; src_atr=_atr(self._tr4[:found+1],self.cfg.ob_atr_len)
                if src_atr is not None and 0<src.high-src.low<=src_atr*self.cfg.max_ob_candle_range_atr:
                    score=60.+vol_score+(10. if bear_fvg else 0.)+(15. if sma_now is not None and candle.close<sma_now else 0.)
                    made.append(OrderBlock(-1,src.high,src.low,src.timestamp,score))
        self.order_blocks.extend(made)
        while len(self.order_blocks)>self.cfg.max_stored_ob:self.order_blocks.pop(0)
        self._body4.append(body); self._sma4.append(candle.close); self._volume4.append(candle.volume)
        self.sma200_4h=_sma(list(self._sma4),self.cfg.sma_length)
        self._last_4h_timestamp=candle.timestamp
        return made

    def _update_rsi(self,close):
        if self._rsi_previous_close is None:
            self._rsi_previous_close=close; self._rsi_values.append(None); return None
        change=close-self._rsi_previous_close; self._rsi_previous_close=close
        gain,loss=max(change,0.),max(-change,0.); n=self.cfg.rsi_length
        if self._rsi_avg_gain is None or self._rsi_avg_loss is None:
            self._rsi_seed_gains.append(gain); self._rsi_seed_losses.append(loss)
            if len(self._rsi_seed_gains)<n:self._rsi_values.append(None);return None
            self._rsi_avg_gain=sum(self._rsi_seed_gains)/n;self._rsi_avg_loss=sum(self._rsi_seed_losses)/n
        else:
            self._rsi_avg_gain=(self._rsi_avg_gain*(n-1)+gain)/n
            self._rsi_avg_loss=(self._rsi_avg_loss*(n-1)+loss)/n
        value=100. if self._rsi_avg_loss<=0 and self._rsi_avg_gain>0 else 50. if self._rsi_avg_loss<=0 else 100.-100./(1.+self._rsi_avg_gain/self._rsi_avg_loss)
        self._rsi_values.append(value);return value

    def _update_divergence(self,bars,idx):
        if not self.cfg.enable_rsi_divergence:return
        n=self.cfg.divergence_pivot_length; c=idx-n
        if c<0 or self._rsi_values[c] is None:return
        value=self._rsi_values[c]
        if self._pivot_low(bars,c,n,n):
            price=bars[c].low
            is_bullish=(self._previous_divergence_price_low is not None and
                        self._previous_rsi_pivot_low is not None and
                        price<self._previous_divergence_price_low and
                        value>self._previous_rsi_pivot_low)
            if is_bullish:
                self._bullish_divergence_bar=idx
                if self._previous_divergence_low_time is not None:
                    self._divergence_lines.append((
                        self._previous_divergence_low_time,self._previous_divergence_price_low,
                        bars[c].timestamp,price,"BULLISH"))
            self._previous_divergence_price_low,self._previous_rsi_pivot_low=price,value
            self._previous_divergence_low_time=bars[c].timestamp
        if self._pivot_high(bars,c,n,n):
            price=bars[c].high
            is_bearish=(self._previous_divergence_price_high is not None and
                        self._previous_rsi_pivot_high is not None and
                        price>self._previous_divergence_price_high and
                        value<self._previous_rsi_pivot_high)
            if is_bearish:
                self._bearish_divergence_bar=idx
                if self._previous_divergence_high_time is not None:
                    self._divergence_lines.append((
                        self._previous_divergence_high_time,self._previous_divergence_price_high,
                        bars[c].timestamp,price,"BEARISH"))
            self._previous_divergence_price_high,self._previous_rsi_pivot_high=price,value
            self._previous_divergence_high_time=bars[c].timestamp
        if len(self._divergence_lines)>self.cfg.max_divergence_lines:
            del self._divergence_lines[:-self.cfg.max_divergence_lines]

    def _rsi_context(self,side,idx):
        if not self.cfg.enable_rsi_divergence:return "DISABLED",self._rsi_values[idx] if idx<len(self._rsi_values) else None
        bull=self._bullish_divergence_bar is not None and idx-self._bullish_divergence_bar<=self.cfg.rsi_divergence_lookback
        bear=self._bearish_divergence_bar is not None and idx-self._bearish_divergence_bar<=self.cfg.rsi_divergence_lookback
        state=("BULLISH" if bull else "OPPOSING_BEARISH" if bear else "NONE") if side=="BUY" else ("BEARISH" if bear else "OPPOSING_BULLISH" if bull else "NONE")
        return state,self._rsi_values[idx] if idx<len(self._rsi_values) else None

    def _signal(self,side,candle,atr,stop,method,idx,ob=None,risk_reward=None,rsi_value=None):
        state,rsi=self._rsi_context(side,idx)
        if rsi_value is not None:rsi=rsi_value
        entry=candle.close+(2*self.cfg.min_tick if side=="BUY" else -2*self.cfg.min_tick)
        rr=self.cfg.risk_reward if risk_reward is None else risk_reward
        return Signal(self.symbol,side,candle.timestamp,entry,stop,atr,
            ob.origin_time if ob else None,ob.top if ob else None,ob.bottom if ob else None,
            self.trend4h,self.sma200_4h,method,rr,None,state,rsi,ob.score if ob else None,tuple(self._divergence_lines))

    def on_15m_close(self,candle:Candle)->Optional[Signal]:
        """Backward-compatible single-signal interface."""
        signals=self.on_15m_close_all(candle)
        return signals[0] if signals else None

    def on_15m_close_all(self,candle:Candle,allow_entries:bool=True)->list[Signal]:
        """Return every independently-qualified engine signal for this candle."""
        if self._last_15m_timestamp is not None and candle.timestamp<=self._last_15m_timestamp:
            raise ValueError("15m candles must be strictly chronological.")
        self.last_early_warning=None; bars=self.candles15; prev_close=bars[-1].close if bars else None
        bars.append(candle);idx=len(bars)-1;self._update_rsi(candle.close)
        self._tr15.append(_tr(candle,prev_close))
        if len(self._tr15)==self.cfg.atr_len:self._atr15_value=sum(self._tr15)/self.cfg.atr_len
        elif len(self._tr15)>self.cfg.atr_len and self._atr15_value is not None:self._atr15_value=(self._atr15_value*(self.cfg.atr_len-1)+self._tr15[-1])/self.cfg.atr_len
        atr=self._atr15_value
        rsi_candidate=self.rsi_engine.on_candle(candle)
        self._update_divergence(bars,idx)
        c=idx-self.cfg.pivot15
        if c>=0:
            if self._pivot_high(bars,c,self.cfg.pivot15,self.cfg.pivot15):
                self.prev_ph15,self.prev_ph15_bar=self.last_ph15,self.last_ph15_bar
                self.last_ph15,self.last_ph15_bar=bars[c].high,c
            if self._pivot_low(bars,c,self.cfg.pivot15,self.cfg.pivot15):
                self.prev_pl15,self.prev_pl15_bar=self.last_pl15,self.last_pl15_bar
                self.last_pl15,self.last_pl15_bar=bars[c].low,c
        self._last_15m_timestamp=candle.timestamp
        if atr is None or atr<=0:return []
        cfg=self.cfg;sma=self.sma200_4h
        # Trendline logic matches the revised Pine: two confirmed pivots,
        # directional slope, confirmed break, then a later retest + confirmation.
        r_now=r_prev=s_now=s_prev=None
        r_valid=(self.prev_ph15 is not None and self.last_ph15 is not None and
                 self.prev_ph15_bar is not None and self.last_ph15_bar is not None and
                 self.last_ph15_bar>self.prev_ph15_bar and self.last_ph15<self.prev_ph15)
        if r_valid:
            slope=(self.last_ph15-self.prev_ph15)/(self.last_ph15_bar-self.prev_ph15_bar)
            r_valid=slope<0
            if r_valid:
                r_now=self._line_value(self.prev_ph15,self.prev_ph15_bar,self.last_ph15,self.last_ph15_bar,idx)
                r_prev=self._line_value(self.prev_ph15,self.prev_ph15_bar,self.last_ph15,self.last_ph15_bar,idx-1)

        s_valid=(self.prev_pl15 is not None and self.last_pl15 is not None and
                 self.prev_pl15_bar is not None and self.last_pl15_bar is not None and
                 self.last_pl15_bar>self.prev_pl15_bar and self.last_pl15>self.prev_pl15)
        if s_valid:
            slope=(self.last_pl15-self.prev_pl15)/(self.last_pl15_bar-self.prev_pl15_bar)
            s_valid=slope>0
            if s_valid:
                s_now=self._line_value(self.prev_pl15,self.prev_pl15_bar,self.last_pl15,self.last_pl15_bar,idx)
                s_prev=self._line_value(self.prev_pl15,self.prev_pl15_bar,self.last_pl15,self.last_pl15_bar,idx-1)

        def nearby_ob(direction, price):
            candidates=[]
            for zone in self.order_blocks:
                if not zone.active or zone.direction!=direction or zone.score<cfg.min_ob_score:
                    continue
                gap=max(zone.bottom-price,price-zone.top,0.0)
                if gap<=atr*cfg.trendline_ob_distance_atr:
                    candidates.append((gap,zone))
            return min(candidates,key=lambda item:item[0])[1] if candidates else None

        break_up=(cfg.enable_trendline_signals and r_valid and r_now is not None and
                  r_prev is not None and candle.close>r_now and prev_close is not None and
                  prev_close<=r_prev and nearby_ob(1,candle.close) is not None)
        break_down=(cfg.enable_trendline_signals and s_valid and s_now is not None and
                    s_prev is not None and candle.close<s_now and prev_close is not None and
                    prev_close>=s_prev and nearby_ob(-1,candle.close) is not None)

        # A break only arms a setup. Entry is not allowed until a later candle
        # retests the broken line and closes in the breakout direction.
        if break_up:
            self._long_pending=True
            self._long_level,self._long_break_bar=r_now,idx
            self._long_sl=self.last_pl15-atr*cfg.sl_buffer_atr if self.last_pl15 is not None else None
            self._long_ob=nearby_ob(1,candle.close)
            self._short_pending,self._short_level,self._short_break_bar,self._short_sl,self._short_ob=False,None,None,None,None
        if break_down:
            self._short_pending=True
            self._short_level,self._short_break_bar=s_now,idx
            self._short_sl=self.last_ph15+atr*cfg.sl_buffer_atr if self.last_ph15 is not None else None
            self._short_ob=nearby_ob(-1,candle.close)
            self._long_pending,self._long_level,self._long_break_bar,self._long_sl,self._long_ob=False,None,None,None,None

        trendline_long_signal=False
        trendline_short_signal=False
        trendline_long_zone=trendline_short_zone=None
        trendline_long_stop=trendline_short_stop=None
        tolerance=atr*cfg.trendline_retest_atr

        if self._long_pending and self._long_break_bar is not None:
            expired=idx-self._long_break_bar>cfg.trendline_pullback_max_wait
            invalidated=self._long_level is not None and candle.close<self._long_level-tolerance
            if expired or invalidated:
                self._long_pending,self._long_level,self._long_break_bar,self._long_sl,self._long_ob=False,None,None,None,None
            elif idx>self._long_break_bar:
                retest=(candle.low<=self._long_level+tolerance and candle.high>=self._long_level-tolerance)
                confirmed=retest and candle.close>candle.open and candle.close>self._long_level
                zone=nearby_ob(1,candle.close)
                sma_allowed=(not cfg.use_sma200_trendline_filter or (sma is not None and candle.close>sma))
                stop=self._long_sl
                stop_valid=stop is not None and stop<candle.close and candle.close-stop>=cfg.min_tick
                if allow_entries and confirmed and zone is not None and sma_allowed and stop_valid:
                    trendline_long_signal=True
                    trendline_long_zone=zone
                    trendline_long_stop=stop

        if self._short_pending and self._short_break_bar is not None:
            expired=idx-self._short_break_bar>cfg.trendline_pullback_max_wait
            invalidated=self._short_level is not None and candle.close>self._short_level+tolerance
            if expired or invalidated:
                self._short_pending,self._short_level,self._short_break_bar,self._short_sl,self._short_ob=False,None,None,None,None
            elif idx>self._short_break_bar:
                retest=(candle.high>=self._short_level-tolerance and candle.low<=self._short_level+tolerance)
                confirmed=retest and candle.close<candle.open and candle.close<self._short_level
                zone=nearby_ob(-1,candle.close)
                sma_allowed=(not cfg.use_sma200_trendline_filter or (sma is not None and candle.close<sma))
                stop=self._short_sl
                stop_valid=stop is not None and stop>candle.close and stop-candle.close>=cfg.min_tick
                if allow_entries and confirmed and zone is not None and sma_allowed and stop_valid:
                    trendline_short_signal=True
                    trendline_short_zone=zone
                    trendline_short_stop=stop

        # OB route: score threshold -> initial touch -> CHoCH/BOS -> OB retest -> candle confirmation.
        consumed_obs=[]
        ob_tol=atr*cfg.retest_atr
        base_signals=[]
        for ob in (self.order_blocks if allow_entries else []):
            if not ob.active or ob.used or ob.score<cfg.min_ob_score:continue
            d,top,bottom=ob.direction,ob.top,ob.bottom
            if cfg.use_trend_filter and not ((d==1 and self.trend4h==1) or (d==-1 and self.trend4h==-1)):continue
            touched=candle.low<=top+ob_tol and candle.high>=bottom-ob_tol
            if touched and not ob.touched:ob.touched,ob.touch_bar=True,idx
            fresh=ob.touched and (not cfg.use_touch_freshness or (ob.touch_bar is not None and idx-ob.touch_bar<=cfg.max_bars_since_touch))
            eligible=not cfg.require_ob_touch or fresh
            bull_cross=self.last_ph15 is not None and prev_close is not None and candle.close>self.last_ph15 and prev_close<=self.last_ph15 and candle.close>candle.open
            bear_cross=self.last_pl15 is not None and prev_close is not None and candle.close<self.last_pl15 and prev_close>=self.last_pl15 and candle.close<candle.open
            bull_strong=not cfg.use_choch_strength or candle.close-candle.open>=atr*cfg.min_choch_body_atr
            bear_strong=not cfg.use_choch_strength or candle.open-candle.close>=atr*cfg.min_choch_body_atr
            if not ob.has_choch and eligible and d==1 and bull_cross and bull_strong:ob.has_choch,ob.choch_level,ob.choch_bar=True,self.last_ph15,idx
            if not ob.has_choch and eligible and d==-1 and bear_cross and bear_strong:ob.has_choch,ob.choch_level,ob.choch_bar=True,self.last_pl15,idx
            if ob.has_choch and ob.choch_bar is not None and idx-ob.choch_bar>cfg.max_wait:
                ob.has_choch,ob.choch_level,ob.choch_bar=False,None,None
                ob.retest_bar=ob.sweep_bar=None;ob.sweep_extreme=ob.sweep_confirm_level=None
            after=ob.has_choch and ob.choch_bar is not None and idx>ob.choch_bar
            if after and touched and ob.retest_bar is None:ob.retest_bar=idx
            if after and touched and ob.sweep_bar is None:
                bull_sweep=d==1 and candle.low<bottom and candle.close>bottom and candle.close<=top
                bear_sweep=d==-1 and candle.high>top and candle.close<top and candle.close>=bottom
                if bull_sweep:ob.sweep_bar,ob.sweep_extreme,ob.sweep_confirm_level,ob.retest_bar=idx,candle.low,candle.high,idx
                elif bear_sweep:ob.sweep_bar,ob.sweep_extreme,ob.sweep_confirm_level,ob.retest_bar=idx,candle.high,candle.low,idx
            has_retest=ob.retest_bar is not None and idx>ob.retest_bar and idx-ob.retest_bar<=cfg.max_wait
            sweep_setup=ob.sweep_bar is not None and ob.sweep_confirm_level is not None and idx>ob.sweep_bar
            bull_normal=has_retest and ob.sweep_bar is None and d==1 and candle.close>candle.open and candle.close>top
            bear_normal=has_retest and ob.sweep_bar is None and d==-1 and candle.close<candle.open and candle.close<bottom
            bull_sweep=sweep_setup and d==1 and candle.close>candle.open and candle.close>ob.sweep_confirm_level
            bear_sweep=sweep_setup and d==-1 and candle.close<candle.open and candle.close<ob.sweep_confirm_level
            bull_power=not cfg.use_confirm_strength or candle.close-candle.open>=atr*cfg.min_confirm_body_atr
            bear_power=not cfg.use_confirm_strength or candle.open-candle.close>=atr*cfg.min_confirm_body_atr
            if d==1 and (bull_normal or bull_sweep) and bull_power and self.last_pl15 is not None:
                ref=min(self.last_pl15,bottom,ob.sweep_extreme) if ob.sweep_extreme is not None else (min(self.last_pl15,bottom) if cfg.use_ob_boundary_sl else self.last_pl15)
                stop=ref-atr*cfg.sl_buffer_atr
                if stop<candle.close and candle.close-stop>=cfg.min_tick and (not cfg.use_sma200_filter or (sma is not None and candle.close>sma)):
                    method="ORDER_BLOCK_SWEEP" if bull_sweep else "ORDER_BLOCK"
                    if not any(item.method==method for item in base_signals):
                        base_signals.append(self._signal("BUY",candle,atr,stop,method,idx,ob))
                        consumed_obs.append(ob)
                        break
            if d==-1 and (bear_normal or bear_sweep) and bear_power and self.last_ph15 is not None:
                ref=max(self.last_ph15,top,ob.sweep_extreme) if ob.sweep_extreme is not None else (max(self.last_ph15,top) if cfg.use_ob_boundary_sl else self.last_ph15)
                stop=ref+atr*cfg.sl_buffer_atr
                if stop>candle.close and stop-candle.close>=cfg.min_tick and (not cfg.use_sma200_filter or (sma is not None and candle.close<sma)):
                    method="ORDER_BLOCK_SWEEP" if bear_sweep else "ORDER_BLOCK"
                    if not any(item.method==method for item in base_signals):
                        base_signals.append(self._signal("SELL",candle,atr,stop,method,idx,ob))
                        consumed_obs.append(ob)
                        break

        # RSI gate mirrors Pine: active directional quality OB within 0.75 ATR
        # and the same confirmed 4H SMA200 filter. A valid RSI trigger is consumed
        # even when a higher-priority OB/trendline signal wins this candle.
        rsi_signal=None
        if allow_entries and rsi_candidate is not None:
            direction=1 if rsi_candidate.side=="BUY" else -1
            candidates=[]
            allowed_gap=atr*cfg.rsi_ob_distance_atr
            for zone in self.order_blocks:
                if not zone.active or zone.direction!=direction or zone.score<cfg.min_ob_score:
                    continue
                gap=max(zone.bottom-candle.close,candle.close-zone.top,0.0)
                if gap<=allowed_gap:
                    candidates.append((gap,zone))
            matching_ob=min(candidates,key=lambda item:item[0])[1] if candidates else None
            # The final Pine requires a same-direction active quality OB and SMA200.
            sma_allowed=(not cfg.use_sma200_filter or
                         (sma is not None and (candle.close>sma if direction==1 else candle.close<sma)))
            stop=rsi_candidate.stop
            valid_stop=(stop<candle.close if direction==1 else stop>candle.close)
            if matching_ob is not None and sma_allowed and valid_stop and abs(candle.close-stop)>=cfg.min_tick:
                rsi_signal=self._signal(
                    rsi_candidate.side,candle,atr,stop,"RSI_BOLLINGER",idx,
                    risk_reward=cfg.risk_reward,rsi_value=rsi_candidate.rsi)
                self.rsi_engine.consume_candidate(rsi_candidate.side)

        # Keep the latest qualified event from each source and direction, matching
        # the Pine confluence window. Position-open candles do not create or retain
        # entry candidates, but all market/indicator state above continues updating.
        ob_signal=base_signals[0] if base_signals else None
        tl_signal=None
        if trendline_long_signal and trendline_long_stop is not None:
            tl_signal=self._signal("BUY",candle,atr,trendline_long_stop,"TRENDLINE",idx)
        elif trendline_short_signal and trendline_short_stop is not None:
            tl_signal=self._signal("SELL",candle,atr,trendline_short_stop,"TRENDLINE",idx)

        raw_sources={"OB":ob_signal,"TL":tl_signal,"RSI":rsi_signal}
        if allow_entries:
            for source,candidate in raw_sources.items():
                if candidate is not None:
                    self._confluence_events[candidate.side][source]=(idx,candidate)
            for side in ("BUY","SELL"):
                expired=[source for source,(bar_index,_) in self._confluence_events[side].items()
                         if idx-bar_index>cfg.confluence_window]
                for source in expired:
                    del self._confluence_events[side][source]
        else:
            self._confluence_events={"BUY":{},"SELL":{}}

        signals=[]
        selected_source=None
        if allow_entries and cfg.entry_mode=="ANY":
            # Pine default: independent routes, with OB > trendline > RSI priority.
            chosen=ob_signal or tl_signal or rsi_signal
            if chosen is not None:
                selected_source=("OB" if ob_signal is not None else
                                 "TL" if tl_signal is not None else "RSI")
                active=self._confluence_events[chosen.side]
                source_names=tuple(source for source in ("OB","TL","RSI") if source in active)
                count=len(source_names)
                signals=[replace(chosen,signal_count=count or 1,
                                 risk_multiplier=cfg.full_confluence_risk_mult if count>=3 else 1.0,
                                 signal_sources=source_names or (selected_source,))]
        elif allow_entries:
            required=3 if cfg.entry_mode=="ALL" else 2
            long_events=self._confluence_events["BUY"]
            short_events=self._confluence_events["SELL"]
            long_names=tuple(source for source in ("OB","TL","RSI") if source in long_events)
            short_names=tuple(source for source in ("OB","TL","RSI") if source in short_events)
            side=None
            active_names=()
            active_events={}
            if len(long_names)>=required and len(short_names)<required:
                side,active_names,active_events="BUY",long_names,long_events
            elif len(short_names)>=required and len(long_names)<required:
                side,active_names,active_events="SELL",short_names,short_events

            if side is not None:
                entry=candle.close+(2*cfg.min_tick if side=="BUY" else -2*cfg.min_tick)
                for source in ("OB","TL","RSI"):
                    if source not in active_events:
                        continue
                    stored=active_events[source][1]
                    stop=(candle.close-atr*cfg.rsi_atr_multiplier if side=="BUY" else
                          candle.close+atr*cfg.rsi_atr_multiplier) if source=="RSI" else stored.stop
                    valid_stop=(stop<candle.close if side=="BUY" else stop>candle.close)
                    if not valid_stop or abs(candle.close-stop)<cfg.min_tick:
                        continue
                    selected_source=source
                    method={"OB":stored.method,"TL":"TRENDLINE","RSI":"RSI_BOLLINGER"}[source]
                    signals=[replace(stored,timestamp=candle.timestamp,entry=entry,stop=stop,
                                     atr=atr,method=method,signal_count=len(active_names),
                                     risk_multiplier=cfg.full_confluence_risk_mult if len(active_names)>=3 else 1.0,
                                     signal_sources=active_names)]
                    break

        if signals:
            chosen=signals[0]
            if chosen.method in {"ORDER_BLOCK","ORDER_BLOCK_SWEEP"} and chosen.ob_time is not None:
                for zone in self.order_blocks:
                    if (zone.origin_time==chosen.ob_time and zone.top==chosen.ob_top
                            and zone.bottom==chosen.ob_bottom):
                        zone.used=True
                        break
            if selected_source=="TL":
                if chosen.side=="BUY":
                    self._long_pending,self._long_level,self._long_break_bar,self._long_sl,self._long_ob=False,None,None,None,None
                else:
                    self._short_pending,self._short_level,self._short_break_bar,self._short_sl,self._short_ob=False,None,None,None,None
            # Pine clears all remembered source bars after a completed entry signal.
            self._confluence_events={"BUY":{},"SELL":{}}
        return signals
