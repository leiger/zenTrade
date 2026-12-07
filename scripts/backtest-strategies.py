"""历史回测：用已结算的 elon-tweets 市场重放全部策略规则。

数据源：
- gamma closed events（区间/clobTokenIds/中奖区间）
- CLOB prices-history（各区间 YES 小时级价格轨迹）
- xtracker posts（推文流水 → 计数轨迹 + 会话/bootstrap 输入）
- 可选 --trades-dir：BitQuery 逐笔成交（scripts/fetch-bitquery-trades.py 的输出），
  按主动成交方向估算买一 / 卖一，替代零价差的 CLOB 最近成交价

策略：
- 老：tail_sweep(99¢扫尾) / settlement_no(旧12h/100 vs 新72h/60) / panic_fade / silent_period
- 新：quant VR 入场（modelProb≥10 中 VR 最高，T-72/48/24/12 各测一次）+ 中心区间命中率
"""

import argparse
import asyncio
import bisect
import gzip
import json
import math
import re
import sqlite3
import statistics
import sys
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

# 概率打分时的下限：模型给 0 的区间命中时按 0.5% 计，避免对数损失无穷大
PROB_FLOOR = 0.005

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "zentrade-backend"))
from app.quant.engine import (  # noqa: E402
    bj_date_key,
    bootstrap_remaining_samples,
    constants_from_daily_rows,
    day_vectors_from_rows,
    evaluate_buckets,
    lambda_mu,
    MIN_CALIBRATION_DAYS,
)
from app.quant.clients import parse_bucket_label  # noqa: E402
from app.xmonitor.track_record import wilson_lower_bound  # noqa: E402

GAMMA = "https://gamma-api.polymarket.com/events"
CLOB = "https://clob.polymarket.com/prices-history"
XTRACKER = "https://xtracker.polymarket.com/api/users/elonmusk/posts"

CONCURRENCY = 8
GAMMA_PAGE = 40             # gamma 单页条数
SNAPSHOT_MAX_AGE_H = 1      # 快照是盘口实况，超过 1h 没有快照视为采集断档
SNAPSHOT_GAP_MINUTES = 15   # 连续性检查：相邻快照间隔超过它算一次断档


def parse_args():
    ap = argparse.ArgumentParser(description="重放已结算 elon-tweets 市场的全部策略规则")
    ap.add_argument("--db", help="含 quant_price_snapshots 的 SQLite 库；给了就优先用 bid/ask 快照，缺的区间回退 CLOB 最近成交价")
    ap.add_argument("--trades-dir", help="BitQuery 逐笔成交目录（<slug>.jsonl.gz）；有文件的市场用成交估算 bid/ask，优先级低于快照")
    ap.add_argument("--days", type=int, default=130, help="推文历史回溯天数")
    ap.add_argument("--holdout", type=int, default=30,
                    help="留出最近 N 期不参与调参：结果按 tune / holdout 分开各报一遍（0 = 不拆）")
    ap.add_argument("--max-events", type=int, default=40, help="最多回测市场数")
    ap.add_argument("--out", default=str(REPO_ROOT / "scripts" / "out" / "backtest_detail.json"),
                    help="逐笔明细输出路径")
    return ap.parse_args()


http: httpx.AsyncClient = None  # created inside main (py3.9 loop binding)
sem: asyncio.Semaphore = None


async def fetch_closed_events(max_events: int):
    out = []
    while len(out) < max_events:
        r = await http.get(GAMMA, params={
            "series_slug": "elon-tweets", "closed": "true",
            "limit": str(min(GAMMA_PAGE, max_events - len(out))), "offset": str(len(out)),
            "order": "endDate", "ascending": "false",
        })
        r.raise_for_status()
        batch = r.json()
        if not isinstance(batch, list) or not batch:
            break
        out.extend(batch)
    return out


def load_snapshot_series(db_path: str):
    """quant_price_snapshots → {(slug, label): [(unix秒, bid¢, ask¢, last¢), …]} + 各市场断档统计。"""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    series, slug_ts = {}, {}
    try:
        cur = con.execute(
            "SELECT event_slug, label, ts, best_bid, best_ask, last_trade "
            "FROM quant_price_snapshots ORDER BY ts")
        for slug, label, ts, bid, ask, last in cur:
            t = int(datetime.fromisoformat(ts).timestamp())
            cents = tuple(None if v is None else float(v) * 100 for v in (bid, ask, last))
            series.setdefault((slug, label), []).append((t, *cents))
            seen = slug_ts.setdefault(slug, [])
            if not seen or seen[-1] != t:
                seen.append(t)
    finally:
        con.close()
    gaps = {}
    for slug, tss in slug_ts.items():
        deltas = [b - a for a, b in zip(tss, tss[1:])]
        big = [d for d in deltas if d > SNAPSHOT_GAP_MINUTES * 60]
        gaps[slug] = {"snapshots": len(tss), "gaps": len(big),
                      "max_gap_h": round(max(deltas) / 3600, 2) if deltas else 0}
    return series, gaps


