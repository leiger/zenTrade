"""A：计数越过区间上限之后，这个已经必输的区间还有多少 YES 成交、什么价格、多快消失。"""
import bisect, gzip, json, os, statistics
from collections import defaultdict
from datetime import datetime
D = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "out", "research"); os.makedirs(D, exist_ok=True)
P = json.load(open(f"{D}/prep.json")); posts = P["posts"]
WINS = [(0, 5), (5, 30), (30, 120), (120, 600), (600, 3600), (3600, 10**9)]
NAMES = ["0-5秒", "5-30秒", "30秒-2分", "2-10分", "10-60分", "1小时后"]
rows = []       # 每次越线一行
mismatch = 0
for ev in P["events"]:
    lo = bisect.bisect_left(posts, ev["start"]); hi = bisect.bisect_right(posts, ev["end"])
    wposts = posts[lo:hi]; final = len(wposts)
    win = next((b for b in ev["buckets"] if b["lower"] <= final and (b["upper"] is None or final <= b["upper"])), None)
    if not win or win["label"] != ev["winner"]: mismatch += 1; continue
    cross = {b["label"]: wposts[b["upper"] + 1 - 1] for b in ev["buckets"] if b["upper"] is not None and final > b["upper"]}
    # 逐笔：同一 tx+label 合并成一笔（吃单行与挂单行重复记了数量）
    groups = defaultdict(list)
    with gzip.open(f"scripts/out/bitquery/{ev['slug']}.jsonl.gz", "rt") as f:
        for line in f:
            r = json.loads(line)
            if r["label"] in cross: groups[(r["tx"], r["label"])].append(r)
    per = {lab: {"pre": None, "pre_t": None, "w": [[0.0, 0.0, 0] for _ in WINS], "first_sub1": None} for lab in cross}
    trades = []
    for (tx, lab), rs in groups.items():
        ab = sum(r["amount"] for r in rs if r["buy"]); as_ = sum(r["amount"] for r in rs if not r["buy"])
        amt = max(ab, as_); tot = sum(r["amount"] for r in rs)
        price = sum(r["price"] * r["amount"] for r in rs) / tot if tot else 0
        t = datetime.fromisoformat(rs[0]["t"].replace("Z", "+00:00")).timestamp()
        trades.append((t, lab, price, amt))
    trades.sort()
    for t, lab, price, amt in trades:
        c = cross[lab]; d = per[lab]
        if t <= c:
            d["pre"], d["pre_t"] = price, t
        else:
            dt = t - c
            for i, (a, b) in enumerate(WINS):
                if a < dt <= b:
                    d["w"][i][0] += price * amt; d["w"][i][1] += amt; d["w"][i][2] += 1
            if price <= 0.011 and d["first_sub1"] is None: d["first_sub1"] = dt
    for lab, d in per.items():
        rows.append({"slug": ev["slug"], "label": lab, "cross": cross[lab], "pre": d["pre"],
                     "pre_age": None if d["pre_t"] is None else cross[lab] - d["pre_t"], "w": d["w"], "first_sub1": d["first_sub1"],
                     "to_end_h": (ev["end"] - cross[lab]) / 3600})
json.dump(rows, open(f"{D}/crossing_rows.json", "w"))
print("events used", len({r["slug"] for r in rows}), "mismatch", mismatch, "crossings", len(rows))
live = [r for r in rows if r["pre"] is not None and r["pre"] >= 0.02 and r["pre_age"] < 3600]
print("越线前 1 小时内有成交且最后成交价 ≥2¢ 的越线:", len(live), "| 其余（越线前已归零或无成交）:", len(rows) - len(live))
def q(xs, p): xs = sorted(xs); return xs[min(len(xs)-1, int(len(xs)*p))] if xs else None
print("这些越线的越线前最后成交价: 中位 %.1f¢ P25 %.1f P75 %.1f" % tuple(100*q([r["pre"] for r in live], p) for p in (.5,.25,.75)))
print("%-10s %8s %10s %12s %12s %10s" % ("窗口", "有成交%", "总USD", "每次中位USD", "每次P90USD", "均价¢"))
for i, name in enumerate(NAMES):
    usd = [r["w"][i][0] for r in live]; sh = sum(r["w"][i][1] for r in live)
    print("%-10s %7.0f%% %10.0f %12.1f %12.1f %10.2f" % (name, 100*sum(1 for u in usd if u > 0)/len(live), sum(usd), q(usd,.5), q(usd,.9), 100*sum(usd)/sh if sh else 0))
tot5m = [sum(r["w"][i][0] for i in range(4)) for r in live]
print("越线后 10 分钟内 YES 成交额(USD): 合计 %.0f 每次中位 %.1f 均值 %.1f P90 %.1f" % (sum(tot5m), q(tot5m,.5), statistics.mean(tot5m), q(tot5m,.9)))
fs = [r["first_sub1"] for r in live if r["first_sub1"] is not None]
print("首次出现 ≤1¢ 成交的延迟(秒): 中位 %.0f P25 %.0f P75 %.0f n=%d/%d" % (q(fs,.5), q(fs,.25), q(fs,.75), len(fs), len(live)))
# 按越线前价格分层
for lo_, hi_ in ((0.02, 0.1), (0.1, 0.3), (0.3, 1.01)):
    g = [r for r in live if lo_ <= r["pre"] < hi_]
    if not g: continue
    t10 = [sum(r["w"][i][0] for i in range(4)) for r in g]; t30 = [sum(r["w"][i][0] for i in range(2)) for r in g]
    print("越线前价 %2.0f–%3.0f¢ n=%3d | 30秒内USD 中位 %.1f 均值 %.1f | 10分内USD 中位 %.1f 均值 %.1f" % (100*lo_, 100*hi_, len(g), q(t30,.5), statistics.mean(t30), q(t10,.5), statistics.mean(t10)))
# 按年份/时期
for nm, f in (("2026-06 前", lambda r: r["cross"] < 1780272000), ("2026-06 起", lambda r: r["cross"] >= 1780272000)):
    g = [r for r in live if f(r)]; t10 = [sum(r["w"][i][0] for i in range(4)) for r in g]
    print(nm, "n=%d 10分内USD 中位 %.1f 均值 %.1f 合计 %.0f" % (len(g), q(t10,.5), statistics.mean(t10), sum(t10)))
