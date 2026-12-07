export type StrategyType = 'silent_period' | 'tail_sweep' | 'settlement_no' | 'panic_fade' | 'early_favorite_no';

/** live 推送提醒；shadow 只记战绩不推送；retired 不评估。规则见 docs/reference/strategy-registry.md */
export type StrategyStage = 'live' | 'shadow' | 'retired';

export interface StrategyInstance {
  id: string;
  strategyType: StrategyType;
  name: string;
  enabled: boolean;
  params: Record<string, number | string | boolean>;
  createdAt: string;
  updatedAt: string;
  stage: StrategyStage;
}

/** 一个策略实例的信号战绩；同一（周期, 区间）只算最早的一笔 */
export interface StrategyTrackRecord {
  strategyInstanceId: string;
  signals: number;
  pending: number;
  settled: number;
  wins: number;
  winRate: number | null;
  /** 胜率的 Wilson 95% 下限 */
  winRateLower: number | null;
  /** 打平胜率 = 平均入场价 / 100 */
  breakevenWinRate: number | null;
  avgEntryPrice: number | null;
  avgReturn: number | null;
  periods: number;
  lossPeriods: number;
}

export interface MonitorAlert {
  id: string;
  strategyInstanceId: string;
  strategyType: StrategyType;
  trackingId: string;
  bracket: string | null;
  triggerData: Record<string, unknown>;
  message: string;
  polymarketUrl: string;
  feedback: 'yes' | 'no' | null;
  feedbackNote: string | null;
  createdAt: string;
  feedbackAt: string | null;
  pushSent: boolean;
  shadow: boolean;
  side: 'yes' | 'no' | null;
  entryPrice: number | null;
  outcome: 'win' | 'loss' | null;
}

export interface ApiHealthStatus {
  xtracker: 'ok' | 'error' | 'unknown';
  polymarket: 'ok' | 'error' | 'unknown';
  xtrackerError: string | null;
  polymarketError: string | null;
  xtrackerLastSuccess: string | null;
  polymarketLastSuccess: string | null;
}

export interface TrackingPeriod {
  id: string;
  title: string;
  startDate: string;
  endDate: string;
  marketLink: string | null;
  isActive: boolean;
  totalPosts: number;
  pace: number;
  dailyAverage: number;
}

export interface MonitorStatus {
  userHandle: string;
  apiHealth: ApiHealthStatus;
  activeTrackings: TrackingPeriod[];
  currentPostCount: number;
  lastPostAt: string | null;
  secondsSinceLastPost: number | null;
  lastPolledAt: string | null;
}

export interface MarketBracket {
  question: string;
  bracketRange: string;
  lowerBound: number;
  upperBound: number | null;
  yesPrice: number;
  noPrice: number;
  volume: number;
  polymarketUrl: string;
}

export interface MarketEvent {
  title: string;
  slug: string;
  startDate: string | null;
  endDate: string | null;
  polymarketUrl: string;
  brackets: MarketBracket[];
}

export interface WsMessage {
  type: 'status_update' | 'new_post' | 'new_alert' | 'api_health_change' | 'market_update';
  data: Record<string, unknown>;
}

export interface StrategyNote {
  id: string;
  title: string;
  content: string;
  createdAt: string;
  updatedAt: string;
}

export interface TradeTag {
  id: string;
  name: string;
  color: string;
  createdAt: string;
}

export interface TradeRecord {
  id: string;
  remainingTime: string;
  amount: number;
  /** Yes price or similar, 0–100, two decimal places */
  price: number;
  /** Positive integer (> 0) */
  remain: number;
  tags: TradeTag[];
  createdAt: string;
  updatedAt: string;
}

export const STRATEGY_TYPE_LABELS: Record<StrategyType, string> = {
  silent_period: 'Silent Period',
  tail_sweep: 'Tail Sweep',
  settlement_no: 'Settlement No',
  panic_fade: 'Panic Fade',
  early_favorite_no: 'Early Favorite No',
};

export const STRATEGY_TYPE_ICONS: Record<StrategyType, string> = {
  silent_period: 'clock',
  tail_sweep: 'check-circle',
  settlement_no: 'alert-triangle',
  panic_fade: 'zap',
  early_favorite_no: 'trending-down',
};