# 成交方向判定的全局统计：known=同一笔交易内能直接认出主动方，tick=靠价格涨跌推断
SIDE_STATS = {"known": 0, "tick": 0, "unclassified": 0, "tick_checked": 0, "tick_agree": 0}


def load_trade_quotes(path: Path):
    """BitQuery 逐笔成交 → {label: [(unix秒, bid¢, ask¢, last¢, bid时刻, ask时刻), …]}。

    链上每次撮合会同时记下吃单方一行和各挂单方各一行，方向相反。
    吃单方买入的成交价 ≈ 当时卖一（ask），吃单方卖出 ≈ 买一（bid）。
    认主动方：同一交易同一区间里份数更大的一侧，或份数相等时只有一行的那一侧；
    认不出来的用 tick 规则——价格高于上一个不同的价格算主动买，低于算主动卖。
    """
    groups = {}
    with gzip.open(path, "rt") as f:
        for line in f:
            r = json.loads(line)
            groups.setdefault((r["tx"], r["label"]), []).append(r)
    out, state = {}, {}
    for (_, label), rows in groups.items():
        buys = [r for r in rows if r["buy"]]
        sells = [r for r in rows if not r["buy"]]
        amt_b, amt_s = sum(r["amount"] for r in buys), sum(r["amount"] for r in sells)
        side = None
        if amt_b > amt_s * 1.01 or (buys and len(buys) == 1 and len(sells) > 1 and amt_b >= amt_s * 0.99):
            side = "buy"
        elif amt_s > amt_b * 1.01 or (sells and len(sells) == 1 and len(buys) > 1 and amt_s >= amt_b * 0.99):
            side = "sell"
        # 单侧只有一行且对侧为空时，这一行可能是吃单方也可能是挂单方，不算已知
        if side and not (buys and sells):
            side = None
        taker_rows = buys if side == "buy" else sells if side == "sell" else rows
        amt = sum(r["amount"] for r in taker_rows)
        if amt <= 0:
            continue
        price = sum(r["price"] * r["amount"] for r in taker_rows) / amt * 100
        t = int(datetime.fromisoformat(rows[0]["t"].replace("Z", "+00:00")).timestamp())

        st = state.setdefault(label, {"bid": None, "ask": None, "tb": None, "ta": None, "prev": None, "dir": None})
        # tick 方向：和上一个不同的价格比；价格没变沿用上一次的方向
        if st["prev"] is not None and abs(price - st["prev"]) > 1e-9:
            st["dir"] = "buy" if price > st["prev"] else "sell"
        if side:
            SIDE_STATS["known"] += 1
            if st["dir"]:
                SIDE_STATS["tick_checked"] += 1
                SIDE_STATS["tick_agree"] += st["dir"] == side
        else:
            side = st["dir"]
            SIDE_STATS["tick" if side else "unclassified"] += 1
        st["prev"] = price
        if side == "buy":
            st["ask"], st["ta"] = price, t
            if st["bid"] is not None and st["bid"] > price:
                st["bid"] = price  # 买一不可能高于刚成交的卖一，旧值已过期
        elif side == "sell":
            st["bid"], st["tb"] = price, t
            if st["ask"] is not None and st["ask"] < price:
                st["ask"] = price
        out.setdefault(label, []).append((t, st["bid"], st["ask"], price, st["tb"], st["ta"]))
    return out


async def fetch_all_posts(days: int):
    """全量分页拉推文（近 days 天），返回按时间升序的 unix 秒级时间戳列表。"""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    out, seen = [], set()
    for page in range(1000):
        async with sem:
            r = await http.get(XTRACKER, params={"limit": 100, "offset": page * 100})
        r.raise_for_status()
        batch = (r.json().get("data") or [])
        # xtracker 翻过末页不返回空而是重复返回数据，靠 id 去重并据此停止
        batch = [p for p in batch if p.get("id") not in seen]
        if not batch:
            break
        seen.update(p.get("id") for p in batch)
        stop = False
        for p in batch:
            ts = datetime.fromisoformat(p["createdAt"].replace("Z", "+00:00"))
            if ts < since:
                stop = True
                break
            out.append(ts)
        if stop:
            break
    out.sort()
    return out


