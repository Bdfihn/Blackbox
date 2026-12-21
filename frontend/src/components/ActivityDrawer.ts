import {
  fetchActivityDetail,
  fetchSubjectDetail,
  fetchSubjects,
  reassignAlias,
  reopenAnswer,
  updateActivityTitle,
  updateSubject,
} from "../api";
import { CATEGORIES, CATEGORY_COLORS, SUBJECT_TYPES, escapeHtml, formatClock, formatDuration } from "../format";
import type { ActivityDetail, EventRow, SubjectDetail, SubjectStretch, SubjectSummary } from "../types";
import { photoStripHtml } from "./PhotoStrip";

export interface DrawerRange {
  start: string;
  end: string;
}

interface Shell {
  drawer: HTMLElement;
  close: () => void;
}

let current: (() => void) | null = null;

function openShell(): Shell {
  current?.();
  const backdrop = document.createElement("div");
  backdrop.className = "drawer-backdrop";
  backdrop.innerHTML = `<div class="drawer"><div class="empty-msg">Loading...</div></div>`;
  document.body.appendChild(backdrop);
  const onKey = (ev: KeyboardEvent) => {
    if (ev.key === "Escape") close();
  };
  const close = () => {
    backdrop.remove();
    document.removeEventListener("keydown", onKey);
    if (current === close) current = null;
  };
  backdrop.addEventListener("click", (ev) => {
    if (ev.target === backdrop) close();
  });
  document.addEventListener("keydown", onKey);
  current = close;
  return { drawer: backdrop.querySelector(".drawer") as HTMLElement, close };
}

function header(title: string, sub: string, actions: string): string {
  return `
    <div class="drawer-head">
      <div class="drawer-head-text">
        <div class="drawer-title">${title}</div>
        <div class="card-sub">${sub}</div>
      </div>
      <div class="drawer-actions">${actions}<button class="btn" data-close>Close</button></div>
    </div>`;
}

function toggle(group: string, count: number): string {
  if (!count) return "";
  return `<button class="toggle-btn" data-toggle="${group}" data-count="${count}" aria-expanded="false">
    <span>Show ${count} more</span>
    <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true"><path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>
  </button>`;
}

function wireToggles(drawer: HTMLElement): void {
  drawer.querySelectorAll<HTMLElement>("[data-toggle]").forEach((btn) =>
    btn.addEventListener("click", () => {
      const open = btn.getAttribute("aria-expanded") !== "true";
      btn.setAttribute("aria-expanded", String(open));
      drawer.querySelectorAll<HTMLElement>(`[data-group="${btn.dataset.toggle}"]`).forEach((row) => (row.hidden = !open));
      (btn.querySelector("span") as HTMLElement).textContent = open ? "Show less" : `Show ${btn.dataset.count} more`;
    })
  );
}

function dot(category: string): string {
  return `<span class="legend-dot" style="background:${CATEGORY_COLORS[category] ?? CATEGORY_COLORS.other}"></span>`;
}

function isBodyReading(ev: EventRow): boolean {
  return ev.source === "iphone_health" && !ev.kind.startsWith("sleep");
}

function eventDetail(ev: EventRow): string {
  try {
    const meta = JSON.parse(ev.metadata || "{}");
    const text = String(meta.text || meta.title || meta.message || meta.summary || "").trim();
    return text && text !== ev.subject ? text : "";
  } catch {
    return "";
  }
}

function overlapSecs(ev: EventRow, startMs: number, endMs: number): number {
  const s = Math.max(Date.parse(ev.start), startMs);
  const e = Math.min(Date.parse(ev.end), endMs);
  return Math.max(0, (e - s) / 1000);
}

interface Run {
  subjectId: number | null;
  subject: string;
  category: string;
  start: string;
  end: string;
  endMs: number;
  secs: number;
  kind: string;
  count: number;
  detail: string;
  detailSecs: number;
  asides: Map<string, Aside>;
}

