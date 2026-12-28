"""Historical paper simulation: closed bars only, next 5m open entry."""
import bisect
import json
from pathlib import Path
from bot import Binance, TF, DAY, now_ms, evaluate, new_trade, advance, stats

def simulate(frames, start, cfg):
    ends={tf:[c.end for c in cs] for tf,cs in frames.items()}
    trades=[]; active=None; pending=None; last_signal={}; skipped=0
    for c in frames["5m"]:
        if c.start<start: continue
        if pending and not active:
            active=new_trade("BACKTEST",pending,c.o,c.start,cfg)
            pending=None
        if active:
            if c.start!=active["last"]:
                raise ValueError("Gap in active backtest data")
            closed,_=advance(active,[c])
            if closed: trades.append(closed); active=None
        if active: continue
        # Evaluate at the close of this candle; next candle open is the fill.
        windows={}
        for tf,cs in frames.items():
            pos=bisect.bisect_right(ends[tf],c.end)
            windows[tf]=cs[max(0,pos-220):pos]
        candidate=evaluate(windows,cfg)
        if candidate:
            side=candidate["side"]
            if c.end-last_signal.get(side,0)>=6*3600000:
                pending=candidate; last_signal[side]=c.end
    return trades,active

def run(cfg,symbol,days):
    if not 1<=days<=90: raise ValueError("days must be 1–90")
    api=Binance(cfg); end=now_ms(); start=end-days*DAY
    frames={}
    for tf,ms in TF.items():
        frames[tf]=api.history(symbol,tf,start-220*ms,end)
        print(tf,len(frames[tf]))
        if len(frames[tf])<100 or any(a.end!=b.start for a,b in zip(frames[tf],frames[tf][1:])):
            raise RuntimeError(f"Insufficient or discontinuous {tf} data")
    trades,active=simulate(frames,start,cfg)
    output={"symbol":symbol,"days":days,"summary":stats(trades),"trades":trades,"open_at_end":active,
            "limitations":"Gross R only; no fees, funding, slippage, spread, universe history or market context. One symbol; next bar open; stop first if both touched."}
    Path("backtest-results.json").write_text(json.dumps(output,indent=2)+"\n")
    print(output["summary"]); print("Saved backtest-results.json")