async def fetch_clob_history(token_id: str):
    async with sem:
        try:
            r = await http.get(CLOB, params={"market": token_id, "interval": "max", "fidelity": "60"})
            r.raise_for_status()
            hist = r.json().get("history", [])
            return [(h["t"], float(h["p"]) * 100) for h in hist]
        except Exception:
            return []


def quote_at(b, ts, max_age_h=None):
    """区间在 ts 时刻的报价 {bid, ask, mid, last}（¢），取 ≤ts 的最后一条。

    有快照：真实盘口，bid/ask 可能为 None（该侧无挂单）；新鲜度固定 SNAPSHOT_MAX_AGE_H。
    有逐笔成交：bid/ask 是最近一次主动卖 / 主动买的成交价，某一侧超过 max_age_h
            没有成交就置 None（估算值，不是盘口）。
    无快照：回退 CLOB 最近成交价，bid=ask=mid=last（零价差，偏乐观）；
            max_age_h 限制成交新鲜度（防陈旧价假信号）。
    """
    snap = b.get("snap")
    if snap:
        i = bisect.bisect_right(b["snap_keys"], ts) - 1
        if i < 0 or ts - snap[i][0] > SNAPSHOT_MAX_AGE_H * 3600:
            return None
        _, bid, ask, last = snap[i]
        mid = (bid + ask) / 2 if bid is not None and ask is not None else last
        if mid is None:
            return None
        return {"bid": bid, "ask": ask, "mid": mid, "last": last}
    tq = b.get("tq")
    if tq:
        i = bisect.bisect_right(b["tq_keys"], ts) - 1
        if i < 0:
            return None
        t0, bid, ask, last, tb, ta = tq[i]
        age = (max_age_h or 24) * 3600
        if ts - t0 > age:
            return None
        if tb is None or ts - tb > age:
            bid = None
        if ta is None or ts - ta > age:
            ask = None
        mid = (bid + ask) / 2 if bid is not None and ask is not None else last
        return {"bid": bid, "ask": ask, "mid": mid, "last": last}
    hist = b.get("hist")
    if not hist:
        return None
    i = bisect.bisect_right(b["hist_keys"], ts) - 1
    if i < 0:
        return None
    t0, p = hist[i]
    if max_age_h is not None and ts - t0 > max_age_h * 3600:
        return None
    return {"bid": p, "ask": p, "mid": p, "last": p}


MONTHS = {m: i + 1 for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june",
     "july", "august", "september", "october", "november", "december"])}


def window_from_slug(slug: str, end_iso: str):
    """slug 'elon-musk-of-tweets-june-30-july-7' → (start_dt, end_dt)，窗口 16:00 UTC 界。"""
    m = re.search(r"tweets-([a-z]+)-(\d+)-([a-z]+)-(\d+)", slug)
    end = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
    if not m:
        return None, end
    sm, sd = MONTHS.get(m.group(1)), int(m.group(2))
    if not sm:
        return None, end
    year = end.year if sm <= end.month else end.year - 1
    start = datetime(year, sm, sd, 16, 0, tzinfo=timezone.utc)
    return start, end


def build_event(e):
    start, end = window_from_slug(e.get("slug", ""), e.get("endDate"))
    st = e.get("startTime")
    if st:
        try:
            start = datetime.fromisoformat(st.replace("Z", "+00:00"))
        except ValueError:
            pass
    if start is None:
        return None
    buckets, winner = [], None
    for mkt in e.get("markets", []):
        label = mkt.get("groupItemTitle") or "?"
        lo, hi = parse_bucket_label(label)
        try:
            ids = json.loads(mkt.get("clobTokenIds") or "[]")
            token = ids[0] if ids else None
        except Exception:
            token = None
        try:
            prices = json.loads(mkt.get("outcomePrices") or "[]")
            resolved_yes = len(prices) > 0 and float(prices[0]) >= 0.99
        except Exception:
            resolved_yes = False
        b = {"label": label, "lower": lo, "upper": hi, "token": token}
        buckets.append(b)
        if resolved_yes:
            winner = label
    buckets.sort(key=lambda b: b["lower"])
    days = (end - start).total_seconds() / 86400
    return {"slug": e.get("slug"), "start": start, "end": end, "days": days,
            "buckets": buckets, "winner": winner}


def count_at(post_ts_sorted, start, t):
    lo = bisect.bisect_left(post_ts_sorted, start)
    hi = bisect.bisect_right(post_ts_sorted, t)
    return max(0, hi - lo)


