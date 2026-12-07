"""H1（在 tune 上提出、此处固定）：距结算 ≥72h，中值 ≥20¢ 的区间，按 100−bid 买 NO。"""
import json, math, os, statistics, sys
from collections import defaultdict
D = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "out", "research"); os.makedirs(D, exist_ok=True)
S = [s for s in json.load(open(f"{D}/calib_samples.json")) if not s["dead"]]
NEV = max(s["ev"] for s in S) + 1; HOLD = NEV - 30
def rn(s):
    if s["bid"] is None: return None
    p = 100 - s["bid"]; return -1.0 if s["y"] else 100 / p - 1
def rep(name, X, first_only=False):
    X = [s for s in X if s["bid"] is not None]
    if first_only:   # 每期每个区间只在第一次满足条件时买一次
        seen, Y = set(), []
        for s in sorted(X, key=lambda s: -s["h"]):
            if (s["ev"], s["label"]) in seen: continue
            seen.add((s["ev"], s["label"])); Y.append(s)
        X = Y
    if not X: print(name, "n=0"); return
    by = defaultdict(list)
    for s in X: by[s["ev"]].append(rn(s))
    m = [statistics.mean(v) for v in by.values()]
    se = statistics.stdev(m) / math.sqrt(len(m)) if len(m) > 1 else float("nan")
    wins = sum(1 for s in X if not s["y"]); n = len(X)
    entry = statistics.mean(100 - s["bid"] for s in X)
    z = 1.96; p = wins / n; lowb = (p + z*z/(2*n) - z*math.sqrt(p*(1-p)/n + z*z/(4*n*n))) / (1 + z*z/n)
    spread = statistics.mean(s["ask"] - s["bid"] for s in X if s["ask"] is not None)
    print("%-34s n=%4d 期=%3d NO胜 %d/%d=%.1f%% 下限 %.1f%% 打平 %.1f%% | 逐笔 %+.1f%% | 按期 %+.1f%% ± %.1f%% | 亏损期 %d | 价差 %.1f¢" % (
        name, n, len(m), wins, n, 100*p, 100*lowb, entry, 100*statistics.mean(rn(s) for s in X), 100*statistics.mean(m), 100*se,
        sum(1 for v in m if v < 0), spread))
for nm, f in (("tune", lambda s: s["ev"] < HOLD), ("HOLDOUT", lambda s: s["ev"] >= HOLD), ("全部", lambda s: True)):
    X = [s for s in S if f(s)]
    print("==", nm)
    rep("H1 T≥72h & 中值≥20¢（每个时点）", [s for s in X if s["h"] >= 72 and s["mid"] >= 20])
    rep("H1 同上，每期每区间只买一次", [s for s in X if s["h"] >= 72 and s["mid"] >= 20], first_only=True)
    for h in (144, 120, 96, 72):
        rep(f"   仅 T-{h}h", [s for s in X if s["h"] == h and s["mid"] >= 20])
    rep("对照 T48-24h & 中值≥20¢", [s for s in X if 24 <= s["h"] <= 60 and s["mid"] >= 20])
    rep("对照 T≥72h & 12–20¢", [s for s in X if s["h"] >= 72 and 12 <= s["mid"] < 20])
    rep("仅快照口径 H1", [s for s in X if s["h"] >= 72 and s["mid"] >= 20 and s["src"] == "snap"])
