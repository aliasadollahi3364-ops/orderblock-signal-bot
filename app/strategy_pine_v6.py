"""Python port of WEEX_OrderBlock_Trendline_Improved_v6.pine.
Closed 4H/15m candles only; independent OB and trendline entry routes.
"""
from __future__ import annotations
from collections import deque
from dataclasses import dataclass, replace
from typing import Deque, Optional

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
    pivot15:int=3; atr_len:int=7
    reversal_setup_max_wait:int=8; pin_wick_body_ratio:float=2.0
    use_trend_filter:bool=True
    retest_atr:float=.15
    enable_trendline_signals:bool=True; use_sma200_trendline_filter:bool=True
    trendline_ob_distance_atr:float=.75
    trendline_max_pivot_gap_bars:int=48
    trendline_max_pivot_age_bars:int=64
    # Legacy persisted tolerance retained for backward compatibility; two confirmed pivots define trendlines.
    # Retained legacy tolerance field for stored settings; the active retest uses trendline_retest_atr.
    trendline_touch_tolerance_atr:float=.35; trendline_retest_atr:float=.15
    trendline_pullback_max_wait:int=12
    spike_body_atr:float=1.20; spike_body_range:float=0.60
    choch_max_wait:int=20; zone_max_wait:int=30; local_ob_search:int=10
    require_htf_ob_at_break:bool=True
    risk_percent:float=1.; risk_reward:float=2.5; sl_buffer_atr:float=2.
    use_ob_boundary_sl:bool=True; use_trailing_stop:bool=False
    sma_length:int=200; use_sma200_filter:bool=True; min_tick:float=1e-8
    enable_rsi_divergence:bool=True; rsi_length:int=14
    divergence_pivot_length:int=5; rsi_divergence_lookback:int=20; max_divergence_lines:int=30
    def __post_init__(self):
        for key in ("pivot4","body_len","ob_search","max_stored_ob","ob_atr_len","ob_volume_length",
                    "pivot15","atr_len","reversal_setup_max_wait","trendline_pullback_max_wait",
                    "choch_max_wait","zone_max_wait","local_ob_search",
                    "trendline_max_pivot_gap_bars","trendline_max_pivot_age_bars",
                    "sma_length","rsi_length","divergence_pivot_length","rsi_divergence_lookback","max_divergence_lines",
                    ):
            if getattr(self,key)<1: raise ValueError(f"{key} must be positive")
        if self.min_tick<=0: raise ValueError("min_tick must be positive")
        if self.pin_wick_body_ratio<1.0: raise ValueError("pin_wick_body_ratio must be at least 1.0")

