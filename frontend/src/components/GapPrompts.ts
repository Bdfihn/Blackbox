import { answerGap, draftGap, fetchGaps } from "../api";
import { CATEGORY_COLORS, escapeHtml, formatClock, formatDayLabel, formatDuration } from "../format";
import type { Gap, GapActivity, GapSegment } from "../types";
import { photoStripHtml } from "./PhotoStrip";

const POLL_MS = 60_000;
const CHEVRON = `<svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true"><path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
const SEND = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 19V5M5 12l7-7 7 7"/></svg>`;
const REMOVE = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>`;

interface ItemState {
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
  private state = new Map<string, ItemState>();
  private open = false;
  private first = true;
  private rendered = "";
  private onAnswered: () => void;
  private onSelect: (gap: Gap) => void;

  constructor(onAnswered: () => void, onSelect: (gap: Gap) => void) {
    this.onAnswered = onAnswered;
    this.onSelect = onSelect;
  }

  start(): void {
    void this.poll();
    window.setInterval(() => void this.poll(), POLL_MS);
    window.addEventListener("gaps-changed", () => {
      this.open = true;
      void this.poll();
    });
  }

  private async poll(): Promise<void> {
    try {
      this.gaps = await fetchGaps();
    } catch {
      return;
    }
    const listed = new Set(this.gaps.map(gapKey));
    [...this.state.keys()].filter((k) => !listed.has(k)).forEach((k) => this.state.delete(k));
    const fresh = this.gaps.filter((g) => !this.state.has(gapKey(g)));
    fresh.forEach((g) => this.state.set(gapKey(g), { text: g.text, segments: null, activities: [], busy: false, error: "" }));
    if (fresh.length && !this.first) this.notify(fresh[fresh.length - 1]);
    this.first = false;
    if (this.gaps.map(gapKey).join() !== this.rendered) this.render();
  }

  private notify(gap: Gap): void {
    if (!("Notification" in window) || Notification.permission !== "granted") return;
    const n = new Notification("What did you do while you were away?", {
      body: `${formatClock(gap.start_local)} – ${formatClock(gap.end_local)}`,
      tag: gapKey(gap),
    });
    n.onclick = () => {
      window.focus();
      this.setOpen(true);
      (this.root()?.querySelector(`[data-gap="${CSS.escape(gapKey(gap))}"] textarea`) as HTMLTextAreaElement | null)?.focus();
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
    if (!this.gaps.length) {
      root.innerHTML = "";
      return;
    }
    root.innerHTML = `
      <div class="card away-card${this.open ? " open" : ""}">
        <button class="away-head" aria-expanded="${this.open}">
          <span class="away-title">While you were away</span>
          <span class="away-count">${this.countLabel()}</span>
          <span class="toggle-btn away-toggle"><span>${this.open ? "Hide" : "Show"}</span>${CHEVRON}</span>
        </button>
        <div class="away-body"><div class="away-list">${this.gaps.map((g) => this.itemHtml(g)).join("")}</div></div>
      </div>`;
    root.querySelector(".away-head")?.addEventListener("click", () => this.setOpen(!this.open));
    root.querySelectorAll<HTMLElement>("[data-gap]").forEach((item) => this.wire(item));
  }

  private countLabel(): string {
    return `${this.gaps.length} to fill in`;
  }

  private setOpen(open: boolean): void {
    this.open = open;
    const card = this.root()?.querySelector(".away-card");
    if (!card) return;
    card.classList.toggle("open", open);
    card.querySelector(".away-head")?.setAttribute("aria-expanded", String(open));
    (card.querySelector(".away-toggle span") as HTMLElement).textContent = open ? "Hide" : "Show";
  }

  private renderItem(key: string): void {
    const item = this.root()?.querySelector<HTMLElement>(`[data-gap="${CSS.escape(key)}"]`);
    const gap = this.gaps.find((g) => gapKey(g) === key);
    if (!item || !gap) return;
    item.outerHTML = this.itemHtml(gap);
    const next = this.root()?.querySelector<HTMLElement>(`[data-gap="${CSS.escape(key)}"]`);
    if (next) this.wire(next);
  }

  private color(st: ItemState, subject: string): string {
    const category = st.activities.find((a) => a.name === subject)?.category ?? "other";
    return CATEGORY_COLORS[category] ?? CATEGORY_COLORS.other;
  }

  private itemHtml(g: Gap): string {
    const st = this.state.get(gapKey(g)) as ItemState;
    const secs = (Date.parse(g.end) - Date.parse(g.start)) / 1000;
    const dis = st.busy ? " disabled" : "";
    const when = `
      <div class="away-when">
        <span class="away-span">${formatDayLabel(g.start_local.slice(0, 10))} ${formatClock(g.start_local)} – ${formatClock(g.end_local)}</span>
        <span class="away-dur">${formatDuration(secs)}</span>
        ${st.segments ? "" : `<button class="away-link" data-skip${dis}>Skip</button>`}
      </div>`;
    const body = st.segments
      ? `
        <div class="away-rows">${st.segments
          .map(
            (s, i) => `
              <div class="away-row" data-row="${i}" style="animation-delay:${i * 0.04}s">
                <input type="time" data-time value="${s.time}"${i === 0 ? " disabled" : dis}>
                <input type="text" data-title value="${escapeHtml(s.title)}"${dis}>
                <span class="away-subject">
                  <span class="legend-dot" style="background:${this.color(st, s.subject)}"></span>
                  <select data-subject${dis}>${st.activities
                    .map((a) => `<option value="${escapeHtml(a.name)}"${a.name === s.subject ? " selected" : ""}>${escapeHtml(a.name)}</option>`)
                    .join("")}</select>
                </span>
                <button class="away-remove" data-remove aria-label="Remove"${dis}>${REMOVE}</button>
              </div>`
          )
          .join("")}</div>
        <div class="away-actions">
          <button class="away-link" data-back${dis}>Back</button>
          <button class="btn primary" data-save${dis}>${st.busy ? "Saving" : "Save"}</button>
        </div>`
      : `
        <div class="ask-compose away-compose">
          <textarea rows="1" placeholder="What did you do?"${dis}>${escapeHtml(st.text)}</textarea>
          <button data-next aria-label="Next"${dis || (st.text.trim() ? "" : " disabled")}>${SEND}</button>
        </div>
        ${st.busy ? `<div class="ask-status away-status">Reading<span class="dots"><i></i><i></i><i></i></span></div>` : ""}`;
    return `
      <div class="away-item" data-gap="${escapeHtml(gapKey(g))}">
        ${when}
        ${photoStripHtml(g.photos)}
        ${body}
        ${st.error ? `<div class="away-error">${escapeHtml(st.error)}</div>` : ""}
      </div>`;
  }

  private wire(item: HTMLElement): void {
    const key = item.dataset.gap as string;
    const gap = this.gaps.find((g) => gapKey(g) === key) as Gap;
    const st = this.state.get(key) as ItemState;
    item.addEventListener("click", (ev) => {
      if (!(ev.target as HTMLElement).closest("button, a")) this.onSelect(gap);
    });
    const input = item.querySelector("textarea");
    if (input) {
      const next = item.querySelector("[data-next]") as HTMLButtonElement;
      const fit = () => {
        input.style.height = "auto";
        input.style.height = `${input.scrollHeight}px`;
      };
      fit();
      input.addEventListener("input", () => {
        st.text = input.value;
        next.disabled = st.busy || !st.text.trim();
        fit();
      });
      input.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" && !ev.shiftKey) {
          ev.preventDefault();
          void this.draft(gap);
        }
      });
      next.addEventListener("click", () => void this.draft(gap));
    }
    item.querySelectorAll<HTMLElement>("[data-row]").forEach((row) => {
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
        this.renderItem(key);
      });
    });
    item.querySelector("[data-skip]")?.addEventListener("click", () => void this.save(gap, []));
    item.querySelector("[data-back]")?.addEventListener("click", () => {
      st.segments = null;
      st.error = "";
      this.renderItem(key);
    });
    item.querySelector("[data-save]")?.addEventListener("click", () => void this.save(gap, st.segments as GapSegment[]));
  }

  private askPermission(): void {
    if ("Notification" in window && Notification.permission === "default") void Notification.requestPermission();
  }

  private async draft(gap: Gap): Promise<void> {
    const key = gapKey(gap);
    const st = this.state.get(key) as ItemState;
    if (!st.text.trim() || st.busy) return;
    this.askPermission();
    st.busy = true;
    st.error = "";
    this.renderItem(key);
    try {
      const draft = await draftGap(gap, st.text);
      st.segments = draft.segments;
      st.activities = draft.activities;
    } catch (err) {
      st.error = err instanceof Error ? err.message : String(err);
    }
    st.busy = false;
    this.renderItem(key);
  }

  private async save(gap: Gap, segments: GapSegment[]): Promise<void> {
    const key = gapKey(gap);
    const st = this.state.get(key) as ItemState;
    if (st.busy) return;
    this.askPermission();
    st.busy = true;
    st.error = "";
    this.renderItem(key);
    try {
      await answerGap(gap, segments.length ? st.text : "", segments);
    } catch (err) {
      st.busy = false;
      st.error = err instanceof Error ? err.message : String(err);
      this.renderItem(key);
      return;
    }
    this.gaps = this.gaps.filter((g) => gapKey(g) !== key);
    this.rendered = this.gaps.map(gapKey).join();
    await this.leave(key);
    this.onAnswered();
  }

  private async leave(key: string): Promise<void> {
    const root = this.root();
    const item = root?.querySelector<HTMLElement>(`[data-gap="${CSS.escape(key)}"]`);
    const target = this.gaps.length ? item : root?.querySelector<HTMLElement>(".away-card");
    if (target) {
      target.style.height = `${target.offsetHeight}px`;
      void target.offsetHeight;
      target.classList.add("leaving");
      await new Promise((resolve) => window.setTimeout(resolve, 320));
    }
    if (!this.gaps.length) {
      if (root) root.innerHTML = "";
      return;
    }
    item?.remove();
    const count = root?.querySelector(".away-count");
    if (count) count.textContent = this.countLabel();
  }
}
