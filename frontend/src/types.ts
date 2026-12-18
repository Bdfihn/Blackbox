export interface DayRow {
  logical_day: string;
  sleep_secs: number | null;
  sleep_deep_secs: number | null;
  sleep_rem_secs: number | null;
  sleep_core_secs: number | null;
  sleep_start_local: string | null;
  sleep_end_local: string | null;
  bedtime_hour: number | null;
  wake_hour: number | null;
  active_secs: number | null;
  late_screen_secs: number | null;
  late_gaming_secs: number | null;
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
  messages: number | null;
  calls: number | null;
  emails: number | null;
  aw_covered_hours: number;
  git_covered_hours: number;
  claude_code_covered_hours: number;
  agy_covered_hours: number;
  iphone_health_covered_hours: number;
  iphone_social_covered_hours: number;
}

export interface ActivityRow {
  id: number;
  start: string;
  end: string;
  start_local: string;
  end_local: string;
  logical_day: string;
  duration_secs: number;
  focused_secs: number;
  event_count: number;
  main_subject_id: number | null;
  main_subject: string;
  main_subject_type: string;
  category: string;
  side_subjects: string;
  details: string;
  title: string;
  title_source: string;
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

export interface SubjectTotal {
  subject_id: number | null;
  subject: string;
  subject_type: string;
  category: string;
  total_secs: number;
  event_count: number;
}

export interface CategoryTotal {
  category: string;
  total_secs: number;
}

export interface SleepStageRow {
  logical_day: string;
  start_local: string;
  end_local: string;
  duration_secs: number;
  stage: string;
}

export interface ChangeItem {
  kind: "measure" | "subject";
  key: string;
  subject_id?: number;
  label: string;
  unit: string;
  range_mean: number;
  baseline_mean: number;
  diff: number;
  range_days: number;
  baseline_days: number;
  score: number | null;
  range_text: string;
  baseline_text: string;
  diff_text: string;
}

export interface BaselineChanges {
  baseline_start: string;
  baseline_end: string;
  baseline_days: number;
  enough_history: boolean;
  changes: ChangeItem[];
}

export interface DashboardResponse {
  changes: BaselineChanges;
  start: string;
  end: string;
  days: DayRow[];
  activities: ActivityRow[];
  coverage: CoverageRow[];
  subject_totals: SubjectTotal[];
  category_totals: CategoryTotal[];
  sleep_stages: SleepStageRow[];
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
  subject_id: number | null;
  subject: string;
  category: string;
  metadata: string;
}

export interface ActivityDetail extends ActivityRow {
  events: EventRow[];
}

export interface HealthInfo {
  status: string;
  timezone: string;
  day_boundary_hour: number;
  today: string;
  events: number;
  activities: number;
  watermarks: Record<string, string>;
}

export interface ChartSpec {
  type: "line" | "bar" | "hbar" | "compare";
  x?: string;
  y?: string;
  series?: string[];
}

export interface CompareGroup {
  n: number;
  mean: number | null;
  median: number | null;
  mean_text?: string;
  median_text?: string;
}

export interface AskStreamEvent {
  type: "token" | "tool_call" | "tool_result" | "done" | "error";
  text?: string;
  name?: string;
  args?: Record<string, unknown>;
  result?: {
    ok: boolean;
    sql?: string;
    condition?: string;
    outcome?: string;
    lag?: number;
    unit?: string | null;
    condition_true?: CompareGroup;
    condition_false?: CompareGroup;
    difference?: number;
    difference_text?: string;
    excluded_days?: number;
    reliable?: boolean;
    note?: string;
    columns?: string[];
    rows?: unknown[][];
    row_count?: number;
    chart?: ChartSpec | null;
    points?: Array<{ day: string; outcome_day: string; group: boolean; value: number }>;
    results?: Array<Record<string, unknown>>;
    error?: string;
  };
  error?: string;
}

export interface SummaryStreamEvent {
  type: "facts" | "token" | "done" | "error";
  text?: string;
  error?: string;
}

export interface SubjectSummary {
  id: number;
  name: string;
  type: string;
  category: string;
  alias_count: number;
}

export interface SubjectDetail {
  id: number;
  name: string;
  type: string;
  category: string;
  first_seen: string | null;
  last_seen: string | null;
  all_time_events: number;
  aliases: Array<{ identifier: string; proposed_by: string; total_secs: number; events: number }>;
  days: Array<{ logical_day: string; secs: number; events: number }>;
  hours: number[];
  activities: Array<{
    id: number;
    logical_day: string;
    start_local: string;
    end_local: string;
    duration_secs: number;
    title: string;
    main_subject: string;
    category: string;
    role: "main" | "side";
  }>;
}
