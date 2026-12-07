'use client';

import { Plus, Pencil, Trash2, Moon, Crosshair, ShieldAlert, Flame, TrendingDown } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Switch } from '@/components/ui/switch';
import { Badge } from '@/components/ui/badge';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from '@/components/ui/tooltip';
import { cn } from '@/lib/utils';
import { STAGE_META, STAGE_ORDER, STRATEGY_BACKLOG } from '@/constants/strategy-registry';
import type { StrategyInstance, StrategyStage, StrategyTrackRecord, StrategyType } from '@/types/xmonitor';
import { STRATEGY_TYPE_LABELS } from '@/types/xmonitor';

interface StrategyListProps {
  strategies: StrategyInstance[];
  trackRecords: StrategyTrackRecord[];
  onToggle: (id: string, enabled: boolean) => void;
  onStageChange: (id: string, stage: StrategyStage) => void;
  onAdd: () => void;
  onEdit: (strategy: StrategyInstance) => void;
  onDelete: (id: string) => void;
}

const STRATEGY_ICONS: Record<StrategyType, typeof Moon> = {
  silent_period: Moon,
  tail_sweep: Crosshair,
  settlement_no: ShieldAlert,
  panic_fade: Flame,
  early_favorite_no: TrendingDown,
};

const STRATEGY_COLORS: Record<StrategyType, string> = {
  silent_period: 'bg-amber-500/10 text-amber-600 border-amber-500/20',
  tail_sweep: 'bg-emerald-500/10 text-emerald-600 border-emerald-500/20',
  settlement_no: 'bg-rose-500/10 text-rose-600 border-rose-500/20',
  panic_fade: 'bg-purple-500/10 text-purple-600 border-purple-500/20',
  early_favorite_no: 'bg-sky-500/10 text-sky-600 border-sky-500/20',
};

// 每类策略的回测结论，出处：docs/journal/2026-12-06-backtest-eval-rerun.md
const STRATEGY_NOTES: Record<StrategyType, string> = {
  silent_period: '纯信息提醒：回测里沉默后的发推数与平时无差别（n=391）',
  tail_sweep: '回测 109/109；线上实际提醒 140/141，输的那一次抵掉全部盈利',
  settlement_no: '回测 283/287、+0.12%/笔，与零无差别；胜率下限 96.5% 低于打平所需的 98.5%',
  panic_fade: '112 期回测零信号，没有胜率证据',
  early_favorite_no: '前 83 期 +12.8% ± 4.0%，留出 30 期 +0.3% ± 6.4%，未复现；按原条件记影子战绩',
};

const pct = (v: number) => `${(v * 100).toFixed(1)}%`;

/** 战绩一行：样本不足时只报笔数，够了才报胜率下限与打平线 */
function trackRecordText(r: StrategyTrackRecord | undefined): string {
  if (!r || r.signals === 0) return '实盘记录：还没有信号';
  if (r.settled === 0) return `实盘记录：${r.signals} 笔，均未结算`;
  const head = `实盘记录：${r.wins}/${r.settled} 胜，${r.periods} 期`;
  const pending = r.pending > 0 ? `，另有 ${r.pending} 笔未结算` : '';
  if (r.winRateLower === null || r.breakevenWinRate === null || r.avgEntryPrice === null) return head + pending;
  return `${head}，均价 ${r.avgEntryPrice.toFixed(1)}¢ · 胜率下限 ${pct(r.winRateLower)} / 打平 ${pct(r.breakevenWinRate)}${pending}`;
}

