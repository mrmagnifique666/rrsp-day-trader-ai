from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime,timezone
from typing import Any

from .database import connect,history

FEATURES=("score","gap_pct","relative_volume","accumulation_score","cmf_60h","adl_slope_pct","spread_bps","hourly_atr_pct")


def candidate_features(c:dict[str,Any])->list[float]:
    price=max(float(c.get("last_price") or c.get("entry_trigger") or 1),1e-9)
    return [
        max(-2,min(2,float(c.get("score",50))/50-1)),
        max(-2,min(2,float(c.get("gap_pct",0))/5)),
        max(-2,min(2,(float(c.get("relative_volume",1))-1)/2)),
        max(-2,min(2,float(c.get("accumulation_score",50))/50-1)),
        max(-2,min(2,float(c.get("cmf_60h",c.get("cmf_20",0)))*2)),
        max(-2,min(2,float(c.get("adl_slope_pct",0))/25)),
        max(-2,min(2,(10-float(c.get("spread_bps",10)))/10)),
        max(-2,min(2,float(c.get("hourly_atr",0))/price*100-0.75)),
    ]


def _sigmoid(z:float)->float:
    z=max(-30,min(30,z));return 1/(1+math.exp(-z))


def _fit_logistic(x:list[list[float]],y:list[int],epochs:int=500,lr:float=0.035,l2:float=0.04)->tuple[list[float],float]:
    if not x:return [],0.0
    d=len(x[0]);rate=max(1e-4,min(.9999,sum(y)/len(y)));bias=math.log(rate/(1-rate));weights=[0.0]*d;n=len(x)
    for _ in range(epochs):
        gw=[0.0]*d;gb=0.0
        for row,target in zip(x,y):
            pred=_sigmoid(bias+sum(w*v for w,v in zip(weights,row)));err=pred-target;gb+=err
            for j,v in enumerate(row):gw[j]+=err*v
        bias-=lr*gb/n
        for j in range(d):weights[j]-=lr*(gw[j]/n+l2*weights[j])
    return weights,bias


def _brier(x:list[list[float]],y:list[int],weights:list[float]|None=None,bias:float|None=None,baseline:float|None=None)->float:
    if not y:return 1.0
    pred=[_sigmoid((bias or 0)+sum(w*v for w,v in zip(weights or [],row))) if weights is not None else float(baseline or 0.5) for row in x]
    return sum((p-t)**2 for p,t in zip(pred,y))/len(y)


def _samples(rows:list[dict[str,Any]])->list[tuple[datetime,list[float],int,float]]:
    samples=[]
    for trade in rows:
        try:
            ctx=json.loads(trade.get("assumptions_json") or "{}")
            candidate=ctx.get("candidate") or ctx.get("candidate_features") or {}
            if not candidate:continue
            ts=datetime.fromisoformat(trade["exit_time"] or trade["entry_time"])
            ret=float(trade.get("return_pct") or 0)
            samples.append((ts,candidate_features(candidate),1 if ret>0 else 0,ret))
        except Exception:
            continue
    return sorted(samples,key=lambda x:x[0])


