import test from "node:test";
import assert from "node:assert/strict";
import { assess, update } from "../web/recovery-model.mjs";

const at = (hour, minute = 0, day = 31) => new Date(2026, 11, day, hour, minute);
const noon = at(12);
const choose = (state, type, value) => update(state, { type, value }, noon).state;
const tick = (state, index, now = noon) => update(state, { type: "step", index }, now).state;
const complete = (state, now) => [0, 1, 2].reduce((s, i) => tick(s, i, now), state);

test("低精力或连续工作满两小时独立触发过载，短休按自评区分", () => {
  const initial = assess(null, noon);
  assert.equal(initial.plan.minutes, 5);
  const fresh = choose(initial.state, "energy", "high");
  assert.equal(assess(fresh, noon).plan.minutes, 2);
  assert.equal(assess(choose(fresh, "work", "60"), noon).plan.minutes, 5);
  assert.equal(assess(choose(fresh, "work", "120"), noon).plan.minutes, 15);
  assert.equal(choose(fresh, "energy", "low").kind, "overload");
});

test("切换方案清掉旧清单，未勾完或取消勾选都不能开始", () => {
  const state = tick(assess(null, noon).state, 0);
  const changed = choose(state, "energy", "low");
  assert.deepEqual(changed.checked, [false, false, false]);
  assert.equal(update(changed, { type: "start" }, noon).state.started, null);
  const ready = complete(changed, noon);
  assert.equal(assess(ready, noon).ready, true);
  assert.equal(update(tick(ready, 1), { type: "start" }, noon).state.started, null);
});

test("刷新后按起始时间计算剩余秒数，倒计时不能跳过，到点可重新评估", () => {
  const ready = complete(assess(null, noon).state, noon);
  const timed = update(ready, { type: "start" }, noon);
  assert.equal(timed.remaining, 300);
  const saved = JSON.parse(JSON.stringify(timed.state));
  const later = new Date(noon.getTime() + 50050);
  assert.equal(assess(saved, later).remaining, 250);
  assert.deepEqual(update(saved, { type: "restart" }, later).state, saved);
  assert.deepEqual(tick(saved, 1, later), saved);
  assert.equal(assess(saved, at(12, 5)).remaining, 0);
  assert.deepEqual(update(saved, { type: "restart" }, at(12, 5)), assess(null, noon));
});

test("23 点打断日间休息并拒绝上一套清单的操作，夜间优先于过载", () => {
  const overload = choose(assess(null, noon).state, "energy", "low");
  const ready = complete(overload, at(22, 59));
  const active = update(ready, { type: "start" }, at(22, 59));
  assert.equal(active.remaining, 900);
  const night = assess(active.state, at(23));
  assert.equal(night.state.kind, "night");
  assert.equal(night.state.started, null);
  assert.equal(night.ready, false);
  assert.deepEqual(tick(ready, 0, at(23)), night.state);
  assert.deepEqual(update(ready, {type: "start"}, at(23)), night);
});

test("跨年午夜保持收工保护，次日 06:00 重置", () => {
  const ready = complete(assess(null, at(23)).state, at(23));
  const closed = update(ready, { type: "start" }, at(23));
  assert.equal(closed.state.started, at(23).getTime());
  assert.deepEqual(update(closed.state, { type: "restart" }, at(0, 0, 32)), closed);
  assert.deepEqual(assess(closed.state, at(5, 59, 32)), closed);
  const morning = at(6, 0, 32);
  assert.deepEqual(assess(closed.state, morning), assess(null, morning));
});

test("损坏的存储值、未来时间及过期的计时不能锁死界面", () => {
  const initial = assess(null, noon);
  const corrupt = { ...initial.state, energy: "bad", work: "60min", checked: ["yes", 1, null], started: 1 };
  assert.deepEqual(assess(corrupt, noon), initial);
  const ready = complete(initial.state, noon);
  for (const started of [at(13).getTime(), at(10, 0, 30).getTime(), NaN]) {
    assert.equal(assess({ ...ready, started }, noon).state.started, null);
  }
});

test("通知延迟时，不同窗口勾选合并，同一勾选不被反转", () => {
  const shown = assess(null, noon).state;
  const latest = tick(shown, 0, noon);
  const click = index => update(latest, { type: "step", index }, noon, shown).state.checked;
  assert.deepEqual(click(1), [true, true, false]);
  assert.deepEqual(click(0), [true, false, false]);
});

test("过期窗口不能勾选已更换的清单或覆盖另一窗口启动的计时", () => {
  const shown = assess(null, noon).state;
  const other = choose(shown, "energy", "low");
  assert.deepEqual(update(other, { type: "step", index: 0 }, noon, shown).state, other);
  const timed = update(complete(shown, noon), { type: "start" }, noon).state;
  assert.deepEqual(update(timed, { type: "step", index: 0 }, noon, shown).state, timed);
});
