"""B 第一步：每期在固定时点对每个区间取一次报价，连同当时条数、位置、结果存成样本。"""
import bisect, importlib.util, json, os, sys
from pathlib import Path
D = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "out", "research"); os.makedirs(D, exist_ok=True)
spec = importlib.util.spec_from_file_location("bt", "scripts/backtest-strategies.py")
bt = importlib.util.module_from_spec(spec); sys.argv = ["x"]; spec.loader.exec_module(bt)
P = json.load(open(f"{D}/prep.json")); posts = P["posts"]
snaps, _ = bt.load_snapshot_series("scripts/out/zentrade-export.db")
HORIZONS = [144, 120, 96, 72, 60, 48, 36, 24, 18, 12, 6, 3, 1]
out = []
for k, ev in enumerate(P["events"]):
    quotes = bt.load_trade_quotes(Path(f"scripts/out/bitquery/{ev['slug']}.jsonl.gz"))
    span = ev["end"] - ev["start"]
    lo = bisect.bisect_left(posts, ev["start"])
    bs = []
    for b in ev["buckets"]:
        s = snaps.get((ev["slug"], b["label"])); tq = quotes.get(b["label"])
        d = dict(b)
        if s: d["snap"], d["snap_keys"] = s, [x[0] for x in s]
        elif tq: d["tq"], d["tq_keys"] = tq, [x[0] for x in tq]
        else: continue
        bs.append(d)
    for h in HORIZONS:
        t = ev["end"] - h * 3600
        if t <= ev["start"] + 6 * 3600: continue
        cnt = bisect.bisect_right(posts, t) - lo
        proj = cnt / (t - ev["start"]) * span
        labels = [b["label"] for b in ev["buckets"]]
        def idx_of(x):
            for i, b in enumerate(ev["buckets"]):
                if b["lower"] <= x and (b["upper"] is None or x <= b["upper"]): return i
            return len(ev["buckets"]) - 1
        ip, ic = idx_of(proj), idx_of(cnt)
        for b in bs:
            q = bt.quote_at(b, int(t), max_age_h=24)
            if q is None: continue
            i = labels.index(b["label"])
            out.append({"ev": k, "slug": ev["slug"], "h": h, "label": b["label"], "bid": q["bid"], "ask": q["ask"], "mid": q["mid"],
                        "y": int(b["label"] == ev["winner"]), "rel": i - ip, "dead": i < ic, "cnt": cnt, "proj": round(proj),
                        "src": "snap" if b.get("snap") else "trade"})
json.dump(out, open(f"{D}/calib_samples.json", "w"))
print(len(out), "samples", len(P["events"]), "events")
