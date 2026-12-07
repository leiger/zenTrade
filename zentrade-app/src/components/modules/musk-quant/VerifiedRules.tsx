import { Ban, CircleCheck, type LucideIcon } from 'lucide-react';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { cn } from '@/lib/utils';

type Rule = {
  kind: 'do' | 'dont';
  title: string;
  evidence: string;
  detail: string;
};

/**
 * 只收 112 期逐笔成交口径回测里站得住的结论。
 * 出处：docs/journal/2026-12-06-backtest-eval-rerun.md 与 docs/journal/2026-12-07-snapshot-backtest-and-live-record.md；重跑回测后在这里同步改数字。
 */
const RULES: Rule[] = [
  {
    kind: 'dont',
    title: '结算 NO 动态 gap 没有正期望的证据',
    evidence: '283/287',
    detail: '线上参数（2.5×、差距下限 40）平均每笔 +0.12%，按期平均 +0.43% ± 0.49%，与零无差别。胜率下限 96.5%，低于打平所需的 98.5%；此前的「75/75 全胜」是样本太少。',
  },
  {
    kind: 'dont',
    title: '扫尾 99% 输过，而且一次抵一百多笔',
    evidence: '140/141',
    detail: '线上实际提醒的战绩：平均入场 99.3¢，唯一一次亏损是结算前 15 分钟计数又冲出了区间。赢 140 次共赚约 1 份本金，输 1 次亏 1 份。',
  },
  {
    kind: 'dont',
    title: 'VR 最高不是入场依据',
    evidence: '70/448',
    detail: '四个时点命中率 11–22%，收益中位数都是 −100%，T-24h 之后平均收益为负。更早入场的正均值靠一两笔低价命中，最近 30 期里是负的。',
  },
  {
    kind: 'dont',
    title: '沉默 6h 不是买入信号',
    evidence: 'n=391',
    detail: '沉默满 6h 起的发推数与平时无差别；恢复发推后的 2h 也不比任意一条推之后更活跃。',
  },
  {
    kind: 'dont',
    title: '模型概率不比市场准',
    evidence: '149/448 vs 183/448',
    detail: '四个时点模型中心区间的命中率全部低于市场最热区间；按整条概率分布打分（对数损失），模型也是四个时点都更差。模型概率、VR、落点预测只作参考，不作仓位依据。',
  },
];

const KIND_META: Record<Rule['kind'], { Icon: LucideIcon; cls: string }> = {
  do: { Icon: CircleCheck, cls: 'text-emerald-500' },
  dont: { Icon: Ban, cls: 'text-rose-500' },
};

/** 回测结论卡：每条带样本量，口径写在标题旁 */
export function VerifiedRules() {
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-base">回测结论</CardTitle>
        <p className="text-xs text-muted-foreground">
          2026-12-07 · 112 期成交估价，其中 44 期与真实盘口核对一致
        </p>
      </CardHeader>
      <CardContent className="space-y-3.5">
        {RULES.map((r) => {
          const { Icon, cls } = KIND_META[r.kind];
          return (
            <div key={r.title} className="space-y-1">
              <p className="flex items-start justify-between gap-2 text-sm font-semibold">
                <span className="flex items-center gap-2">
                  <Icon className={cn('h-4 w-4 shrink-0', cls)} />
                  {r.title}
                </span>
                <span className="shrink-0 text-xs font-normal tabular-nums text-muted-foreground">
                  {r.evidence}
                </span>
              </p>
              <p className="pl-6 text-sm leading-relaxed text-muted-foreground">{r.detail}</p>
            </div>
          );
        })}
      </CardContent>
    </Card>
  );
}
