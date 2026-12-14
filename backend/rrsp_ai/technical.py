from __future__ import annotations

from statistics import mean
from typing import Any
from .models import Bar


def accumulation_distribution(hourly_bars: list[Bar], window: int = 60, trend_lookback: int = 10) -> dict[str, Any]:
    """Hourly OHLCV accumulation/distribution proxy, not participant identification.

    ADL and CMF infer close-location-weighted volume, not actual institutional
    ownership, aggressor-side flow, or beneficial owner activity. Flat bars use
    multiplier zero; malformed/non-positive-volume bars are ignored.
    """
    bars=sorted(hourly_bars,key=lambda b:b.timestamp)
    valid=[b for b in bars if b.high>=b.low and b.low<=b.close<=b.high and b.volume>0]
    if len(valid)<max(window,trend_lookback+1):
        return {"available":False,"reason":f"Need at least {max(window,trend_lookback+1)} valid completed 1h OHLCV bars","bars_used":len(valid),"flow_label":"unavailable","accumulation_score":0.0,"cmf":None,"adl_slope_pct":None,"up_down_volume_ratio":None}
    mfv=[];volumes=[];up_vol=0.0;down_vol=0.0
    for i,b in enumerate(valid):
        spread=b.high-b.low
        multiplier=0.0 if spread==0 else ((2*b.close-b.high-b.low)/spread)
        mfv.append(multiplier*b.volume);volumes.append(float(b.volume))
        if i>0:
            if b.close>valid[i-1].close:up_vol+=b.volume
            elif b.close<valid[i-1].close:down_vol+=b.volume
    adl=[0.0]
    for flow in mfv:adl.append(adl[-1]+flow)
    mfv_window=mfv[-window:];vol_window=volumes[-window:]
    denom=sum(vol_window);cmf=sum(mfv_window)/denom if denom>0 else 0.0
    base_volume=sum(volumes[-(trend_lookback+1):-1])
    adl_delta=sum(mfv[-trend_lookback:])
    adl_slope=adl_delta/base_volume if base_volume>0 else 0.0
    ratio=up_vol/(down_vol or 1.0)
    cmf_component=max(0.0,min(1.0,(cmf+0.20)/0.40))
    slope_component=max(0.0,min(1.0,(adl_slope+0.20)/0.40))
    ratio_component=max(0.0,min(1.0,(ratio-0.75)/0.75))
    score=round(100*(0.45*cmf_component+0.35*slope_component+0.20*ratio_component),2)
    if cmf>=0.05 and adl_slope>0 and ratio>1.05:label="accumulation_proxy"
    elif cmf<=-0.05 and adl_slope<0 and ratio<0.95:label="distribution_proxy"
    else:label="neutral_or_mixed"
    return {"available":True,"flow_label":label,"accumulation_score":score,"cmf":round(cmf,4),"adl_slope_pct":round(adl_slope*100,3),"up_down_volume_ratio":round(ratio,3),"adl_delta":round(adl_delta,2),"window_hours":window,"bars_used":len(valid),"interpretation":"Hourly close-location-weighted volume proxy; does not identify institutions or net capital flows."}
