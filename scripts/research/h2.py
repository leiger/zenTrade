"""H2（由 tune 的价位表提出）：距结算 ≥24h，中值 2–12¢ 的未出局区间，按 ask 买 YES。"""
import json, math, os, statistics
from collections import defaultdict
D = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "out", "research"); os.makedirs(D, exist_ok=True)
S = [s for s in json.load(open(f"{D}/calib_samples.json")) if not s["dead"]]
NEV = max(s["ev"] for s in S) + 1; HOLD = NEV - 30
def ry(s): return 100 / s["ask"] - 1 if s["y"] else -1.0
def rep(name, X):
    X = [s for s in X if s["ask"] is not None and s["ask"] > 0]
    by = defaultdict(list)
    for s in X: by[s["ev"]].append(ry(s))
    m = [statistics.mean(v) for v in by.values()]
    se = statistics.stdev(m) / math.sqrt(len(m))
    wins = sum(s["y"] for s in X)
    print("%-30s n=%4d 期=%3d 中奖 %d=%.1f%% 均ask %.1f¢ | 逐笔 %+.1f%% | 按期 %+.1f%% ± %.1f%% | 按期中位 %+.0f%% | 盈利期 %d/%d" % (
        name, len(X), len(m), wins, 100*wins/len(X), statistics.mean(s["ask"] for s in X), 100*statistics.mean(ry(s) for s in X),
        100*statistics.mean(m), 100*se, 100*statistics.median(m), sum(1 for v in m if v > 0), len(m)))
for nm, f in (("tune", lambda s: s["ev"] < HOLD), ("HOLDOUT", lambda s: s["ev"] >= HOLD)):
    X = [s for s in S if f(s)]
    print("==", nm)
    rep("H2 T≥24h & 2–12¢", [s for s in X if s["h"] >= 24 and 2 <= s["mid"] < 12])
    rep("   其中 T≥72h", [s for s in X if s["h"] >= 72 and 2 <= s["mid"] < 12])
    rep("   其中 T48–24h", [s for s in X if 24 <= s["h"] < 72 and 2 <= s["mid"] < 12])
