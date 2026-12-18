import { streamAskQuestion } from "../api";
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

  constructor(root: HTMLElement) {
    this.root = root;
  }

  mount(): void {
    this.root.innerHTML = `
      <div class="ask-wrap">
        <form class="ask-form" id="ask-form">
          <input type="text" id="ask-input" placeholder="Ask anything about your timeline, sleep, projects, or correlations..." autocomplete="off">
          <button type="submit" id="ask-submit">Ask</button>
        </form>
        <div class="chip-row">
          ${EXAMPLES.map((q) => `<button type="button" class="chip">${q}</button>`).join("")}
        </div>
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

    this.root.querySelectorAll(".chip").forEach((chip) => {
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
    answerEl.innerHTML = `<div class="empty-msg">Thinking...</div>`;

    let proseEl: HTMLElement | null = null;
    let textBuffer = "";

    try {
      for await (const ev of streamAskQuestion(question)) {
        if (ev.type === "tool_result") {
          renderToolResultBlock(toolsEl, ev);
        } else if (ev.type === "token" && ev.text) {
          if (!proseEl) {
            answerEl.innerHTML = "";
            proseEl = document.createElement("div");
            proseEl.className = "answer-prose";
            answerEl.appendChild(proseEl);
          }
          textBuffer += ev.text;
          proseEl.textContent = textBuffer;
        } else if (ev.type === "error") {
          answerEl.innerHTML = `<div class="tool-card" style="color:#ef4444">${ev.error ?? "Error"}</div>`;
        }
      }
      if (!proseEl && !toolsEl.children.length) {
        answerEl.innerHTML = `<div class="empty-msg">No response returned.</div>`;
      }
    } catch (err) {
      answerEl.innerHTML = `<div class="tool-card" style="color:#ef4444">${String(err)}</div>`;
    } finally {
      this.busy = false;
      btn.disabled = false;
    }
  }
}
