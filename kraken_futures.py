"""Ibrahim Kraken Futures — experimental, educational, public market data and paper positions only.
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
BASE="https://futures.kraken.com"
STATE=ROOT/"state"/"kraken_futures.json"
# Experimental fixed defaults, NOT optimized parameters.
CFG=dict(top_n=10,min_quote_volume=5_000_000,workers=4,max_open=8,max_alerts=3,
         max_age=10*M,expiry_hours=24,cooldown=6*H,max_funding=.0005/8,
         min_oi_change=0.0,cost_rate=.0012, min_score=85)
# Explicit initial crypto-only allowlist to avoid equity/commodity/index contracts.
# Review listings periodically; ranks are by volume within this list.
CRYPTO=set("BTC ETH SOL BNB XRP ADA LINK AVAX LTC SUI".split())

def fmt(x):
    return f"{x:.12f}".rstrip("0").rstrip(".") or "0"

def parse_kraken_candles(rows,tf,cutoff):
    out={}; step=TF[tf]
    for r in rows:
        t=int(r['time']); end=t+step
        if end>cutoff: continue
        x=bot.Candle(t,end,*[float(r[k]) for k in ('open','high','low','close','volume')])
        if t%step or not all(math.isfinite(z) for z in (x.o,x.h,x.l,x.c,x.v)) or min(x.o,x.h,x.l,x.c)<=0 or x.v<0 or x.l>min(x.o,x.c) or x.h<max(x.o,x.c):
            raise ValueError('Invalid Kraken candle')
        out[t]=x
    return sorted(out.values(),key=lambda x:x.start)

class Futures(bot.Binance):
    """Public Kraken linear perpetual data. Never sends exchange orders."""
    def __init__(self):
        super().__init__({'binance_url':BASE})
        self._tickers=None
    def get(self,path,**params):
        if self.blocked.is_set(): raise RuntimeError('Kraken requests paused after restriction')
        try:
            return bot.request(BASE+path,params)
        except RuntimeError as e:
            if str(e) in ('HTTP 403','HTTP 418','HTTP 429','HTTP 451'): self.blocked.set()
            raise
    def tickers(self):
        if self._tickers is None:
            d=self.get('/derivatives/api/v3/tickers')
            if d.get('result')!='success': raise RuntimeError('Kraken ticker API error')
            self._tickers={r['symbol'].upper():r for r in d['tickers'] if r.get('tag')=='perpetual' and not r.get('suspended',False)}
        return self._tickers
    def symbol(self,base):
        names=['PF_'+base+'USD']+(['PF_XBTUSD'] if base=='BTC' else [])
        return next((s for s in names if s in self.tickers()),None)
    def btc_symbol(self):
        sym=self.symbol('BTC')
        if not sym: raise RuntimeError('BTC perpetual unavailable')
        return sym
    def universe(self):
        pairs=[(b,self.symbol(b)) for b in sorted(CRYPTO)]
        print('Kraken listings:',dict(pairs))
        ranked=[]
        for base,s in pairs:
            if s:
                try: volume=float(self.tickers()[s]['volumeQuote'])
                except (KeyError,ValueError,TypeError): continue
                if math.isfinite(volume) and volume>=CFG['min_quote_volume']: ranked.append((volume,s))
        return [s for _,s in sorted(ranked,reverse=True)[:CFG['top_n']]]
    def candles(self,symbol,tf,cutoff,limit=220):
        d=self.get(f'/api/charts/v1/trade/{symbol}/{tf}',count=limit+1)
        return parse_kraken_candles(d['candles'],tf,cutoff)[-limit:]
    def history(self,symbol,tf,start,end):
        step=TF[tf]; start=start//step*step; stop=end//step*step; out={}
        while start<stop:
            hi=min(stop,start+200*step)
            d=self.get(f'/api/charts/v1/trade/{symbol}/{tf}',**{'from':start//1000,'to':hi//1000})
            if d.get('more_candles'): raise RuntimeError('Kraken truncated candle range')
            for c in parse_kraken_candles(d['candles'],tf,hi):
                if start<=c.start<hi: out[c.start]=c
            start=hi
        return sorted(out.values(),key=lambda c:c.start)
    def funding(self,symbol,start,end):
        d=self.get('/derivatives/api/v3/historical-funding-rates',symbol=symbol)
        if d.get('result')!='success': raise RuntimeError('Kraken funding API error')
        out={}
        for r in d['rates']:
            t=int(dt.datetime.fromisoformat(r['timestamp'].replace('Z','+00:00')).timestamp()*1000)+H
            # Conservative delay: treat record as available one hour after its timestamp.
            rate=float(r['relativeFundingRate'])
            if start<=t<=end and math.isfinite(rate): out[t]=rate
        return sorted(out.items())
    def oi(self,symbol,start,end):
        out={}; step=15*M
        start=start//step*step
        while start<end:
            hi=min(end,start+200*step)
            d=self.get(f'/api/charts/v1/analytics/{symbol}/open-interest',since=start//1000,to=hi//1000,interval=900)
            if d.get('errors'): raise RuntimeError('Kraken open-interest API error')
            r=d['result']; times=r['timestamp']; rows=r['data']
            if len(times)!=len(rows) or r.get('more'): raise RuntimeError('Incomplete Kraken open-interest response')
            for stamp,row in zip(times,rows):
                # OHLC bucket close becomes usable only after bucket end.
                t=int(stamp)*1000+step
                if not isinstance(row,list) or len(row)!=4: raise RuntimeError('Unknown Kraken OI schema')
                if row[-1] is None: continue
                value=float(row[-1])
                if t<=end and math.isfinite(value) and value>0: out[t]=value
            start=hi
        return sorted(out.items())
    def last_price(self,symbol):
        d=self.get('/derivatives/api/v3/tickers/'+symbol)
        if d.get('result')!='success': raise RuntimeError('Kraken price API error')
        t=d['ticker']; price=float(t['last']); latest=int(dt.datetime.fromisoformat(t['lastTime'].replace('Z','+00:00')).timestamp()*1000)
        if not math.isfinite(price) or price<=0 or not 0<=bot.now_ms()-latest<=TF['5m'] or t.get('suspended'): raise RuntimeError('Kraken last trade stale')
        return price

def sample_at(series,stamp,max_age):
    # Rightmost sample available at decision time, no future information.
    i=bisect.bisect_right(series,(stamp,float("inf")))-1
    if i<0 or stamp-series[i][0]>max_age: return None
    v=series[i][1]
    return v if math.isfinite(v) else None

def derivatives_context(funding,oi,stamp):
    f=sample_at(funding,stamp,2*H)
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
    return ("IBRAHIM KRAKEN FUTURES | PAPER ONLY\n"+("LONG" if t["side"]==1 else "SHORT")+f" | {t['symbol']}\n"
            f"Reference entry: {fmt(t['entry'])}\nSL: {fmt(t['stop'])}\n"+
            "\n".join(f"TP{i+1}: {fmt(v)} ({i+1}R)" for i,v in enumerate(t["targets"]))+
            f"\nScore: {t['score']}/100 (not probability)\nRelative funding/hour (delayed): {f*100:+.4f}% | OI 1h: {oi*100:+.2f}%\n"+
            "\n".join(t["reasons"])+f"\nObserved: {bot.fmt_time(t['opened'])}\n"
            "Kraken USD perpetual contract data; not Binance. No orders. Paper exits at TP3/SL/24h expiry; TP1/2 milestones only. No liquidation model.")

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
                st["pending"].append(f"KRAKEN {sym}: {close['status']} | Gross {close['r']:+.2f}R | Est. net {close['net_r']:+.2f}R | Exit {fmt(close['exit'])}")
            elif notes: st["pending"].append(f"KRAKEN {sym}: "+", ".join(notes)+" (paper only)")
        except Exception as e: print("Tracking failed",sym,type(e).__name__)
    save(); flush()
    universe=api.universe()
    if not universe: raise RuntimeError("No eligible Futures contracts")
    btc_sym=api.btc_symbol()
    btc={tf:api.candles(btc_sym,tf,stamp) for tf in ("1h","4h")}
    if dry:
        f=api.funding(btc_sym,stamp-24*H,stamp)
        oi=api.oi(btc_sym,stamp-3*H,stamp)
        print("BTC funding samples:",len(f),"OI samples:",len(oi))
        if derivatives_context(f,oi,stamp) is None: raise RuntimeError("BTC derivatives data stale or missing")
        print("BTC derivatives context: OK")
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
        except Exception as e: print("Scan failed",sym,type(e).__name__,str(e) if isinstance(e,RuntimeError) else "invalid response"); return sym,None,None,"API error"
    eligible=[s for s in universe if s not in st["open"]]
    with concurrent.futures.ThreadPoolExecutor(max_workers=CFG["workers"]) as pool:
        results=list(pool.map(inspect,eligible))
    reasons=Counter(r[3] for r in results)
    print("Kraken eligible:",len(universe),"examined:",len(eligible),"rejections:",dict(reasons))
    if eligible and reasons["API error"]+reasons["stale"]==len(eligible): raise RuntimeError("No fresh successful scans")
    count=0
    market=None
    for sym,c,ctx,_ in sorted(results,key=lambda r:r[1]["score"] if r[1] else 0,reverse=True):
        if not c or count>=CFG["max_alerts"] or len(st["open"])>=CFG["max_open"]: continue
        if bot.now_ms()-stamp>CFG["max_age"]: break
        key=f"{sym}:{c['side']}"
        if stamp-st["seen"].get(key,0)<CFG["cooldown"]: continue
        try: entry=api.last_price(sym)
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
        st["pending"].append(f"KRAKEN FUTURES daily cumulative paper report ({day} UTC)\n{bot.stats(st['closed'])}\nEst. net R: {sum(t['net_r'] for t in st['closed']):+.2f} | Open: {len(st['open'])}\nEstimated fee/slippage allowance only; funding and liquidation not modeled.")
    save(); flush()
    print("Kraken signals:",count)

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
            if len(data)<100 or not data or data[0].start>(start-TF[tf]) or data[-1].end!=end//TF[tf]*TF[tf] or any(a.end!=b.start for a,b in zip(data,data[1:])): raise RuntimeError(f"Missing/gapped {sym} {tf} history")
            out[tf]=data
        return out
    btc=histories(api.btc_symbol(),("1h","4h"))
    mapped={base:api.symbol(base) for base in symbols}
    if not all(mapped.values()): raise RuntimeError(f"Unavailable Kraken contracts: {mapped}")
    symbols=list(mapped.values())
    result={"start":bot.fmt_time(start),"split":bot.fmt_time(split),"end":bot.fmt_time(end),"cost_allowance":CFG["cost_rate"],
            "venue":"Kraken USD linear perpetuals","notes":"Funding relative hourly, 1-hour conservative delay; OI completed buckets with added delay. Hourly funding threshold is old 8h threshold / 8, not optimized. Two disjoint halves, same historical futures bars; fixed rules, no tuning. V1 is a futures-data proxy using old technical rules, not actual spot V1; common entry drift, 24h expiry, cost and cooldown. Funding used for V2 gate but cashflows/liquidation not modeled. Independent symbol trades, no portfolio limits. No current/news lookahead. No profitability guarantee.","symbols":{}}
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
    Path("kraken-backtest-results.json").write_text(json.dumps(result,indent=2)+"\n")
    print("Backtest results saved. Do not enable automatic alerts merely because a small sample is positive.")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=["scan","dry-run","backtest","test-telegram"])
    p.add_argument("--symbols",default="BTC,ETH,SOL")
    p.add_argument("--days",type=int,default=14)
    a=p.parse_args()
    if a.mode=="test-telegram": bot.send("Ibrahim Kraken Futures: Telegram connection successful. Paper only.")
    elif a.mode=="backtest":
        syms=list(dict.fromkeys(x.strip().upper() for x in a.symbols.split(",") if x.strip()))
        if not 1<=len(syms)<=5 or any(x not in CRYPTO for x in syms): raise ValueError("Enter 1–5 allowlisted base symbols (e.g. BTC,ETH,SOL)")
        backtest(syms,a.days)
    else: scan(a.mode=="dry-run")
if __name__=="__main__":
    try: main()
    except Exception as e:
        print("Kraken failed:",type(e).__name__,str(e) if isinstance(e,RuntimeError) else "Check inputs/data",file=sys.stderr)
        sys.exit(1)
