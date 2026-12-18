import { fetchSuggestions, streamAskQuestion, type AskTurn } from "../api";
import { escapeHtml, renderMarkdown } from "../format";
import { renderToolResultBlock } from "./AskChart";

export const SPARKLE = `<svg class="sparkle" viewBox="5 5 22 22" aria-hidden="true"><defs><linearGradient id="sparkle-fill" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#60a5fa"/><stop offset="1" stop-color="#a855f7"/></linearGradient></defs><path d="M16 5.5 C17.1 13 19 14.9 26.5 16 C19 17.1 17.1 19 16 26.5 C14.9 19 13 17.1 5.5 16 C13 14.9 14.9 13 16 5.5 Z" fill="url(#sparkle-fill)"/></svg>`;

const ICON = {
  expand: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7"/></svg>`,
  shrink: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 14h6v6M20 10h-6V4M14 10l7-7M3 21l7-7"/></svg>`,
  close: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>`,
  reset: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>`,
  send: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 19V5M5 12l7-7 7 7"/></svg>`,
};

const EXAMPLES = [
  "What did I spend the most time on last week?",
  "How is my sleep over the past 14 days?",
  "Is there a correlation between gaming hours and sleep duration?",
  "Which git repos did I commit to most this month?",
];

export class AskPanel {
  private panel: HTMLElement;
  private busy = false;
  private history: AskTurn[] = [];
  private questions: string[] = EXAMPLES;

  constructor(panel: HTMLElement) {
    this.panel = panel;
  }

  mount(): void {
    this.panel.innerHTML = `
      <div class="ask-inner">
        <div class="ask-head">
          <div class="ask-head-title">${SPARKLE}<span>Ask</span></div>
          <div class="ask-head-actions">
            <button class="icon-btn" id="ask-reset" aria-label="New chat" title="New chat">${ICON.reset}</button>
            <button class="icon-btn" id="ask-wide" aria-label="Expand" title="Expand">${ICON.expand}</button>
            <button class="icon-btn" id="ask-close" aria-label="Close" title="Close">${ICON.close}</button>
          </div>
        </div>
        <div class="ask-scroll" id="ask-scroll">
          <div class="ask-empty" id="ask-empty">
            <div class="ask-empty-mark">${SPARKLE}</div>
            <div class="ask-empty-text">Ask anything about your time, sleep, and projects.</div>
            <div class="chip-row" id="ask-chips"></div>
          </div>
          <div id="ask-turns"></div>
        </div>
        <form class="ask-compose" id="ask-form">
          <input type="text" id="ask-input" placeholder="Ask about your data" autocomplete="off">
          <button type="submit" id="ask-submit" aria-label="Send">${ICON.send}</button>
        </form>
      </div>
    `;

    const input = this.panel.querySelector("#ask-input") as HTMLInputElement;
    this.panel.querySelector("#ask-form")?.addEventListener("submit", (ev) => {
      ev.preventDefault();
      if (this.busy || !input.value.trim()) return;
      const question = input.value.trim();
      input.value = "";
      void this.run(question);
    });
    this.panel.querySelector("#ask-close")?.addEventListener("click", () => this.setOpen(false));
    this.panel.querySelector("#ask-wide")?.addEventListener("click", () => this.setWide(!this.panel.classList.contains("wide")));
    this.panel.querySelector("#ask-reset")?.addEventListener("click", () => {
      if (this.busy) return;
      this.history = [];
      (this.panel.querySelector("#ask-turns") as HTMLElement).innerHTML = "";
      (this.panel.querySelector("#ask-empty") as HTMLElement).hidden = false;
      input.focus();
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && this.isOpen() && !document.querySelector(".drawer-backdrop")) this.setOpen(false);
    });

    this.renderChips();
    void fetchSuggestions()
      .then((questions) => {
        this.questions = questions;
        this.renderChips();
      })
      .catch(() => undefined);