@dataclass
class OrderBlock:
    direction:int; top:float; bottom:float; origin_time:int; score:float
    active:bool=True; used:bool=False
    reversal_pending:bool=False; reversal_level:Optional[float]=None
    reversal_bar:Optional[int]=None; reversal_extreme:Optional[float]=None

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
        self._tl_long={"stage":0,"break_bar":None,"choch_bar":None,"choch_level":None,
                       "leg_extreme":None,"fvg_top":None,"fvg_bottom":None,"ob_top":None,"ob_bottom":None}
        self._tl_short={"stage":0,"break_bar":None,"choch_bar":None,"choch_level":None,
                        "leg_extreme":None,"fvg_top":None,"fvg_bottom":None,"ob_top":None,"ob_bottom":None}
        self.last_early_warning=None
        self._rsi_previous_close=None; self._rsi_seed_gains=[]; self._rsi_seed_losses=[]
        self._rsi_avg_gain=self._rsi_avg_loss=None; self._rsi_values=[]
        self._previous_rsi_pivot_low=self._previous_rsi_pivot_high=None
        self._previous_divergence_price_low=self._previous_divergence_price_high=None
        self._previous_divergence_low_time=self._previous_divergence_high_time=None
        self._divergence_lines=[]
        self._bullish_divergence_bar=self._bearish_divergence_bar=None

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
        bars.append(candle);idx=len(bars)-1
        # Keep RSI divergence state current on every confirmed entry-timeframe candle.
        # It is annotation/confirmation context only and never gates an OB or trendline entry.
        self._update_rsi(candle.close)
        self._update_divergence(bars,idx)
        self._tr15.append(_tr(candle,prev_close))
        if len(self._tr15)==self.cfg.atr_len:self._atr15_value=sum(self._tr15)/self.cfg.atr_len
        elif len(self._tr15)>self.cfg.atr_len and self._atr15_value is not None:self._atr15_value=(self._atr15_value*(self.cfg.atr_len-1)+self._tr15[-1])/self.cfg.atr_len
        atr=self._atr15_value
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
        # Trendline route: spike break -> CHOCH -> FVG/OB pullback -> reversal candle.
        r_now=r_prev=s_now=s_prev=None
        r_valid=(self.prev_ph15 is not None and self.last_ph15 is not None and
                 self.prev_ph15_bar is not None and self.last_ph15_bar is not None and
                 self.last_ph15_bar>self.prev_ph15_bar and self.last_ph15<self.prev_ph15)
        if r_valid:
            r_now=self._line_value(self.prev_ph15,self.prev_ph15_bar,self.last_ph15,self.last_ph15_bar,idx)
            r_prev=self._line_value(self.prev_ph15,self.prev_ph15_bar,self.last_ph15,self.last_ph15_bar,idx-1)
        s_valid=(self.prev_pl15 is not None and self.last_pl15 is not None and
                 self.prev_pl15_bar is not None and self.last_pl15_bar is not None and
                 self.last_pl15_bar>self.prev_pl15_bar and self.last_pl15>self.prev_pl15)
        if s_valid:
            s_now=self._line_value(self.prev_pl15,self.prev_pl15_bar,self.last_pl15,self.last_pl15_bar,idx)
            s_prev=self._line_value(self.prev_pl15,self.prev_pl15_bar,self.last_pl15,self.last_pl15_bar,idx-1)

        def nearby_ob_distance(direction, price):
            gaps=[]
            for zone in self.order_blocks:
                if not zone.active or zone.direction!=direction or zone.score<cfg.min_ob_score:
                    continue
                gap=max(zone.bottom-price,price-zone.top,0.0)
                gaps.append(gap)
            return min(gaps) if gaps else None

        prior_atr=self._tr15 and (self._atr15_value if len(self._tr15)==cfg.atr_len else None)
        # ATR used by Pine's spike test is the previous bar's ATR, not current ATR.
        if len(self._tr15)>cfg.atr_len:
            prior_tr=self._tr15[:-1]
            prior_atr=_atr(prior_tr,cfg.atr_len)
        spike=(prior_atr is not None and prior_atr>0 and
               abs(candle.close-candle.open)>=prior_atr*cfg.spike_body_atr and
               abs(candle.close-candle.open)>=max(candle.high-candle.low,0.0)*cfg.spike_body_range)
        bull_ref=min(candle.low,bars[idx-1].low if idx>=1 else candle.low)
        bear_ref=max(candle.high,bars[idx-1].high if idx>=1 else candle.high)
        bull_gap=nearby_ob_distance(1,bull_ref)
        bear_gap=nearby_ob_distance(-1,bear_ref)
        bull_near=(bull_gap is not None and bull_gap<=atr*cfg.trendline_ob_distance_atr)
        bear_near=(bear_gap is not None and bear_gap<=atr*cfg.trendline_ob_distance_atr)
        break_up=(cfg.enable_trendline_signals and r_valid and r_now is not None and r_prev is not None and
                  spike and candle.close>candle.open and candle.close>r_now and
                  prev_close is not None and prev_close<=r_prev and
                  (not cfg.require_htf_ob_at_break or bull_near))
        break_down=(cfg.enable_trendline_signals and s_valid and s_now is not None and s_prev is not None and
                    spike and candle.close<candle.open and candle.close<s_now and
                    prev_close is not None and prev_close>=s_prev and
                    (not cfg.require_htf_ob_at_break or bear_near))

        def reset_setup(setup):
            setup.update(stage=0,break_bar=None,choch_bar=None,choch_level=None,
                         leg_extreme=None,fvg_top=None,fvg_bottom=None,ob_top=None,ob_bottom=None)

        long_setup=self._tl_long
        short_setup=self._tl_short
        if break_up and long_setup["stage"]==0:
            reset_setup(short_setup)
            long_setup.update(stage=1,break_bar=idx,choch_bar=None,
                choch_level=self.last_ph15 if self.last_ph15 is not None and candle.close<self.last_ph15 else None,
                leg_extreme=min([b.low for b in bars[max(0,idx-2):idx+1]]))
        if break_down and short_setup["stage"]==0:
            reset_setup(long_setup)
            short_setup.update(stage=1,break_bar=idx,choch_bar=None,
                choch_level=self.last_pl15 if self.last_pl15 is not None and candle.close>self.last_pl15 else None,
                leg_extreme=max([b.high for b in bars[max(0,idx-2):idx+1]]))

        def advance_setup(setup, direction):
            if setup["stage"]==0:return
            if direction==1:
                if setup["stage"]==1:setup["leg_extreme"]=min(setup["leg_extreme"],candle.low)
                timed_out=idx-setup["break_bar"]>cfg.choch_max_wait if setup["stage"]==1 else idx-setup["choch_bar"]>cfg.zone_max_wait
                invalid=setup["stage"]==2 and candle.close<setup["leg_extreme"]
                if timed_out or invalid:
                    reset_setup(setup);return
                if setup["stage"]==1:
                    if setup["choch_level"] is None and self.last_ph15 is not None and self.last_ph15_bar is not None and self.last_ph15_bar>=setup["break_bar"]:
                        setup["choch_level"]=self.last_ph15
                    if idx>setup["break_bar"] and setup["choch_level"] is not None and candle.close>setup["choch_level"]:
                        setup["stage"]=2;setup["choch_bar"]=idx
                        # Most recent still-unfilled bullish FVG in the breakout leg.
                        for j in range(idx,max(setup["break_bar"]-1,1),-1):
                            if j>=2 and bars[j].low>bars[j-2].high:
                                gap_top,gap_bottom=bars[j].low,bars[j-2].high
                                if min(x.low for x in bars[j:idx+1])>gap_bottom:
                                    setup["fvg_top"],setup["fvg_bottom"]=gap_top,gap_bottom
                                    break
                        # Last opposing candle immediately before the spike leg.
                        for j in range(setup["break_bar"]-1,max(-1,setup["break_bar"]-cfg.local_ob_search-1),-1):
                            if bars[j].close<bars[j].open:
                                setup["ob_top"],setup["ob_bottom"]=bars[j].high,bars[j].low
                                setup["leg_extreme"]=min(setup["leg_extreme"],bars[j].low)
                                break
                        if setup["fvg_top"] is None and setup["ob_top"] is None:reset_setup(setup)
            else:
                if setup["stage"]==1:setup["leg_extreme"]=max(setup["leg_extreme"],candle.high)
                timed_out=idx-setup["break_bar"]>cfg.choch_max_wait if setup["stage"]==1 else idx-setup["choch_bar"]>cfg.zone_max_wait
                invalid=setup["stage"]==2 and candle.close>setup["leg_extreme"]
                if timed_out or invalid:
                    reset_setup(setup);return
                if setup["stage"]==1:
                    if setup["choch_level"] is None and self.last_pl15 is not None and self.last_pl15_bar is not None and self.last_pl15_bar>=setup["break_bar"]:
                        setup["choch_level"]=self.last_pl15
                    if idx>setup["break_bar"] and setup["choch_level"] is not None and candle.close<setup["choch_level"]:
                        setup["stage"]=2;setup["choch_bar"]=idx
                        for j in range(idx,max(setup["break_bar"]-1,1),-1):
                            if j>=2 and bars[j].high<bars[j-2].low:
                                gap_top,gap_bottom=bars[j-2].low,bars[j].high
                                if max(x.high for x in bars[j:idx+1])<gap_top:
                                    setup["fvg_top"],setup["fvg_bottom"]=gap_top,gap_bottom
                                    break
                        for j in range(setup["break_bar"]-1,max(-1,setup["break_bar"]-cfg.local_ob_search-1),-1):
                            if bars[j].close>bars[j].open:
                                setup["ob_top"],setup["ob_bottom"]=bars[j].high,bars[j].low
                                setup["leg_extreme"]=max(setup["leg_extreme"],bars[j].high)
                                break
                        if setup["fvg_top"] is None and setup["ob_top"] is None:reset_setup(setup)

        # Do not advance on the same candle that arms a new setup.
        if not break_up:advance_setup(long_setup,1)
        if not break_down:advance_setup(short_setup,-1)

        trendline_long_signal=trendline_short_signal=False
        trendline_long_stop=trendline_short_stop=None
        tolerance=atr*cfg.trendline_retest_atr
        if long_setup["stage"]==2 and idx>long_setup["choch_bar"]:
            in_fvg=(long_setup["fvg_top"] is not None and candle.low<=long_setup["fvg_top"]+tolerance and candle.close>=long_setup["fvg_bottom"])
            in_ob=(long_setup["ob_top"] is not None and candle.low<=long_setup["ob_top"]+tolerance and candle.close>=long_setup["ob_bottom"])
            sma_allowed=(not cfg.use_sma200_trendline_filter or (sma is not None and candle.close>sma))
            body=max(abs(candle.close-candle.open),cfg.min_tick)
            lower=min(candle.open,candle.close)-candle.low
            upper=candle.high-max(candle.open,candle.close)
            reversal=(candle.close>candle.open and
                      ((idx>0 and bars[idx-1].close<bars[idx-1].open and candle.open<=bars[idx-1].close and candle.close>=bars[idx-1].open) or
                       (lower>=body*cfg.pin_wick_body_ratio and lower>0 and upper<=body)))
            stop=long_setup["leg_extreme"]-atr*cfg.sl_buffer_atr
            if allow_entries and (in_fvg or in_ob) and reversal and sma_allowed and stop<candle.close and candle.close-stop>=cfg.min_tick:
                trendline_long_signal=True;trendline_long_stop=stop
        if short_setup["stage"]==2 and idx>short_setup["choch_bar"]:
            in_fvg=(short_setup["fvg_bottom"] is not None and candle.high>=short_setup["fvg_bottom"]-tolerance and candle.close<=short_setup["fvg_top"])
            in_ob=(short_setup["ob_bottom"] is not None and candle.high>=short_setup["ob_bottom"]-tolerance and candle.close<=short_setup["ob_top"])
            sma_allowed=(not cfg.use_sma200_trendline_filter or (sma is not None and candle.close<sma))
            body=max(abs(candle.close-candle.open),cfg.min_tick)
            lower=min(candle.open,candle.close)-candle.low
            upper=candle.high-max(candle.open,candle.close)
            reversal=(candle.close<candle.open and
                      ((idx>0 and bars[idx-1].close>bars[idx-1].open and candle.open>=bars[idx-1].close and candle.close<=bars[idx-1].open) or
                       (upper>=body*cfg.pin_wick_body_ratio and upper>0 and lower<=body)))
            stop=short_setup["leg_extreme"]+atr*cfg.sl_buffer_atr
            if allow_entries and (in_fvg or in_ob) and reversal and sma_allowed and stop>candle.close and stop-candle.close>=cfg.min_tick:
                trendline_short_signal=True;trendline_short_stop=stop

        # OB route mirrors the reference Pine: touch the active 4H OB,
        # confirm a bullish/bearish reversal candle, then enter only on a later
        # 15m close through that reversal candle's high/low. No CHoCH, BOS,
        # structural pullback, or second OB retest is required.
        ob_tol=atr*cfg.retest_atr
        base_signals=[]
        candle_body=max(abs(candle.close-candle.open),cfg.min_tick)
        lower_wick=min(candle.open,candle.close)-candle.low
        upper_wick=candle.high-max(candle.open,candle.close)
        previous_candle=bars[idx-1] if idx>0 else None
        bullish_engulfing=(previous_candle is not None and candle.close>candle.open and
                           previous_candle.close<previous_candle.open and
                           candle.open<=previous_candle.close and candle.close>=previous_candle.open)
        bearish_engulfing=(previous_candle is not None and candle.close<candle.open and
                           previous_candle.close>previous_candle.open and
                           candle.open>=previous_candle.close and candle.close<=previous_candle.open)
        bullish_pin=(candle.close>candle.open and
                     lower_wick>=candle_body*cfg.pin_wick_body_ratio and lower_wick>0 and
                     upper_wick<=candle_body)
        bearish_pin=(candle.close<candle.open and
                     upper_wick>=candle_body*cfg.pin_wick_body_ratio and upper_wick>0 and
                     lower_wick<=candle_body)
        bullish_reversal=bullish_engulfing or bullish_pin
        bearish_reversal=bearish_engulfing or bearish_pin

        if allow_entries:
            for ob in self.order_blocks:
                if not ob.active or ob.used or ob.score<cfg.min_ob_score:
                    continue
                direction,top,bottom=ob.direction,ob.top,ob.bottom
                aligned=(not cfg.use_trend_filter or
                         (direction==1 and self.trend4h==1) or
                         (direction==-1 and self.trend4h==-1))
                if not aligned:
                    continue

                sma_bull=(not cfg.use_sma200_filter or (sma is not None and candle.close>sma))
                sma_bear=(not cfg.use_sma200_filter or (sma is not None and candle.close<sma))
                touched=candle.low<=top+ob_tol and candle.high>=bottom-ob_tol

                if ob.reversal_pending and ob.reversal_bar is not None:
                    if idx-ob.reversal_bar>cfg.reversal_setup_max_wait:
                        ob.reversal_pending=False
                        ob.reversal_level=ob.reversal_bar=ob.reversal_extreme=None

                # Stage 1: a valid reversal candle must close while price is
                # touching the OB zone. The reversal's extreme is retained for SL.
                if not ob.reversal_pending and touched:
                    if direction==1 and bullish_reversal and sma_bull:
                        ob.reversal_pending=True
                        ob.reversal_level=candle.high
                        ob.reversal_bar=idx
                        ob.reversal_extreme=candle.low
                    elif direction==-1 and bearish_reversal and sma_bear:
                        ob.reversal_pending=True
                        ob.reversal_level=candle.low
                        ob.reversal_bar=idx
                        ob.reversal_extreme=candle.high

                # Stage 2: on a later confirmed candle, break the reversal high/low.
                after_reversal=(ob.reversal_pending and ob.reversal_bar is not None and
                                idx>ob.reversal_bar)
                bull_break=(after_reversal and direction==1 and candle.close>ob.reversal_level and
                            prev_close is not None and prev_close<=ob.reversal_level and
                            candle.close>candle.open and sma_bull)
                bear_break=(after_reversal and direction==-1 and candle.close<ob.reversal_level and
                            prev_close is not None and prev_close>=ob.reversal_level and
                            candle.close<candle.open and sma_bear)

                if bull_break and ob.reversal_extreme is not None:
                    stop_reference=min(bottom,ob.reversal_extreme) if cfg.use_ob_boundary_sl else ob.reversal_extreme
                    stop=stop_reference-atr*cfg.sl_buffer_atr
                    if stop<candle.close and candle.close-stop>=cfg.min_tick:
                        base_signals.append(self._signal("BUY",candle,atr,stop,"ORDER_BLOCK",idx,ob))
                        break

                if bear_break and ob.reversal_extreme is not None:
                    stop_reference=max(top,ob.reversal_extreme) if cfg.use_ob_boundary_sl else ob.reversal_extreme
                    stop=stop_reference+atr*cfg.sl_buffer_atr
                    if stop>candle.close and stop-candle.close>=cfg.min_tick:
                        base_signals.append(self._signal("SELL",candle,atr,stop,"ORDER_BLOCK",idx,ob))
                        break

        # Select one qualified entry for this confirmed candle. OB has priority
        # when both the OB and trendline routes qualify simultaneously.
        ob_signal=base_signals[0] if base_signals else None
        tl_signal=None
        if trendline_long_signal and trendline_long_stop is not None:
            tl_signal=self._signal("BUY",candle,atr,trendline_long_stop,"TRENDLINE",idx)
        elif trendline_short_signal and trendline_short_stop is not None:
            tl_signal=self._signal("SELL",candle,atr,trendline_short_stop,"TRENDLINE",idx)

        # The Pine reference has two independent routes (OB and trendline),
        # with OB taking priority if both qualify on the same closed candle.
        signals=[]
        selected_source=None
        if allow_entries:
            chosen=ob_signal or tl_signal
            if chosen is not None:
                selected_source="OB" if ob_signal is not None else "TL"
                signals=[replace(chosen,signal_count=1,risk_multiplier=1.0,
                                 signal_sources=(selected_source,))]

        if signals:
            chosen=signals[0]
            if chosen.method == "ORDER_BLOCK" and chosen.ob_time is not None:
                for zone in self.order_blocks:
                    if (zone.origin_time==chosen.ob_time and zone.top==chosen.ob_top
                            and zone.bottom==chosen.ob_bottom):
                        zone.used=True
                        break
            if selected_source=="TL":
                if chosen.side=="BUY":
                    reset_setup(self._tl_long)
                    self._long_pending,self._long_level,self._long_break_bar,self._long_sl,self._long_ob=False,None,None,None,None
                else:
                    reset_setup(self._tl_short)
                    self._short_pending,self._short_level,self._short_break_bar,self._short_sl,self._short_ob=False,None,None,None,None
        return signals
