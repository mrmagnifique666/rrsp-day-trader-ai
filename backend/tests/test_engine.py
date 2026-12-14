from __future__ import annotations
import sys
import unittest
import json
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rrsp_ai.backtest import replay_session
from rrsp_ai.config import settings
from rrsp_ai.database import history, init_db, latest_analysis, outcomes_for_run, save_analysis
from rrsp_ai.eligibility import check_rrsp_eligibility
from rrsp_ai.learning import evaluate_learning
from rrsp_ai.continuous import enqueue_paper_setups, monitor_paper_session
from rrsp_ai.execution import simulate_intraday_trade
from rrsp_ai.models import Bar, Instrument
from rrsp_ai.marketdata import TwelveDataProvider, quote_age_seconds
from rrsp_ai.reporting import build_daily_report, persist_daily_report
from rrsp_ai.risk import daily_loss_halt, size_cash_long
from rrsp_ai.screening import screen_market
from rrsp_ai.technical import accumulation_distribution

ET=ZoneInfo('America/Toronto')
NOW=datetime(2026,12,11,9,0,tzinfo=ET).astimezone(timezone.utc)

class FakeProvider:
    name='FixtureMarketDataProvider'
    def __init__(self, now=NOW, quote_lag=0, minute_volume=20000, distribution=False):
        self.now=now; self.quote_lag=quote_lag; self.minute_volume=minute_volume; self.distribution=distribution
    def daily_bars(self, instrument, outputsize=30):
        end=(self.now.astimezone(ET).date()-timedelta(days=1))
        days=[]; d=end-timedelta(days=40); n=0
        while d<=end:
            if d.weekday()<5:
                close=80+n*.8
                stamp=datetime.combine(d,datetime.min.time().replace(hour=16),ET).astimezone(timezone.utc)
                days.append(Bar(instrument.symbol,instrument.exchange,'1day',stamp,close-.3,close+1,close-1,close,1_000_000,instrument.currency,self.name)); n+=1
            d+=timedelta(days=1)
        return days[-outputsize:]
    def hourly_bars(self,instrument,outputsize=100):
        d=self.now.astimezone(ET).date()-timedelta(days=1);out=[]
        for ix in range(80):
            stamp=datetime.combine(d,datetime.min.time().replace(hour=9),ET)+timedelta(hours=ix)
            if self.distribution:
                low=100-ix*.05;high=low+2;close=low+.1
            else:
                close=100+ix*.05;low=close-1;high=close+.2
            out.append(Bar(instrument.symbol,instrument.exchange,'1h',stamp.astimezone(timezone.utc),close-.2,high,low,close,self.minute_volume,instrument.currency,self.name))
        return out[-outputsize:]
    def minute_bars(self, instrument, outputsize=500):
        d=self.now.astimezone(ET).date()-timedelta(days=1)
        out=[]
        for ix in range(90):
            stamp=datetime.combine(d,datetime.min.time().replace(hour=9,minute=30),ET)+timedelta(minutes=ix)
            out.append(Bar(instrument.symbol,instrument.exchange,'1min',stamp.astimezone(timezone.utc),100,100.3,99.8,100.1,self.minute_volume,instrument.currency,self.name))
        return out[-outputsize:]
    def latest_quote(self, instrument):
        stamp=self.now-timedelta(seconds=self.quote_lag)
        return {'symbol':instrument.symbol,'exchange':instrument.exchange,'mic_code':'XTSE' if instrument.exchange=='TSX' else 'XNGS','price':113.0,'timestamp':stamp,'source':self.name,'currency':instrument.currency,'volume':100000,'average_volume':1000000,'bid':112.99,'ask':113.01,'security_type':'COMMON STOCK','is_market_open':True}
    def usd_cad_quote(self): return {'rate':1.36,'timestamp':self.now,'source':self.name}

def sample_instrument(exchange='TSX', currency='CAD', tier=None, **kwargs):
    return Instrument('TEST','Test Listed Inc.',exchange,currency,'Common Stock',listing_tier=tier,full_listing=True,qualified_verified=True,**kwargs)

class BacktestProvider(FakeProvider):
    def minute_bars(self, instrument, outputsize=500):
        d=self.now.astimezone(ET).date(); out=[]
        for ix in range(390):
            stamp=datetime.combine(d,datetime.min.time().replace(hour=9,minute=30),ET)+timedelta(minutes=ix)
            if ix==0: op,hi,lo,cl,vol=100,101,99.8,100.5,100000
            elif ix==1: op,hi,lo,cl,vol=100.5,105,97,101,100000
            else: op,hi,lo,cl,vol=101,101.1,100.9,101,100000
            out.append(Bar(instrument.symbol,instrument.exchange,'1min',stamp.astimezone(timezone.utc),op,hi,lo,cl,vol,instrument.currency,self.name))
        return out[-outputsize:]

