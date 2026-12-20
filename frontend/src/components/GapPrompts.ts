import { answerGap, fetchGaps } from "../api";
import { escapeHtml, formatClock, formatDuration } from "../format";
import type { Gap } from "../types";

const POLL_MS = 60_000;

function gapKey(gap: Gap): string {
  return `${gap.start}|${gap.end}`;
}

export class GapPrompts {
  private gaps: Gap[] = [];
  private seen = new Set<string>();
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
    const fresh = this.gaps.filter((g) => !this.seen.has(gapKey(g)));
    fresh.forEach((g) => this.seen.add(gapKey(g)));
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
    const drafts = new Map<string, string>();
    root.querySelectorAll<HTMLElement>("[data-gap]").forEach((card) => {
      const value = (card.querySelector("textarea") as HTMLTextAreaElement).value;
      if (value) drafts.set(card.dataset.gap as string, value);
    });
    root.innerHTML = this.gaps
      .map((g) => {
        const secs = (Date.parse(g.end) - Date.parse(g.start)) / 1000;
        return `
          <div class="card gap-card" data-gap="${escapeHtml(gapKey(g))}">
            <div class="card-header">
              <div class="card-title">Away ${formatClock(g.start_local)} – ${formatClock(g.end_local)}</div>
              <div class="card-sub">${formatDuration(secs)}</div>
            </div>
            <textarea rows="2" placeholder="What did you do?">${escapeHtml(drafts.get(gapKey(g)) ?? "")}</textarea>
            <div class="gap-actions">
              <button class="btn" data-skip>Skip</button>
              <button class="btn primary" data-save>Save</button>
            </div>
          </div>`;
      })
      .join("");
    root.querySelectorAll<HTMLElement>("[data-gap]").forEach((card) => {
      const gap = this.gaps.find((g) => gapKey(g) === card.dataset.gap) as Gap;
      const input = card.querySelector("textarea") as HTMLTextAreaElement;
      const submit = (text: string) => void this.submit(card, gap, text);
      card.querySelector("[data-save]")?.addEventListener("click", () => {
        if (input.value.trim()) submit(input.value);
      });
      card.querySelector("[data-skip]")?.addEventListener("click", () => submit(""));
      input.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey) && input.value.trim()) submit(input.value);
      });
    });
  }

  private async submit(card: HTMLElement, gap: Gap, text: string): Promise<void> {
    if ("Notification" in window && Notification.permission === "default") void Notification.requestPermission();
    card.querySelectorAll<HTMLButtonElement | HTMLTextAreaElement>("button, textarea").forEach((el) => (el.disabled = true));
    try {
      await answerGap(gap, text);
    } catch {
      card.querySelectorAll<HTMLButtonElement | HTMLTextAreaElement>("button, textarea").forEach((el) => (el.disabled = false));
      return;
    }
    this.gaps = this.gaps.filter((g) => gapKey(g) !== gapKey(gap));
    this.render();
    this.onAnswered();
  }
}
