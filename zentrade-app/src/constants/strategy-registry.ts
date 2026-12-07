import type { StrategyStage } from '@/types/xmonitor';

/**
 * 策略状态的展示文案，以及还没有后端实例的调研项 / 已否定的思路。
 * 权威版本在 docs/reference/strategy-registry.md，改这里时两边一起改。
 */
export const STAGE_META: Record<StrategyStage, { label: string; hint: string }> = {
  live: { label: '在用', hint: '推送提醒' },
  shadow: { label: '影子', hint: '只记战绩，不推送' },
  retired: { label: '退役', hint: '不再评估' },
};

export const STAGE_ORDER: StrategyStage[] = ['live', 'shadow', 'retired'];

export type BacklogItem = {
  kind: 'research' | 'rejected';
  title: string;
  detail: string;
};

export const STRATEGY_BACKLOG: BacklogItem[] = [
  {
    kind: 'research',
    title: '按钱包拆分盈亏',
    detail: '这个市场里赚钱的是谁：抢速度的机器人、挂单方，还是提前买入的人。需要重新拉取带钱包地址的成交，还没做。',
  },
  {
    kind: 'research',
    title: '早期热门区间买 NO',
    detail: '距结算 ≥72 小时、中值 ≥20¢ 买 NO。前 83 期 +12.8% ± 4.0%，留出 30 期 +0.3% ± 6.4%，未复现。',
  },
  {
    kind: 'rejected',
    title: '越线后扫过时挂单',
    detail: '每周上限约 $400，一半以上在越线后 5 秒内成交，首笔 ≤1¢ 成交的中位延迟是 4 秒。',
  },
  {
    kind: 'rejected',
    title: '低价区间（2–12¢）买 YES',
    detail: '前 83 期 +36.7% ± 16.9%，留出 30 期 −8.0% ± 22.5%，未复现。',
  },
  {
    kind: 'rejected',
    title: '沉默期买入、恢复发推后卖出',
    detail: '沉默满 6h 后的发推数与平时无差别（n=391）；11 月样本里价格在恢复发推后继续下跌。',
  },
  {
    kind: 'rejected',
    title: '按模型 VR 最高的区间建主仓',
    detail: '四个时点命中率 11–22%，模型中心命中率全部低于市场最热区间（149/448 对 183/448）。',
  },
];