class ContinuousProvider(FakeProvider):
    def __init__(self,now):super().__init__(now=now)
    def minute_bars(self,instrument,outputsize=40):
        d=self.now.astimezone(ET).date();out=[]
        for ix in range(46):
            stamp=datetime.combine(d,datetime.min.time().replace(hour=9,minute=30),ET)+timedelta(minutes=ix)
            if ix==6:op,hi,lo,cl=99.9,101,99.8,100.5
            elif ix==7:op,hi,lo,cl=100.5,105,97,101
            else:op,hi,lo,cl=101,101.1,100.9,101
            out.append(Bar(instrument.symbol,instrument.exchange,'1min',stamp.astimezone(timezone.utc),op,hi,lo,cl,100000,instrument.currency,self.name))
        return out[-outputsize:]

class EngineTests(unittest.TestCase):
    def setUp(self): self.cfg=replace(settings,market_data_license_confirmed=True,market_data_api_key='fixture',scheduler_enabled=False)

    def test_market_api_key_is_header_only_and_future_quotes_rejected(self):
        from unittest.mock import Mock
        response=Mock();response.json.return_value={'price':'100'}
        with patch('rrsp_ai.marketdata.requests.get',return_value=response) as get:
            provider=TwelveDataProvider('fixture-key-not-real')
            self.assertEqual(provider._get('price',{'symbol':'AAPL'}),{'price':'100'})
            args,kwargs=get.call_args
            self.assertNotIn('fixture-key-not-real',args[0])
            self.assertNotIn('fixture-key-not-real',str(kwargs.get('params',{})))
            self.assertEqual(kwargs['headers']['Authorization'],'apikey fixture-key-not-real')
        self.assertIsNone(quote_age_seconds(NOW+timedelta(seconds=10),NOW))

    def test_exchange_eligibility_and_otc_exception(self):
        self.assertTrue(check_rrsp_eligibility(sample_instrument()).eligible)
        self.assertTrue(check_rrsp_eligibility(sample_instrument('TSXV',tier=2)).eligible)
        self.assertFalse(check_rrsp_eligibility(sample_instrument('TSXV',tier=3)).eligible)
        otc=Instrument('OTC','OTC Name','OTC','USD','Common Stock',is_otc=True,qualified_verified=True,broker_approved=None)
        self.assertFalse(check_rrsp_eligibility(otc).eligible)
        self.assertTrue(check_rrsp_eligibility(replace(otc,broker_approved=True)).eligible)
        self.assertFalse(check_rrsp_eligibility(replace(sample_instrument(),is_leveraged=True)).eligible)

    def test_hourly_adl_cmf_distinguishes_accumulation_and_distribution_proxies(self):
        start=datetime(2026,12,1,9,tzinfo=ET)
        def make_flow(close_to_high):
            bars=[]
            for i in range(65):
                base=100+i*.01 if close_to_high else 100-i*.01
                lo=base;hi=base+2
                close=(hi-.1 if close_to_high else lo+.1)
                bars.append(Bar('TEST','TSX','1h',start.astimezone(timezone.utc)+timedelta(hours=i),close-.2,hi,lo,close,50000,'CAD','fixture'))
            return accumulation_distribution(bars)
        acc=make_flow(True);dist=make_flow(False)
        self.assertEqual(acc['flow_label'],'accumulation_proxy')
        self.assertEqual(dist['flow_label'],'distribution_proxy')
        self.assertIn('does not identify institutions',acc['interpretation'])

    def test_scanner_requires_licensed_feed_and_full_liquidity_gates(self):
        blocked=screen_market(FakeProvider(),[sample_instrument()],replace(self.cfg,market_data_license_confirmed=False),now=NOW)
        self.assertEqual(blocked['status'],'blocked'); self.assertFalse(blocked['candidates'])
        result=screen_market(FakeProvider(),[sample_instrument()],self.cfg,now=NOW)
        self.assertEqual(len(result['candidates']),1)
        c=result['candidates'][0]
        self.assertTrue(c['fillable_10k']); self.assertLess(c['spread_bps'],20)
        self.assertTrue(c['eligible']); self.assertEqual(c['data_quality'],'fresh_quote+NBBO+1h+1m')
        self.assertEqual(c['flow_label'],'accumulation_proxy'); self.assertGreater(c['cmf_60h'],0)
        distribution=screen_market(FakeProvider(distribution=True),[sample_instrument()],self.cfg,now=NOW)
        self.assertFalse(distribution['candidates'])
        self.assertTrue(any(x['gate']=='hourly_flow' and 'distribution proxy' in x['reason'] for x in distribution['rejected']))

    def test_scanner_rejects_stale_quotes_and_untradeable_volume(self):
        stale=screen_market(FakeProvider(quote_lag=120),[sample_instrument()],self.cfg,now=NOW)
        self.assertFalse(stale['candidates']); self.assertEqual(stale['rejected'][0]['gate'],'freshness')
        thin=screen_market(FakeProvider(minute_volume=200),[sample_instrument()],self.cfg,now=NOW)
        self.assertFalse(thin['candidates'])
        self.assertTrue(any(x['gate']=='fillability' for x in thin['rejected']))

    def test_cash_risk_and_daily_halt(self):
        d=size_cash_long(100,98,10000,1,10000,0,self.cfg)
        self.assertTrue(d.allowed); self.assertEqual(d.shares,25); self.assertEqual(d.max_loss_cad,50)
        self.assertFalse(size_cash_long(100,98,50,1,10000,0,self.cfg).allowed)
        self.assertTrue(daily_loss_halt(-200,10000,self.cfg))
        self.assertFalse(daily_loss_halt(-150,10000,self.cfg))

    def test_minute_replay_stop_first_on_ambiguous_bar_and_no_overnight(self):
        instr=sample_instrument()
        d=date(2026,12,10)
        bars=[]
        for ix in range(390):
            stamp=datetime.combine(d,datetime.min.time().replace(hour=9,minute=30),ET)+timedelta(minutes=ix)
            if ix==0: op,hi,lo,cl,vol=100,101,99.8,100.5,100000
            elif ix==1: op,hi,lo,cl,vol=100.5,105,97,101,100000
            else: op,hi,lo,cl,vol=101,101.1,100.9,101,100000
            bars.append(Bar('TEST','TSX','1min',stamp.astimezone(timezone.utc),op,hi,lo,cl,vol,'CAD','fixture'))
        candidate={'symbol':'TEST','exchange':'TSX','currency':'CAD','entry_trigger':100,'stop_loss':98,'take_profit':104,'spread_bps':2,'shares_for_10k':100}
        result=simulate_intraday_trade(candidate,bars,10000,1,self.cfg)
        self.assertEqual(result['status'],'closed')
        self.assertEqual(result['exit_reason'],'stop_loss_ambiguous_bar_stop_first')
        self.assertEqual(result['open_shares_eod'],0)
        self.assertEqual(result['fees_cad'],0)
        self.assertGreater(result['entry_price'],100)
        self.assertLess(result['net_pnl_cad'],0)

    def test_continuous_paper_setup_fills_and_closes_with_zero_commission(self):
        with TemporaryDirectory() as td:
            p=Path(td)/'continuous.sqlite3';cfg=replace(self.cfg,database_path=p)
            with patch('rrsp_ai.database.settings',cfg):
                init_db(p)
                preopen=datetime(2026,12,11,9,25,tzinfo=ET)
                provider=ContinuousProvider(preopen)
                candidate={'symbol':'RY','name':'Royal Bank of Canada','exchange':'TSX','currency':'CAD','score':80,'spread_bps':2,'last_price':100,'entry_trigger':100,'stop_loss':98,'take_profit':104,'expected_risk_per_share':2,'avg_dollar_volume':50000000,'relative_volume':1.4,'accumulation_score':90,'flow_label':'accumulation_proxy','cmf_60h':.4,'adl_slope_pct':5,'hourly_atr':1.2,'gap_pct':1,'shares_for_10k':99,'fillable_10k':True,'eligible':True,'eligibility_evidence':'CRA folio','data_quality':'fresh_quote+NBBO+1h+1m','reasons':['hourly accumulation proxy'],'strategy_version':'1.1.0'}
                queued=enqueue_paper_setups('continuous-1','2026-12-11',[candidate],provider,cfg,preopen)
                self.assertEqual(queued['queued'],1)
                provider.now=datetime(2026,12,11,10,15,tzinfo=ET).astimezone(timezone.utc)
                monitored=monitor_paper_session(provider,cfg,provider.now)
                self.assertEqual(len(monitored['fills']),1);self.assertEqual(len(monitored['exits']),1)
                self.assertEqual(monitored['open_positions'],0);self.assertEqual(monitored['open_orders'],0)
                trade=history(10,p)[0]
                self.assertEqual(trade['status'],'closed');self.assertEqual(trade['side'],'long');self.assertEqual(trade['fees'],0)

    def test_learning_waits_for_sample_then_validates_chronological_holdout(self):
        small=[]
        for i in range(20):
            small.append({'status':'closed','return_pct':1,'entry_time':f'2026-01-{i+1:02d}T10:00:00+00:00','exit_time':f'2026-01-{i+1:02d}T11:00:00+00:00','net_pnl':10,'assumptions_json':json.dumps({'candidate':{'last_price':100,'score':75,'gap_pct':2,'relative_volume':2,'accumulation_score':80,'cmf_60h':.3,'adl_slope_pct':5,'spread_bps':2,'hourly_atr':1,'flow_label':'accumulation_proxy'}})})
        self.assertEqual(evaluate_learning(small)['model_status'],'insufficient_sample')
        rows=[]
        for i in range(100):
            accum=i%2==0; day=datetime(2026,1,1,tzinfo=timezone.utc)+timedelta(days=i)
            candidate={'last_price':100,'score':80 if accum else 20,'gap_pct':2 if accum else -1,'relative_volume':2 if accum else .7,'accumulation_score':90 if accum else 10,'cmf_60h':.4 if accum else -.4,'adl_slope_pct':10 if accum else -10,'spread_bps':2,'hourly_atr':1,'flow_label':'accumulation_proxy' if accum else 'distribution_proxy'}
            rows.append({'status':'closed','return_pct':2 if accum else -1,'entry_time':day.isoformat(),'exit_time':(day+timedelta(hours=1)).isoformat(),'net_pnl':20 if accum else -10,'assumptions_json':json.dumps({'candidate':candidate})})
        result=evaluate_learning(rows)
        self.assertEqual(result['model_status'],'candidate_validated')
        self.assertEqual(result['train_count'],80);self.assertEqual(result['holdout_count'],20)
        self.assertIn('accumulation_proxy',result['flow_performance'])

    def test_after_hours_replay_persists_fill_test_trade_and_reason(self):
        with TemporaryDirectory() as td:
            p=Path(td)/'replay.sqlite3';cfg=replace(self.cfg,database_path=p)
            with patch('rrsp_ai.database.settings',cfg):
                init_db(p)
                run={'id':'replay-1','session_date':'2026-12-11','created_at':datetime.now(timezone.utc).isoformat(),'status':'partial','source':'fixture','strategy_version':'1.0.0','assumptions':{},'quality':{'coverage':'licensed/confirmed by configuration'}}
                c={'symbol':'RY','name':'Royal Bank of Canada','exchange':'TSX','currency':'CAD','score':80,'spread_bps':2,'last_price':100,'entry_trigger':100,'stop_loss':98,'take_profit':104,'expected_risk_per_share':2,'avg_dollar_volume':50000000,'relative_volume':1.4,'gap_pct':1,'shares_for_10k':99,'fillable_10k':True,'eligible':True,'eligibility_evidence':'CRA folio','data_quality':'fresh_quote+NBBO+1m','reasons':['fresh quote'],'rejection_reasons':[],'strategy_version':'1.0.0'}
                save_analysis(run,[c],p)
                provider=BacktestProvider(datetime(2026,12,11,16,10,tzinfo=ET).astimezone(timezone.utc))
                result=replay_session(provider,'2026-12-11')
                self.assertEqual(result['ten_k_fill_tested'],1);self.assertEqual(result['ten_k_fill_passes'],1)
                self.assertEqual(result['outcomes'][0]['status'],'closed')
                self.assertEqual(len(outcomes_for_run('replay-1',p)),1)
                trades=history(10,p);self.assertEqual(trades[0]['status'],'closed');self.assertNotEqual(trades[0]['exit_reason'],'overnight')

    def test_database_persists_analysis_and_report(self):
        with TemporaryDirectory() as td:
            p=Path(td)/'test.sqlite3'; init_db(p)
            run={'id':'run-1','session_date':'2026-12-11','created_at':NOW.isoformat(),'status':'partial','source':'fixture','strategy_version':'1.0.0','assumptions':{'risk':.5},'quality':{'coverage':'fixture_test_only'}}
            candidate={'symbol':'TEST','exchange':'TSX','score':75.0,'eligible':True,'fillable_10k':True,'data_quality':'fixture','name':'Test','currency':'CAD'}
            save_analysis(run,[candidate],p)
            stored=latest_analysis(p); self.assertEqual(stored['opportunities'][0]['symbol'],'TEST')
            report=build_daily_report('2026-12-11',10000,[{'status':'closed','capital_deployed_cad':2000,'gross_pnl_cad':100,'fees_cad':10,'net_pnl_cad':90,'return_on_deployed_pct':4.5,'symbol':'TEST'}],0,0,{'coverage':'fixture_test_only'},{},10,10,1)
            self.assertEqual(report.status,'complete'); self.assertEqual(report.cash_eod,10090)
            incomplete=build_daily_report('2026-12-12',10000,[{'status':'closed','capital_deployed_cad':2000,'gross_pnl_cad':100,'fees_cad':10,'net_pnl_cad':90,'return_on_deployed_pct':4.5,'symbol':'TEST'}],0,0,{'coverage':'fixture_test_only'},{},10,10,0)
            self.assertEqual(incomplete.status,'incomplete')
            with __import__('rrsp_ai.database',fromlist=['connect']).connect(p) as db: persist_daily_report(report,'run-1',db)

if __name__=='__main__': unittest.main(verbosity=2)
