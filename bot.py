"""Public market data only. No order execution. Python 3.11+; standard library."""
import argparse
import concurrent.futures
import datetime as dt
import json
import math
import os
from pathlib import Path
import sys
import time
import threading
import urllib.parse
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from dataclasses import dataclass, asdict

ROOT = Path(__file__).resolve().parent
TF = {"5m": 300000, "15m": 900000, "1h": 3600000, "4h": 14400000, "1d": 86400000}
DAY = 86400000

def now_ms():
    return int(time.time()*1000)

def fmt_time(ms):
    return dt.datetime.fromtimestamp(ms/1000, dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

def price(x):
    return f"{x:.9g}"

def config():
    return json.loads((ROOT/"config.json").read_text())

def request(url, params=None, post=False, raw=False, retries=2):
    payload = urllib.parse.urlencode(params or {}).encode()
    if not post and payload:
        url += "?" + payload.decode()
    for i in range(retries+1):
        try:
            req = urllib.request.Request(url, data=payload if post else None, headers={"User-Agent":"IbrahimCryptoIntelligence/1.0"})
            with urllib.request.urlopen(req, timeout=12) as res:
                data = res.read(25_000_000)
            return data if raw else json.loads(data)
        except urllib.error.HTTPError as e:
            # Never retry rate limits or access restrictions; respect venue restrictions.
            if e.code < 500 or i == retries:
                raise RuntimeError(f"HTTP {e.code}") from None
        except (OSError, ValueError):
            if i == retries:
                raise RuntimeError("Network or response error") from None
        time.sleep(2**i)
    raise RuntimeError("Request failed")

@dataclass(frozen=True)
class Candle:
    start: int
    end: int
    o: float
    h: float
    l: float
    c: float
    v: float

def parse_candles(rows, cutoff):
    result = []
    for r in rows:
        if int(r[6]) >= cutoff:
            continue
        x = Candle(int(r[0]),int(r[6])+1,*map(float,r[1:6]))
        if not all(math.isfinite(v) for v in (x.o,x.h,x.l,x.c,x.v)) or min(x.o,x.h,x.l,x.c)<=0 or x.v<0 or x.l>min(x.o,x.c) or x.h<max(x.o,x.c):
            raise ValueError("Invalid candle")
        result.append(x)
    return sorted({x.start:x for x in result}.values(),key=lambda x:x.start)

class Binance:
    def __init__(self,cfg):
        self.url=cfg["binance_url"].rstrip("/")
        self.blocked=threading.Event()
    def get(self,path,**params):
        if self.blocked.is_set(): raise RuntimeError("Binance requests paused after API restriction")
        try:
            return request(self.url+"/api/v3/"+path,params)
        except RuntimeError as e:
            if str(e) in ("HTTP 429","HTTP 418","HTTP 451","HTTP 403"):
                self.blocked.set()
            raise
    def universe(self,cfg):
        allowed={s["symbol"] for s in self.get("exchangeInfo")["symbols"]
                 if s["status"]=="TRADING" and s["quoteAsset"]=="USDT"
                 and s.get("isSpotTradingAllowed",True) and s["baseAsset"] not in cfg["excluded_bases"]}
        tickers=self.get("ticker/24hr")
        ranked=sorted((x for x in tickers if x["symbol"] in allowed and float(x["quoteVolume"])>=cfg["min_quote_volume"]),key=lambda x:float(x["quoteVolume"]),reverse=True)
        return [x["symbol"] for x in ranked[:cfg["top_n"]]]
    def candles(self,symbol,tf,cutoff,limit=220,start=None):
        kwargs=dict(symbol=symbol,interval=tf,limit=limit,endTime=cutoff-1)
        if start is not None: kwargs["startTime"]=start
        return parse_candles(self.get("klines",**kwargs),cutoff)
    def history(self,symbol,tf,start,end):
        out=[]
        while start<end:
            batch=self.candles(symbol,tf,end,1000,start)
            if not batch: break
            out.extend(batch)
            start=batch[-1].end
            if len(batch)<1000: break
            time.sleep(.1)
        return out

def ema(xs,n):
    a=2/(n+1); out=[xs[0]]
    for x in xs[1:]: out.append(a*x+(1-a)*out[-1])
    return out

def indicators(cs):
    if len(cs)<100: return None
    if any(a.end!=b.start for a,b in zip(cs,cs[1:])): return None
    closes=[x.c for x in cs]
    e20,e50=ema(closes,20),ema(closes,50)
    macd=[a-b for a,b in zip(ema(closes,12),ema(closes,26))]
    hist=[a-b for a,b in zip(macd,ema(macd,9))]
    changes=[b-a for a,b in zip(closes,closes[1:])]
    gains=[max(x,0) for x in changes]; losses=[max(-x,0) for x in changes]
    ag=sum(gains[:14])/14; al=sum(losses[:14])/14
    for g,l in zip(gains[14:],losses[14:]):
        ag=(ag*13+g)/14; al=(al*13+l)/14
    rsi=100-100/(1+ag/al) if al else (100 if ag else 50)
    tr=[max(b.h-b.l,abs(b.h-a.c),abs(b.l-a.c)) for a,b in zip(cs,cs[1:])]
    atr=sum(tr[:14])/14
    for x in tr[14:]: atr=(atr*13+x)/14
    vol=sum(x.v for x in cs[-21:-1])/20
    return dict(c=closes[-1],ema20=e20[-1],ema50=e50[-1],macd=hist[-1],prior_hist=hist[-2],rsi=rsi,atr=atr,volume=cs[-1].v/vol if vol else 0,
                resistance=max(x.h for x in cs[-21:-1]),support=min(x.l for x in cs[-21:-1]))

def trend(d,side):
    return side*(d["ema20"]-d["ema50"])>0 and side*(d["c"]-d["ema20"])>0

def evaluate(frames,cfg):
    """Score is heuristic indicator agreement, NOT a win probability."""
    ds={tf:indicators(frames[tf]) for tf in TF}
    if not all(ds.values()): return None
    d=ds["5m"]
    if d["atr"]<=0 or not .0005<=d["atr"]/d["c"]<=.06: return None
    for side in (1,-1):
        if not all(trend(ds[t],side) for t in ("5m","15m","1h")): continue
        if not (side*d["macd"]>0 and d["volume"]>=1.3): continue
        if not (52<=d["rsi"]<=75 if side==1 else 25<=d["rsi"]<=48): continue
        score=65; reasons=["5m, 15m, 1h EMA alignment","5m MACD, RSI and volume confirmation"]
        for tf,points in (("4h",10),("1d",10)):
            if trend(ds[tf],side): score+=points; reasons.append(tf+" trend aligned")
        if side*(d["macd"]-d["prior_hist"])>0: score+=5; reasons.append("MACD momentum rising")
        if d["volume"]>=2: score+=5; reasons.append("Volume ≥ 2x average")
        if (d["c"]>d["resistance"] if side==1 else d["c"]<d["support"]): score+=5; reasons.append("20-bar breakout")
        if score>=cfg["min_score"]:
            return dict(side=side,score=score,reasons=reasons,atr=d["atr"],reference=d["c"])
    return None

def levels(candidate,entry,cfg):
    side=candidate["side"]; risk=candidate["atr"]*cfg["atr_stop_multiplier"]
    if entry<=0 or risk<=0 or entry-side*risk<=0 or entry+side*3*risk<=0: return None
    return dict(entry=entry,stop=entry-side*risk,targets=[entry+side*risk*k for k in (1,2,3)],risk=risk)

def new_trade(symbol,candidate,entry,stamp,cfg):
    lv=levels(candidate,entry,cfg)
    if not lv: return None
    return dict(symbol=symbol,**candidate,**lv,opened=stamp,last=stamp,hit=0,id=f"{symbol}:{candidate['side']}:{stamp}",expires=stamp+cfg["expiry_hours"]*3600000)

def advance(trade,candles):
    """Conservative candle simulation: stop wins same-bar ambiguity; gap at open."""
    notes=[]
    s=trade["side"]
    for c in candles:
        if c.start<trade["last"]: continue
        if c.start>=trade["expires"]:
            return dict(trade, exit=c.o,closed=c.start,status="EXPIRED",r=s*(c.o-trade["entry"])/trade["risk"]),notes
        if (c.l<=trade["stop"] if s==1 else c.h>=trade["stop"]):
            fill=min(c.o,trade["stop"]) if s==1 else max(c.o,trade["stop"])
            return dict(trade,exit=fill,closed=c.end,status="SL",r=s*(fill-trade["entry"])/trade["risk"]),notes
        for i,t in enumerate(trade["targets"]):
            if i>=trade["hit"] and (c.h>=t if s==1 else c.l<=t):
                trade["hit"]=i+1; notes.append(f"TP{i+1} touched")
        if trade["hit"]==3:
            return dict(trade,exit=trade["targets"][2],closed=c.end,status="TP3",r=3.0),notes
        trade["last"]=c.end
    return None,notes

def market_context(cfg):
    lines=[]
    try:
        d=request("https://api.alternative.me/fng/",{"limit":1},retries=0)["data"][0]
        lines.append(f"Fear & Greed: {int(d['value'])}/100 ({d['value_classification']}) — Alternative.me")
    except Exception: lines.append("Fear & Greed: unavailable")
    try:
        d=request("https://api.coingecko.com/api/v3/global",retries=0)["data"]
        lines.append(f"Market cap 24h: {float(d['market_cap_change_percentage_24h_usd']):+.2f}% | BTC dominance: {float(d['market_cap_percentage']['btc']):.1f}% — CoinGecko")
    except Exception: lines.append("Global market data: unavailable")
    if cfg.get("news_context"):
        try:
            xml=ET.fromstring(request("https://news.google.com/rss/search",{"q":"cryptocurrency market when:1d","hl":"en-US","gl":"US","ceid":"US:en"},raw=True,retries=0))
            title=xml.findtext("./channel/item/title")
            if title: lines.append("Recent headline (unverified): "+title[:200]+" — Google News")
        except Exception: lines.append("News: unavailable")
    return "\n".join(lines)

def send(message,dry=False):
    if dry:
        print(message); return
    token=os.environ.get("TELEGRAM_BOT_TOKEN","")
    chat=os.environ.get("TELEGRAM_CHAT_ID","")
    if not token or not chat: raise RuntimeError("Set Telegram secrets in GitHub")
    result=request("https://api.telegram.org/bot"+token+"/sendMessage",{"chat_id":chat,"text":message[:3900],"disable_web_page_preview":"true"},post=True,retries=0)
    if not result.get("ok"): raise RuntimeError("Telegram send failed")

def signal_text(t,context):
    direction="BUY / LONG idea" if t["side"]==1 else "SELL / SHORT idea"
    return (f"IBRAHIM CRYPTO INTELLIGENCE\n{direction} | {t['symbol']}\n"
            f"Reference entry: {price(t['entry'])} USDT\nSL: {price(t['stop'])}\n"
            + "\n".join(f"TP{i+1}: {price(v)} ({i+1}R)" for i,v in enumerate(t["targets"]))
            +f"\nStrategy score: {t['score']}/100 (not probability)\n"
            +"\n".join(t["reasons"])+f"\nObserved: {fmt_time(t['opened'])}\n\n{context}\n"
            "Paper signal only; spot data, no orders. Tracking starts next full 5m bar. TP1/2 are milestones; simulated exit at TP3/SL/expiry. Price may change.")

def load_state(path):
    if not path.exists(): return {"open":{},"closed":[],"seen":{},"report_day":"","pending":[]}
    return json.loads(path.read_text())

def save_state(path,state):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state,indent=2,sort_keys=True)+"\n")
    tmp.replace(path)

