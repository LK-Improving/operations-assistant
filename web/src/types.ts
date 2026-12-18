export type DailyMetric = {
  day: "昨天" | "今天";
  visitors: number;
  paying_buyers: number;
  gmv_yuan: number;
  conversion_pct: number;
  source: string;
};

export type ConversionView = {
  status: "ok" | "insufficient" | "not_requested";
  current_day: string | null;
  baseline_day: string | null;
  overall_change: number | null;
  mix_effect: number | null;
  rate_effect: number | null;
  interaction: number | null;
  overall_change_label: string | null;
  mix_effect_label: string | null;
  rate_effect_label: string | null;
  interaction_label: string | null;
  source: string | null;
  message: string;
};

export type OperationsView = {
  source: string;
  metrics: DailyMetric[];
  conversion: ConversionView;
};

export const emptyView: OperationsView = {
  source: "本地模拟数据",
  metrics: [],
  conversion: {
    status: "not_requested",
    current_day: null,
    baseline_day: null,
    overall_change: null,
    mix_effect: null,
    rate_effect: null,
    interaction: null,
    overall_change_label: null,
    mix_effect_label: null,
    rate_effect_label: null,
    interaction_label: null,
    source: null,
    message: "",
  },
};
