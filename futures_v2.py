"""Ibrahim Futures V2 — educational, public market data and paper positions only.
Requires the original bot.py and config.json in the same directory.
"""
import argparse, bisect, concurrent.futures, datetime as dt, json, math, sys
from collections import Counter
from pathlib import Path
import bot

TF=bot.TF
M=60000
H=60*M
DAY=24*H
ROOT=Path(__file__).resolve().parent
BASE="https://fapi.binance.com"
STATE=ROOT/"state"/"futures_v2.json"
# Experimental fixed defaults, NOT optimized parameters.
CFG=dict(top_n=50,min_quote_volume=5_000_000,workers=4,max_open=8,max_alerts=3,
         max_age=10*M,expiry_hours=24,cooldown=6*H,max_funding=.0005,
         min_oi_change=0.0,cost_rate=.0012, min_score=85)
# Explicit initial crypto-only allowlist to avoid equity/commodity/index contracts.
# Review listings periodically; ranks are by volume within this list.
CRYPTO=set("""BTC ETH BNB SOL XRP DOGE ADA TRX AVAX LINK DOT TON SUI BCH LTC UNI NEAR APT ARB OP ATOM ETC FIL HBAR XLM INJ AAVE ICP RUNE SEI ALGO TIA WLD JUP ENA ONDO SUSHI CRV LDO PEPE 1000PEPE 1000SHIB 1000BONK 1000FLOKI SHIB BONK FLOKI PUMP WIF FET RENDER RNDR POL MATIC STX IMX GALA DYDX STRK PYTH JTO JASMY SAND MANA AXS ENS COMP SNX ZEC DASH XMR HYPE TAO KAS AERO ZK BERA S APE CAKE BOME NOT 1000SATS ORDI SATS ACT PNUT POPCAT MOODENG ME W MOVE PENGU VIRTUAL VET IOTA ZRO MAGIC EGLD CHZ THETA NEO EOS FLOW SFP CFX GMT MASK MINA CELO ROSE GRT XTZ KAVA BLUR LPT GMX ZIL ENJ RSR ZRX ZEN DUSK""".split())

def fmt(x):
    return f"{x:.12f}".rstrip("0").rstrip(".") or "0"

class Futures(bot.Binance):
    def __init__(self):
        super().__init__({"binance_url":BASE})
    def get(self,path,**params):
        if self.blocked.is_set(): raise RuntimeError("Futures API requests paused after restriction")
        uri=path if path.startswith("/") else "/fapi/v1/"+path
        try:
            return bot.request(BASE+uri,params)
        except RuntimeError as e:
            if str(e) in ("HTTP 403","HTTP 418","HTTP 429","HTTP 451"): self.blocked.set()
            raise
    def universe(self):
        info=self.get("exchangeInfo")["symbols"]
        allowed={s["symbol"] for s in info if s.get("status")=="TRADING" and
                 s.get("contractType")=="PERPETUAL" and s.get("quoteAsset")=="USDT"
                 and s.get("marginAsset")=="USDT" and s.get("baseAsset") in CRYPTO}
        rows=self.get("ticker/24hr")
        ranked=sorted((r for r in rows if r["symbol"] in allowed and float(r["quoteVolume"])>=CFG["min_quote_volume"]),
                      key=lambda r:float(r["quoteVolume"]),reverse=True)
        return [r["symbol"] for r in ranked[:CFG["top_n"]]]
    def funding(self,symbol,start,end):
        rows=self.get("fundingRate",symbol=symbol,startTime=start,endTime=end,limit=1000)
        return sorted((int(r["fundingTime"]),float(r["fundingRate"])) for r in rows)
    def oi(self,symbol,start,end):
        # 15m samples, chunks bounded by API result limit. Data retention is limited.
        out={}
        while start<=end:
            stop=min(end,start+479*15*M)
            rows=self.get("/futures/data/openInterestHist",symbol=symbol,period="15m",startTime=start,endTime=stop,limit=500)
            for r in rows:
                out[int(r["timestamp"])]=float(r["sumOpenInterest"])
            start=stop+1
        return sorted(out.items())

def sample_at(series,stamp,max_age):
    # Rightmost sample available at decision time, no future information.
    i=bisect.bisect_right(series,(stamp,float("inf")))-1
    if i<0 or stamp-series[i][0]>max_age: return None
    v=series[i][1]
    return v if math.isfinite(v) else None

def derivatives_context(funding,oi,stamp):
    f=sample_at(funding,stamp,24*H)
    a=sample_at(oi,stamp-15*M,35*M)
    b=sample_at(oi,stamp-H-15*M,35*M)
    if f is None or a is None or b is None or b<=0 or a<=0: return None
    return f,(a/b-1)