interface Aside {
  secs: number;
  count: number;
  kind: string;
}

const RUN_GAP_MS = 60_000;
const BLIP_SECS = 300;
const SOCIAL_KINDS = new Set(["message", "email", "call"]);
const REJOIN_GAP_MS = 300_000;
const AGENT_NAMES: Record<string, string> = { claude_code: "Claude Code", agy: "Antigravity" };

function absorb(into: Run, run: Run): void {
  into.secs += run.secs;
  into.count += run.count;
  if (run.endMs > into.endMs) {
    into.endMs = run.endMs;
    into.end = run.end;
  }
  if (run.detail && run.detailSecs >= into.detailSecs) {
    into.detail = run.detail;
    into.detailSecs = run.detailSecs;
  }
  run.asides.forEach((aside, name) => addAside(into, name, aside));
}

function addAside(into: Run, name: string, aside: Aside): void {
  const prev = into.asides.get(name);
  into.asides.set(name, prev ? { ...prev, secs: prev.secs + aside.secs, count: prev.count + aside.count } : { ...aside });
}

function foldBlips(runs: Run[]): Run[] {
  const out: Run[] = [];
  for (const run of runs) {
    const last = out[out.length - 1];
    const isBlip = SOCIAL_KINDS.has(run.kind) || (run.secs > 0 && run.secs < BLIP_SECS);
    if (last && isBlip && last.secs >= BLIP_SECS) {
      if (run.subject === last.subject) absorb(last, run);
      else addAside(last, run.subject, { secs: run.secs, count: run.count, kind: run.kind });
      continue;
    }
    if (last && last.subject === run.subject && Date.parse(`${run.start}Z`) - Date.parse(`${last.end}Z`) <= REJOIN_GAP_MS) {
      absorb(last, run);
      continue;
    }
    out.push(run);
  }
  return out;
}

function toRuns(events: EventRow[]): Run[] {
  const runs: Run[] = [];
  for (const ev of events) {
    const secs = ev.counted_secs;
    const evEnd = Date.parse(ev.end);
    const detail = eventDetail(ev);
    const last = runs[runs.length - 1];
    if (last && last.subject === ev.subject && Date.parse(ev.start) - last.endMs <= RUN_GAP_MS) {
      absorb(last, { ...last, secs, count: 1, endMs: evEnd, end: ev.end_local, detail, detailSecs: detail ? secs : -1, asides: new Map() });
      continue;
    }
    runs.push({
      subjectId: ev.subject_id,
      subject: ev.subject,
      category: ev.category,
      start: ev.start_local,
      end: ev.end_local,
      endMs: evEnd,
      secs,
      kind: ev.kind,
      count: 1,
      detail,
      detailSecs: detail ? secs : -1,
      asides: new Map(),
    });
  }
  return foldBlips(runs);
}

function asideText(run: Run): string {
  const parts = [...run.asides.entries()]
    .filter(([, a]) => a.secs >= 60 || a.secs === 0)
    .sort((a, b) => b[1].secs - a[1].secs)
    .slice(0, 3)
    .map(([name, a]) => `${name} ${a.secs >= 60 ? formatDuration(a.secs) : `${a.count} ${a.kind}${a.count > 1 ? "s" : ""}`}`);
  return parts.length ? `also ${parts.join(", ")}` : "";
}

function runDuration(run: Run): string {
  if (run.secs >= 60) return formatDuration(run.secs);
  if (run.secs > 0) return "<1m";
  return run.count > 1 ? `${run.count} ${run.kind}s` : run.kind.replace("_", " ");
}

interface PanelContext {
  range: DrawerRange;
  onChanged: () => void;
  close: () => void;
  reopen: (activityId: number) => void;
}

