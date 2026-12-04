"""Independent RSI + Bollinger-middle entry engine, ported from the unified Pine v6 strategy."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Optional

@dataclass(frozen=True)
class RSICandidate:
    side: str
    stop: float
    rsi: float
    atr: Optional[float]

class RSIBollingerEngine:
    """Confirmed 15m RSI extreme -> reclaim -> Bollinger-middle crossover."""
    def __init__(self, config):
        self.cfg=config
        self.previous_close=None
        self.seed_gains=[]; self.seed_losses=[]
        self.avg_gain=None; self.avg_loss=None
        self.raw_values=[]; self.smooth_values=[]; self.signal_values=[]; self.bb_values=[]
        self.smooth_ema=None; self.smooth_rma=None
        self.signal_ema=None; self.signal_rma=None
        self.wait_long=False; self.wait_short=False
        self.previous_atr_close=None; self.tr_values=[]; self.atr_value=None

    @staticmethod
    def _average(values,length):
        usable=[value for value in values if value is not None]
        return sum(usable[-length:])/length if len(usable)>=length else None

    @staticmethod
    def _smooth(value,mode,length,history,previous_ema,previous_rma):
        if value is None: return None,previous_ema,previous_rma
        if mode=="NONE": return value,previous_ema,previous_rma
        if mode=="SMA": return RSIBollingerEngine._average(history+[value],length),previous_ema,previous_rma
        if mode=="EMA":
            alpha=2.0/(length+1.0)
            result=value if previous_ema is None else alpha*value+(1.0-alpha)*previous_ema
            return result,result,previous_rma
        if mode=="RMA":
            alpha=1.0/length
            result=value if previous_rma is None else alpha*value+(1.0-alpha)*previous_rma
            return result,previous_ema,result
        raise ValueError(f"Unsupported RSI smoothing mode: {mode}")

    def _update_rsi(self,close):
        if self.previous_close is None:
            self.previous_close=close; self.raw_values.append(None); return None
        change=close-self.previous_close; self.previous_close=close
        gain,loss=max(change,0.0),max(-change,0.0)
        length=self.cfg.rsi_engine_length
        if self.avg_gain is None or self.avg_loss is None:
            self.seed_gains.append(gain); self.seed_losses.append(loss)
            if len(self.seed_gains)<length:
                self.raw_values.append(None); return None
            self.avg_gain=sum(self.seed_gains)/length
            self.avg_loss=sum(self.seed_losses)/length
        else:
            self.avg_gain=(self.avg_gain*(length-1)+gain)/length
            self.avg_loss=(self.avg_loss*(length-1)+loss)/length
        value=100.0 if self.avg_loss<=0 and self.avg_gain>0 else 50.0 if self.avg_loss<=0 else 100.0-100.0/(1.0+self.avg_gain/self.avg_loss)
        self.raw_values.append(value); return value

    def _update_atr(self,candle):
        previous=self.previous_atr_close
        true_range=candle.high-candle.low if previous is None else max(candle.high-candle.low,abs(candle.high-previous),abs(candle.low-previous))
        self.previous_atr_close=candle.close; self.tr_values.append(true_range)
        length=self.cfg.rsi_atr_length
        if len(self.tr_values)==length: self.atr_value=sum(self.tr_values)/length
        elif len(self.tr_values)>length and self.atr_value is not None:
            self.atr_value=(self.atr_value*(length-1)+true_range)/length
        return self.atr_value

    def consume_candidate(self, side: str) -> None:
        """Consume the armed extreme-zone setup only after the outer Pine filters pass."""
        if side == "BUY":
            self.wait_long = False
        elif side == "SELL":
            self.wait_short = False

    def on_candle(self,candle)->Optional[RSICandidate]:
        raw=self._update_rsi(candle.close)
        atr=self._update_atr(candle)
        smooth,self.smooth_ema,self.smooth_rma=self._smooth(
            raw,self.cfg.rsi_smooth_mode,self.cfg.rsi_smooth_length,
            self.smooth_values,self.smooth_ema,self.smooth_rma)
        signal,self.signal_ema,self.signal_rma=self._smooth(
            smooth,self.cfg.rsi_signal_mode,self.cfg.rsi_signal_length,
            self.smooth_values,self.signal_ema,self.signal_rma)
        bb_middle=self._average(self.smooth_values+[smooth],self.cfg.rsi_bb_length) if smooth is not None else None
        previous_smooth=self.smooth_values[-1] if self.smooth_values else None
        previous_bb=self.bb_values[-1] if self.bb_values else None
        was_waiting_long=self.wait_long; was_waiting_short=self.wait_short
        extreme_high=smooth is not None and smooth>=self.cfg.rsi_extreme_high
        extreme_low=smooth is not None and smooth<=self.cfg.rsi_extreme_low
        cross_up=(smooth is not None and bb_middle is not None and previous_smooth is not None and previous_bb is not None and smooth>bb_middle and previous_smooth<=previous_bb)
        cross_down=(smooth is not None and bb_middle is not None and previous_smooth is not None and previous_bb is not None and smooth<bb_middle and previous_smooth>=previous_bb)
        raw_long=self.cfg.enable_rsi_engine and was_waiting_long and not extreme_high and cross_up
        raw_short=self.cfg.enable_rsi_engine and was_waiting_short and not extreme_low and cross_down
        if extreme_low: self.wait_long,self.wait_short=True,False
        if extreme_high: self.wait_short,self.wait_long=True,False
        self.smooth_values.append(smooth); self.signal_values.append(signal); self.bb_values.append(bb_middle)
        if not (raw_long or raw_short) or atr is None or smooth is None: return None
        if raw_long:
            if self.cfg.rsi_sl_mode=="SIGNAL_CANDLE": stop=candle.low
            elif self.cfg.rsi_sl_mode=="ATR": stop=candle.close-atr*self.cfg.rsi_atr_multiplier
            else: stop=candle.close*(1.0-self.cfg.rsi_fixed_sl_percent/100.0)
            return RSICandidate("BUY",stop,smooth,atr) if stop<candle.close else None
        if self.cfg.rsi_sl_mode=="SIGNAL_CANDLE": stop=candle.high
        elif self.cfg.rsi_sl_mode=="ATR": stop=candle.close+atr*self.cfg.rsi_atr_multiplier
        else: stop=candle.close*(1.0+self.cfg.rsi_fixed_sl_percent/100.0)
        return RSICandidate("SELL",stop,smooth,atr) if stop>candle.close else None
