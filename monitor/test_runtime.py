import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "monitor"))
sys.path.insert(0, str(ROOT / "web"))

import build_status
import check
import digest
import refresh
from x_profile import ProfileFetchError


class RuntimeRegressionTests(unittest.TestCase):
    def test_check_edit_downgrade_suppressed_and_upgrade_emitted(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            watchlist = tmp_path / "watchlist.json"
            state_path = tmp_path / "state.json"
            events_path = tmp_path / "events.jsonl"
            latest_path = tmp_path / "latest.json"
            watchlist.write_text(
                json.dumps({"accounts": [{"username": "OpenAI", "name": "OpenAI", "org": "OpenAI", "role": "official"}]}),
                encoding="utf-8",
            )
            state_path.write_text(
                json.dumps(
                    {
                        "seen": {
                            "1": {"username": "OpenAI", "text": "Reset usage limits now", "level": "alert"},
                            "2": {"username": "OpenAI", "text": "A gift is coming", "level": "watch"},
                            "3": {"username": "OpenAI", "text": "Updated pricing", "level": "info"},
                        }
                    }
                ),
                encoding="utf-8",
            )
            posts = [
                {"id": "1", "text": "Reset soon for everyone", "created_at": "2026-12-20T00:00:00+00:00"},  # alert -> watch (suppress)
                {"id": "2", "text": "Reset usage limits now!", "created_at": "2026-12-20T01:00:00+00:00"},  # watch -> alert (emit)
                {"id": "3", "text": "Updated pricing tiers", "created_at": "2026-12-20T02:00:00+00:00"},  # info -> info (suppress)
            ]
            with (
                patch.object(check, "WATCHLIST_PATH", watchlist),
                patch.object(check, "STATE_PATH", state_path),
                patch.object(check, "EVENTS_PATH", events_path),
                patch.object(check, "LATEST_PATH", latest_path),
                patch.object(check, "fetch_original_posts", return_value=posts),
            ):
                report = check.run_check()
            self.assertEqual([item["id"] for item in report["new_alerts"]], ["2"])
            self.assertEqual(report["new_watches"], [])
            self.assertEqual(report["new_info"], [])
            self.assertEqual(len(events_path.read_text(encoding="utf-8").splitlines()), 1)
            saved_state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(saved_state["seen"]["1"]["level"], "watch")

    def test_digest_uses_consistent_clock_and_z_suffix(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            events_path = tmp_path / "events.jsonl"
            offers_path = tmp_path / "open-offers.json"
            events_path.write_text(
                "\n".join(
                    [
                        json.dumps({"id": "recent", "created_at": "2026-12-24T12:00:00Z"}),
                        json.dumps({"id": "old", "created_at": "2026-12-20T12:00:00Z"}),
                        json.dumps({"id": "bad", "created_at": "not-a-date"}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            offers_path.write_text(
                json.dumps(
                    [
                        {"id": "expired", "expires_at": "2026-12-10T22:00:00Z"},
                        {"id": "active", "expires_at": "2026-12-31T08:00:00Z"},
                        {"id": "undated"},
                    ]
                ),
                encoding="utf-8",
            )
            now = datetime(2026, 12, 24, 18, 0, tzinfo=timezone.utc)
            with patch.object(digest, "EVENTS_PATH", events_path), patch.object(digest, "OFFERS_PATH", offers_path):
                events = digest.load_events(24, now=now)
                offers = digest.load_open_offers(now)
            self.assertEqual([e["id"] for e in events], ["recent"])
            self.assertEqual([o["id"] for o in offers], ["active", "undated"])

    def test_build_status_filters_expired_offers_dynamic_summary_and_case_insensitive(self):
        now = datetime(2026, 12, 24, 18, 0, tzinfo=timezone.utc)
        offers = build_status.filter_active_offers(
            [
                {"id": "expired", "expires_at": "2026-12-10T22:00:00+00:00"},
                {"id": "active", "expires_at": "2026-12-31T08:00:00Z"},
            ],
            now,
        )
        self.assertEqual([o["id"] for o in offers], ["active"])
        payload = {
            "offers": [{"id": "o1", "username": "claudedevs", "title": "Full reset", "due": "12月31日前", "due_en": "By Dec 31", "product": "Claude"}],
            "signals": [{"id": "s1", "username": "openai", "quoted": {"username": "OPENai"}}],
        }
        build_status.add_overview(payload, [], now=now)
        self.assertEqual(payload["offers"][0]["model"], "claude")
        self.assertEqual(payload["signals"][0]["model"], "codex")
        claude = next(m for m in payload["models"] if m["id"] == "claude")
        codex = next(m for m in payload["models"] if m["id"] == "codex")
        self.assertNotIn("12月10日", claude["summary"])
        self.assertIn("12月31日前", claude["summary"])
        self.assertNotIn("11月30日", codex["summary"])

    def test_build_status_even_median_and_forecast(self):
        self.assertEqual(build_status._median_days([2, 10]), 6)
        self.assertEqual(build_status._median_days([3, 5, 20]), 5)
        skewed_fc = build_status.forecast_for(["2026-12-01", "2026-12-03", "2026-12-13"], datetime(2026, 12, 15).date())
        self.assertEqual(skewed_fc["median"], 6)
        self.assertTrue(skewed_fc["skewed"])
        self.assertEqual(skewed_fc["calm_on"], "2026-12-23")
        self.assertEqual(skewed_fc["mark_on"], "2026-12-23")
        even_fc = build_status.forecast_for(["2026-12-01", "2026-12-05", "2026-12-15"], datetime(2026, 12, 16).date())
        self.assertEqual(even_fc["median"], 7)
        self.assertFalse(even_fc["skewed"])
        self.assertEqual(even_fc["next_on"], "2026-12-22")
        self.assertEqual(even_fc["mark_on"], "2026-12-22")
        self.assertFalse(even_fc["overdue"])

    def test_build_status_summary_when_signup_closed_but_perk_active(self):
        now = datetime(2026, 12, 24, 18, 0, tzinfo=timezone.utc)
        payload = {
            "offers": [
                {
                    "id": "o2",
                    "username": "thsottiaux",
                    "product": "ChatGPT Business",
                    "title": "新建工作区，用量翻倍到 12月31日",
                    "due": "11月30日前",
                    "due_at": "2026-11-30T23:59:00-08:00",
                    "ends_on": "2026-12-31",
                    "expires_at": "2026-12-31T08:00:00+00:00",
                }
            ],
            "signals": [],
        }
        build_status.add_overview(payload, [], now=now)
        codex = next(m for m in payload["models"] if m["id"] == "codex")
        self.assertIn("申请已于截止日结束", codex["summary"])
        self.assertNotIn("11月30日前", codex["summary"])

    def test_status_json_atomic_write_permissions_fsync_nan_and_interrupt_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            web_dir = Path(tmp)
            status_path = web_dir / "status.json"
            # Seed an existing status.json with overly restrictive 0600 permissions (regression for mkstemp 0600 bug)
            status_path.write_text('{"ok": true}\n', encoding="utf-8")
            os.chmod(status_path, 0o600)

            fsync_calls: list[int] = []
            real_fsync = os.fsync

            def tracked_fsync(fd: int) -> None:
                fsync_calls.append(fd)
                real_fsync(fd)

            with patch("build_status.os.fsync", side_effect=tracked_fsync):
                build_status._atomic_write_json(status_path, {"checked_at": "2026-12-25T00:00:00Z", "ok": 1}, mode=0o644)

            self.assertGreaterEqual(len(fsync_calls), 1)
            self.assertEqual(stat.S_IMODE(status_path.stat().st_mode), 0o644)
            self.assertEqual(json.loads(status_path.read_text(encoding="utf-8"))["ok"], 1)
            self.assertEqual(list(web_dir.glob(".*.tmp")), [])

            # Invalid JSON token (NaN / Infinity) must fail BEFORE creating temp files or clobbering status.json
            before = status_path.read_text(encoding="utf-8")
            with self.assertRaises(ValueError):
                build_status._atomic_write_json(status_path, {"bad": float("nan")})
            self.assertEqual(status_path.read_text(encoding="utf-8"), before)
            self.assertEqual(list(web_dir.glob(".*.tmp")), [])

            # BaseException (KeyboardInterrupt) mid-write must preserve old status.json and unlink .tmp
            with patch("build_status.os.replace", side_effect=KeyboardInterrupt("simulated SIGINT")):
                with self.assertRaises(KeyboardInterrupt):
                    build_status._atomic_write_json(status_path, {"ok": 2})
            self.assertEqual(status_path.read_text(encoding="utf-8"), before)
            self.assertEqual(list(web_dir.glob(".*.tmp")), [])

    def test_corrupt_jsonl_and_malformed_dates_do_not_crash_pipeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            events_path = tmp_path / "events.jsonl"
            offers_path = tmp_path / "open-offers.json"
            events_path.write_text(
                "\n".join(
                    [
                        json.dumps({"id": "ok1", "username": "thsottiaux", "level": "alert", "created_at": "2026-12-24T12:00:00Z"}),
                        '{"id": "truncated_crash_line", "text": "unterminated',
                        "[1, 2, 3]",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            offers_path.write_text("[]", encoding="utf-8")
            loaded = build_status.load_events(events_path)
            self.assertEqual([e["id"] for e in loaded], ["ok1"])

            now = datetime(2026, 12, 24, 18, 0, tzinfo=timezone.utc)
            with patch.object(digest, "EVENTS_PATH", events_path), patch.object(digest, "OFFERS_PATH", offers_path):
                digest_events = digest.load_events(36, now=now)
            self.assertEqual([e["id"] for e in digest_events], ["ok1"])

            # Malformed offer dates ("TBD", invalid ends_on) must not poison calendar.marks or crash add_overview
            payload = {
                "offers": [
                    {
                        "id": "bad-dates",
                        "username": "thsottiaux",
                        "title": "Perk",
                        "due_on": "TBD",
                        "due_at": "2026-11-30T23:59:00-08:00",
                        "ends_on": "invalid-date",
                        "expires_at": "not-an-iso-date",
                    }
                ],
                "signals": loaded,
            }
            build_status.add_overview(payload, loaded, now=now)
            for day_key in payload["calendar"]["marks"]:
                self.assertRegex(day_key, r"^\d{4}-\d{2}-\d{2}$")

    def test_avatar_download_validates_username_and_image_magic_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            web_dir = Path(tmp)
            avatars_dir = web_dir / "avatars"
            avatars_dir.mkdir()
            existing = avatars_dir / "thsottiaux.png"
            valid_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
            existing.write_bytes(valid_png)

            with patch.object(build_status, "WEB", web_dir), patch("build_status.urllib.request.urlopen") as mocked:
                for unsafe_user in ("../evil", "bad/user", "user?x=1", ""):
                    self.assertIsNone(build_status.download_avatar(unsafe_user))
                    self.assertIsNone(build_status.existing_avatar(unsafe_user))
                mocked.assert_not_called()

            class FakeResp:
                def __init__(self, body: bytes):
                    self._body = body

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self) -> bytes:
                    return self._body

            profile_html = b'<img src="https://pbs.twimg.com/profile_images/1/abc_400x400.png">'
            # HTML error page returned for image URL must NOT clobber existing cached PNG
            with (
                patch.object(build_status, "WEB", web_dir),
                patch.object(build_status, "_avatar_candidates_from_fxtwitter", return_value=[]),
                patch(
                    "build_status.urllib.request.urlopen",
                    side_effect=[FakeResp(profile_html), FakeResp(b"<html>Error</html>")],
                ),
            ):
                self.assertIsNone(build_status.download_avatar("thsottiaux"))
            self.assertEqual(existing.read_bytes(), valid_png)

            # Valid PNG bytes via HTML fallback atomically replace target with 0644 mode
            new_png = b"\x89PNG\r\n\x1a\n" + b"\x01" * 20
            with (
                patch.object(build_status, "WEB", web_dir),
                patch.object(build_status, "_avatar_candidates_from_fxtwitter", return_value=[]),
                patch(
                    "build_status.urllib.request.urlopen",
                    side_effect=[FakeResp(profile_html), FakeResp(new_png)],
                ),
            ):
                rel = build_status.download_avatar("thsottiaux")
            self.assertEqual(rel, "avatars/thsottiaux.png")
            self.assertEqual(existing.read_bytes(), new_png)
            self.assertEqual(stat.S_IMODE(existing.stat().st_mode), 0o644)

            # FxTwitter profile endpoint upgrades _200x200 to _400x400 before falling back
            fx_json = json.dumps(
                {"user": {"avatar_url": "https://pbs.twimg.com/profile_images/2/def_200x200.png"}}
            ).encode("utf-8")
            fx_png = b"\x89PNG\r\n\x1a\n" + b"\x02" * 20
            with (
                patch.object(build_status, "WEB", web_dir),
                patch(
                    "build_status.urllib.request.urlopen",
                    side_effect=[FakeResp(fx_json), FakeResp(fx_png)],
                ) as fx_mock,
            ):
                rel_fx = build_status.download_avatar("thsottiaux")
            self.assertEqual(rel_fx, "avatars/thsottiaux.png")
            self.assertEqual(existing.read_bytes(), fx_png)
            self.assertIn("_400x400.png", fx_mock.call_args_list[1].args[0].full_url)

    def test_frontend_index_html_ui_invariants_in_node(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node runtime not installed")

        html_text = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        scripts = re.findall(r"<script>([\s\S]*?)</script>", html_text)
        self.assertEqual(len(scripts), 2)
        main_script = scripts[1]
        status_json_path = ROOT / "web" / "status.json"

        harness = r"""
const fs = require("fs");
const vm = require("vm");

const scriptCode = fs.readFileSync(process.env.MAIN_SCRIPT_FILE, "utf8");
const realStatus = JSON.parse(fs.readFileSync(process.env.STATUS_JSON_FILE, "utf8"));

function makeMiniDOM(fetchImpl) {
  const byId = new Map();
  class Node {
    constructor(tag) {
      this.tagName = String(tag).toUpperCase();
      this.className = "";
      this.id = "";
      this.hidden = false;
      this.dataset = {};
      this.attributes = {};
      this.children = [];
      this.parentNode = null;
      this.listeners = {};
      this._text = "";
      this.innerHTML = "";
      this.href = "";
      this.src = "";
      this.alt = "";
      this.type = "";
      this.value = "";
      this.title = "";
      this.tabIndex = 0;
      const self = this;
      this.classList = {
        add(...cls) {
          const set = new Set(self.className.split(/\s+/).filter(Boolean));
          cls.forEach((c) => set.add(c));
          self.className = [...set].join(" ");
        },
        toggle(c, force) {
          const set = new Set(self.className.split(/\s+/).filter(Boolean));
          const on = force === undefined ? !set.has(c) : Boolean(force);
          if (on) set.add(c); else set.delete(c);
          self.className = [...set].join(" ");
        },
        contains(c) {
          return self.className.split(/\s+/).filter(Boolean).includes(c);
        }
      };
    }
    get textContent() {
      if (this.children.length === 0) return this._text;
      return this._text + this.children.map((c) => c.textContent).join("");
    }
    set textContent(v) {
      this.children = [];
      this._text = v == null ? "" : String(v);
    }
    append(...nodes) {
      for (const n of nodes) {
        const child = typeof n === "string" ? new TextNode(n) : n;
        child.parentNode = this;
        this.children.push(child);
      }
    }
    replaceChildren(...nodes) {
      this.children = [];
      this._text = "";
      this.append(...nodes);
    }
    setAttribute(k, v) { this.attributes[k] = String(v); }
    getAttribute(k) { return this.attributes[k] ?? null; }
    addEventListener(type, fn) {
      (this.listeners[type] ||= []).push(fn);
    }
    dispatch(type, extra = {}) {
      let cur = this;
      const event = { type, target: this, preventDefault() {}, ...extra };
      while (cur) {
        for (const fn of (cur.listeners[type] || [])) fn(event);
        cur = cur.parentNode;
      }
    }
    click() { this.dispatch("click"); }
    focus() {}
    scrollIntoView() {}
    closest(sel) {
      let cur = this;
      while (cur) {
        if (matches(cur, sel)) return cur;
        cur = cur.parentNode;
      }
      return null;
    }
  }
  class TextNode {
    constructor(t) { this._text = String(t); }
    get textContent() { return this._text; }
  }
  function matches(node, sel) {
    if (!node || !node.tagName) return false;
    if (sel.startsWith("#")) return node.id === sel.slice(1);
    if (sel.startsWith(".")) return node.classList.contains(sel.slice(1));
    if (sel === "button") return node.tagName === "BUTTON";
    if (sel === "button.day") return node.tagName === "BUTTON" && node.classList.contains("day");
    const attrMatch = sel.match(/^button\[data-(cause|month)="([^"]+)"\]$/);
    if (attrMatch) return node.tagName === "BUTTON" && node.dataset[attrMatch[1]] === attrMatch[2];
    return false;
  }
  function walk(root, fn) {
    fn(root);
    for (const c of (root.children || [])) walk(c, fn);
  }
  const root = new Node("main");
  const ids = [
    "title", "board-name", "theme", "lang", "checked", "fresh",
    "overview-section", "overview-label", "models",
    "cal-block", "months", "causes", "cal", "day-detail", "legend", "note",
    "usable-section", "usable-label", "now",
    "done-section", "done-label", "done",
    "early-section", "early-label", "early", "accounts"
  ];
  for (const id of ids) {
    const n = new Node("div");
    n.id = id;
    byId.set(id, n);
    root.append(n);
  }
  const store = new Map();
  const document = {
    title: "",
    documentElement: { lang: "zh-CN", dataset: {} },
    createElement: (tag) => new Node(tag),
    createTextNode: (txt) => new TextNode(txt),
    querySelector(sel) {
      if (sel.startsWith("#causes ")) {
        const sub = sel.slice("#causes ".length);
        let hit = null;
        walk(byId.get("causes"), (n) => { if (!hit && matches(n, sub)) hit = n; });
        return hit;
      }
      if (sel.startsWith("#months ")) {
        const sub = sel.slice("#months ".length);
        let hit = null;
        walk(byId.get("months"), (n) => { if (!hit && matches(n, sub)) hit = n; });
        return hit;
      }
      if (sel.startsWith("#")) return byId.get(sel.slice(1)) || null;
      let hit = null;
      walk(root, (n) => { if (!hit && matches(n, sel)) hit = n; });
      return hit;
    },
    querySelectorAll(sel) {
      const out = [];
      if (sel === "#cal button.day") {
        walk(byId.get("cal"), (n) => { if (matches(n, "button.day")) out.push(n); });
        return out;
      }
      walk(root, (n) => { if (matches(n, sel)) out.push(n); });
      return out;
    }
  };
  const localStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v))
  };
  const ctx = vm.createContext({
    document, localStorage, fetch: fetchImpl, URL, Intl, Date, Number, Set, Map, Array, JSON, Math, String, Boolean, console
  });
  vm.runInContext(scriptCode, ctx);
  return { ctx, byId, store, document };
}

(async () => {
  // Scenario 1: Happy path with real web/status.json
  const okDom = makeMiniDOM(async () => ({ ok: true, status: 200, json: async () => realStatus }));
  await new Promise((r) => setTimeout(r, 20));

  // Verify safeUrl & sourceLabel invariants
  if (okDom.ctx.safeUrl("javascript:alert(1)") !== "") throw new Error("XSS url not blocked");
  if (okDom.ctx.safeUrl("avatars/../status.json") !== "") throw new Error("avatar path traversal not blocked");
  if (okDom.ctx.sourceLabel("https://x.com/thsottiaux/status/123") !== "原帖") throw new Error("X status should be 原帖");
  if (okDom.ctx.sourceLabel("https://x.com/thsottiaux") !== "X 主页") throw new Error("X profile should be X 主页");
  if (okDom.ctx.sourceLabel("https://www.agyresets.com/") !== "agyresets.com") throw new Error("3rd party domain label wrong");

  // Verify closed-signup active perk lead card shows 生效中 & detail rather than stale 去新建
  const nowText = okDom.byId.get("now").textContent;
  if (!nowText.includes("生效中") || !nowText.includes("申请已截止")) {
    throw new Error("closed-signup active offer did not render closed-signup state: " + nowText);
  }
  if (nowText.includes("去新建")) {
    throw new Error("stale 去新建 CTA still rendered after due_at passed");
  }

  // Verify cause filter never allows deselecting all 3 causes down to 0
  const causeButtons = () => okDom.byId.get("causes").children;
  causeButtons()[0].click();
  causeButtons()[1].click();
  causeButtons()[2].click(); // 3rd click on last active cause must be ignored
  const savedCauses = JSON.parse(okDom.store.get("board-causes"));
  if (!Array.isArray(savedCauses) || savedCauses.length < 1) {
    throw new Error("causes allowed empty selection: " + JSON.stringify(savedCauses));
  }

  // Scenario 2: Fetch failure / empty state + language switch still updates chrome & empty text
  const failDom = makeMiniDOM(async () => ({ ok: false, status: 500, json: async () => ({}) }));
  await new Promise((r) => setTimeout(r, 20));
  if (failDom.byId.get("checked").textContent !== "没有数据") {
    throw new Error("expected zh empty message, got: " + failDom.byId.get("checked").textContent);
  }
  if (!failDom.byId.get("overview-section").hidden || !failDom.byId.get("usable-section").hidden) {
    throw new Error("empty sections should be hidden on load failure");
  }
  failDom.byId.get("lang").click();
  if (failDom.byId.get("checked").textContent !== "No data" || failDom.byId.get("board-name").textContent !== "reset board") {
    throw new Error("language toggle failed in error state: " + failDom.byId.get("checked").textContent);
  }
  console.log("FRONTEND_INVARIANTS_OK");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        with tempfile.TemporaryDirectory() as tmp:
            script_file = Path(tmp) / "index_script.js"
            harness_file = Path(tmp) / "harness.js"
            script_file.write_text(main_script, encoding="utf-8")
            harness_file.write_text(harness, encoding="utf-8")
            env = {
                **os.environ,
                "MAIN_SCRIPT_FILE": str(script_file),
                "STATUS_JSON_FILE": str(status_json_path),
            }
            proc = subprocess.run([node_bin, "--check", str(script_file)], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            run_proc = subprocess.run([node_bin, str(harness_file)], env=env, capture_output=True, text=True, check=False)
            self.assertEqual(run_proc.returncode, 0, run_proc.stderr or run_proc.stdout)
            self.assertIn("FRONTEND_INVARIANTS_OK", run_proc.stdout)

    def test_check_all_failed_preserves_last_success_at(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            watchlist = tmp_path / "watchlist.json"
            state_path = tmp_path / "state.json"
            events_path = tmp_path / "events.jsonl"
            latest_path = tmp_path / "latest.json"
            watchlist.write_text(
                json.dumps({"accounts": [{"username": "OpenAI", "name": "OpenAI", "org": "OpenAI", "role": "official"}]}),
                encoding="utf-8",
            )
            previous_ts = "2026-12-24T00:00:00+00:00"
            state_path.write_text(
                json.dumps({"seen": {}, "last_check_at": previous_ts, "last_success_at": previous_ts}),
                encoding="utf-8",
            )
            with (
                patch.object(check, "WATCHLIST_PATH", watchlist),
                patch.object(check, "STATE_PATH", state_path),
                patch.object(check, "EVENTS_PATH", events_path),
                patch.object(check, "LATEST_PATH", latest_path),
                patch.object(check, "fetch_original_posts", side_effect=ProfileFetchError("network down")),
            ):
                report = check.run_check()
            self.assertTrue(report["all_failed"])
            self.assertEqual(report["checked_at"], previous_ts)
            self.assertEqual(report["last_success_at"], previous_ts)
            self.assertTrue(report["attempted_at"])
            saved_state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(saved_state["last_check_at"], previous_ts)
            self.assertEqual(saved_state["last_success_at"], previous_ts)
            self.assertEqual(len(saved_state["last_errors"]), 1)

    def test_build_status_dynamic_span_note_and_ends_title(self):
        now = datetime(2026, 12, 25, 15, 0, tzinfo=timezone.utc)
        payload = {
            "offers": [
                {
                    "id": "holiday",
                    "username": "ClaudeDevs",
                    "product": "Claude",
                    "title": "Holiday 2x",
                    "due_on": "TBD",
                    "expires_at": "2027-01-04T00:00:00+00:00",
                },
                {
                    "id": "split-window",
                    "username": "thsottiaux",
                    "product": "ChatGPT Business",
                    "title": "Business Promo",
                    "due_on": "2026-11-30",
                    "ends_on": "2027-01-03",
                    "ends_at": "2027-01-03T16:00:00-08:00",
                    "ends_title": "Claude 圣诞最高 2 倍用量用到这天",
                    "ends_title_en": "Claude holiday up to 2x usage runs through this day",
                    "expires_at": "2027-01-04T00:00:00+00:00",
                },
            ],
            "signals": [],
        }
        build_status.add_overview(payload, [], now=now)
        self.assertIn(payload["history_from"], payload["calendar"]["span_note"])
        self.assertIn(payload["history_to"], payload["calendar"]["span_note"])
        self.assertNotIn("近三个月", payload["calendar"]["span_note"])
        jan3_events = payload["calendar"]["marks"]["2027-01-03"]["events"]
        titles = [e["title"] for e in jan3_events]
        titles_en = [e["title_en"] for e in jan3_events]
        # Malformed due_on="TBD" fell back cleanly to expires_at PT date (2027-01-03)
        self.assertIn("Holiday 2x", titles)
        # Separate ends_on uses explicit ends_title/ends_title_en instead of hardcoded double-usage text
        self.assertIn("Claude 圣诞最高 2 倍用量用到这天", titles)
        self.assertIn("Claude holiday up to 2x usage runs through this day", titles_en)

    def test_refresh_validate_data_catches_errors_and_warnings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "monitor").mkdir()
            (root / "data").mkdir()
            (root / "web").mkdir()
            (root / "monitor" / "watchlist.json").write_text(
                json.dumps({"accounts": [{"username": "thsottiaux", "role": "operator"}]}), encoding="utf-8"
            )
            (root / "data" / "history.json").write_text(
                json.dumps(
                    {
                        "from": "2026-12-01",
                        "to": "2026-12-10",
                        "events": [
                            {"date": "2026-12-15", "model": "codex", "kind": "reset", "cause": "gift", "title": "OOB"}
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (root / "data" / "open-offers.json").write_text(
                json.dumps(
                    [
                        {
                            "id": "old",
                            "expires_at": "2026-12-10T00:00:00Z",
                            "ends_at": "2026-12-11T00:00:00Z",
                        }
                    ]
                ),
                encoding="utf-8",
            )
            (root / "data" / "events.jsonl").write_text('{"id":"1"}\n{broken\n', encoding="utf-8")
            (root / "data" / "latest.json").write_text(
                json.dumps({"checked_at": "2026-12-20T00:00:00+00:00", "all_failed": True, "errors": [{"username": "x"}]}),
                encoding="utf-8",
            )
            (root / "data" / "state.json").write_text(json.dumps({"seen": {}}), encoding="utf-8")
            (root / "web" / "status.json").write_text(
                json.dumps({"checked_at": "2026-12-19T00:00:00+00:00"}), encoding="utf-8"
            )
            now = datetime(2026, 12, 25, 15, 0, tzinfo=timezone.utc)
            res = refresh.validate_data(root=root, now=now, max_age_hours=48, history_lag_days=7)
            self.assertFalse(res["ok"])
            joined_err = "\n".join(res["errors"])
            joined_warn = "\n".join(res["warnings"])
            self.assertIn("outside window", joined_err)
            self.assertIn("events.jsonl line 2", joined_err)
            self.assertIn("all_failed=true", joined_err)
            self.assertIn("behind PT today", joined_warn)
            self.assertIn("is expired", joined_warn)
            self.assertIn("differs from ends_at", joined_warn)
            self.assertIn("is stale", joined_warn)
            self.assertIn("differs from data/latest.json", joined_warn)

    def test_frontend_cross_year_and_stale_banner(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node runtime not installed")
        html_text = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        main_script = re.findall(r"<script>([\s\S]*?)</script>", html_text)[1]
        js_check = r"""
const fs = require("fs");
const vm = require("vm");
const code = fs.readFileSync(process.env.MAIN_SCRIPT_FILE, "utf8");
const byId = new Map();
function makeNode(tag) {
  const n = {
    tagName: tag.toUpperCase(), className: "", id: "", hidden: false, dataset: {}, attributes: {}, children: [],
    _text: "", listeners: {},
    classList: { add(){}, toggle(){}, contains(){ return false; } },
    set textContent(v) { this.children = []; this._text = v == null ? "" : String(v); },
    get textContent() { return this._text + this.children.map((c) => c.textContent || "").join(""); },
    append(...xs) { this.children.push(...xs.map((x) => typeof x === "string" ? { textContent: x } : x)); },
    replaceChildren(...xs) { this.children = []; this._text = ""; this.append(...xs); },
    setAttribute(k, v) { this.attributes[k] = String(v); },
    addEventListener() {},
  };
  return n;
}
["title","board-name","theme","lang","checked","fresh","overview-section","overview-label","models","cal-block","months","causes","cal","day-detail","legend","note","usable-section","usable-label","now","done-section","done-label","done","early-section","early-label","early","accounts"].forEach((id) => {
  const n = makeNode("div"); n.id = id; byId.set(id, n);
});
const doc = {
  title: "", documentElement: { lang: "zh-CN", dataset: {} },
  createElement: makeNode, createTextNode: (t) => ({ textContent: String(t) }),
  querySelector: (s) => s.startsWith("#") ? (byId.get(s.slice(1)) || null) : null,
  querySelectorAll: () => [],
};
const staleData = {
  checked_at: "2026-12-01T00:00:00+00:00",
  all_failed: true,
  errors: [{ username: "thsottiaux", error: "down" }],
  offers: [], signals: [], models: [], accounts: [], calendar: { months: [], marks: {} }, icons: {}
};
const ctx = vm.createContext({
  document: doc, localStorage: { getItem: () => null, setItem() {} },
  fetch: async () => ({ ok: true, status: 200, json: async () => staleData }),
  URL, Intl, Date, Number, Set, Map, Array, JSON, Math, String, Boolean, console
});
vm.runInContext(code, ctx);
(async () => {
  await new Promise((r) => setTimeout(r, 20));
  const checked = byId.get("checked").textContent;
  if (!checked.includes("本轮抓取失败")) throw new Error("missing allFailed notice: " + checked);
  if (!checked.includes("48 小时")) throw new Error("missing stale notice: " + checked);
  if (!ctx.shortDay("2027-01-03").includes("2027")) throw new Error("missing cross-year in shortDay: " + ctx.shortDay("2027-01-03"));
  console.log("CROSS_YEAR_STALE_OK");
})().catch((e) => { console.error(e); process.exit(1); });
"""
        with tempfile.TemporaryDirectory() as tmp:
            sf = Path(tmp) / "s.js"
            hf = Path(tmp) / "h.js"
            sf.write_text(main_script, encoding="utf-8")
            hf.write_text(js_check, encoding="utf-8")
            proc = subprocess.run([node_bin, str(hf)], env={**os.environ, "MAIN_SCRIPT_FILE": str(sf)}, capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            self.assertIn("CROSS_YEAR_STALE_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
