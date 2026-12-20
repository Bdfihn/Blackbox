import { answerGap, draftGap, fetchGaps } from "../api";
import { CATEGORY_COLORS, escapeHtml, formatClock, formatDuration } from "../format";
import type { Gap, GapActivity, GapSegment } from "../types";

const POLL_MS = 60_000;

interface CardState {
  text: string;
  segments: GapSegment[] | null;
  activities: GapActivity[];
  busy: boolean;
  error: string;
}

function gapKey(gap: Gap): string {
  return `${gap.start}|${gap.end}`;
}

export class GapPrompts {
  private gaps: Gap[] = [];
  private state = new Map<string, CardState>();
  private first = true;
  private rendered = "";
  private onAnswered: () => void;

  constructor(onAnswered: () => void) {
    this.onAnswered = onAnswered;
  }

  start(): void {
    void this.poll();
    window.setInterval(() => void this.poll(), POLL_MS);
  }

  private async poll(): Promise<void> {
    try {
      this.gaps = await fetchGaps();
    } catch {
      return;
    }
    const fresh = this.gaps.filter((g) => !this.state.has(gapKey(g)));
    fresh.forEach((g) => this.state.set(gapKey(g), { text: g.text, segments: null, activities: [], busy: false, error: "" }));
    if (fresh.length && !this.first) this.notify(fresh[fresh.length - 1]);
    this.first = false;
    if (this.gaps.map(gapKey).join() !== this.rendered) this.render();
  }

  private notify(gap: Gap): void {
    if (!("Notification" in window) || Notification.permission !== "granted") return;
    const n = new Notification("What did you do?", {
      body: `Away ${formatClock(gap.start_local)} – ${formatClock(gap.end_local)}`,
      tag: gapKey(gap),
    });
    n.onclick = () => {
      window.focus();
      (this.root()?.querySelector("textarea") as HTMLTextAreaElement | null)?.focus();
      n.close();
    };
  }

  private root(): HTMLElement | null {
    return document.getElementById("gap-prompts");
  }

  render(): void {
    const root = this.root();
    if (!root) return;
    this.rendered = this.gaps.map(gapKey).join();
    root.innerHTML = this.gaps.map((g) => this.cardHtml(g)).join("");
    root.querySelectorAll<HTMLElement>("[data-gap]").forEach((card) => this.wire(card));
  }

  private renderCard(key: string): void {
    const card = this.root()?.querySelector<HTMLElement>(`[data-gap="${CSS.escape(key)}"]`);
    const gap = this.gaps.find((g) => gapKey(g) === key);
    if (!card || !gap) return;
    card.outerHTML = this.cardHtml(gap);
    const next = this.root()?.querySelector<HTMLElement>(`[data-gap="${CSS.escape(key)}"]`);
    if (next) this.wire(next);
  }

  private cardHtml(g: Gap): string {
    const st = this.state.get(gapKey(g)) as CardState;
    const secs = (Date.parse(g.end) - Date.parse(g.start)) / 1000;
    const dis = st.busy ? " disabled" : "";
    const body = st.segments
      ? `<div class="gap-rows">${st.segments
          .map(
            (s, i) => `
              <div class="gap-row" data-row="${i}">
                <input type="time" data-time value="${s.time}"${i === 0 ? " disabled" : dis}>
                <input type="text" data-title value="${escapeHtml(s.title)}"${dis}>
                <span class="gap-subject">
                  <span class="legend-dot" style="background:${this.color(st, s.subject)}"></span>
                  <select data-subject${dis}>${st.activities
                    .map((a) => `<option value="${escapeHtml(a.name)}"${a.name === s.subject ? " selected" : ""}>${escapeHtml(a.name)}</option>`)
                    .join("")}</select>
                </span>
                <button class="icon-btn" data-remove aria-label="Remove"${dis}>×</button>
              </div>`
          )
          .join("")}</div>`
      : `<textarea rows="2" placeholder="What did you do?"${dis}>${escapeHtml(st.text)}</textarea>`;
    const actions = st.segments
      ? `<button class="btn" data-back${dis}>Back</button><button class="btn primary" data-save${dis}>Save</button>`
      : `<button class="btn" data-skip${dis}>Skip</button><button class="btn primary" data-next${dis}>${st.busy ? "Reading…" : "Next"}</button>`;
    return `
      <div class="card gap-card" data-gap="${escapeHtml(gapKey(g))}">
        <div class="card-header">
          <div class="card-title">Away ${formatClock(g.start_local)} – ${formatClock(g.end_local)}</div>
          <div class="card-sub">${formatDuration(secs)}</div>
        </div>
        ${body}
        ${st.error ? `<div class="gap-error">${escapeHtml(st.error)}</div>` : ""}
        <div class="gap-actions">${actions}</div>
      </div>`;
  }

