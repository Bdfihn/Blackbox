import "./style.css";
import { fetchHealth } from "./api";
import { AskView } from "./components/AskView";
import { DashboardView } from "./components/Dashboard";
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
      <nav class="nav-tabs">
        <button class="nav-btn active" data-tab="dashboard">Dashboard</button>
        <button class="nav-btn" data-tab="ask">Ask</button>
        <button class="nav-btn" data-tab="settings">Settings</button>
      </nav>
    </header>
    <main class="container" id="main-view"></main>
  `;

  const mainView = document.getElementById("main-view") as HTMLElement;
  const dash = new DashboardView(mainView, health, tooltip);
  const ask = new AskView(mainView);

  await dash.mount();

  app.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      app.querySelectorAll(".nav-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const tab = btn.getAttribute("data-tab");
      if (tab === "ask") {
        ask.mount();
      } else if (tab === "settings") {
        void mountSettings(mainView);
      } else {
        void dash.mount();
      }
    });
  });
}

void bootstrap();
