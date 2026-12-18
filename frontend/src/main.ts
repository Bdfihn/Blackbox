import "./style.css";
import { fetchHealth } from "./api";
import { AskView } from "./components/AskView";
import { mountOverview } from "./components/OverviewView";
import { mountSleepView } from "./components/SleepView";
import { mountSubject } from "./components/SubjectView";
import { mountTimeline } from "./components/TimelineView";
import { RangeState } from "./range";
import type { HealthInfo } from "./types";

const TABS = [
  ["overview", "Overview"],
  ["timeline", "Timeline"],
  ["sleep", "Sleep"],
  ["ask", "Ask"],
] as const;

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
        ${TABS.map(([id, label]) => `<a class="nav-btn" data-tab="${id}" href="#/${id}">${label}</a>`).join("")}
      </nav>
    </header>
    <main class="container" id="main-view"></main>
  `;

  const mainView = document.getElementById("main-view") as HTMLElement;
  const range = new RangeState(health.today);
  const ask = new AskView(mainView);

  const route = () => {
    const [page, arg] = window.location.hash.replace(/^#\/?/, "").split("/");
    const current = page || "overview";
    app.querySelectorAll<HTMLElement>(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === current));
    tooltip.style.display = "none";
    if (current === "timeline") void mountTimeline(mainView, health, range, tooltip);
    else if (current === "sleep") void mountSleepView(mainView, range);
    else if (current === "subject" && arg) void mountSubject(mainView, health, range, Number(arg));
    else if (current === "ask") ask.mount();
    else void mountOverview(mainView, range);
  };

  range.onChange(route);
  window.addEventListener("hashchange", route);
  route();
}

void bootstrap();