def breakout_retest(cs,side,atr):
    # A completed breakout 1–6 candles earlier; latest candle retests and closes on correct side.
    if len(cs)<30: return None
    last=cs[-1]
    for j in range(len(cs)-2,max(len(cs)-8,20),-1):
        prev=cs[j-20:j]
        level=max(x.h for x in prev) if side==1 else min(x.l for x in prev)
        br=cs[j]
        if side*(br.c-level)<.1*atr: continue
        if any(side*(x.c-level)<-.35*atr for x in cs[j+1:]): continue
        touch=last.l if side==1 else last.h
        if abs(touch-level)>.45*atr or side*(last.c-level)<.05*atr or side*(last.c-last.o)<=0: continue
        swing=min(x.l for x in cs[j+1:]) if side==1 else max(x.h for x in cs[j+1:])
        return level,swing
    return None

def technical(frames,btc):
    d={tf:bot.indicators(frames[tf]) for tf in TF}
    b={tf:bot.indicators(btc[tf]) for tf in ("1h","4h")}
    if not all(d.values()) or not all(b.values()): return None,"insufficient history/gap"
    x=d["5m"]
    if not .0008<=x["atr"]/x["c"]<=.035: return None,"volatility"
    for s in (1,-1):
        if not all(bot.trend(d[t],s) for t in ("5m","15m","1h","4h")): continue
        if not all(bot.trend(b[t],s) for t in ("1h","4h")): return None,"BTC regime"
        if not (53<=x["rsi"]<=70 if s==1 else 30<=x["rsi"]<=47): return None,"RSI"
        if s*x["macd"]<=0 or x["volume"]<1.15: return None,"momentum/volume"
        retest=breakout_retest(frames["5m"],s,x["atr"])
        if not retest: return None,"no confirmed retest"
        level,swing=retest
        score=85+(5 if bot.trend(d["1d"],s) else 0)+(5 if x["volume"]>=1.5 else 0)+(5 if s*(x["macd"]-x["prior_hist"])>0 else 0)
        return dict(side=s,score=score,atr=x["atr"],reference=x["c"],level=level,swing=swing,
                    resistance=d["1h"]["resistance"],support=d["1h"]["support"],
                    reasons=["5m/15m/1h/4h EMA trend","BTC 1h/4h trend aligned","5m confirmed breakout + retest","RSI/MACD/volume filter"]),"candidate"
    return None,"trend mismatch"

def gate(c,ctx):
    if ctx is None: return False,"missing/stale futures context"
    f,oi=ctx
    if c["side"]*f>CFG["max_funding"]: return False,"crowded funding"
    if oi<CFG["min_oi_change"]: return False,"falling open interest"
    return True,"qualified"

def make_trade(symbol,c,entry,stamp,version="V2"):
    s=c["side"]; atr=c["atr"]
    if abs(entry-c["reference"])>.5*atr: return None
    if version=="V2":
        # Structural stop padded beyond retest swing, minimum 1.5 ATR.
        risk=max(1.5*atr,s*(entry-c["swing"])+.25*atr)
        if risk>3*atr or risk/entry<.002: return None
        obstacle=c["resistance"] if s==1 else c["support"]
        room=s*(obstacle-entry)
        if 0<room<2*risk: return None
    else: risk=1.5*atr
    if entry-s*risk<=0 or entry+s*3*risk<=0: return None
    return dict(symbol=symbol,**c,entry=entry,stop=entry-s*risk,targets=[entry+s*risk*k for k in (1,2,3)],
                risk=risk,opened=stamp,last=stamp,hit=0,id=f"{version}:{symbol}:{s}:{stamp}",
                expires=stamp+CFG["expiry_hours"]*H)

def net(trade):
    # Estimated combined fee/slippage allowance as fraction of entry notional; not exchange fee quote.
    return trade["r"]-CFG["cost_rate"]*trade["entry"]/trade["risk"]

def msg(t,ctx):
    f,oi=ctx
    return ("IBRAHIM FUTURES V2 | PAPER ONLY\n"+("LONG" if t["side"]==1 else "SHORT")+f" | {t['symbol']}\n"
            f"Reference entry: {fmt(t['entry'])}\nSL: {fmt(t['stop'])}\n"+
            "\n".join(f"TP{i+1}: {fmt(v)} ({i+1}R)" for i,v in enumerate(t["targets"]))+
            f"\nScore: {t['score']}/100 (not probability)\nFunding (last settled): {f*100:+.4f}% | OI 1h: {oi*100:+.2f}%\n"+
            "\n".join(t["reasons"])+f"\nObserved: {bot.fmt_time(t['opened'])}\n"
            "USDT-M perpetual contract data. No orders. Paper exits at TP3/SL/24h expiry; TP1/2 milestones only. No liquidation model.")

