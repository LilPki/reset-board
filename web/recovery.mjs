import { assess, update } from "./recovery-model.mjs";

const key = "reset-board:recovery:v1";
const byId = id => document.getElementById(id);
const choices = document.querySelectorAll("[data-energy], [data-work]");
const steps = [...document.querySelectorAll("[data-step]")];
const start = byId("start");
const pad = n => String(n).padStart(2, "0");
const clock = date => pad(date.getHours()) + ":" + pad(date.getMinutes());
let current;
let localOnly = false;

function read() {
  if (localOnly) return current;
  try {
    return JSON.parse(localStorage.getItem(key));
  } catch {
    return null;
  }
}

function reason({ state, remaining }) {
  if (state.started) {
    if (state.kind === "night") return "06:00 后可重新评估精力";
    return remaining ? "计时结束后，再评估一次精力" : "慢慢回来，重新评估精力";
  }
  if (state.kind === "night") return "夜间保护  23:00 – 06:00";
  if (state.energy === "low") return "精力见底，先不接新任务";
  if (state.work === "120") return "连续工作已满 2 小时";
  if (state.kind === "break") return "给自己留一段离屏时间";
  return "在下一个任务前歇一会儿";
}

function paint(result) {
  const { state, plan, ready, remaining } = result;
  const night = state.kind === "night";
  const locked = Boolean(state.started);
  const count = state.checked.filter(Boolean).length;
  const finished = locked && remaining === 0;
  document.body.dataset.kind = state.kind;
  document.body.classList.toggle("finished", finished);
  byId("label").textContent = locked ? (night ? "已收工" : remaining ? "休息中" : "计时结束") : plan.label;
  byId("title").textContent = !locked ? plan.title : night ? "明天见，晚安" : remaining ? "休息中" : "休息结束";
  byId("reason").textContent = reason(result);
  byId("arc").style.strokeDashoffset = 100 * (1 - count / steps.length);
  byId("heading").textContent = night ? "收工清单" : "恢复清单";
  byId("count").textContent = count + " / " + steps.length;
  for (const button of choices) {
    const type = button.hasAttribute("data-energy") ? "energy" : "work";
    button.setAttribute("aria-pressed", button.dataset[type] === state[type]);
    button.disabled = locked;
  }
  steps.forEach((button, i) => {
    button.textContent = plan.steps[i];
    button.setAttribute("aria-pressed", state.checked[i]);
    button.disabled = locked;
  });
  start.disabled = !ready || Boolean(remaining) || (night && locked);
  start.textContent = !locked ? plan.action : night ? "已收工  ·  " + clock(new Date(state.started)) : "重新评估";
}

function refresh(action) {
  const now = new Date();
  const source = read();
  const result = action ? update(source, action, now, current) : assess(source, now);
  const serialized = JSON.stringify(result.state);
  if (!localOnly && serialized !== JSON.stringify(source)) {
    try {
      localStorage.setItem(key, serialized);
    } catch {
      localOnly = true;
      byId("storage").textContent = "无法保存，仅本页有效";
    }
  }
  if (serialized !== JSON.stringify(current)) {
    current = result.state;
    paint(result);
  } else if (current.started && !result.remaining && !document.body.classList.contains("finished")) {
    paint(result);
  }
  if (result.remaining) {
    start.textContent = "休息剩余  " + pad(Math.floor(result.remaining / 60)) + ":" + pad(result.remaining % 60);
  }
  if (byId("clock").textContent !== clock(now)) byId("clock").textContent = clock(now);
}

for (const button of choices) {
  const type = button.hasAttribute("data-energy") ? "energy" : "work";
  button.addEventListener("click", () => refresh({ type, value: button.dataset[type] }));
}
steps.forEach((button, index) => button.addEventListener("click", () => refresh({ type: "step", index })));
start.addEventListener("click", () => refresh({ type: current.started ? "restart" : "start" }));
window.addEventListener("storage", event => {
  if (event.key === key || event.key === null) refresh();
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) refresh();
});
refresh();
setInterval(() => refresh(), 1000);