def evaluate_learning(trades:list[dict[str,Any]])->dict[str,Any]:
    closed=[t for t in trades if t.get("status")=="closed"]
    samples=_samples(closed)
    n=len(samples);wins=sum(s[2] for s in samples)
    flow_groups={}
    for trade in closed:
        try:
            ctx=json.loads(trade.get("assumptions_json") or "{}");candidate=ctx.get("candidate") or ctx.get("candidate_features") or {}
            label=str(candidate.get("flow_label") or "unknown");flow_groups.setdefault(label,[]).append(trade)
        except Exception:continue
    flow_performance={}
    for label,items in flow_groups.items():
        returns=[float(t.get("return_pct") or 0) for t in items]
        flow_performance[label]={"trades":len(items),"wins":sum(x>0 for x in returns),"win_rate_pct":round(sum(x>0 for x in returns)/len(returns)*100,2) if returns else None,"avg_return_pct":round(sum(returns)/len(returns),4) if returns else None,"net_pnl_cad":round(sum(float(t.get("net_pnl") or 0) for t in items),2)}
    suggestions=[]
    for label,stats in flow_performance.items():
        if stats["trades"]>=10 and stats["avg_return_pct"] is not None:
            suggestions.append(f"{label}: {stats['trades']} trades, mean {stats['avg_return_pct']:+.3f}%/trade; review this feature only with a new holdout test.")
    result={"strategy_version":"1.1.0","sample_count":n,"win_rate_pct":round(wins/n*100,2) if n else None,"avg_return_pct":round(sum(s[3] for s in samples)/n,4) if n else None,"flow_performance":flow_performance,"suggestions":suggestions,"model_status":"insufficient_sample","active_weights":False,"features":list(FEATURES),"suggestion":"Collect at least 50 timestamped closed paper trades before fitting; no model has been trained or activated."}
    if n<50:return result

    split=max(30,int(n*.8));train=samples[:split];test=samples[split:]
    if len(test)<10:return result|{"model_status":"insufficient_holdout","suggestion":"Need at least 10 chronological holdout outcomes."}
    xtrain=[s[1] for s in train];ytrain=[s[2] for s in train];xtest=[s[1] for s in test];ytest=[s[2] for s in test]
    weights,bias=_fit_logistic(xtrain,ytrain);baseline=sum(ytrain)/len(ytrain)
    base=_brier(xtest,ytest,baseline=baseline);model=_brier(xtest,ytest,weights,bias)
    improvement=base-model
    result.update({"model_status":"candidate_validated" if improvement>=0.01 else "candidate_not_better_than_baseline","train_count":len(train),"holdout_count":len(test),"baseline_brier":round(base,5),"model_brier":round(model,5),"holdout_brier_improvement":round(improvement,5),"weights":{k:round(v,6) for k,v in zip(FEATURES,weights)},"bias":round(bias,6),"suggestion":"Paper-only ranking may use the validated model on the next scan." if improvement>=0.01 else "Keep the transparent factor ranking; learned model failed the holdout threshold."})
    return result


def load_active_model()->dict[str,Any]|None:
    with connect() as db:
        row=db.execute("SELECT version,config_json,evaluation_json FROM strategy_versions WHERE active=1 ORDER BY created_at DESC LIMIT 1").fetchone()
        if not row:return None
        config=json.loads(row["config_json"]);evaluation=json.loads(row["evaluation_json"])
        if evaluation.get("model_status")!="candidate_validated":return None
        return {"version":row["version"],"weights":config["weights"],"bias":config["bias"],"evaluation":evaluation}


def predict_probability(candidate:dict[str,Any],model:dict[str,Any])->float:
    x=candidate_features(candidate);weights=model.get("weights",{});z=float(model.get("bias",0))+sum(float(weights.get(name,0))*v for name,v in zip(FEATURES,x))
    return _sigmoid(z)


def refresh_learning()->dict[str,Any]:
    closed=[t for t in history(5000) if t.get("status")=="closed"]
    evaluation=evaluate_learning(closed)
    now=datetime.now(timezone.utc).isoformat()
    if evaluation.get("model_status")=="candidate_validated":
        config={"features":list(FEATURES),"weights":evaluation["weights"],"bias":evaluation["bias"],"train_count":evaluation["train_count"],"holdout_count":evaluation["holdout_count"],"validation":"chronological 80/20 holdout, Brier improvement >= 0.01","paper_only":True}
        stamp=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()[:10]
        version=f"paper-1.2.0-{stamp}"
        with connect() as db:
            db.execute("UPDATE strategy_versions SET active=0")
            db.execute("INSERT OR REPLACE INTO strategy_versions(version,created_at,config_json,evaluation_json,active) VALUES(?,?,?,?,1)",(version,now,json.dumps(config,sort_keys=True),json.dumps(evaluation,sort_keys=True)))
        evaluation["strategy_version"]=version;evaluation["active_weights"]=True
    else:
        with connect() as db:
            db.execute("UPDATE strategy_versions SET evaluation_json=? WHERE version='1.1.0'",(json.dumps(evaluation,sort_keys=True),))
    return evaluation
