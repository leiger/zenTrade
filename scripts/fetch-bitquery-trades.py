"""从 BitQuery 拉取已结算 elon-tweets 市场的逐笔成交（链上成交，无盘口）。

用法：
  BITQUERY_ACCESS_TOKEN=... zentrade-backend/venv/bin/python scripts/fetch-bitquery-trades.py \
      --slug elon-musk-of-tweets-november-27-december-4-2026

输出：scripts/out/bitquery/<slug>.jsonl.gz，每行一笔成交：
  {"t": 成交时间(UTC ISO), "label": 区间, "price": YES 价格(0-1), "amount": 份数,
   "usd": 成交额, "buy": 是否主动买入 YES, "tx": 交易哈希}
只拉每个区间的 YES token。密钥只从环境变量读，不落盘。
每次运行前后各读一次账户用量，打印本次消耗的点数（账户若有其他调用方，差值会偏大）。
"""

import argparse
import gzip
import json
import os
import sys
import time
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
GAMMA = "https://gamma-api.polymarket.com/events"
BITQUERY = "https://streaming.bitquery.io/graphql"
USAGE = "https://account.bitquery.io/api/usage"
PAGE = 10000  # BitQuery 不写 limit 时的默认上限也是 10000

QUERY = """
query ($ids: [String!], $since: DateTime, $limit: Int, $offset: Int) {
  EVM(dataset: combined, network: matic) {
    PredictionTrades(
      where: {TransactionStatus: {Success: true}, Block: {Time: {since: $since}},
              Trade: {Prediction: {OutcomeToken: {AssetId: {in: $ids}}}}}
      orderBy: [{ascending: Block_Time}, {ascending: Transaction_Hash}]
      limit: {count: $limit, offset: $offset}
    ) {
      Block { Time }
      Transaction { Hash }
      Trade {
        OutcomeTrade { Price Amount CollateralAmountInUSD IsOutcomeBuy }
        Prediction { OutcomeToken { AssetId } }
      }
    }
  }
}
"""


def points_used(client: httpx.Client) -> int:
    r = client.get(USAGE)
    r.raise_for_status()
    return int(r.json()["billing_period"]["usage"]["points_usage"])


def main():
    ap = argparse.ArgumentParser(description="拉取一期 elon-tweets 市场的 BitQuery 逐笔成交")
    ap.add_argument("--slug", required=True, help="gamma event slug")
    ap.add_argument("--max-pages", type=int, default=200, help="最多拉取页数（每页 10000 笔），用于控制点数消耗")
    ap.add_argument("--out-dir", default=str(REPO_ROOT / "scripts" / "out" / "bitquery"))
    args = ap.parse_args()

    token = os.environ.get("BITQUERY_ACCESS_TOKEN")
    if not token:
        sys.exit("缺少环境变量 BITQUERY_ACCESS_TOKEN")

    ev = httpx.get(GAMMA, params={"slug": args.slug}, timeout=30).json()
    if not ev:
        sys.exit(f"gamma 找不到 {args.slug}")
    ev = ev[0]
    labels = {}
    for m in ev["markets"]:
        ids = json.loads(m.get("clobTokenIds") or "[]")
        if ids:
            labels[ids[0]] = m.get("groupItemTitle") or "?"
    # 市场通常在计数窗口开始前几天就开盘，往前多取 10 天
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(
        time.mktime(time.strptime(ev["endDate"][:19], "%Y-%m-%dT%H:%M:%S")) - 20 * 86400))

    out_path = Path(args.out_dir) / f"{args.slug}.jsonl.gz"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    client = httpx.Client(timeout=180, headers={"Authorization": f"Bearer {token}"})
    before = points_used(client)
    rows, t0 = 0, time.time()
    with gzip.open(out_path, "wt") as f:
        for page in range(args.max_pages):
            r = client.post(BITQUERY, json={"query": QUERY, "variables": {
                "ids": list(labels), "since": since, "limit": PAGE, "offset": page * PAGE}})
            r.raise_for_status()
            body = r.json()
            if body.get("errors"):
                sys.exit(f"BitQuery 返回错误：{json.dumps(body['errors'], ensure_ascii=False)[:500]}")
            batch = body["data"]["EVM"]["PredictionTrades"]
            for x in batch:
                ot = x["Trade"]["OutcomeTrade"]
                f.write(json.dumps({
                    "t": x["Block"]["Time"],
                    "label": labels.get(x["Trade"]["Prediction"]["OutcomeToken"]["AssetId"], "?"),
                    "price": ot["Price"], "amount": float(ot["Amount"]),
                    "usd": float(ot["CollateralAmountInUSD"]), "buy": ot["IsOutcomeBuy"],
                    "tx": x["Transaction"]["Hash"],
                }) + "\n")
            rows += len(batch)
            print(f"  第 {page + 1} 页 {len(batch)} 笔，累计 {rows}，已用 {time.time() - t0:.0f}s", flush=True)
            if len(batch) < PAGE:
                break
    # 用量统计有延迟，等几秒再读
    time.sleep(15)
    after = points_used(client)
    print(json.dumps({"slug": args.slug, "buckets": len(labels), "trades": rows,
                      "points": after - before, "seconds": round(time.time() - t0),
                      "out": str(out_path), "bytes": out_path.stat().st_size}, ensure_ascii=False))


if __name__ == "__main__":
    main()