function activityBody(detail: ActivityDetail, showMix: boolean): string {
  const startMs = Date.parse(detail.start);
  const endMs = Date.parse(detail.end);
  const events = detail.events.filter((ev) => !isBodyReading(ev));

  const side = JSON.parse(detail.side_subjects || "[]") as {
    subject_id: number | null;
    name: string;
    category: string;
    duration_secs: number;
  }[];
  const mixRows = [
    {
      id: detail.main_subject_id,
      name: detail.main_subject,
      category: detail.category,
      secs: detail.focused_secs - side.reduce((total, s) => total + s.duration_secs, 0),
    },
    ...side.map((s) => ({ id: s.subject_id, name: s.name, category: s.category, secs: s.duration_secs })),
  ].sort((a, b) => b.secs - a.secs);
  const shownMix = mixRows.filter((m) => m.secs >= 60);
  const hiddenMix = mixRows.length - shownMix.length;
  const maxSecs = mixRows[0]?.secs ?? 1;
  const isAnswer = Boolean(JSON.parse(detail.details || "{}").note);
  const runs = toRuns(events.filter((ev) => ev.counted_secs > 0 || SOCIAL_KINDS.has(ev.kind)));
  const sessions = new Map<string, { source: string; subject: string; start: string; end: string; detail: string; secs: number }>();
  for (const ev of events) {
    const secs = overlapSecs(ev, startMs, endMs) - ev.counted_secs;
    if (ev.kind !== "ai_session" || secs <= 0) continue;
    let key = String(ev.id);
    try {
      key = String(JSON.parse(ev.metadata || "{}").session_uuid ?? key);
    } catch {}
    const prev = sessions.get(key);
    const longest = !prev || secs > prev.secs;
    sessions.set(key, {
      source: ev.source,
      subject: ev.subject,
      start: prev && prev.start < ev.start_local ? prev.start : ev.start_local,
      end: prev && prev.end > ev.end_local ? prev.end : ev.end_local,
      detail: longest ? eventDetail(ev) : prev?.detail ?? "",
      secs: longest ? secs : prev?.secs ?? secs,
    });
  }
  const meanwhile = [
    ...[...sessions.values()].map((s) => ({
      at: s.start,
      time: `${formatClock(s.start)}–${formatClock(s.end)}`,
      label: `${AGENT_NAMES[s.source] ?? s.source} worked on ${s.subject}`,
      detail: s.detail,
    })),
    ...events
      .filter((ev) => ev.kind === "commit")
      .map((ev) => ({ at: ev.start_local, time: formatClock(ev.start_local), label: `Commit to ${ev.subject}`, detail: eventDetail(ev) })),
  ].sort((a, b) => a.at.localeCompare(b.at));

  return `
    <div class="drawer-row">
      <span class="card-sub" style="flex:1">${detail.logical_day} · ${formatClock(detail.start_local)}–${formatClock(detail.end_local)} · ${formatDuration(detail.focused_secs)}</span>
      ${
        isAnswer
          ? `<button class="btn" data-reopen="edit">Edit answer</button><button class="btn" data-reopen="delete">Delete</button>`
          : `<button class="btn" data-rename>Rename</button>`
      }
    </div>
    <div class="drawer-row" data-rename-row hidden>
      <input type="text" data-title-input value="${escapeHtml(detail.title)}" style="flex:1">
      <button class="btn" data-title-save>Save</button>
    </div>

    ${
      showMix && shownMix.length > 1
        ? `
    <section>
      <div class="drawer-section">In this activity</div>
      <div class="mix-list">
        ${shownMix
          .map(
            (m) => `
          <button class="mix-row" ${m.id != null ? `data-subject="${m.id}"` : "disabled"}>
            <span class="mix-name">${dot(m.category)}${escapeHtml(m.name)}</span>
            <span class="mix-bar"><span style="width:${Math.max(2, (m.secs / maxSecs) * 100)}%;background:${
              CATEGORY_COLORS[m.category] ?? CATEGORY_COLORS.other
            }"></span></span>
            <span class="num">${m.secs >= 60 ? formatDuration(m.secs) : "<1m"}</span>
          </button>`
          )
          .join("")}
      </div>
      ${hiddenMix ? `<div class="run-detail">${hiddenMix} more under a minute</div>` : ""}
    </section>`
        : ""
    }

    ${detail.photos.length ? `<section><div class="drawer-section">Photos</div>${photoStripHtml(detail.photos)}</section>` : ""}

    <section>
      <div class="drawer-section">What happened</div>
      <div class="run-list">
        ${runs
          .map(
            (r) => `
          <div class="run">
            <span class="run-time">${formatClock(r.start)}${r.secs >= 60 ? `–${formatClock(r.end)}` : ""}</span>
            <span class="run-main">
              <span>${escapeHtml(r.subject)}</span>
              ${r.detail ? `<span class="run-detail">${escapeHtml(r.detail.slice(0, 140))}</span>` : ""}
              ${asideText(r) ? `<span class="run-detail">${escapeHtml(asideText(r))}</span>` : ""}
            </span>
            <span class="num muted">${runDuration(r)}</span>
          </div>`
          )
          .join("")}
      </div>
    </section>
    ${
      meanwhile.length
        ? `
    <section>
      <div class="drawer-section">Meanwhile</div>
      <div class="run-list">
        ${meanwhile
          .map(
            (m) => `
          <div class="run">
            <span class="run-time">${m.time}</span>
            <span class="run-main">
              <span>${escapeHtml(m.label)}</span>
              ${m.detail ? `<span class="run-detail">${escapeHtml(m.detail.slice(0, 140))}</span>` : ""}
            </span>
            <span></span>
          </div>`
          )
          .join("")}
      </div>
    </section>`
        : ""
    }
  `;
}