def scan(dry=False):
    api=Futures(); stamp=bot.now_ms(); st=bot.load_state(STATE)
    def save():
        if not dry: bot.save_state(STATE,st)
    def flush():
        while st["pending"]:
            bot.send(st["pending"][0],dry); st["pending"].pop(0); save()
    flush()
    # Catch up on existing positions before finding new entries.
    for sym,t in list(st["open"].items()):
        try:
            cs=api.history(sym,"5m",t["last"],stamp)
            if cs and (cs[0].start!=t["last"] or any(a.end!=b.start for a,b in zip(cs,cs[1:]))): raise RuntimeError("Tracking gap")
            close,notes=bot.advance(t,cs)
            if close:
                close["net_r"]=net(close); st["closed"].append(close); del st["open"][sym]
                st["pending"].append(f"V2 {sym}: {close['status']} | Gross {close['r']:+.2f}R | Est. net {close['net_r']:+.2f}R | Exit {fmt(close['exit'])}")
            elif notes: st["pending"].append(f"V2 {sym}: "+", ".join(notes)+" (paper only)")
        except Exception as e: print("Tracking failed",sym,type(e).__name__)
    save(); flush()
    universe=api.universe()
    if not universe: raise RuntimeError("No eligible Futures contracts")
    btc={tf:api.candles("BTCUSDT",tf,stamp) for tf in ("1h","4h")}
    def fresh(frames):
        return all(cs and 0<=stamp-cs[-1].end<TF[tf] for tf,cs in frames.items())
    if not fresh(btc): raise RuntimeError("BTC candles stale")
    def inspect(sym):
        try:
            frames={tf:api.candles(sym,tf,stamp) for tf in TF}
            if not fresh(frames) or stamp-frames["5m"][-1].end>CFG["max_age"]: return sym,None,None,"stale"
            c,reason=technical(frames,btc)
            if not c: return sym,None,None,reason
            ctx=derivatives_context(api.funding(sym,stamp-24*H,stamp),api.oi(sym,stamp-3*H,stamp),stamp)
            ok,reason=gate(c,ctx)
            return sym,c if ok else None,ctx,reason
        except Exception as e: print("Scan failed",sym,type(e).__name__); return sym,None,None,"API error"
    eligible=[s for s in universe if s not in st["open"]]
    with concurrent.futures.ThreadPoolExecutor(max_workers=CFG["workers"]) as pool:
        results=list(pool.map(inspect,eligible))
    reasons=Counter(r[3] for r in results)
    print("V2 eligible:",len(universe),"examined:",len(eligible),"rejections:",dict(reasons))
    if eligible and reasons["API error"]+reasons["stale"]==len(eligible): raise RuntimeError("No fresh successful scans")
    count=0
    market=None
    for sym,c,ctx,_ in sorted(results,key=lambda r:r[1]["score"] if r[1] else 0,reverse=True):
        if not c or count>=CFG["max_alerts"] or len(st["open"])>=CFG["max_open"]: continue
        if bot.now_ms()-stamp>CFG["max_age"]: break
        key=f"{sym}:{c['side']}"
        if stamp-st["seen"].get(key,0)<CFG["cooldown"]: continue
        try: entry=float(api.get("ticker/price",symbol=sym)["price"])
        except Exception: continue
        opened=bot.now_ms(); t=make_trade(sym,c,entry,opened)
        if not t: continue
        t["last"]=(opened//TF["5m"]+1)*TF["5m"]
        st["open"][sym]=t; st["seen"][key]=opened; count+=1
        if market is None: market=bot.market_context({"news_context":False})
        st["pending"].append(msg(t,ctx)+"\n"+market)
    st["seen"]={k:v for k,v in st["seen"].items() if stamp-v<7*DAY}
    day=dt.datetime.fromtimestamp(stamp/1000,dt.timezone.utc).date().isoformat()
    if st["report_day"]!=day:
        st["report_day"]=day
        st["pending"].append(f"FUTURES V2 daily cumulative paper report ({day} UTC)\n{bot.stats(st['closed'])}\nEst. net R: {sum(t['net_r'] for t in st['closed']):+.2f} | Open: {len(st['open'])}\nEstimated fee/slippage allowance only; funding and liquidation not modeled.")
    save(); flush()
    print("V2 signals:",count)

def windows(series,ends,stamp):
    return {tf:cs[max(0,(i:=bisect.bisect_right(ends[tf],stamp))-220):i] for tf,cs in series.items()}

def simulate(symbol,frames,btc,funding,oi,start,end,version):
    ends={tf:[c.end for c in cs] for tf,cs in frames.items()}
    b_ends={tf:[c.end for c in cs] for tf,cs in btc.items()}
    closed=[]; active=None; pending=None; seen={}; skips=Counter(); started=0
    old=bot.config()
    for bar in frames["5m"]:
        if bar.start<start or bar.end>end: continue
        if pending and active is None:
            active=make_trade(symbol,pending,bar.o,bar.start,version)
            if active: started+=1; seen[active["side"]]=bar.start
            else: skips["entry/stop/room"]+=1
            pending=None
        if active:
            if active["last"]!=bar.start: raise RuntimeError("Gap in historical active trade")
            close,_=bot.advance(active,[bar])
            if close:
                close["net_r"]=net(close); closed.append(close); active=None
        if active: continue
        w=windows(frames,ends,bar.end)
        if version=="V1":
            c=bot.evaluate(w,old)
            reason="baseline technical rules"
        else:
            c,reason=technical(w,windows(btc,b_ends,bar.end))
            if c:
                ok,reason=gate(c,derivatives_context(funding,oi,bar.end))
                if not ok: c=None
        if c and bar.end-seen.get(c["side"],0)>=CFG["cooldown"]: pending=c
        else: skips[reason]+=1
    return closed,active,started,dict(skips)

def metrics(trades,active,started,skips):
    gross=sum(t["r"] for t in trades); est=sum(t["net_r"] for t in trades)
    n=len(trades); peak=equity=dd=0
    for t in trades:
        equity+=t["net_r"]; peak=max(peak,equity); dd=max(dd,peak-equity)
    return dict(started=started,closed=n,gross_positive=sum(t["r"]>0 for t in trades),
                est_net_positive=sum(t["net_r"]>0 for t in trades),gross_r=round(gross,4),est_net_r=round(est,4),
                avg_est_net_r=round(est/n,4) if n else None,est_net_drawdown_r=round(dd,4),
                open_at_end=bool(active),reasons=skips)

def backtest(symbols,days):
    if not 2<=days<=21: raise ValueError("Use 2–21 days within OI history retention")
    api=Futures(); end=bot.now_ms()//TF["5m"]*TF["5m"]; start=end-days*DAY
    split=start+(end-start)//2//TF["5m"]*TF["5m"]
    def histories(sym,tfs):
        out={}
        for tf in tfs:
            data=api.history(sym,tf,start-220*TF[tf],end)
            if len(data)<100 or any(a.end!=b.start for a,b in zip(data,data[1:])): raise RuntimeError(f"Missing/gapped {sym} {tf} history")
            out[tf]=data
        return out
    btc=histories("BTCUSDT",("1h","4h"))
    result={"start":bot.fmt_time(start),"split":bot.fmt_time(split),"end":bot.fmt_time(end),"cost_allowance":CFG["cost_rate"],
            "notes":"Two disjoint halves, same historical futures bars; fixed rules, no tuning. V1 is a futures-data proxy using old technical rules, not actual spot V1; common entry drift, 24h expiry, cost and cooldown. Funding used for V2 gate but cashflows/liquidation not modeled. Independent symbol trades, no portfolio limits. No current/news lookahead. No profitability guarantee.","symbols":{}}
    for sym in symbols:
        fr=histories(sym,TF); funding=api.funding(sym,start-DAY,end); oi=api.oi(sym,start-3*H,end)
        if not funding or not oi: raise RuntimeError(f"No historical funding/OI for {sym}")
        record={}
        for label,a,b in (("first_half",start,split),("second_half",split,end)):
            record[label]={}
            for v in ("V1","V2"):
                ts,active,started,skips=simulate(sym,fr,btc,funding,oi,a,b,v)
                record[label][v]=metrics(ts,active,started,skips)
                print(sym,label,v,json.dumps(record[label][v]))
        result["symbols"][sym]=record
    Path("futures-backtest-results.json").write_text(json.dumps(result,indent=2)+"\n")
    print("Backtest results saved. Do not enable automatic alerts merely because a small sample is positive.")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=["scan","dry-run","backtest","test-telegram"])
    p.add_argument("--symbols",default="BTCUSDT,ETHUSDT,SOLUSDT")
    p.add_argument("--days",type=int,default=14)
    a=p.parse_args()
    if a.mode=="test-telegram": bot.send("Ibrahim Futures V2: Telegram connection successful. Paper only.")
    elif a.mode=="backtest":
        syms=list(dict.fromkeys(x.strip().upper() for x in a.symbols.split(",") if x.strip()))
        if not 1<=len(syms)<=5 or any(not x.endswith("USDT") or x[:-4] not in CRYPTO for x in syms): raise ValueError("Enter 1–5 allowlisted USDT symbols")
        backtest(syms,a.days)
    else: scan(a.mode=="dry-run")
if __name__=="__main__":
    try: main()
    except Exception as e:
        print("V2 failed:",type(e).__name__,str(e) if isinstance(e,RuntimeError) else "Check inputs/data",file=sys.stderr)
        sys.exit(1)
