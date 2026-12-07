"""B 第二步：按价位 / 位置 / 时点看市场是否校准，以及吃单买 YES、买 NO 的收益（按期聚合）。"""
import json, math, os, statistics, sys
from collections import defaultdict
D = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "out", "research"); os.makedirs(D, exist_ok=True)
S = [s for s in json.load(open(f"{D}/calib_samples.json")) if not s["dead"]]
NEV = max(s["ev"] for s in S) + 1
HOLD = NEV - 30
def ret_yes(s): return None if s["ask"] is None or s["ask"] <= 0 else (100 / s["ask"] - 1 if s["y"] else -1.0)
def ret_no(s):
    if s["bid"] is None or s["bid"] >= 100: return None
    p = 100 - s["bid"]; return (-1.0 if s["y"] else 100 / p - 1)
def clus(vals_by_ev):
    """每期先取均值，再跨期平均 ± 标准误。"""
    m = [statistics.mean(v) for v in vals_by_ev.values() if v]
    if len(m) < 2: return (statistics.mean(m) if m else float("nan"), float("nan"), len(m))
    return statistics.mean(m), statistics.stdev(m) / math.sqrt(len(m)), len(m)
def table(samples, key, title, order=None):
    print(f"\n## {title}")
    print("%-14s %6s %5s %8s %8s %9s | %18s | %18s" % ("组", "n", "期数", "均价¢", "中奖%", "偏差¢±se", "买YES收益%±se", "买NO收益%±se"))
    groups = defaultdict(list)
    for s in samples:
        k = key(s)
        if k is not None: groups[k].append(s)
    for k in (order or sorted(groups)):
        g = groups.get(k)
        if not g: continue
        dev, ry, rn = defaultdict(list), defaultdict(list), defaultdict(list)
        for s in g:
            dev[s["ev"]].append(100 * s["y"] - s["mid"])
            a, b = ret_yes(s), ret_no(s)
            if a is not None: ry[s["ev"]].append(a)
            if b is not None: rn[s["ev"]].append(b)
        d, y, n_ = clus(dev), clus(ry), clus(rn)
        print("%-14s %6d %5d %8.2f %8.2f %+5.2f±%4.2f | %+8.1f ± %5.1f | %+8.2f ± %5.2f" % (
            str(k), len(g), d[2], statistics.mean(s["mid"] for s in g), 100 * statistics.mean(s["y"] for s in g), d[0], d[1],
            100 * y[0], 100 * y[1], 100 * n_[0], 100 * n_[1]))
BINS = [(0, 1), (1, 2), (2, 4), (4, 7), (7, 12), (12, 20), (20, 35), (35, 55), (55, 80), (80, 95), (95, 100.01)]
def pbin(s):
    for a, b in BINS:
        if a <= s["mid"] < b: return f"{a:g}-{b:g}¢"
ORDER = [f"{a:g}-{b:g}¢" for a, b in BINS]
def hgrp(s): return "T≥72h" if s["h"] >= 72 else "T48-24h" if s["h"] >= 24 else "T≤18h"
def rel(s): r = s["rel"]; return "≤-3" if r <= -3 else "≥+4" if r >= 4 else f"{r:+d}"
REL = ["≤-3", "-2", "-1", "+0", "+1", "+2", "+3", "≥+4"]
which = sys.argv[1] if len(sys.argv) > 1 else "all"
sets = {"all": S, "tune": [s for s in S if s["ev"] < HOLD], "hold": [s for s in S if s["ev"] >= HOLD]}
X = sets[which]
print(f"样本集 {which}: {len(X)} 个样本，{len({s['ev'] for s in X})} 期；已排除必输区间")
table(X, pbin, "按价位（全部时点）", ORDER)
for hg in ("T≥72h", "T48-24h", "T≤18h"):
    table([s for s in X if hgrp(s) == hg], pbin, f"按价位 · {hg}", ORDER)
table(X, rel, "按位置（相对线性外推落点所在区间，+ 为更高的区间）", REL)
for hg in ("T≥72h", "T48-24h", "T≤18h"):
    table([s for s in X if hgrp(s) == hg], rel, f"按位置 · {hg}", REL)
