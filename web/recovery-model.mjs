const protocols = {
  night: {
    title: "今晚到此为止", label: "防熬夜熔断", minutes: 0,
    steps: ["保存进度，关掉工作窗口", "写下明早的第一件事", "开启勿扰，把手机放远"],
    action: "确认收工",
  },
  overload: {
    title: "先停 15 分钟", label: "过载熔断", minutes: 15,
    steps: ["保存进度，暂停接收新任务", "写下回来后的第一步", "离开座位，放下屏幕"],
    action: "开始休息 15 分钟",
  },
  break: {
    title: "休息 5 分钟", label: "精力恢复", minutes: 5,
    steps: ["记下当前进度", "把消息切到静音", "起身接一杯水"],
    action: "开始休息 5 分钟",
  },
  pause: {
    title: "放松 2 分钟", label: "短暂休息", minutes: 2,
    steps: ["暂停手头的任务", "松开鼠标，放下手机", "把目光移到窗外"],
    action: "开始放松 2 分钟",
  },
};

// Midnight belongs to the same shutdown. Use local calendar dates, including on DST changes.
function cycle(now) {
  const date = new Date(now);
  if (date.getHours() < 6) date.setDate(date.getDate() - 1);
  return [date.getFullYear(), date.getMonth() + 1, date.getDate()].join("-");
}

function mode(energy, work, now) {
  if (now.getHours() >= 23 || now.getHours() < 6) return "night";
  if (energy === "low" || work === "120") return "overload";
  if (energy === "mid" || work === "60") return "break";
  return "pause";
}

// Both storage and user actions pass through the same protocol / expiry checks.
export function assess(saved, now) {
  const day = cycle(now);
  const prior = saved?.day === day ? saved : {};
  const energy = ["low", "mid", "high"].includes(prior.energy) ? prior.energy : "mid";
  const work = ["0", "60", "120"].includes(prior.work) ? prior.work : "0";
  const kind = mode(energy, work, now);
  const plan = protocols[kind];
  const checked = plan.steps.map((_, i) => kind === prior.kind && prior.checked?.[i] === true);
  const ready = checked.every(Boolean);
  const started = ready && Number.isSafeInteger(prior.started) && prior.started > 0
    && prior.started <= now.getTime() && cycle(prior.started) === day ? prior.started : null;
  const remaining = started ? Math.max(0, Math.ceil((started + plan.minutes * 60000 - now) / 1000)) : 0;
  const state = { day, energy, work, kind, checked, started };
  return { state, plan, ready, remaining };
}

export function update(saved, action, now, displayed = saved) {
  const { state, ready, remaining } = assess(saved, now);
  if (state.started) {
    if (action.type === "restart" && !remaining && state.kind !== "night") return assess(null, now);
    return assess(state, now);
  }
  // A background tab may still show the previous checklist when the user clicks.
  if (state.kind !== displayed?.kind || state.day !== displayed?.day) return assess(state, now);
  if (action.type === "energy" || action.type === "work") state[action.type] = action.value;
  if (action.type === "step" && Number.isInteger(action.index) && action.index in state.checked) {
    // Apply the intended check/uncheck, preserving other steps from the latest record.
    state.checked[action.index] = displayed.checked?.[action.index] !== true;
  }
  if (action.type === "start" && ready) state.started = now.getTime();
  return assess(state, now);
}