def hourly_rows_from_posts(posts):
    """全量推文 → (BJ date, hour, count) 行，供 day_vectors / constants 用。"""
    agg = {}
    for ts in posts:
        bj = ts + timedelta(hours=8)
        key = (bj.strftime("%Y-%m-%d"), bj.hour)
        agg[key] = agg.get(key, 0) + 1
    return [{"date": d, "hour": h, "count": c} for (d, h), c in sorted(agg.items())]


def today_by_hour_at(posts, t):
    bj_t = t + timedelta(hours=8)
    day = bj_t.strftime("%Y-%m-%d")
    row = [0] * 24
    for ts in posts:
        bj = ts + timedelta(hours=8)
        if bj.strftime("%Y-%m-%d") == day and bj <= bj_t:
            row[bj.hour] += 1
    return row


async def main():
    global http, sem
    args = parse_args()
    http = httpx.AsyncClient(timeout=30.0)
    sem = asyncio.Semaphore(CONCURRENCY)

    snap_series, snap_gaps = {}, {}
    if args.db:
        print(f"读取价格快照 {args.db} …", flush=True)
        snap_series, snap_gaps = load_snapshot_series(args.db)
        print(f"  {len(snap_gaps)} 个市场、{len(snap_series)} 个区间有快照", flush=True)

    print("拉取已结算市场 …", flush=True)
    raw = await fetch_closed_events(args.max_events)
    # arch- 前缀是同一期的归档副本，成交极少，会和正本重复计数
    events = [ev for ev in (build_event(e) for e in raw)
              if ev and ev["winner"] and not ev["slug"].startswith("arch-")]
    print(f"  {len(events)} 个已结算且有中奖区间的市场", flush=True)

    print(f"拉取近 {args.days} 天推文 …", flush=True)
    posts = await fetch_all_posts(args.days)
    print(f"  {len(posts)} 条推文（{posts[0].date()} → {posts[-1].date()}）", flush=True)
    all_rows = hourly_rows_from_posts(posts)
    oldest_post = posts[0]

    # 只回测推文历史完整覆盖的市场
    events = [ev for ev in events if ev["start"] >= oldest_post]
    weekly = [ev for ev in events if ev["days"] >= 5]
    short = [ev for ev in events if ev["days"] < 5]
    print(f"  可回测：{len(weekly)} 个周度市场 + {len(short)} 个短周期市场", flush=True)

    # 快照优先；没有快照的区间才去拉 CLOB 最近成交价
    for ev in events:
        for b in ev["buckets"]:
            snap = snap_series.get((ev["slug"], b["label"]))
            if snap:
                b["snap"] = snap
                b["snap_keys"] = [x[0] for x in snap]
    # 逐笔成交文件按市场逐个加载（全量几百 MB，不一次读进内存），这里只标记哪些市场有
    for ev in events:
        tp = Path(args.trades_dir) / f"{ev['slug']}.jsonl.gz" if args.trades_dir else None
        ev["trades_path"] = tp if tp and tp.exists() else None
    print("拉取 CLOB 价格轨迹 …", flush=True)
    tokens = [(ev, b) for ev in events for b in ev["buckets"]
              if b["token"] and not b.get("snap") and not ev["trades_path"]]
    histories = await asyncio.gather(*(fetch_clob_history(b["token"]) for _, b in tokens))
    for (_, b), h in zip(tokens, histories):
        b["hist"] = h
        b["hist_keys"] = [x[0] for x in h]
    got = sum(1 for _, b in tokens if b.get("hist"))
    n_snap = sum(1 for ev in events for b in ev["buckets"] if b.get("snap"))
    print(f"  快照区间 {n_snap} 个；CLOB 回退 {got}/{len(tokens)} 个区间有价格数据", flush=True)

    results = {
        "tail_sweep": [], "settle_old": [], "settle_new": [], "panic": [],
        "settle_dyn2": [], "settle_dyn25": [], "settle_dyn3": [],
        "vr": {72: [], 48: [], 24: [], 12: []},
        "center": {72: [], 48: [], 24: [], 12: []},
        "score": {72: [], 48: [], 24: [], 12: []},
    }
    coverage = []

    for ev in events:
        start, end, winner = ev["start"], ev["end"], ev["winner"]
        span_h = int((end - start).total_seconds() // 3600)
        if ev["trades_path"]:
            quotes = load_trade_quotes(ev["trades_path"])
            for b in ev["buckets"]:
                if not b.get("snap") and quotes.get(b["label"]):
                    b["tq"] = quotes[b["label"]]
                    b["tq_keys"] = [x[0] for x in b["tq"]]
        n_snap_b = sum(1 for b in ev["buckets"] if b.get("snap"))
        n_tq = sum(1 for b in ev["buckets"] if b.get("tq"))
        n_hist = n_snap_b + n_tq + sum(1 for b in ev["buckets"] if b.get("hist"))
        coverage.append({"slug": ev["slug"], "buckets": len(ev["buckets"]),
                         "with_hist": n_hist, "with_snapshot": n_snap_b, "with_trades": n_tq})
        if n_hist == 0:
            continue

        # ── 老策略：逐小时扫描（价格需 24h 内有成交，防陈旧价假信号）──
        fired = {k: set() for k in ("ts", "so", "sn", "d2", "d25", "d3")}
        for hh in range(1, span_h + 1):
            t = start + timedelta(hours=hh)
            ts = int(t.timestamp())
            cnt = count_at(posts, start, t)
            remaining_h = (end - t).total_seconds() / 3600
            elapsed_d = max(1 / 24, (t - start).total_seconds() / 86400)
            pace_t = cnt / elapsed_d
            for b in ev["buckets"]:
                q = quote_at(b, ts, max_age_h=24)
                if q is None:
                    continue
                hi = b["upper"] if b["upper"] is not None else 10 ** 9
                # tail_sweep：已进入未冲破 & YES 买入价（ask）≥99（CLOB 回退时要求 6h 内新鲜成交）
                q_fresh = quote_at(b, ts, max_age_h=6)
                yes_ask = q_fresh["ask"] if q_fresh else None
                if (b["label"] not in fired["ts"] and b["lower"] <= cnt <= hi
                        and yes_ask is not None and yes_ask >= 99):
                    fired["ts"].add(b["label"])
                    results["tail_sweep"].append(
                        {"win": b["label"] == winner, "price": yes_ask, "slug": ev["slug"]})
                gap = b["lower"] - cnt
                # NO 可成交买价 = 100 − YES bid；YES 无买盘时 NO 买不到便宜价，跳过
                yes_bid = q["bid"]
                if yes_bid is None or gap <= 0:
                    continue
                p = yes_bid
                no_p = 100 - yes_bid
                if no_p >= 99.5:
                    continue
                # settlement_no 旧参数 12h/100gap
                if b["label"] not in fired["so"] and remaining_h <= 12 and gap >= 100:
                    fired["so"].add(b["label"])
                    results["settle_old"].append(
                        {"win": b["label"] != winner, "no_price": no_p, "slug": ev["slug"]})
                # settlement_no 新参数 72h/60gap
                if b["label"] not in fired["sn"] and remaining_h <= 72 and gap >= 60:
                    fired["sn"].add(b["label"])
                    results["settle_new"].append(
                        {"win": b["label"] != winner, "no_price": no_p, "slug": ev["slug"]})
                # 动态 gap：所需超过当前节奏外推的 k 倍（k=2 / 3），72h 窗口
                exp_remaining = pace_t * remaining_h / 24
                if (b["label"] not in fired["d2"] and remaining_h <= 72
                        and gap >= max(30, 2.0 * exp_remaining)):
                    fired["d2"].add(b["label"])
                    results["settle_dyn2"].append(
                        {"win": b["label"] != winner, "no_price": no_p, "slug": ev["slug"]})
                # 2.5× / gap 下限 40 与线上 settlement_no 的默认参数一致
                if (b["label"] not in fired["d25"] and remaining_h <= 72
                        and gap >= max(40, 2.5 * exp_remaining)):
                    fired["d25"].add(b["label"])
                    results["settle_dyn25"].append(
                        {"win": b["label"] != winner, "no_price": no_p, "slug": ev["slug"]})
                if (b["label"] not in fired["d3"] and remaining_h <= 72
                        and gap >= max(40, 3.0 * exp_remaining)):
                    fired["d3"].add(b["label"])
                    results["settle_dyn3"].append(
                        {"win": b["label"] != winner, "no_price": no_p, "slug": ev["slug"]})
                # panic_fade：最后2h gap≥50 且 YES≥5
                if remaining_h <= 2 and gap >= 50 and p >= 5:
                    results["panic"].append(
                        {"win": b["label"] != winner, "yes": p, "slug": ev["slug"]})

        # ── 新策略：VR 入场 + 中心命中（各决策时点）──
        for back_h in (72, 48, 24, 12):
            t = end - timedelta(hours=back_h)
            if t <= start + timedelta(hours=6):
                continue  # 决策点太靠近开盘无意义
            ts = int(t.timestamp())
            cnt = count_at(posts, start, t)
            if cnt == 0:
                continue
            elapsed_d = max(1 / 24, (t - start).total_seconds() / 86400)
            pace = cnt / elapsed_d
            remaining_h = back_h

            tbh = today_by_hour_at(posts, t)
            decision_bj = bj_date_key(t)
            rows_before = [r for r in all_rows if r["date"] < decision_bj]
            vecs = day_vectors_from_rows(rows_before, decision_bj)
            samples = (bootstrap_remaining_samples(
                vecs, (t + timedelta(hours=8)).hour,
                max(0, round((remaining_h - (24 - (t + timedelta(hours=8)).hour)) / 24)),
                n_samples=800, seed=zlib.crc32(ev["slug"].encode()) % 10 ** 6)
                if len(vecs) >= MIN_CALIBRATION_DAYS else None)

            # 常量只用决策日之前的数据重估，避免冻结常量带入未来信息；
            # 历史不足 MIN_CALIBRATION_DAYS 天时函数内部回退冻结默认值（该情形仍有泄漏）
            consts = constants_from_daily_rows(rows_before, decision_bj)
            lam = lambda_mu(cnt, pace, remaining_h, tbh, t, consts)

            eng_buckets = []
            for b in ev["buckets"]:
                q = quote_at(b, ts, max_age_h=48)
                if q is None:
                    continue
                eng_buckets.append({
                    "label": b["label"], "lower_bound": b["lower"], "upper_bound": b["upper"],
                    "best_bid": None if q["bid"] is None else q["bid"] / 100,
                    "best_ask": None if q["ask"] is None else q["ask"] / 100,
                    "last_trade": None if q["last"] is None else q["last"] / 100,
                    "mid": q["mid"],
                })
            if len(eng_buckets) < 3:
                continue
            probs = evaluate_buckets(eng_buckets, lam, current=cnt, samples=samples)

            # 整条分布的打分：对数损失与 Brier，模型对市场（中值归一化）。
            # 概率下限 0.5%，避免模型给 0 的区间命中时损失无穷大。
            mid_total = sum(b["mid"] for b in eng_buckets if b["mid"])
            if mid_total > 0 and any(b["label"] == winner for b in eng_buckets):
                model_p = {p.label: p.model_prob / 100 for p in probs}
                market_p = {b["label"]: (b["mid"] or 0) / mid_total for b in eng_buckets}

                def _score(dist):
                    ll = -math.log(max(PROB_FLOOR, dist.get(winner, 0.0)))
                    brier = sum((dist.get(b["label"], 0.0) - (1.0 if b["label"] == winner else 0.0)) ** 2
                                for b in eng_buckets)
                    return ll, brier

                m_ll, m_br = _score(model_p)
                k_ll, k_br = _score(market_p)
                results["score"][back_h].append({
                    "model_ll": m_ll, "market_ll": k_ll, "model_brier": m_br, "market_brier": k_br,
                    "slug": ev["slug"],
                })

            # 中心命中率 + 市场最热区间基准
            center = next((p for p in probs if p.is_center), None)
            fav = max(eng_buckets, key=lambda b: b["mid"])
            if center:
                results["center"][back_h].append({
                    "hit": center.label == winner,
                    "fav_hit": fav["label"] == winner,
                    "slug": ev["slug"],
                })

            # VR 主仓：modelProb≥10 中 VR 最高
            cands = [p for p in probs if p.model_prob >= 10 and p.ask_pct > 0]
            if cands:
                main = max(cands, key=lambda p: p.vr)
                # 收益按买入价（ask）算，不再用中值
                ret = (100 / main.ask_pct - 1) if main.label == winner else -1.0
                results["vr"][back_h].append({
                    "win": main.label == winner, "vr": main.vr,
                    "price": main.ask_pct, "ret": ret, "slug": ev["slug"],
                })

        for b in ev["buckets"]:  # 用完即释放，控制内存
            b.pop("tq", None)
            b.pop("tq_keys", None)

    # ── silent_period：6h 沉默后是否有爆发 ──
    def posts_within(t, hours):
        """(t, t+hours] 内的推文数，不含 t 时刻本身。"""
        return bisect.bisect_right(posts, t + timedelta(hours=hours)) - bisect.bisect_right(posts, t)

    # 旧口径：从恢复发推的那一条数起（含它自己）——保留只为与 7 月报告对照
    gaps_after = []
    # 公平口径：恢复那条之后的 2h（不含它自己），对照"任意一条推之后的 2h"
    after_resume, extra_wait_h = [], []
    # 思路 A 口径：站在"沉默刚满 6h"的时刻往后看（此时还不知道何时恢复）
    from_mark_2h, from_mark_6h = [], []
    for i in range(1, len(posts)):
        gap_h = (posts[i] - posts[i - 1]).total_seconds() / 3600
        if gap_h >= 6:
            after_resume.append(posts_within(posts[i], 2))
            gaps_after.append(after_resume[-1] + 1)
            extra_wait_h.append(gap_h - 6)
            mark = posts[i - 1] + timedelta(hours=6)
            from_mark_2h.append(posts_within(mark, 2))
            from_mark_6h.append(posts_within(mark, 6))
    edge = posts[-1] - timedelta(hours=2)  # 末尾 2h 观察窗不完整，不计入对照
    after_any = [posts_within(p, 2) for p in posts if p <= edge]
    total_span_h = (posts[-1] - posts[0]).total_seconds() / 3600
    base_rate = len(posts) / total_span_h * 2  # 任意 2h 的均值

    # ── 输出 ──
    out = {"events": len(events), "weekly": len(weekly), "short": len(short)}

    def agg(trades, ret_key=None):
        if not trades:
            return {"n": 0}
        wins = sum(1 for x in trades if x.get("win") or x.get("hit"))
        d = {"n": len(trades), "wins": wins, "win_rate": round(wins / len(trades) * 100, 1)}
        if ret_key:
            rets = [x[ret_key] for x in trades if ret_key in x]
            if rets:
                d["avg_ret_pct"] = round(statistics.mean(rets) * 100, 1)
        return d

    def agg_priced(trades, price_key, entry_name):
        """高价入场类策略：除逐笔均值外，按期聚合（同一期内的信号高度相关）并给出胜率下限与打平线。"""
        d = agg(trades)
        if not trades:
            return d
        rets = [(100 / x[price_key] - 1) if x["win"] else -1.0 for x in trades]
        avg_entry = statistics.mean(x[price_key] for x in trades)
        d["avg_ret_pct"] = round(statistics.mean(rets) * 100, 2)
        d[entry_name] = round(avg_entry, 2)
        d["win_rate_lower"] = round(wilson_lower_bound(d["wins"], d["n"]) * 100, 2)
        d["breakeven_win_rate"] = round(avg_entry, 2)
        by_period: dict[str, list[float]] = {}
        for x, r in zip(trades, rets):
            by_period.setdefault(x["slug"], []).append(r)
        period_rets = [statistics.mean(v) for v in by_period.values()]
        d["periods"] = len(period_rets)
        d["loss_periods"] = sum(1 for v in by_period.values() if min(v) < 0)
        d["period_avg_ret_pct"] = round(statistics.mean(period_rets) * 100, 2)
        if len(period_rets) > 1:
            d["period_se_pct"] = round(statistics.stdev(period_rets) / math.sqrt(len(period_rets)) * 100, 2)
        return d

    def summarize(keep):
        """keep(slug) → bool；对保留的市场把所有策略汇总一遍。"""
        def sel(rows):
            return [x for x in rows if keep(x["slug"])]

        d = {
            "tail_sweep": agg_priced(sel(results["tail_sweep"]), "price", "avg_entry"),
            "settle_old": agg_priced(sel(results["settle_old"]), "no_price", "avg_no_entry"),
            "settle_new": agg_priced(sel(results["settle_new"]), "no_price", "avg_no_entry"),
            "settle_dyn2x": agg_priced(sel(results["settle_dyn2"]), "no_price", "avg_no_entry"),
            "settle_dyn2_5x": agg_priced(sel(results["settle_dyn25"]), "no_price", "avg_no_entry"),
            "settle_dyn3x": agg_priced(sel(results["settle_dyn3"]), "no_price", "avg_no_entry"),
            "panic": {"n_signals": len(sel(results["panic"]))},
            "vr": {}, "center": {}, "score": {},
        }
        for h, trades in results["vr"].items():
            trades = sel(trades)
            a = agg(trades, "ret")
            if trades:
                a["vr>=1.2"] = agg([x for x in trades if x["vr"] >= 1.2], "ret")
                a["vr<1.2"] = agg([x for x in trades if x["vr"] < 1.2], "ret")
                # 中位数不受单笔高倍命中左右
                a["median_ret_pct"] = round(statistics.median(x["ret"] for x in trades) * 100, 1)
            d["vr"][f"T-{h}h"] = a
        for h, t in results["center"].items():
            t = sel(t)
            a = agg(t)
            if t:
                a["fav_win_rate"] = round(sum(1 for x in t if x["fav_hit"]) / len(t) * 100, 1)
            d["center"][f"T-{h}h"] = a
        for h, rows in results["score"].items():
            rows = sel(rows)
            if not rows:
                d["score"][f"T-{h}h"] = {"n": 0}
                continue
            diffs = [x["model_ll"] - x["market_ll"] for x in rows]
            a = {
                "n": len(rows),
                "model_logloss": round(statistics.mean(x["model_ll"] for x in rows), 3),
                "market_logloss": round(statistics.mean(x["market_ll"] for x in rows), 3),
                # 正数 = 模型比市场差；每期一个配对差值
                "logloss_diff": round(statistics.mean(diffs), 3),
                "model_brier": round(statistics.mean(x["model_brier"] for x in rows), 3),
                "market_brier": round(statistics.mean(x["market_brier"] for x in rows), 3),
                "model_better_pct": round(sum(1 for x in diffs if x < 0) / len(diffs) * 100, 1),
            }
            if len(diffs) > 1:
                a["logloss_diff_se"] = round(statistics.stdev(diffs) / math.sqrt(len(diffs)), 3)
            d["score"][f"T-{h}h"] = a
        return d

    out.update(summarize(lambda slug: True))

    # 留出集：最近 N 期只用来验证，不参与任何参数选择
    priced = sorted((ev for ev, c in zip(events, coverage) if c["with_hist"] > 0), key=lambda e: e["end"])
    if args.holdout > 0 and len(priced) > args.holdout:
        holdout_slugs = {ev["slug"] for ev in priced[-args.holdout:]}
        out["split"] = {
            "holdout_events": len(holdout_slugs),
            "holdout_from": priced[-args.holdout]["end"].isoformat(),
            "tune": summarize(lambda slug: slug not in holdout_slugs),
            "holdout": summarize(lambda slug: slug in holdout_slugs),
        }

    out["coverage"] = {
        "events_with_prices": sum(1 for c in coverage if c["with_hist"] > 0),
        "events_with_snapshots": sum(1 for c in coverage if c["with_snapshot"] > 0),
        "events_with_trades": sum(1 for c in coverage if c["with_trades"] > 0),
        "events_total": len(coverage),
    }
    source = []
    if args.db:
        source.append("snapshot bid/ask")
    if args.trades_dir:
        source.append("BitQuery 逐笔成交估算 bid/ask（非盘口）")
    out["price_source"] = ("、".join(source) + "（缺失回退 CLOB last-trade）" if source
                           else "CLOB last-trade（零价差，偏乐观）")
    if args.trades_dir:
        out["trade_side"] = dict(SIDE_STATS)
    if snap_gaps:
        out["snapshot_continuity"] = snap_gaps

    def mean2(xs):
        return round(statistics.mean(xs), 2) if xs else 0

    def share(xs, pred):
        return round(sum(1 for x in xs if pred(x)) / len(xs) * 100, 1) if xs else 0

    out["silent"] = {
        "n_gaps_6h": len(gaps_after),
        # 旧口径（含恢复那条）vs 无条件基线：7 月报告的 2.3× 就是这两个数
        "legacy_avg_posts_next_2h": mean2(gaps_after),
        "baseline_2h": round(base_rate, 2),
        # 公平对照：两边都以"刚发了一条"为条件、都不含那一条
        "after_resume_next_2h": mean2(after_resume),
        "after_any_post_next_2h": mean2(after_any),
        # 思路 A：沉默满 6h 那一刻起
        "from_6h_mark_next_2h": mean2(from_mark_2h),
        "from_6h_mark_next_6h": mean2(from_mark_6h),
        "baseline_6h": round(base_rate * 3, 2),
        "resumed_within_2h_pct": share(extra_wait_h, lambda x: x <= 2),
        "resumed_within_6h_pct": share(extra_wait_h, lambda x: x <= 6),
        "median_extra_wait_h": round(statistics.median(extra_wait_h), 2) if extra_wait_h else 0,
    }

    print("\n===== RESULT_JSON =====")
    print(json.dumps(out, ensure_ascii=False, indent=1))

    # 保存明细供追查
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w") as f:
        json.dump({k: v for k, v in results.items() if k not in ("center", "score")}, f,
                  ensure_ascii=False, default=str, indent=1)
    print(f"明细已写入 {out_path}", flush=True)

    await http.aclose()


if __name__ == "__main__":
    asyncio.run(main())
