import { fetchSuggestions, streamAskQuestion } from "../api";
import { escapeHtml, renderMarkdown } from "../format";
import { renderToolResultBlock } from "./AskChart";

const EXAMPLES = [
  "What did I spend the most time on last week?",
  "How is my sleep over the past 14 days?",
  "Is there a correlation between gaming hours and sleep duration?",
  "Which git repos did I commit to most this month?",
];

export class AskView {
  private root: HTMLElement;
  private busy = false;
  private questions: string[] = EXAMPLES;

  constructor(root: HTMLElement) {
    this.root = root;
  }

  mount(): void {
    this.root.innerHTML = `
      <div class="ask-wrap">
        <form class="ask-form" id="ask-form">
          <input type="text" id="ask-input" placeholder="Ask about your data" autocomplete="off">
          <button type="submit" id="ask-submit">Ask</button>
        </form>
        <div class="chip-row" id="ask-chips"></div>
        <div id="ask-tools"></div>
        <div id="ask-answer"></div>
      </div>
    `;

    const form = this.root.querySelector("#ask-form") as HTMLFormElement;
    const input = this.root.querySelector("#ask-input") as HTMLInputElement;

    form.addEventListener("submit", (ev) => {
      ev.preventDefault();
      if (this.busy || !input.value.trim()) return;
      void this.run(input.value.trim());
    });

    this.renderChips(input);
    void fetchSuggestions()
      .then((questions) => {
        this.questions = questions;
        if (input.isConnected) this.renderChips(input);
      })
      .catch(() => undefined);
  }

  private renderChips(input: HTMLInputElement): void {
    const row = this.root.querySelector("#ask-chips") as HTMLElement;
    row.innerHTML = this.questions.map((q) => `<button type="button" class="chip">${escapeHtml(q)}</button>`).join("");
    row.querySelectorAll(".chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        if (this.busy) return;
        input.value = chip.textContent ?? "";
        void this.run(input.value);
      });
    });
  }

  private async run(question: string): Promise<void> {
    this.busy = true;
    const btn = this.root.querySelector("#ask-submit") as HTMLButtonElement;
    const toolsEl = this.root.querySelector("#ask-tools") as HTMLElement;
    const answerEl = this.root.querySelector("#ask-answer") as HTMLElement;
    btn.disabled = true;
    toolsEl.innerHTML = "";
    const setStatus = (label: string) => {
      answerEl.innerHTML = `<div class="ask-status">${label}<span class="dots"><i></i><i></i><i></i></span></div>`;
    };
    setStatus("Thinking");

    let proseEl: HTMLElement | null = null;
    let textBuffer = "";

    try {
      for await (const ev of streamAskQuestion(question)) {
        if (ev.type === "tool_call") {
          setStatus(ev.name === "search_text" ? "Searching your history" : "Querying your data");
        } else if (ev.type === "tool_result") {
          renderToolResultBlock(toolsEl, ev);
          setStatus("Thinking");
        } else if (ev.type === "token" && ev.text) {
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
        } else if (ev.type === "error") {
          answerEl.innerHTML = `<div class="tool-card" style="color:#ef4444">${ev.error ?? "Error"}</div>`;
        }
      }
      if (proseEl) {
        proseEl.innerHTML = renderMarkdown(textBuffer);
      } else if (answerEl.querySelector(".ask-status")) {
        answerEl.innerHTML = toolsEl.children.length ? "" : `<div class="empty-msg">No answer</div>`;
      }
    } catch (err) {
      answerEl.innerHTML = `<div class="tool-card" style="color:#ef4444">${String(err)}</div>`;
    } finally {
      this.busy = false;
      btn.disabled = false;
    }
  }
}
