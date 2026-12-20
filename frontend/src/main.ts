import "./style.css";
import { fetchHealth } from "./api";
import { AskPanel, SPARKLE } from "./components/AskPanel";
import { DashboardView } from "./components/Dashboard";
import { GapPrompts } from "./components/GapPrompts";
import { mountSettings } from "./components/SettingsView";
import type { HealthInfo } from "./types";

async function bootstrap(): Promise<void> {
  const app = document.getElementById("app");
  if (!app) return;

  const tooltip = document.createElement("div");
  tooltip.className = "tooltip";
  document.body.appendChild(tooltip);

  let health: HealthInfo;
  try {
    health = await fetchHealth();
  } catch (err) {
    app.innerHTML = `<div class="container"><div class="card">Failed to reach Blackbox API: ${String(err)}</div></div>`;
    return;
  }

  app.innerHTML = `
    <header class="topbar">
      <div class="brand">
        <img class="brand-logo" src="/favicon.svg" alt="">
        <h1>Blackbox</h1>
        <span class="status-pill">${health.events.toLocaleString()} events · ${health.activities.toLocaleString()} activities · ${health.timezone}</span>
      </div>
      <div class="topbar-right">
        <nav class="nav-tabs">
          <button class="nav-btn active" data-tab="dashboard">Dashboard</button>
          <button class="nav-btn" data-tab="settings">Settings</button>
        </nav>
        <button class="ai-btn" id="ask-toggle" aria-label="Ask" title="Ask">${SPARKLE}</button>
      </div>
    </header>
    <div class="shell">
      <main class="container" id="main-view"></main>
      <aside class="ask-panel" id="ask-panel"></aside>
    </div>
  `;

  const mainView = document.getElementById("main-view") as HTMLElement;
  const dash = new DashboardView(mainView, health, tooltip);
  const ask = new AskPanel(document.getElementById("ask-panel") as HTMLElement);
  ask.mount();
  document.getElementById("ask-toggle")?.addEventListener("click", () => ask.setOpen(!ask.isOpen()));

  const gaps = new GapPrompts(() => void dash.load());
  await dash.mount();
  gaps.start();

  app.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      app.querySelectorAll(".nav-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      if (btn.getAttribute("data-tab") === "settings") {
        void mountSettings(mainView);
      } else {
        void dash.mount().then(() => gaps.render());
      }
    });
  });
}

void bootstrap();
