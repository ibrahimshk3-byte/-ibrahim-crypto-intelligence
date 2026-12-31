import unittest
from unittest.mock import patch
import bot
import kraken_futures as v

class V2Tests(unittest.TestCase):
    def test_decimal(self):
        self.assertEqual(v.fmt(.00000371),"0.00000371")
    def test_context_asof(self):
        m=v.M
        f=[(1*m,.0001),(1000*m,.1)]
        oi=[(45*m,100),(105*m,110),(120*m,999)]
        self.assertAlmostEqual(v.derivatives_context(f,oi,120*m)[1],.1)
        self.assertIsNone(v.derivatives_context([],oi,120*m))
    def test_context_filter(self):
        self.assertTrue(v.gate({"side":1},(.00001,.02))[0])
        self.assertFalse(v.gate({"side":1},(.001,.02))[0])
        self.assertFalse(v.gate({"side":-1},(-.001,.02))[0])
        self.assertFalse(v.gate({"side":1},(.0001,-.02))[0])
        self.assertFalse(v.gate({"side":1},None)[0])
    def test_retest(self):
        ms=bot.TF["5m"]
        cs=[bot.Candle(i*ms,(i+1)*ms,99,100,98,99,10) for i in range(31)]
        cs.append(bot.Candle(31*ms,32*ms,99,102,99,101,20))
        cs.append(bot.Candle(32*ms,33*ms,100.2,101.5,99.95,101,20))
        self.assertEqual(v.breakout_retest(cs,1,1),(100,99.95))
        cs[-1]=bot.Candle(32*ms,33*ms,100.2,101.5,98,99,20)
        self.assertIsNone(v.breakout_retest(cs,1,1))
    def test_structural_stop(self):
        c=dict(side=1,atr=1,reference=100,swing=98.5,resistance=110,support=90,score=90,reasons=[])
        t=v.make_trade("BTCUSDT",c,100,0)
        self.assertAlmostEqual(t["stop"],98.25)
        self.assertAlmostEqual(t["targets"][2],105.25)
        self.assertIsNone(v.make_trade("BTCUSDT",dict(c,resistance=101),100,0))
        self.assertIsNone(v.make_trade("BTCUSDT",c,102,0))
        self.assertIsNone(v.make_trade("BTCUSDT",dict(c,swing=95),100,0))
    def test_short_stop(self):
        c=dict(side=-1,atr=1,reference=100,swing=101.5,resistance=110,support=90,score=90,reasons=[])
        t=v.make_trade("BTCUSDT",c,100,0)
        self.assertAlmostEqual(t["stop"],101.75)
        self.assertAlmostEqual(t["targets"][2],94.75)
    def test_stop_first_and_net(self):
        c=dict(side=1,atr=1,reference=100,swing=98.5,resistance=110,support=90,score=90,reasons=[])
        t=v.make_trade("BTCUSDT",c,100,0)
        close,_=bot.advance(t,[bot.Candle(0,300000,100,110,95,101,10)])
        self.assertEqual(close["status"],"SL")
        self.assertLess(v.net(close),-1)
    def test_universe(self):
        api=v.Futures()
        ticks={"result":"success","tickers":[dict(symbol="PF_"+x+"USD",tag="perpetual",volumeQuote=10000000) for x in ("BTC","ETH","SOXLB","USDC")]}
        with patch.object(api,"get",return_value=ticks):
            self.assertEqual(set(api.universe()),{"PF_BTCUSD","PF_ETHUSD"})
    def test_candles_closed_only(self):
        rows=[dict(time=t,open="100",high="102",low="99",close="101",volume=10) for t in (0,300000)]
        self.assertEqual(len(v.parse_kraken_candles(rows,"5m",300000)),1)
    def test_funding_uses_relative_and_delay(self):
        api=v.Futures()
        with patch.object(api,"get",return_value={"result":"success","rates":[{"timestamp":"1970-01-01T00:00:00Z","fundingRate":42,"relativeFundingRate":0.00001}]}):
            self.assertEqual(api.funding("PF_BTCUSD",0,7200000),[(3600000,0.00001)])
            self.assertEqual(api.funding("PF_BTCUSD",0,1000000),[])
    def test_oi_uses_close_and_bucket_end(self):
        api=v.Futures()
        with patch.object(api,"get",return_value={"result":{"timestamp":[0,900],"data":[[1,4,1,3],[3,5,2,4]],"more":False},"errors":[]}):
            self.assertEqual(api.oi("PF_BTCUSD",0,900000),[(900000,3.0)])
    def test_no_lookahead(self):
        series={tf:[bot.Candle(i*m,(i+1)*m,100,101,99,100,10) for i in range(10)] for tf,m in v.TF.items()}
        ends={tf:[x.end for x in cs] for tf,cs in series.items()}
        t=900000
        self.assertTrue(all(x.end<=t for cs in v.windows(series,ends,t).values() for x in cs))
    def test_simulator_next_bar_entry(self):
        ms=bot.TF["5m"]
        base=10*v.DAY
        c=dict(side=1,atr=1,reference=100,swing=98.5,resistance=110,support=90,score=90,reasons=[])
        frames={"5m":[bot.Candle(base+i*ms,base+(i+1)*ms,100,101,99,100,10) for i in range(3)]}
        frames["5m"][1]=bot.Candle(base+ms,base+2*ms,100.2,107,99.5,105,10)
        with patch("kraken_futures.technical",side_effect=[(c,"candidate"),(None,"none"),(None,"none")]),patch("kraken_futures.derivatives_context",return_value=(0,.01)):
            closed,active,started,skips=v.simulate("BTCUSDT",frames,{},[],[],base,base+3*ms,"V2")
        self.assertEqual(started,1)
        self.assertEqual(closed[0]["entry"],100.2)
        self.assertEqual(closed[0]["opened"],base+ms)
        self.assertEqual(closed[0]["status"],"TP3")
    def test_metrics_empty(self):
        self.assertIsNone(v.metrics([],None,0,{})["avg_est_net_r"])
    def test_diagnostic_gate(self):
        sig={"side":-1}
        self.assertEqual(v.gate(sig,(0,-.1))[1],"falling open interest")
    def test_api_block(self):
        api=v.Futures()
        with patch("bot.request",side_effect=RuntimeError("HTTP 451")) as req:
            with self.assertRaises(RuntimeError): api.get("ping")
            with self.assertRaises(RuntimeError): api.get("ping")
            self.assertEqual(req.call_count,1)
if __name__=="__main__": unittest.main()
