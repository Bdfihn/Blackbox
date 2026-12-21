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

export interface DashboardResponse {
  start: string;
  end: string;
  days: DayRow[];
  activities: ActivityRow[];
  coverage: CoverageRow[];
  subject_totals: SubjectTotal[];
  category_totals: CategoryTotal[];
  sleep_stages: SleepStageRow[];
  photos: PhotoRef[];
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
  counted_secs: number;
}

export interface PhotoRef {
  id: string;
  time_local: string;
  place: string;
}

export interface ActivityDetail extends ActivityRow {
  events: EventRow[];
  photos: PhotoRef[];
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

export interface SubjectSummary {
  id: number;
  name: string;
  type: string;
  category: string;
  alias_count: number;
}

export interface SubjectIdentifier {
  identifier: string;
  proposed_by: string | null;
  range_secs: number;
  total_secs: number;
  titles: string[];
}

export interface SubjectActivity {
  id: number;
  logical_day: string;
  start_local: string;
  end_local: string;
  title: string;
  title_source: string;
  focused_secs: number;
  own_secs: number;
  main_subject: string;
  role: "main" | "side";
}

export interface SubjectDetail {
  id: number;
  name: string;
  type: string;
  category: string;
  identifiers: SubjectIdentifier[];
  activities: SubjectActivity[];
}

export interface SourceStatus {
  name: string;
  ok: boolean | null;
  error: string | null;
  last_run: string | null;
  first_day: string | null;
  last_day: string | null;
  last_data: string | null;
}

export interface SettingsInfo {
  day_boundary_hour: number;
  models: Record<string, string>;
  ollama_ok: boolean;
  available_models: string[];
  sources: SourceStatus[];
}

export interface Gap {
  start: string;
  end: string;
  start_local: string;
  end_local: string;
  text: string;
  photos: PhotoRef[];
}

export interface GapSegment {
  time: string;
  subject: string;
  title: string;
}

export interface GapActivity {
  name: string;
  category: string;
}

export interface GapDraftResult {
  segments: GapSegment[];
  activities: GapActivity[];
}