    this.setWide(localStorage.getItem("ask-wide") === "1", false);
    this.setOpen(localStorage.getItem("ask-open") === "1", false);
  }

  isOpen(): boolean {
    return this.panel.classList.contains("open");
  }

  setOpen(open: boolean, persist = true): void {
    this.panel.classList.toggle("open", open);
    document.querySelector("#ask-toggle")?.classList.toggle("active", open);
    if (persist) localStorage.setItem("ask-open", open ? "1" : "0");
    if (open) window.setTimeout(() => (this.panel.querySelector("#ask-input") as HTMLInputElement | null)?.focus(), 250);
  }

  private setWide(wide: boolean, persist = true): void {
    this.panel.classList.toggle("wide", wide);
    const btn = this.panel.querySelector("#ask-wide") as HTMLElement;
    btn.innerHTML = wide ? ICON.shrink : ICON.expand;
    btn.title = wide ? "Shrink" : "Expand";
    if (persist) localStorage.setItem("ask-wide", wide ? "1" : "0");
  }

  private renderChips(): void {
    const row = this.panel.querySelector("#ask-chips") as HTMLElement | null;
    if (!row) return;
    row.innerHTML = this.questions.map((q) => `<button type="button" class="chip">${escapeHtml(q)}</button>`).join("");
    row.querySelectorAll(".chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        if (!this.busy) void this.run(chip.textContent ?? "");
      });
    });
  }

  private async run(question: string): Promise<void> {
    this.busy = true;
    const btn = this.panel.querySelector("#ask-submit") as HTMLButtonElement;
    const scroll = this.panel.querySelector("#ask-scroll") as HTMLElement;
    btn.disabled = true;
    (this.panel.querySelector("#ask-empty") as HTMLElement).hidden = true;

    const turn = document.createElement("div");
    turn.className = "turn";
    turn.innerHTML = `<div class="q-bubble">${escapeHtml(question)}</div><div class="turn-tools"></div><div class="turn-answer"></div>`;
    (this.panel.querySelector("#ask-turns") as HTMLElement).appendChild(turn);
    const toolsEl = turn.querySelector(".turn-tools") as HTMLElement;
    const answerEl = turn.querySelector(".turn-answer") as HTMLElement;

    const nearBottom = () => scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 80;
    const follow = (force = false) => {
      if (force || nearBottom()) scroll.scrollTop = scroll.scrollHeight;
    };
    const setStatus = (label: string) => {
      answerEl.innerHTML = `<div class="ask-status">${label}<span class="dots"><i></i><i></i><i></i></span></div>`;
      follow();
    };
    setStatus("Thinking");
    follow(true);

    let proseEl: HTMLElement | null = null;
    let textBuffer = "";
    const queries: string[] = [];

    try {
      for await (const ev of streamAskQuestion(question, this.history)) {
        if (ev.type === "tool_call") {
          setStatus(ev.name === "search_text" ? "Searching your history" : "Querying your data");
        } else if (ev.type === "tool_result") {
          const res = ev.result;
          if (res?.ok) queries.push(...[res.sql, res.series_a_sql, res.series_b_sql].filter((q): q is string => !!q));
          const stick = nearBottom();
          renderToolResultBlock(toolsEl, ev);
          setStatus("Thinking");
          follow(stick);
        } else if (ev.type === "token" && ev.text) {
          const stick = nearBottom();
          if (!proseEl) {
            answerEl.innerHTML = "";
            proseEl = document.createElement("div");
            proseEl.className = "answer-prose";
            answerEl.appendChild(proseEl);
          }
          textBuffer += ev.text;
          proseEl.innerHTML = renderMarkdown(textBuffer);
          const blocks = proseEl.querySelectorAll("p, li, h4");
          blocks[blocks.length - 1]?.insertAdjacentHTML("beforeend", `<span class="caret"></span>`);
          follow(stick);
        } else if (ev.type === "error") {
          answerEl.innerHTML = `<div class="tool-card ask-error">${escapeHtml(ev.error ?? "Error")}</div>`;
        }
      }
      if (proseEl) {
        proseEl.innerHTML = renderMarkdown(textBuffer);
        this.history.push({ question, answer: textBuffer, queries });
      } else if (answerEl.querySelector(".ask-status")) {
        answerEl.innerHTML = toolsEl.children.length ? "" : `<div class="empty-msg">No answer</div>`;
      }
    } catch (err) {
      answerEl.innerHTML = `<div class="tool-card ask-error">${escapeHtml(String(err))}</div>`;
    } finally {
      this.busy = false;
      btn.disabled = false;
    }
  }
}