async function expandActivity(host: HTMLElement, activityId: number, ctx: PanelContext, showMix: boolean, loaded?: ActivityDetail): Promise<void> {
  let detail: ActivityDetail;
  try {
    detail = loaded ?? (await fetchActivityDetail(activityId));
  } catch {
    host.innerHTML = `<div class="empty-msg">Failed to load activity.</div>`;
    return;
  }
  host.innerHTML = activityBody(detail, showMix);

  host.querySelector("[data-rename]")?.addEventListener("click", () => {
    const row = host.querySelector("[data-rename-row]") as HTMLElement;
    row.hidden = !row.hidden;
    if (!row.hidden) (row.querySelector("input") as HTMLInputElement).focus();
  });
  const saveTitle = async () => {
    const value = (host.querySelector("[data-title-input]") as HTMLInputElement).value.trim();
    if (!value) return;
    await updateActivityTitle(detail.id, value);
    ctx.onChanged();
    ctx.reopen(detail.id);
  };
  host.querySelector("[data-title-save]")?.addEventListener("click", saveTitle);
  host.querySelector("[data-title-input]")?.addEventListener("keydown", (ev) => {
    if ((ev as KeyboardEvent).key === "Enter") void saveTitle();
  });
  host.querySelectorAll<HTMLButtonElement>("[data-reopen]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      const keepText = btn.dataset.reopen === "edit";
      if (!keepText && btn.textContent !== "Confirm delete") {
        btn.textContent = "Confirm delete";
        return;
      }
      btn.disabled = true;
      await reopenAnswer(detail.id, keepText);
      ctx.close();
      ctx.onChanged();
    })
  );
  host.querySelectorAll<HTMLElement>("[data-subject]").forEach((btn) =>
    btn.addEventListener("click", () => void openSubjectDrawer(Number(btn.dataset.subject), ctx.range, ctx.onChanged))
  );
}

