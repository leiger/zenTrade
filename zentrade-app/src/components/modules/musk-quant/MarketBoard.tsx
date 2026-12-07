'use client';

import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { useMuskQuantAnalysis } from '@/hooks/useMuskQuantAnalysis';
import type { BucketProb } from '@/lib/musk-quant-engine';
import { cn } from '@/lib/utils';

type StatProps = { label: string; value: string; hint?: string };

function Stat({ label, value, hint }: StatProps) {
  return (
    <div className="rounded-lg border border-border/60 px-4 py-3">
      <p className="text-xs text-muted-foreground">{label}</p>
      <p className="mt-1 text-2xl font-semibold tabular-nums">{value}</p>
      {hint && <p className="mt-0.5 text-xs text-muted-foreground">{hint}</p>}
    </div>
  );
}

/** 0–1 的盘口价 → ¢ 文本；该侧无挂单时显示 — */
function cents(v: number | null): string {
  return v !== null && v > 0 ? `${(v * 100).toFixed(1)}¢` : '—';
}

function neededText(p: BucketProb): string {
  if (p.status === 'passed') return '已进入';
  return `+${p.tweetsNeededMin}`;
}

/**
 * Overview 主面板：只放事实（计数、节奏、盘口），不放模型给出的仓位建议。
 * 模型概率保留一列作参考，表头标明未验证。
 */
export function MarketBoard() {
  const analysis = useMuskQuantAnalysis();

  if (!analysis) {
    return (
      <div className="rounded-lg border border-border/50 bg-muted/20 px-4 py-8 text-center text-sm text-muted-foreground">
        暂无市场数据，请刷新或选择其他市场
      </div>
    );
  }

  const { probs, total, todayCount, pace, remainingDays, remainingHours, daily } = analysis;
  // 线性外推：只用「当前计数 + 节奏 × 剩余时间」，不含任何模型修正
  const linear = Math.round(total + pace * remainingDays);
  const rows = [...probs]
    .sort((a, b) => a.bucket.min - b.bucket.min)
    .filter((p) => p.status !== 'busted' && (p.status === 'passed' || p.askPct >= 1 || p.bidPct >= 1));
  const maxDaily = Math.max(1, ...daily.map((d) => d.count));

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="本期计数" value={`${total}`} hint={`今日 ${todayCount} 条`} />
        <Stat label="日均节奏" value={`${pace.toFixed(1)}/d`} />
        <Stat
          label="距结算"
          value={remainingHours >= 48 ? `${remainingDays.toFixed(1)} 天` : `${remainingHours.toFixed(1)} 小时`}
        />
        <Stat label="按当前节奏外推" value={`~${linear}`} hint="线性外推，非模型预测" />
      </div>

      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-base">区间盘口</CardTitle>
          <p className="text-xs text-muted-foreground">
            买入付卖一价，卖出得买一价；价差是一进一出的成本
          </p>
        </CardHeader>
        <CardContent>
          {rows.length === 0 ? (
            <p className="text-sm text-muted-foreground">暂无有报价的区间</p>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>区间</TableHead>
                  <TableHead className="text-right">买入价</TableHead>
                  <TableHead className="text-right">卖出价</TableHead>
                  <TableHead className="text-right">价差</TableHead>
                  <TableHead className="text-right">还需</TableHead>
                  <TableHead className="text-right">模型概率（未验证）</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {rows.map((p) => (
                  <TableRow key={p.bucket.marketId} className={cn(p.status === 'passed' && 'bg-muted/40')}>
                    <TableCell className="py-2.5 font-medium tabular-nums">{p.bucket.label}</TableCell>
                    <TableCell className="py-2.5 text-right tabular-nums">{cents(p.bucket.bestAsk)}</TableCell>
                    <TableCell className="py-2.5 text-right tabular-nums">{cents(p.bucket.bestBid)}</TableCell>
                    <TableCell
                      className={cn(
                        'py-2.5 text-right tabular-nums',
                        p.spreadPct !== null && p.spreadPct >= 5 ? 'text-amber-600 dark:text-amber-400' : 'text-muted-foreground',
                      )}
                    >
                      {p.spreadPct !== null ? `${p.spreadPct.toFixed(1)}¢` : '—'}
                    </TableCell>
                    <TableCell className="py-2.5 text-right tabular-nums text-muted-foreground">
                      {neededText(p)}
                    </TableCell>
                    <TableCell className="py-2.5 text-right tabular-nums text-muted-foreground">
                      {p.modelProb.toFixed(1)}%
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-base">本期每日发推</CardTitle>
        </CardHeader>
        <CardContent className="space-y-1.5">
          {daily.length === 0 && <p className="text-sm text-muted-foreground">暂无本期每日数据</p>}
          {daily.map((d, i) => (
            <div key={d.date} className="flex items-center gap-2">
              <span
                className={cn(
                  'w-14 shrink-0 text-sm tabular-nums',
                  i === daily.length - 1 ? 'font-semibold' : 'text-muted-foreground',
                )}
              >
                {d.date.slice(5)}
              </span>
              <div className="h-4 flex-1 overflow-hidden rounded-sm bg-muted/30">
                <div
                  className="h-full rounded-sm bg-primary/60"
                  style={{ width: `${Math.max(4, (d.count / maxDaily) * 100)}%` }}
                />
              </div>
              <span className="w-8 shrink-0 text-right text-sm tabular-nums text-muted-foreground">{d.count}</span>
            </div>
          ))}
        </CardContent>
      </Card>
    </div>
  );
}