export function StrategyList({
  strategies,
  trackRecords,
  onToggle,
  onStageChange,
  onAdd,
  onEdit,
  onDelete,
}: StrategyListProps) {
  const recordById = new Map(trackRecords.map((r) => [r.strategyInstanceId, r]));
  const counts = STAGE_ORDER.map((stage) => ({
    stage,
    items: strategies.filter((s) => s.stage === stage),
  }));

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <div className="space-y-0.5">
          <h2 className="text-lg font-semibold">Strategies</h2>
          <p className="text-xs text-muted-foreground">
            {counts.map(({ stage, items }) => `${STAGE_META[stage].label} ${items.length}`).join(' · ')}
            {' · 只有「在用」会推送提醒'}
          </p>
        </div>
        <TooltipProvider>
          <Tooltip>
            <TooltipTrigger asChild>
              <Button variant="outline" size="icon" className="h-8 w-8" onClick={onAdd}>
                <Plus className="h-3.5 w-3.5" />
              </Button>
            </TooltipTrigger>
            <TooltipContent>Add Strategy</TooltipContent>
          </Tooltip>
        </TooltipProvider>
      </div>

      {strategies.length === 0 && (
        <div className="rounded-lg border border-dashed p-8 text-center">
          <p className="text-sm text-muted-foreground">No strategies configured</p>
        </div>
      )}

      {counts
        .filter(({ items }) => items.length > 0)
        .map(({ stage, items }) => (
          <section key={stage} className="space-y-2">
            <h3 className="text-sm font-medium">
              {STAGE_META[stage].label}
              <span className="ml-2 text-xs font-normal text-muted-foreground">{STAGE_META[stage].hint}</span>
            </h3>
            <div className="grid gap-2 lg:grid-cols-2">
              {items.map((s) => {
                const Icon = STRATEGY_ICONS[s.strategyType];
                const active = s.enabled && s.stage !== 'retired';

                return (
                  <div
                    key={s.id}
                    className={cn(
                      'group/strat flex items-start gap-3 rounded-lg border px-4 py-3 transition-all',
                      active ? 'bg-card hover:bg-accent/40' : 'bg-muted/20 opacity-60',
                    )}
                  >
                    <div
                      className={cn(
                        'flex h-8 w-8 items-center justify-center rounded-md shrink-0',
                        STRATEGY_COLORS[s.strategyType],
                      )}
                    >
                      <Icon className="h-4 w-4" />
                    </div>

                    <div className="flex-1 min-w-0">
                      <div className="flex items-center gap-2">
                        <p className="text-sm font-medium truncate">{s.name}</p>
                        <Badge variant="outline" className="text-xs px-1.5 py-0 shrink-0">
                          {STRATEGY_TYPE_LABELS[s.strategyType]}
                        </Badge>
                      </div>
                      <div className="flex flex-wrap gap-x-3 gap-y-0 mt-0.5">
                        {Object.entries(s.params).map(([k, v]) => (
                          <span key={k} className="text-xs text-muted-foreground">
                            {k.replace(/_/g, ' ')}: {String(v)}
                          </span>
                        ))}
                      </div>
                      <p className="mt-1 text-xs text-amber-600 dark:text-amber-400">
                        {STRATEGY_NOTES[s.strategyType]}
                      </p>
                      {s.strategyType !== 'silent_period' && (
                        <p className="mt-0.5 text-xs tabular-nums text-muted-foreground">
                          {trackRecordText(recordById.get(s.id))}
                        </p>
                      )}
                    </div>

                    <div className="flex items-center shrink-0">
                      <div className="flex items-center gap-0.5 opacity-0 group-hover/strat:opacity-100 transition-opacity">
                        <Button variant="ghost" size="icon" className="h-7 w-7" onClick={() => onEdit(s)}>
                          <Pencil className="h-3 w-3" />
                        </Button>
                        <Button
                          variant="ghost"
                          size="icon"
                          className="h-7 w-7 text-destructive"
                          onClick={() => onDelete(s.id)}
                        >
                          <Trash2 className="h-3 w-3" />
                        </Button>
                      </div>
                      <Select value={s.stage} onValueChange={(v) => onStageChange(s.id, v as StrategyStage)}>
                        <SelectTrigger size="sm" className="ml-1 h-7 w-[76px] text-xs" aria-label="策略状态">
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          {STAGE_ORDER.map((st) => (
                            <SelectItem key={st} value={st} className="text-xs">
                              {STAGE_META[st].label}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                      <Switch
                        className="ml-2"
                        checked={s.enabled}
                        disabled={s.stage === 'retired'}
                        onCheckedChange={(checked) => onToggle(s.id, checked)}
                      />
                    </div>
                  </div>
                );
              })}
            </div>
          </section>
        ))}

      {/* 没有后端实例的两类：还在调研的，和回测否定掉的 */}
      <section className="space-y-2">
        <h3 className="text-sm font-medium">
          调研与已否定
          <span className="ml-2 text-xs font-normal text-muted-foreground">只在回测里，线上不运行</span>
        </h3>
        <div className="grid gap-2 lg:grid-cols-2">
          {STRATEGY_BACKLOG.map((item) => (
            <div key={item.title} className="rounded-lg border border-dashed px-4 py-3">
              <div className="flex items-center gap-2">
                <p className="text-sm font-medium">{item.title}</p>
                <Badge variant="outline" className="text-xs px-1.5 py-0 shrink-0">
                  {item.kind === 'research' ? '调研' : '已否定'}
                </Badge>
              </div>
              <p className="mt-0.5 text-xs leading-relaxed text-muted-foreground">{item.detail}</p>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}