def stats(trades):
    n=len(trades); positive=sum(t["r"]>0 for t in trades)
    return f"Closed: {n} | Positive: {positive}/{n} | Gross R: {sum(t['r'] for t in trades):+.2f} | Avg R: {sum(t['r'] for t in trades)/n if n else 0:+.2f}"

def scan(cfg,path,dry=False):
    api=Binance(cfg); stamp=now_ms(); state=load_state(path)
    # Pending outbox is retried on later scans; uncertain delivery can duplicate.
    def enqueue(message):
        state["pending"].append(message)
    def persist():
        if not dry: save_state(path,state)
    def flush():
        while state["pending"]:
            send(state["pending"][0],dry)
            state["pending"].pop(0); persist()
    flush()
    universe=api.universe(cfg)
    if not universe: raise RuntimeError("No eligible Binance symbols")
    # Monitor existing positions even if they drop from ranking.
    for symbol,t in list(state["open"].items()):
        try:
            cs=api.history(symbol,"5m",t["last"],stamp)
            if cs and (cs[0].start!=t["last"] or any(a.end!=b.start for a,b in zip(cs,cs[1:]))):
                print("Missing tracking candles:",symbol); continue
            closed,notes=advance(t,cs)
            if closed:
                state["closed"].append(closed); del state["open"][symbol]
                enqueue(f"{symbol} paper close: {closed['status']} | {closed['r']:+.2f}R | Exit {price(closed['exit'])}")
            elif notes: enqueue(f"{symbol}: "+", ".join(notes)+" (paper milestone)")
        except Exception as e: print("Tracking failed:",symbol,type(e).__name__)
    persist()
    def inspect(symbol):
        try:
            frames={tf:api.candles(symbol,tf,stamp) for tf in TF}
            if any(not cs or stamp-cs[-1].end>=TF[tf] for tf,cs in frames.items()): return symbol,None,False
            if stamp-frames["5m"][-1].end>cfg["max_signal_age_minutes"]*60000: return symbol,None,False
            c=evaluate(frames,cfg)
            return symbol,c,True
        except Exception as e:
            print("Scan failed:",symbol,type(e).__name__); return symbol,None,False
    eligible=[s for s in universe if s not in state["open"]]
    with concurrent.futures.ThreadPoolExecutor(max_workers=cfg["workers"]) as pool:
        results=list(pool.map(inspect,eligible))
    print(f"Universe {len(universe)}; complete fresh scans {sum(ok for _,_,ok in results)}/{len(eligible)}; open {len(state['open'])}")
    if eligible and not any(ok for _,_,ok in results):
        persist(); flush(); raise RuntimeError("All symbol scans failed; inspect API access")
    candidates=sorted(((s,c) for s,c,ok in results if c),key=lambda p:p[1]["score"],reverse=True)
    context=None
    count=0
    for symbol,c in candidates:
        if count>=cfg["max_alerts_per_scan"] or len(state["open"])>=cfg["max_open_signals"]: break
        if now_ms()-stamp>cfg["max_signal_age_minutes"]*60000: break
        key=f"{symbol}:{c['side']}"
        if stamp-state["seen"].get(key,0)<6*3600000: continue
        # At signal time get current observed ticker; reject price drift > 0.5 ATR.
        try: entry=float(api.get("ticker/price",symbol=symbol)["price"])
        except Exception: continue
        if abs(entry-c["reference"])>.5*c["atr"]: continue
        opened=now_ms()
        # Tracking starts at next full 5m candle: partial bar is explicitly excluded.
        track_start=((opened+TF["5m"]-1)//TF["5m"])*TF["5m"]
        t=new_trade(symbol,c,entry,opened,cfg)
        if not t: continue
        t["last"]=track_start
        if context is None: context=market_context(cfg)
        state["open"][symbol]=t; state["seen"][key]=opened; count+=1
        enqueue(signal_text(t,context))
    state["seen"]={k:v for k,v in state["seen"].items() if stamp-v<7*DAY}
    day=dt.datetime.fromtimestamp(stamp/1000,dt.timezone.utc).date().isoformat()
    if state["report_day"]!=day:
        enqueue(f"Daily cumulative paper report ({day} UTC)\n{stats(state['closed'])}\nOpen: {len(state['open'])}\nGross before fees/funding/slippage; not actual results.")
        state["report_day"]=day
    persist(); flush()
    print("Signals generated:",count)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=["scan","test-telegram","backtest"])
    p.add_argument("--dry-run",action="store_true")
    p.add_argument("--state",type=Path,default=ROOT/"state"/"paper.json")
    p.add_argument("--symbol",default="BTCUSDT")
    p.add_argument("--days",type=int,default=30)
    args=p.parse_args()
    cfg=config()
    if args.mode=="test-telegram": send("Ibrahim Crypto Intelligence: Telegram connection successful. Signal-only bot.",args.dry_run)
    elif args.mode=="scan": scan(cfg,args.state,args.dry_run)
    else:
        from backtest import run
        run(cfg,args.symbol.upper(),args.days)

if __name__=="__main__":
    try: main()
    except Exception as e:
        # Never print request URLs or secrets.
        print(f"Bot failed: {type(e).__name__}: {str(e) if isinstance(e,RuntimeError) else 'check configuration or data'}",file=sys.stderr)
        sys.exit(1)
