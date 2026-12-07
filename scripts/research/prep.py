"""一次性准备：已结算周度市场清单（含中奖区间）+ 推文时间戳，缓存到 scratchpad。"""
import asyncio, importlib.util, json, os, sqlite3, sys
from datetime import datetime
import httpx
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "out", "research"); os.makedirs(OUT, exist_ok=True)
spec = importlib.util.spec_from_file_location("bt", "scripts/backtest-strategies.py")
bt = importlib.util.module_from_spec(spec); sys.argv = ["x"]; spec.loader.exec_module(bt)
async def main():
    bt.http = httpx.AsyncClient(timeout=30.0)
    raw = await bt.fetch_closed_events(160)
    evs = []
    for e in raw:
        ev = bt.build_event(e)
        if not ev or not ev["winner"] or not (6 <= ev["days"] <= 8): continue
        evs.append({"slug": ev["slug"], "start": ev["start"].timestamp(), "end": ev["end"].timestamp(), "winner": ev["winner"],
                    "buckets": [{"label": b["label"], "lower": b["lower"], "upper": b["upper"]} for b in ev["buckets"]]})
    await bt.http.aclose()
    c = sqlite3.connect(os.path.abspath("scripts/out/zentrade-export.db"))
    posts = sorted(datetime.fromisoformat(r[0].replace("Z", "+00:00")).timestamp() for r in c.execute("SELECT created_at FROM xmonitor_historical_posts"))
    evs = [e for e in evs if e["start"] >= posts[0] and os.path.exists(f"scripts/out/bitquery/{e['slug']}.jsonl.gz")]
    evs.sort(key=lambda e: e["end"])
    json.dump({"events": evs, "posts": posts}, open(f"{OUT}/prep.json", "w"))
    print(len(evs), "events", len(posts), "posts", evs[0]["slug"], evs[-1]["slug"])
asyncio.run(main())
