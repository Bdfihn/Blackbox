export interface DayRow {
  logical_day: string;
  sleep_secs: number | null;
  sleep_deep_secs: number | null;
  sleep_rem_secs: number | null;
  sleep_core_secs: number | null;
  sleep_start_local: string | null;
  sleep_end_local: string | null;
  active_secs: number | null;
  coding_secs: number | null;
  gaming_secs: number | null;
  browsing_secs: number | null;
  media_secs: number | null;
  communication_secs: number | null;
  productivity_secs: number | null;
  other_secs: number | null;
  commits: number | null;
  ai_sessions: number | null;
  steps: number | null;
  resting_hr: number | null;
  hrv_ms: number | null;
  walking_hr: number | null;
  exercise_min: number | null;
  daylight_min: number | null;
  workouts: number | null;
  social_events: number | null;
  aw_covered_hours: number;
  git_covered_hours: number;
  claude_code_covered_hours: number;
  agy_covered_hours: number;
  iphone_health_covered_hours: number;
  iphone_social_covered_hours: number;
  diary_exists: number;
}

export interface SegmentRow {
  id: number;
  start: string;
  end: string;
  start_local: string;
  end_local: string;
  logical_day: string;
  duration_secs: number;
  focused_secs: number;
  event_count: number;
  primary_entity_id: number | null;
  primary_entity: string;
  primary_entity_type: string;
  primary_category: string;
  secondary_entities: string;
  label: string;
  label_source: string;
}

export interface CoverageRow {
  id: number;
  source: string;
  start: string;
  end: string;
  start_local: string;
  end_local: string;
  logical_day: string;
  covered_secs: number;
  covered_hours: number;
}

export interface EntityTotal {
  entity_id: number | null;
  entity_name: string;
  entity_type: string;
  category: string;
  total_secs: number;
  event_count: number;
}

export interface CategoryTotal {
  category: string;
  total_secs: number;
}

export interface FilterEntity {
  entity_id: number;
  entity_name: string;
  category: string;
}

export interface DiaryRow {
  logical_day: string;
  content: string;
  updated_at: string;
}

export interface DashboardResponse {
  start: string;
  end: string;
  days: DayRow[];
  segments: SegmentRow[];
  coverage: CoverageRow[];
  entity_totals: EntityTotal[];
  category_totals: CategoryTotal[];
  filter_entities: FilterEntity[];
  diaries: DiaryRow[];
}

export interface EventRow {
  id: number;
  start: string;
  end: string;
  start_local: string;
  end_local: string;
  duration_secs: number;
  source: string;
  kind: string;
  identifier: string;
  entity_id: number | null;
  entity_name: string;
  category: string;
  metadata: string;
}

export interface SegmentDetail extends SegmentRow {
  events: EventRow[];
}

export interface HealthInfo {
  status: string;
  timezone: string;
  day_boundary_hour: number;
  today: string;
  events: number;
  segments: number;
  watermarks: Record<string, string>;
}

export interface ChartSpec {
  type: "line" | "bar" | "hbar" | "scatter";
  x?: string;
  y?: string;
  series?: string[];
  x_label?: string;
  y_label?: string;
  lag?: number;
  stats?: {
    n: number;
    pearson_r: number | null;
    pearson_p: number | null;
    spearman_rho: number | null;
    spearman_p: number | null;
    slope: number | null;
    intercept: number | null;
    verdict: string;
  };
}

export interface AskStreamEvent {
  type: "token" | "tool_call" | "tool_result" | "done" | "error";
  text?: string;
  name?: string;
  args?: Record<string, unknown>;
  result?: {
    ok: boolean;
    sql?: string;
    series_a_sql?: string;
    series_b_sql?: string;
    columns?: string[];
    rows?: unknown[][];
    row_count?: number;
    chart?: ChartSpec | null;
    points?: Array<{ day: string; target_day: string; a: number; b: number }>;
    stats?: ChartSpec["stats"];
    results?: Array<Record<string, unknown>>;
    error?: string;
  };
  error?: string;
}