export async function openActivityDrawer(activityId: number, onChanged: () => void, range: DrawerRange): Promise<void> {
  let detail: ActivityDetail;
  try {
    detail = await fetchActivityDetail(activityId);
  } catch {
    openShell().drawer.innerHTML = `<p>Failed to load activity.</p>`;
    return;
  }
  if (detail.main_subject_id != null) {
    void openSubjectDrawer(detail.main_subject_id, range, onChanged, detail);
    return;
  }
  const { drawer, close } = openShell();
  drawer.innerHTML = `${header(escapeHtml(detail.title), "", "")}<div data-activity-body></div>`;
  drawer.querySelector("[data-close]")?.addEventListener("click", close);
  const ctx: PanelContext = { range, onChanged, close, reopen: (id) => void openActivityDrawer(id, onChanged, range) };
  await expandActivity(drawer.querySelector("[data-activity-body]") as HTMLElement, activityId, ctx, true, detail);
}

function moveOptions(subjects: SubjectSummary[], exclude: number): string {
  return (
    `<option value="" selected>Move to…</option>` +
    subjects
      .filter((s) => s.id !== exclude && s.alias_count > 0)
      .map((s) => `<option value="${s.id}">${escapeHtml(s.name)}</option>`)
      .join("")
  );
}

export async function openSubjectDrawer(
  subjectId: number,
  range: DrawerRange,
  onChanged: () => void,
  focus?: ActivityDetail
): Promise<void> {
  const { drawer, close } = openShell();
  let detail: SubjectDetail;
  let subjects: SubjectSummary[];
  try {
    [detail, subjects] = await Promise.all([fetchSubjectDetail(subjectId, range.start, range.end), fetchSubjects()]);
  } catch {
    drawer.innerHTML = `<p>Failed to load subject.</p>`;
    return;
  }

  const stretches = [...detail.stretches];
  if (focus && !stretches.some((st) => st.activity_id === focus.id)) {
    stretches.unshift({
      start: focus.start,
      start_local: focus.start_local,
      end_local: focus.end_local,
      secs: focus.focused_secs,
      title: focus.title,
      activity_id: focus.id,
    });
  }
  const totalSecs = detail.stretches.reduce((sum, st) => sum + st.secs, 0);
  const minorCount = detail.identifiers.filter((ident, i) => !(ident.range_secs >= 60 || i < 3)).length;
  const focusIndex = focus ? stretches.findIndex((st) => st.activity_id === focus.id) : -1;
  const isBrief = (st: SubjectStretch, i: number) => st.secs < 60 && i !== focusIndex;
  const briefCount = stretches.filter(isBrief).length;
  const rangeText = range.start === range.end ? range.start : `${range.start} to ${range.end}`;
  const multiDay = range.start !== range.end;
  const reload = () => {
    onChanged();
    void openSubjectDrawer(subjectId, range, onChanged);
  };
  const ctx: PanelContext = {
    range,
    onChanged,
    close,
    reopen: (id) => void openActivityDrawer(id, onChanged, range),
  };

  drawer.innerHTML = `
    ${header(
      `${dot(detail.category)}${escapeHtml(detail.name)}`,
      `${formatDuration(totalSecs)} on ${rangeText}`,
      `<button class="btn" data-edit>Edit</button>`
    )}
    <div class="subject-settings" data-settings hidden>
      <div class="drawer-row" style="flex-wrap:wrap">
        <input type="text" data-name value="${escapeHtml(detail.name)}" style="flex:1;min-width:140px">
        <select data-type>${SUBJECT_TYPES.map((t) => `<option ${t === detail.type ? "selected" : ""}>${t}</option>`).join("")}</select>
        <select data-category>${CATEGORIES.map((c) => `<option ${c === detail.category ? "selected" : ""}>${c}</option>`).join("")}</select>
        <button class="btn" data-save>Save</button>
      </div>
      <section>
        <div class="drawer-section">Counted as ${escapeHtml(detail.name)}</div>
        <div class="ident-list">
          ${detail.identifiers
            .map(
              (ident, i) => `
            <div class="ident" ${ident.range_secs >= 60 || i < 3 ? "" : `data-group="idents" hidden`}>
              <div class="ident-main">
                <code class="clip" title="${escapeHtml(ident.identifier)}">${escapeHtml(ident.identifier)}</code>
                ${ident.titles.map((t) => `<span class="run-detail clip" title="${escapeHtml(t)}">${escapeHtml(t)}</span>`).join("")}
              </div>
              <span class="num muted">${
                ident.range_secs >= 60 ? formatDuration(ident.range_secs) : ident.range_secs > 0 ? "<1m" : "not in range"
              }</span>
              <select class="ident-move" data-ident="${i}">${moveOptions(subjects, detail.id)}</select>
            </div>`
            )
            .join("")}
          ${toggle("idents", minorCount)}
        </div>
      </section>
    </div>

    <section>
      <div class="run-list">
        ${
          stretches.length
            ? stretches
                .map(
                  (st, i) => `
          <div ${isBrief(st, i) ? `data-group="brief" hidden` : ""}>
            <button class="run run-link" data-stretch="${i}" ${st.activity_id == null ? "disabled" : ""} aria-expanded="false">
              <span class="run-time">${multiDay ? `${st.start_local.slice(5, 10)} ` : ""}${formatClock(st.start_local)}${
                    st.secs >= 60 ? `–${formatClock(st.end_local)}` : ""
                  }</span>
              <span class="run-main"><span class="clip">${escapeHtml(st.title || detail.name)}</span></span>
              <span class="num muted">${st.secs >= 60 ? formatDuration(st.secs) : "<1m"}</span>
            </button>
            <div class="activity-body" data-body="${i}" hidden></div>
          </div>`
                )
                .join("")
            : `<div class="empty-msg">Nothing on ${rangeText}</div>`
        }
        ${toggle("brief", briefCount)}
      </div>
    </section>
  `;

  drawer.querySelector("[data-close]")?.addEventListener("click", close);
  drawer.querySelector("[data-edit]")?.addEventListener("click", () => {
    const settings = drawer.querySelector("[data-settings]") as HTMLElement;
    settings.hidden = !settings.hidden;
  });
  wireToggles(drawer);
  drawer.querySelector("[data-save]")?.addEventListener("click", async () => {
    const name = (drawer.querySelector("[data-name]") as HTMLInputElement).value.trim();
    if (!name) return;
    await updateSubject(detail.id, {
      name,
      type: (drawer.querySelector("[data-type]") as HTMLSelectElement).value,
      category: (drawer.querySelector("[data-category]") as HTMLSelectElement).value,
    });
    reload();
  });
  drawer.querySelectorAll<HTMLSelectElement>("[data-ident]").forEach((select) =>
    select.addEventListener("change", async () => {
      const ident = detail.identifiers[Number(select.dataset.ident)];
      const target = select.selectedOptions[0]?.textContent ?? "";
      if (!select.value || !confirm(`Move ${ident.identifier} to ${target}? Past activities are rebuilt.`)) {
        select.value = "";
        return;
      }
      select.disabled = true;
      await reassignAlias(ident.identifier, { subject_id: Number(select.value) });
      reload();
    })
  );
  const expand = (btn: HTMLElement, loaded?: ActivityDetail) => {
    const i = Number(btn.dataset.stretch);
    const activityId = stretches[i].activity_id;
    if (activityId == null) return;
    const body = drawer.querySelector(`[data-body="${i}"]`) as HTMLElement;
    const open = btn.getAttribute("aria-expanded") !== "true";
    btn.setAttribute("aria-expanded", String(open));
    body.hidden = !open;
    if (open && !body.childElementCount) {
      body.innerHTML = `<div class="empty-msg">Loading...</div>`;
      void expandActivity(body, activityId, ctx, true, loaded);
    }
  };
  drawer.querySelectorAll<HTMLElement>("[data-stretch]").forEach((btn) => btn.addEventListener("click", () => expand(btn)));
  if (focus && focusIndex >= 0) {
    const btn = drawer.querySelector(`[data-stretch="${focusIndex}"]`) as HTMLElement;
    expand(btn, focus);
    btn.scrollIntoView({ block: "start" });
  }
}