  private color(st: CardState, subject: string): string {
    const category = st.activities.find((a) => a.name === subject)?.category ?? "other";
    return CATEGORY_COLORS[category] ?? CATEGORY_COLORS.other;
  }

  private wire(card: HTMLElement): void {
    const key = card.dataset.gap as string;
    const gap = this.gaps.find((g) => gapKey(g) === key) as Gap;
    const st = this.state.get(key) as CardState;
    const input = card.querySelector("textarea");
    input?.addEventListener("input", () => (st.text = input.value));
    input?.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) void this.draft(gap);
    });
    card.querySelectorAll<HTMLElement>("[data-row]").forEach((row) => {
      const seg = (st.segments as GapSegment[])[Number(row.dataset.row)];
      const time = row.querySelector("[data-time]") as HTMLInputElement;
      const title = row.querySelector("[data-title]") as HTMLInputElement;
      const subject = row.querySelector("[data-subject]") as HTMLSelectElement;
      time.addEventListener("input", () => (seg.time = time.value));
      title.addEventListener("input", () => (seg.title = title.value));
      subject.addEventListener("change", () => {
        seg.subject = subject.value;
        (row.querySelector(".legend-dot") as HTMLElement).style.background = this.color(st, seg.subject);
      });
      row.querySelector("[data-remove]")?.addEventListener("click", () => {
        const rest = (st.segments as GapSegment[]).filter((s) => s !== seg);
        st.segments = rest.length ? rest : null;
        st.error = "";
        this.renderCard(key);
      });
    });
    card.querySelector("[data-next]")?.addEventListener("click", () => void this.draft(gap));
    card.querySelector("[data-skip]")?.addEventListener("click", () => void this.save(gap, []));
    card.querySelector("[data-back]")?.addEventListener("click", () => {
      st.segments = null;
      st.error = "";
      this.renderCard(key);
    });
    card.querySelector("[data-save]")?.addEventListener("click", () => void this.save(gap, st.segments as GapSegment[]));
  }

  private async draft(gap: Gap): Promise<void> {
    const key = gapKey(gap);
    const st = this.state.get(key) as CardState;
    if (!st.text.trim() || st.busy) return;
    if ("Notification" in window && Notification.permission === "default") void Notification.requestPermission();
    st.busy = true;
    st.error = "";
    this.renderCard(key);
    try {
      const draft = await draftGap(gap, st.text);
      st.segments = draft.segments;
      st.activities = draft.activities;
    } catch (err) {
      st.error = err instanceof Error ? err.message : String(err);
    }
    st.busy = false;
    this.renderCard(key);
  }

  private async save(gap: Gap, segments: GapSegment[]): Promise<void> {
    const key = gapKey(gap);
    const st = this.state.get(key) as CardState;
    if (st.busy) return;
    if ("Notification" in window && Notification.permission === "default") void Notification.requestPermission();
    st.busy = true;
    st.error = "";
    this.renderCard(key);
    try {
      await answerGap(gap, segments.length ? st.text : "", segments);
    } catch (err) {
      st.busy = false;
      st.error = err instanceof Error ? err.message : String(err);
      this.renderCard(key);
      return;
    }
    this.gaps = this.gaps.filter((g) => gapKey(g) !== key);
    this.render();
    this.onAnswered();
  }
}
