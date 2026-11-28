"""Tests for airboss's renumbering and run registry. Run: python3 -m unittest -v test_airboss"""
import contextlib, importlib.machinery, importlib.util, io, json, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
loader = importlib.machinery.SourceFileLoader("airboss", str(HERE / "airboss"))
spec = importlib.util.spec_from_loader("airboss", loader)
ac = importlib.util.module_from_spec(spec)
loader.exec_module(ac)

M = "db/migration"
T = "src/test"


def git(repo, *args):
    subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, text=True)


def write(repo, rel, text=""):
    p = Path(repo, rel)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


class RenumberTest(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp()
        git(self.repo, "init", "-q", "-b", "dev")
        git(self.repo, "config", "user.email", "t@t"); git(self.repo, "config", "user.name", "t")
        for n in (1, 2, 69):
            write(self.repo, f"{M}/V{n}__base_{n}.sql")
        write(self.repo, f"{T}/BaseTest.java", 'Flyway.target("69")')
        git(self.repo, "add", "-A"); git(self.repo, "commit", "-qm", "base")
        git(self.repo, "branch", "base")
        git(self.repo, "checkout", "-qb", "feature")

    def commit(self):
        git(self.repo, "add", "-A"); git(self.repo, "commit", "-qm", "feature")

    def names(self):
        return sorted(os.listdir(Path(self.repo, M)), key=lambda n: int(n[1:].split("__")[0]))

    def test_collisions_move_above_base_and_keep_order(self):
        # Both sides have a V69 (the #217 case), plus a second migration of ours.
        write(self.repo, f"{M}/V69__ours_a.sql"); write(self.repo, f"{M}/V70__ours_b.sql")
        write(self.repo, f"{T}/OursTest.java", 'Flyway.target("69"); other target("2")')
        self.commit()
        mapping, base_max = ac.renumber(self.repo, "base", M, T)
        self.assertEqual(base_max, 69)
        self.assertEqual(mapping, {69: 70, 70: 71})
        self.assertIn("V70__ours_a.sql", self.names()); self.assertIn("V71__ours_b.sql", self.names())
        self.assertIn("V69__base_69.sql", self.names())
        # Our test follows our migration; the base's own test keeps pinning the base's V69.
        self.assertEqual(Path(self.repo, T, "OursTest.java").read_text(), 'Flyway.target("70"); other target("2")')
        self.assertEqual(Path(self.repo, T, "BaseTest.java").read_text(), 'Flyway.target("69")')

    def test_two_files_with_same_prefix_are_renamed_by_exact_name(self):
        # The #225 bug: after a merge, two files started with V73__.
        write(self.repo, f"{M}/V2__ours_dup.sql")
        self.commit()
        mapping, _ = ac.renumber(self.repo, "base", M, T)
        self.assertEqual(mapping, {2: 70})
        self.assertIn("V2__base_2.sql", self.names()); self.assertIn("V70__ours_dup.sql", self.names())

    def test_placeholder_numbers_are_compacted(self):
        # The #232 case: a V90 placeholder while the base is at V69 becomes V70, with no gap.
        write(self.repo, f"{M}/V90__ours.sql"); write(self.repo, f"{M}/V95__ours_b.sql")
        self.commit()
        mapping, _ = ac.renumber(self.repo, "base", M, T)
        self.assertEqual(mapping, {90: 70, 95: 71})
        self.assertIn("V70__ours.sql", self.names()); self.assertIn("V71__ours_b.sql", self.names())

    def test_already_next_free_is_left_alone(self):
        write(self.repo, f"{M}/V70__ours.sql")
        self.commit()
        mapping, _ = ac.renumber(self.repo, "base", M, T)
        self.assertEqual(mapping, {})
        self.assertIn("V70__ours.sql", self.names())

    def test_no_new_migrations(self):
        write(self.repo, "README", "x"); self.commit()
        self.assertEqual(ac.renumber(self.repo, "base", M, T)[0], {})


class RegistryTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        ac.HOME = Path(self.home); ac.RUNS = ac.HOME / "runs"

    def test_dead_pid_becomes_exited_and_agy_denial_is_flagged(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"]); p.wait()
        log = Path(self.home, "x.log")
        log.write_text('{"event":"result","result":{"status":"SUCCESS","denied_actions":[{"action":"command"}],"response":""}}\n')
        run = {"name": "x", "agent": "agy", "pid": p.pid, "log": str(log), "started": ac.now(), "status": "running"}
        ac.save(run)
        self.assertEqual(ac.refresh(ac.load("x"))["status"], "denied")

    def test_live_pid_stays_running(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
        try:
            ac.save({"name": "y", "agent": "codex", "pid": p.pid, "log": "/dev/null", "started": ac.now(), "status": "running"})
            self.assertEqual(ac.refresh(ac.load("y"))["status"], "running")
        finally:
            p.terminate(); p.wait()



class HomeTest(unittest.TestCase):
    def home_for(self, env=None, dirs=()):
        base = tempfile.mkdtemp()
        for d in dirs:
            os.makedirs(os.path.join(base, d))
        e = {k: v for k, v in os.environ.items() if k not in ("AIRBOSS_HOME", "AGENTCTL_HOME")}
        e.update(env or {}, HOME=base)
        out = subprocess.run([sys.executable, "-c", f"import importlib.machinery as m, importlib.util as u;"
                              f"l=m.SourceFileLoader('a', {str(HERE / 'airboss')!r});s=u.spec_from_loader('a', l);"
                              f"x=u.module_from_spec(s);l.exec_module(x);print(x.HOME)"],
                             env=e, capture_output=True, text=True, check=True).stdout.strip()
        return out.replace(base, "~")

    def test_new_install_uses_airboss_dir(self):
        self.assertEqual(self.home_for(), "~/.airboss")

    def test_existing_agentctl_setup_keeps_working(self):
        self.assertEqual(self.home_for(dirs=[".agentctl"]), "~/.agentctl")
        self.assertEqual(self.home_for(dirs=[".agentctl", ".airboss"]), "~/.airboss")

    def test_env_overrides_old_and_new(self):
        self.assertEqual(self.home_for({"AGENTCTL_HOME": "/x"}), "/x")
        self.assertEqual(self.home_for({"AIRBOSS_HOME": "/y", "AGENTCTL_HOME": "/x"}), "/y")



class LaunchTest(unittest.TestCase):
    def test_launch_records_and_finishes_with_a_dummy_agent(self):
        home = tempfile.mkdtemp()
        ac.HOME = Path(home); ac.RUNS = ac.HOME / "runs"
        Path(home, "config.json").write_text(json.dumps({"agents": {"dummy": {
            "cmd": [sys.executable, "-c", "import sys; print('brief was:', sys.stdin.read().strip())"],
            "stdin": "brief", "env": {}}}}))
        brief = Path(home, "brief.md"); brief.write_text("do the thing")
        work = tempfile.mkdtemp()
        args = type("A", (), dict(name="t1", agent="dummy", brief=str(brief), dir=work, model=None, effort=None,
                                  home=None, branch="feat/x", force=False))
        ac.cmd_launch(args)
        run = ac.load("t1")
        self.assertEqual((run["agent"], run["branch"], run["status"]), ("dummy", "feat/x", "running"))
        for _ in range(50):
            if ac.refresh(ac.load("t1"))["status"] != "running":
                break
            time.sleep(0.1)
        self.assertEqual(ac.load("t1")["status"], "exited")
        self.assertIn("brief was: do the thing", Path(run["log"]).read_text())


class CursorAndLimitsTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        ac.HOME = Path(self.home); ac.RUNS = ac.HOME / "runs"
        Path(self.home, "config.json").write_text(json.dumps({"max_running": 1, "agents": {
            "cursor": {"allowed_models": ["grok-[0-9.]+(-[a-z]+)*"]},
            "dummy": {"cmd": [sys.executable, "-c", "import time; time.sleep(3)"], "stdin": None, "env": {}}}}))
        self.brief = Path(self.home, "b.md"); self.brief.write_text("x")

    def args(self, name, agent, model=None, force=False):
        return type("A", (), dict(name=name, agent=agent, brief=str(self.brief), dir=tempfile.mkdtemp(), model=model,
                                  effort=None, home=None, branch="b", force=force))

    def test_credit_models_are_refused_for_cursor(self):
        with self.assertRaises(SystemExit) as e:
            ac.cmd_launch(self.args("c1", "cursor", model="gpt-6.1-sol"))
        self.assertIn("not allowed", str(e.exception))

    def test_running_limit(self):
        ac.cmd_launch(self.args("d1", "dummy"))
        with self.assertRaises(SystemExit) as e:
            ac.cmd_launch(self.args("d2", "dummy"))
        self.assertIn("already running", str(e.exception))
        ac.cmd_launch(self.args("d3", "dummy", force=True))  # explicit override

    def test_log_holder_keeps_a_replaced_process_alive(self):
        # Cursor's auto-update: the launched PID is gone but a new process writes the same log.
        log = Path(self.home, "c.log"); log.write_text("")
        dead = subprocess.Popen([sys.executable, "-c", "pass"]); dead.wait()
        holder = subprocess.Popen([sys.executable, "-c", f"f=open({str(log)!r}, 'a'); import time; time.sleep(5)"])
        try:
            time.sleep(0.5)
            ac.save({"name": "c", "agent": "cursor", "pid": dead.pid, "log": str(log), "started": ac.now(), "status": "running"})
            self.assertEqual(ac.refresh(ac.load("c"))["status"], "running")
        finally:
            holder.terminate(); holder.wait()
        self.assertEqual(ac.refresh(ac.load("c"))["status"], "no-result")
        log.write_text('{"type":"result","subtype":"success","is_error":false,"result":"done"}\n')
        self.assertIn("cursor success", ac.summary(ac.load("c")))


class UsageTest(unittest.TestCase):
    def log(self, text):
        f = Path(tempfile.mkdtemp(), "run.log"); f.write_text(text)
        return {"log": str(f)}

    def test_codex_tokens_used_summed_across_resumes(self):
        self.assertEqual(ac.run_tokens(self.log("x\ntokens used\n1,200\nmore\ntokens used\n300\n")), 1500)

    def test_agy_counts_result_total_not_steps(self):
        step = json.dumps({"event": "step_update", "step_update": {"usage": {"total_tokens": 40}}})
        res = json.dumps({"event": "result", "result": {"status": "SUCCESS", "usage": {"total_tokens": 100}}})
        self.assertEqual(ac.run_tokens(self.log(f"{step}\n{res}\n")), 100)

    def test_cursor_result_usage(self):
        res = json.dumps({"type": "result", "usage": {"inputTokens": 70, "outputTokens": 30, "cacheReadTokens": 9999}})
        self.assertEqual(ac.run_tokens(self.log(res + "\n")), 100)

    def test_no_usage_is_none(self):
        self.assertIsNone(ac.run_tokens(self.log("nothing here\n")))

    def snapshot(self, home, primary, secondary):
        d = Path(home, "sessions/2026/11/11"); d.mkdir(parents=True, exist_ok=True)
        lim = {"primary": primary, "secondary": secondary}
        Path(d, "rollout-a.jsonl").write_text(json.dumps({"payload": {"rate_limits": {"primary": None}}}) + "\n"
                                              + json.dumps({"payload": {"info": None, "rate_limits": lim}}) + "\n")

    def test_limits_read_and_warning_only_for_live_windows(self):
        home = tempfile.mkdtemp(); future = time.time() + 3600; past = time.time() - 60
        c = {"agents": {"cx": {"env": {"CODEX_HOME": "{home}"}, "defaults": {"home": home}}}}
        self.snapshot(home, {"used_percent": 95.0, "resets_at": past}, {"used_percent": 40.0, "resets_at": future})
        lim, _ = ac.codex_limits(home)
        self.assertEqual(lim["secondary"]["used_percent"], 40.0)
        self.assertIsNone(ac.codex_warning(c, "cx"))       # the hot window already reset
        self.snapshot(home, {"used_percent": 10.0, "resets_at": future}, {"used_percent": 85.0, "resets_at": future})
        self.assertIn("weekly 85%", ac.codex_warning(c, "cx"))
        self.assertIsNone(ac.codex_warning(c, "agy"))

    def test_run_limit_use_reads_only_its_own_session(self):
        home = tempfile.mkdtemp(); d = Path(home, "sessions/2026/11/11"); d.mkdir(parents=True)
        def sess(name, cwd, pcts):
            meta = {"type": "session_meta", "payload": {"cwd": cwd, "timestamp": "2020-01-01T00:00:05Z"}}
            lines = [json.dumps(meta)] + [json.dumps({"payload": {"rate_limits": {
                "primary": {"used_percent": p, "resets_at": 1000}, "secondary": {"used_percent": w, "resets_at": 5000}}}},
                separators=(",", ":")) for p, w in pcts]
            Path(d, name).write_text("\n".join(lines) + "\n")
        sess("rollout-mine.jsonl", "/w/mine", [(10, 50), (30, 53)])
        sess("rollout-other.jsonl", "/w/other", [(30, 53), (90, 60)])
        c = {"agents": {"cx": {"env": {"CODEX_HOME": "{home}"}, "defaults": {"home": home}}}}
        u = ac.run_limit_use({"agent": "cx", "dir": "/w/mine", "started": "2020-01-01T00:00:00Z"}, c)
        self.assertEqual((u["5h"], u["weekly"], u["weekly_now"]), (20, 3, 53))

    def test_claude_result_usage(self):
        res = json.dumps({"type": "result", "subtype": "success", "usage": {"input_tokens": 60, "output_tokens": 40,
                                                                          "cache_read_input_tokens": 5000}})
        self.assertEqual(ac.run_tokens(self.log(res + "\n")), 100)


CLAUDE_EVENT = {"type": "rate_limit_event", "rate_limit_info": {
    "status": "allowed", "resetsAt": 0, "rateLimitType": "five_hour", "overageStatus": "rejected",
    "unifiedWindows": {"five_hour": {"utilization": 0.45, "resetsAt": 0, "status": "allowed"},
                       "seven_day": {"utilization": 0.37, "resetsAt": 0, "status": "allowed"}}}}


class LimitFiguresTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        ac.HOME = Path(self.home); ac.RUNS = ac.HOME / "runs"; ac.RUNS.mkdir()
        self.future = int(time.time()) + 3600
        self.claude_home = tempfile.mkdtemp()
        self.c = {"usage_warn": 80, "usage_block": 95, "agents": {
            "claude": {"env": {"CLAUDE_CONFIG_DIR": "{home}"}, "defaults": {"home": self.claude_home}},
            "cursor": {"env": {}}}}

    def event(self, five, week, status="allowed", reset=None):
        e = json.loads(json.dumps(CLAUDE_EVENT)); i = e["rate_limit_info"]; reset = reset or self.future
        i["status"] = status
        i["unifiedWindows"]["five_hour"].update(utilization=five, resetsAt=reset)
        i["unifiedWindows"]["seven_day"].update(utilization=week, resetsAt=reset)
        return json.dumps(e)

    def add_run(self, name, lines, home=None, agent="claude"):
        log = ac.RUNS / f"{name}.log"; log.write_text("\n".join(lines) + "\n")
        r = {"name": name, "agent": agent, "log": str(log), "started": ac.now(), "status": "exited"}
        if home:
            r["home"] = home
        ac.save(r)

    def test_claude_event_is_parsed_to_percent_and_reset(self):
        self.add_run("r1", ["not json", self.event(0.1, 0.2), '{"type":"result"}', self.event(0.45, 0.37)])
        rows = ac.account_rows(self.c, "claude", None, ac.run_records())
        self.assertEqual([(r["window"], round(r["pct"]), r["resets"], r["source"]) for r in rows],
                         [("5h", 45, self.future, "run log"), ("weekly", 37, self.future, "run log")])

    def test_claude_status_only_event_keeps_status(self):
        e = {"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": self.future,
                                                              "rateLimitType": "five_hour"}}
        self.add_run("r1", [json.dumps(e)])
        rows = ac.account_rows(self.c, "claude", None, ac.run_records())
        self.assertEqual((rows[0]["window"], rows[0]["pct"], rows[0]["status"]), ("5h", None, "rejected"))
        self.assertIn("5h limit reached", ac.usage_guard(self.c, "claude")[0])

    def test_claude_accounts_are_separate_by_home(self):
        other = tempfile.mkdtemp()
        self.add_run("r1", [self.event(0.2, 0.2)])
        self.add_run("r2", [self.event(0.9, 0.5)], home=other)
        self.assertIsNone(ac.usage_guard(self.c, "claude")[1])
        self.assertIn("5h 90%", ac.usage_guard(self.c, "claude", other)[1])
        labels = {r["label"] for r in ac.limit_rows(self.c)}
        self.assertEqual(len(labels), 2)

    def test_claude_without_events_says_so(self):
        self.add_run("r1", ["nothing"])
        rows = ac.account_rows(self.c, "claude", None, ac.run_records())
        self.assertEqual((rows[0]["pct"], rows[0]["source"]), (None, "no data yet"))
        self.assertEqual(ac.usage_guard(self.c, "claude"), (None, None))

    def set(self, agent, pct, window="weekly", resets=None, note=None):
        ac.cmd_usage_set(type("A", (), dict(agent=agent, percent=pct, window=window, resets=resets, note=note)))

    def test_recorded_figure_shows_age_and_goes_stale_after_reset(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.set("cursor", 95.0, "weekly", "2099-01-02")
        r = ac.recorded_rows()[0]
        self.assertEqual((r["agent"], r["pct"], r["source"], r["date_only"]), ("cursor", 95.0, "recorded", True))
        self.assertFalse(ac.is_stale(r))
        self.assertIn("weekly 95%", ac.usage_guard(self.c, "cursor")[0])
        with contextlib.redirect_stdout(io.StringIO()):
            self.set("cursor", 95.0, "weekly", "2020-01-02")
        self.assertTrue(ac.is_stale(ac.recorded_rows()[0]))
        self.assertEqual(ac.usage_guard(self.c, "cursor"), (None, None))

    def test_recorded_without_reset_expires_after_its_window(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.set("cursor", 90.0, "5h")
        r = ac.recorded_rows()[0]
        self.assertAlmostEqual(r["expires"] - r["asof"].timestamp(), 5 * 3600, delta=1)
        self.assertFalse(ac.is_stale(r))
        self.assertTrue(ac.is_stale(r, r["expires"] + 1))

    def test_set_validates_input(self):
        for pct, resets in ((101, None), (-1, None), (50, "tomorrow")):
            with self.assertRaises(SystemExit):
                self.set("cursor", pct, "weekly", resets)
        Path(self.home, "usage.json").write_text("{broken")
        with self.assertRaises(SystemExit) as e:
            self.set("cursor", 50)
        self.assertIn("not valid JSON", str(e.exception))
        self.assertEqual(Path(self.home, "usage.json").read_text(), "{broken")

    def test_guard_thresholds_and_config(self):
        self.add_run("r1", [self.event(0.79, 0.1)])
        self.assertEqual(ac.usage_guard(self.c, "claude"), (None, None))
        self.add_run("r1", [self.event(0.80, 0.1)])
        block, warn = ac.usage_guard(self.c, "claude")
        self.assertIsNone(block); self.assertIn("5h 80%", warn)
        self.add_run("r1", [self.event(0.95, 0.1)])
        block, warn = ac.usage_guard(self.c, "claude")
        self.assertIn("5h 95%", block); self.assertIsNone(warn)
        self.c.update(usage_warn=50, usage_block=99)
        block, warn = ac.usage_guard(self.c, "claude")
        self.assertIsNone(block); self.assertIn("5h 95%", warn)

    def test_a_window_that_already_reset_does_not_count(self):
        self.add_run("r1", [self.event(0.99, 0.99, reset=int(time.time()) - 60)])
        self.assertEqual(ac.usage_guard(self.c, "claude"), (None, None))

    def test_codex_uses_the_same_thresholds(self):
        home = tempfile.mkdtemp()
        d = Path(home, "sessions/2026/11/11"); d.mkdir(parents=True)
        lim = {"primary": {"used_percent": 82.0, "resets_at": self.future}, "secondary": {"used_percent": 96.0, "resets_at": self.future}}
        Path(d, "rollout-a.jsonl").write_text(json.dumps({"payload": {"rate_limits": lim}}) + "\n")
        c = {"agents": {"cx": {"env": {"CODEX_HOME": "{home}"}, "defaults": {"home": home}}}}
        block, warn = ac.usage_guard(c, "cx")
        self.assertIn("weekly 96%", block); self.assertIn("5h 82%", warn)

    def launch(self, force, agent="cursor"):
        Path(self.home, "config.json").write_text(json.dumps({"agents": {"cursor": {
            "cmd": [sys.executable, "-c", "pass"], "stdin": None, "env": {}, "defaults": {}}}}))
        brief = Path(self.home, "b.md"); brief.write_text("x")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            ac.cmd_launch(type("A", (), dict(name="g1", agent=agent, brief=str(brief), dir=tempfile.mkdtemp(), model=None,
                                             effort=None, home=None, branch="b", force=force)))
        return err.getvalue()

    def test_launch_warns_refuses_and_force_overrides(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.set("cursor", 85.0, "weekly", "2099-01-02")
        self.assertIn("warning: cursor is at weekly 85%", self.launch(False))
        ac.RUNS.joinpath("g1.json").unlink()
        with contextlib.redirect_stdout(io.StringIO()):
            self.set("cursor", 96.0, "weekly", "2099-01-02")
        with self.assertRaises(SystemExit) as e:
            self.launch(False)
        self.assertIn("weekly 96%", str(e.exception)); self.assertIn("--force", str(e.exception))
        self.assertFalse(ac.RUNS.joinpath("g1.json").exists())
        self.assertIn("warning: cursor is at weekly 96%", self.launch(True))
        self.assertEqual(ac.load("g1")["agent"], "cursor")

    def test_cli_usage_set_then_table(self):
        env = dict(os.environ, AIRBOSS_HOME=self.home)
        cmd = [sys.executable, str(HERE / "airboss")]
        s = subprocess.run(cmd + ["usage", "set", "cursor", "95", "--window", "weekly", "--resets", "2099-11-28",
                                  "--note", "plan"], env=env, capture_output=True, text=True)
        self.assertEqual(s.returncode, 0, s.stderr)
        u = subprocess.run(cmd + ["usage"], env=env, capture_output=True, text=True)
        self.assertEqual(u.returncode, 0, u.stderr)
        self.assertIn("cursor", u.stdout); self.assertIn("95%", u.stdout); self.assertIn("11-28", u.stdout)
        self.assertIn("recorded", u.stdout)


class QueueLockTest(unittest.TestCase):
    def test_second_queue_waits_for_the_first(self):
        home = tempfile.mkdtemp()
        holder = subprocess.Popen([sys.executable, "-c", f"import fcntl,time;f=open('{home}/queue.lock','w');fcntl.flock(f,fcntl.LOCK_EX);time.sleep(2)"])
        time.sleep(0.5)
        env = dict(os.environ, AIRBOSS_HOME=home)
        start = time.time()
        r = subprocess.run([sys.executable, str(HERE / "airboss"), "queue", "999999"], env=env, capture_output=True, text=True, timeout=30)
        holder.wait()
        self.assertIn("another queue is running", r.stdout)
        self.assertGreaterEqual(time.time() - start, 1.0)


class StatusRoundsTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        ac.HOME = Path(self.home); ac.RUNS = ac.HOME / "runs"
        Path(self.home, "config.json").write_text(json.dumps({"agents": {"dummy": {
            "cmd": [sys.executable, "-c", "pass"], "stdin": None, "env": {}}}}))
        self.brief = Path(self.home, "b.md"); self.brief.write_text("x")
        self._pr = ac.pr_for; ac.pr_for = lambda b: None
        self.addCleanup(lambda: setattr(ac, "pr_for", self._pr))

    def ago(self, hours):
        return (ac.datetime.now(ac.timezone.utc) - ac.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def old_run(self, name, hours, **extra):
        ac.save(dict({"name": name, "agent": "dummy", "pid": 0, "log": "/dev/null", "started": self.ago(hours + 1),
                      "ended": self.ago(hours), "status": "exited", "branch": "b-" + name}, **extra))

    def status(self, **kw):
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ac.cmd_status(type("A", (), dict({"active": False, "all": False}, **kw)))
        return buf.getvalue()

    def test_default_hides_old_finished_runs_and_says_how_many(self):
        self.old_run("fresh", 2); self.old_run("stale1", 30); self.old_run("stale2", 90)
        out = self.status()
        self.assertIn("fresh", out); self.assertNotIn("stale", out)
        self.assertIn("2 older runs hidden", out)
        self.assertIn("stale1", self.status(all=True)); self.assertNotIn("hidden", self.status(all=True))

    def test_running_run_is_always_shown_and_active_hides_finished(self):
        self.old_run("done", 2)
        ac.save({"name": "live", "agent": "dummy", "pid": os.getpid(), "log": "/dev/null", "started": self.ago(80),
                 "status": "running"})
        self.assertIn("live", self.status())
        out = self.status(active=True)
        self.assertIn("live", out); self.assertNotIn("done", out)

    def test_plain_status_keeps_the_old_columns(self):
        self.old_run("solo", 1)
        header = self.status().splitlines()[0].split()
        self.assertEqual(header, ["NAME", "AGENT", "MODEL", "STATUS", "TIME", "LOG", "BRANCH", "PR"])

    def test_nothing_recent_says_so(self):
        self.old_run("stale", 100)
        self.assertIn("no running or recent runs", self.status())

    def launch(self, name, **kw):
        ac.cmd_launch(type("A", (), dict(name=name, agent="dummy", brief=str(self.brief), dir=tempfile.mkdtemp(), model=None,
                                         effort=None, home=None, branch="feat/x", force=True, **kw)))

    def test_fix_round_records_lineage_and_groups_under_first_name(self):
        self.launch("x")
        ac.cmd_verdict(type("A", (), dict(name="x", verdict="FIX", note="rename the helper")))
        self.launch("x-fix1", fix_of="x", verdict=None)
        self.launch("x-fix2", fix_of="x-fix1", verdict="REDO")
        self.launch("other")
        for i, n in enumerate(["x", "x-fix1", "x-fix2", "other"]):  # launches within one second: spread the start times
            r = ac.load(n); r["started"] = self.ago(4 - i); ac.save(r)
        r2, r3 = ac.load("x-fix1"), ac.load("x-fix2")
        self.assertEqual((r2["round"], r2["prev"], r2["round_verdict"], r2["round_note"]), (2, "x", "FIX", "rename the helper"))
        self.assertEqual((r3["round"], r3["prev"], r3["round_verdict"]), (3, "x-fix1", "REDO"))
        self.assertEqual(ac.load("x-fix1")["verdict"], "REDO")  # launching with --verdict marks the previous round
        out = self.status()
        lines = out.splitlines()
        self.assertIn("round 2 (FIX)", out); self.assertIn("round 3 (REDO)", out)
        self.assertIn("verdict note: rename the helper", out)
        names = [l.split()[0] for l in lines if l.split() and l.split()[0] in ("x", "x-fix1", "x-fix2", "other")]
        self.assertEqual(names, ["x", "x-fix1", "x-fix2", "other"])  # rounds sit together, in order
        self.assertTrue(any(l.startswith("  x-fix1") for l in lines))  # later rounds are indented under the first name

    def test_fix_of_unknown_run_and_verdict_without_fix_of_are_refused(self):
        with self.assertRaises(SystemExit):
            self.launch("a", fix_of="nope", verdict=None)
        with self.assertRaises(SystemExit) as e:
            self.launch("b", fix_of=None, verdict="FIX")
        self.assertIn("--fix-of", str(e.exception))
        self.assertFalse((ac.RUNS / "a.json").exists() or (ac.RUNS / "b.json").exists())

    def test_verdict_replaces_note_and_shows_in_status(self):
        self.old_run("v", 1)
        ac.cmd_verdict(type("A", (), dict(name="v", verdict="FIX", note="n1")))
        ac.cmd_verdict(type("A", (), dict(name="v", verdict="APPROVE", note=None)))
        run = ac.load("v")
        self.assertEqual(run["verdict"], "APPROVE"); self.assertNotIn("verdict_note", run)
        self.assertIn("APPROVE", self.status())

    def test_cli_verdict_accepts_lowercase_and_rejects_unknown(self):
        self.old_run("c", 1)
        env = dict(os.environ, AIRBOSS_HOME=self.home)
        ok = subprocess.run([sys.executable, str(HERE / "airboss"), "verdict", "c", "approve", "--note", "lgtm"], env=env, capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stderr); self.assertEqual(ac.load("c")["verdict"], "APPROVE")
        bad = subprocess.run([sys.executable, str(HERE / "airboss"), "verdict", "c", "maybe"], env=env, capture_output=True, text=True)
        self.assertNotEqual(bad.returncode, 0)


class DeployTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        ac.HOME = Path(self.home); ac.RUNS = ac.HOME / "runs"
        root = tempfile.mkdtemp()
        self.origin, self.repo = os.path.join(root, "origin.git"), os.path.join(root, "repo")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.origin], check=True)
        subprocess.run(["git", "clone", "-q", self.origin, self.repo], check=True, capture_output=True)
        git(self.repo, "config", "user.email", "t@t"); git(self.repo, "config", "user.name", "t")
        git(self.repo, "checkout", "-q", "-b", "main")
        self.commit("initial")
        self.deployed = self.head()
        self.set_config({"deploy": {"workflow": "deploy.yml", "ref": "main", "batch": 3}})
        self.next_id = 100
        self.calls, self.runs, self.run_status = [], [], {"status": "completed", "conclusion": "success"}
        self.last_deploy = [{"databaseId": 7, "headSha": self.deployed, "createdAt": "2026-11-20T10:00:00Z", "url": "u7"}]
        self._sh, self._sleep, self._poll = ac.sh, ac.time.sleep, ac.POLL
        ac.sh = self.fake_sh; ac.time.sleep = lambda s: None
        self.addCleanup(self.restore)

    def restore(self):
        ac.sh, ac.time.sleep = self._sh, self._sleep

    def set_config(self, extra):
        Path(self.home, "config.json").write_text(json.dumps(dict({"repo": self.repo, "base": "main"}, **extra)))

    def commit(self, subject, body=None):
        args = ["commit", "-q", "--allow-empty", "-m", subject] + (["-m", body] if body else [])
        git(self.repo, *args); git(self.repo, "push", "-q", "origin", "main")

    def head(self):
        return subprocess.run(["git", "-C", self.repo, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    def fake_sh(self, args, cwd=None, check=True, capture=True):
        if args[0] != "gh":
            return self._sh(args, cwd=cwd, check=check, capture=capture)
        self.calls.append(args)
        if args[1:3] == ["run", "list"]:
            if "--status" in args:
                return json.dumps(self.last_deploy)
            return json.dumps(self.runs)
        if args[1:3] == ["workflow", "run"]:
            created = ac.datetime.now(ac.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            self.next_id += 1; mine = self.next_id
            self.runs = [  # a stale dispatch on the right branch, another branch, and a push-triggered run: none are ours
                {"databaseId": 1, "event": "workflow_dispatch", "createdAt": "2026-11-01T00:00:00Z", "headBranch": "main", "url": "u1"},
            ] + self.runs + [
                {"databaseId": 90, "event": "workflow_dispatch", "createdAt": created, "headBranch": "other", "url": "u90"},
                {"databaseId": 91, "event": "push", "createdAt": created, "headBranch": "main", "url": "u91"},
                {"databaseId": mine, "event": "workflow_dispatch", "createdAt": created, "headBranch": "main", "url": f"u{mine}"}]
            return ""
        if args[1:3] == ["run", "view"]:
            if "jobs" in args:
                return "  build: success\n  ship: success"
            return self.run_status["status"] + " " + self.run_status["conclusion"]
        raise AssertionError(f"unexpected gh call {args}")

    def run_cmd(self, action=None, force=False, wait=False):
        import io, contextlib
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                ac.cmd_deploy(type("A", (), dict(action=action, force=force, wait=wait)))
        except SystemExit as e:
            return buf.getvalue(), e
        return buf.getvalue(), None

    def test_unconfigured_explains_how(self):
        self.set_config({})
        _, e = self.run_cmd("status")
        self.assertIn('"deploy"', str(e)); self.assertIn("workflow", str(e))

    def merge_three(self):
        self.commit("Merge pull request #11 from a/b", "Add the thing")
        self.commit("Fix the bug (#12)")
        self.commit("direct push without a number")
        self.commit("Merge pull request #13 from a/c", "Another change")

    def test_status_lists_prs_since_last_deploy_and_batch_ready(self):
        out, _ = self.run_cmd("status")
        self.assertIn("merged since: 0", out); self.assertIn("not yet a batch: 0 of 3", out)
        self.assertIn("run 7", out)
        self.merge_three()
        out, _ = self.run_cmd("status")
        self.assertIn("merged since: 3 (plus 1 commit without a PR number)", out)
        self.assertIn("#11 Add the thing", out); self.assertIn("#12 Fix the bug (#12)", out); self.assertIn("#13 Another change", out)
        self.assertIn("batch ready (3 merged, batch is 3)", out)
        self.assertTrue(any(c[1:3] == ["run", "list"] and "--workflow" in c and c[c.index("--workflow") + 1] == "deploy.yml"
                            and "--status" in c for c in self.calls))

    def test_status_with_no_previous_deploy_counts_all_merged_prs(self):
        self.last_deploy = []
        orig = self.fake_sh
        def with_pr_list(args, cwd=None, check=True, capture=True):
            if args[:3] == ["gh", "pr", "list"]:
                return json.dumps([{"number": 5, "title": "five"}, {"number": 2, "title": "two"}])
            return orig(args, cwd, check, capture)
        ac.sh = with_pr_list
        out, _ = self.run_cmd("status")
        self.assertIn("none found", out); self.assertIn("merged since: 2", out)

    def test_deploy_refuses_when_nothing_merged_unless_forced(self):
        out, e = self.run_cmd()
        self.assertIn("nothing has merged", str(e)); self.assertIn("--force", str(e))
        self.assertFalse(any(c[1:3] == ["workflow", "run"] for c in self.calls))
        out, e = self.run_cmd(force=True)
        self.assertIsNone(e); self.assertTrue(any(c[1:3] == ["workflow", "run"] for c in self.calls))

    def test_deploy_dispatches_on_ref_and_finds_only_its_own_run(self):
        self.merge_three()
        self.runs = [{"databaseId": 5, "event": "workflow_dispatch", "createdAt": "2026-11-27T00:00:00Z", "headBranch": "main", "url": "u5"}]
        out, e = self.run_cmd()
        self.assertIsNone(e)
        trigger = next(c for c in self.calls if c[1:3] == ["workflow", "run"])
        self.assertEqual(trigger, ["gh", "workflow", "run", "deploy.yml", "--ref", "main"])
        self.assertIn("deploy run 101 u101", out); self.assertIn("3 PRs", out)
        self.assertFalse(any(c[1:3] == ["run", "view"] for c in self.calls))  # no waiting without --wait

    def test_wait_prints_jobs_and_exit_status(self):
        self.merge_three()
        out, e = self.run_cmd(wait=True)
        self.assertIsNone(e); self.assertIn("build: success", out); self.assertIn("deploy success", out)
        self.run_status = {"status": "completed", "conclusion": "failure"}
        out, e = self.run_cmd(force=True, wait=True)
        self.assertEqual(e.code, 1); self.assertIn("deploy failure", out)

    def test_missing_run_is_reported_not_guessed(self):
        self.merge_three()
        orig = self.fake_sh
        def no_new_run(args, cwd=None, check=True, capture=True):
            if args[1:3] == ["workflow", "run"]:
                return ""
            return orig(args, cwd, check, capture)
        ac.sh = no_new_run
        _, e = self.run_cmd()
        self.assertIn("run was not found", str(e))

    def test_queue_never_deploys(self):
        src = (HERE / "airboss").read_text()
        queue_src = src[src.index("# ---------------------------------------------------------------- queue"):src.index("# ---------------------------------------------------------------- deploy")]
        self.assertNotIn("deploy", queue_src)


def captured(fn):
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            fn()
    except SystemExit as e:
        return buf.getvalue(), e
    return buf.getvalue(), None


class IdleWaitTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        ac.HOME = Path(self.home); ac.RUNS = ac.HOME / "runs"
        self._sh, self._sleep = ac.sh, ac.time.sleep
        self.addCleanup(self.restore)

    def restore(self):
        ac.sh, ac.time.sleep = self._sh, self._sleep

    def test_default_is_off_even_when_config_omits_it(self):
        self.assertIs(ac.DEFAULTS["wait_for_idle_machine"], False)
        Path(self.home, "config.json").write_text(json.dumps({"repo": "/r", "max_load": 3}))
        c = ac.cfg()
        self.assertIs(c["wait_for_idle_machine"], False)
        self.assertEqual(c["max_load"], 3)
        Path(self.home, "config.json").write_text(json.dumps({"wait_for_idle_machine": True}))
        self.assertIs(ac.cfg()["wait_for_idle_machine"], True)

    def test_disabled_wait_does_not_check_load_or_ci(self):
        def boom(*_a, **_k):
            raise AssertionError("idle wait called gh")
        ac.sh = boom
        ac.wait_idle({"wait_for_idle_machine": False, "max_load": 0}, "before #1")

    def test_enabled_wait_uses_ci_and_max_load(self):
        calls, slept = [], []
        def fake(args, cwd=None, check=True, capture=True):
            calls.append(args)
            return "0"
        ac.sh = fake
        ac.time.sleep = lambda s: slept.append(s)
        repo = tempfile.mkdtemp()
        c = {"wait_for_idle_machine": True, "max_load": 1e9, "workflow": "ci.yml", "repo": repo}
        ac.wait_idle(c, "before #1")
        self.assertEqual(slept, [])
        self.assertTrue(any("length" in " ".join(a) for a in calls))
        calls.clear()
        c["max_load"] = 0  # today's behaviour: a busy machine keeps the queue waiting
        ac.time.sleep = lambda _s: (_ for _ in ()).throw(SystemExit("slept"))
        out, err = captured(lambda: ac.wait_idle(c, "before #1"))
        self.assertEqual(str(err), "slept")
        self.assertIn("waiting for CI and machine to be idle", out)
        self.assertTrue(calls)


class StackOrderTest(unittest.TestCase):
    def test_requested_order_is_kept_when_bases_are_unrelated(self):
        ordered, msg = ac.ancestry_order([
            {"number": 2, "head": "b", "base": "main"},
            {"number": 1, "head": "a", "base": "main"},
        ])
        self.assertEqual([p["number"] for p in ordered], [2, 1])
        self.assertIsNone(msg)

    def test_parent_branch_goes_first_and_is_announced(self):
        ordered, msg = ac.ancestry_order([
            {"number": 2, "head": "b", "base": "a"},
            {"number": 1, "head": "a", "base": "main"},
        ])
        self.assertEqual([p["number"] for p in ordered], [1, 2])
        self.assertIn("PR #2 is based on a (#1)", msg)
        self.assertIn("processing in ancestry order: #1 #2", msg)
        # Already in order: still say so.
        ordered, msg = ac.ancestry_order([
            {"number": 1, "head": "a", "base": "main"},
            {"number": 2, "head": "b", "base": "a"},
        ])
        self.assertEqual([p["number"] for p in ordered], [1, 2])
        self.assertIn("processing in ancestry order: #1 #2", msg)

    def test_grandchild_is_stacked_on_the_root(self):
        prs = [
            {"number": 1, "head": "a", "base": "main"},
            {"number": 2, "head": "b", "base": "a"},
            {"number": 3, "head": "c", "base": "b"},
        ]
        self.assertTrue(ac.stacked_on(prs, 3, 1))
        self.assertTrue(ac.stacked_on(prs, 2, 1))
        self.assertFalse(ac.stacked_on(prs, 1, 2))
        ordered, msg = ac.ancestry_order([prs[2], prs[0], prs[1]])
        self.assertEqual([p["number"] for p in ordered], [1, 2, 3])
        self.assertIn("PR #3 is based on b (#2)", msg)
        self.assertIn("PR #2 is based on a (#1)", msg)
        self.assertIn("processing in ancestry order: #1 #2 #3", msg)

    def test_base_branch_cycle_is_refused(self):
        with self.assertRaises(SystemExit) as e:
            ac.ancestry_order([
                {"number": 1, "head": "a", "base": "b"},
                {"number": 2, "head": "b", "base": "a"},
            ])
        self.assertIn("cycle", str(e.exception))

    def test_contained_tip_follows_commits_unless_stacked_or_closed(self):
        repo = tempfile.mkdtemp()
        git(repo, "init", "-q", "-b", "main")
        git(repo, "config", "user.email", "t@t"); git(repo, "config", "user.name", "t")
        write(repo, "f.txt", "base\n"); git(repo, "add", "-A"); git(repo, "commit", "-qm", "base")
        git(repo, "checkout", "-qb", "feat/a")
        write(repo, "f.txt", "a\n"); git(repo, "add", "-A"); git(repo, "commit", "-qm", "a")
        sha_a = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        git(repo, "checkout", "-qb", "feat/b")
        write(repo, "f.txt", "b\n"); git(repo, "add", "-A"); git(repo, "commit", "-qm", "b")
        sha_b = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        git(repo, "checkout", "-qb", "feat/c")
        write(repo, "g.txt", "c\n"); git(repo, "add", "-A"); git(repo, "commit", "-qm", "c")
        sha_c = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        a = {"number": 1, "head": "feat/a", "base": "main", "sha": sha_a, "state": "OPEN"}
        b = {"number": 2, "head": "feat/b", "base": "main", "sha": sha_b, "state": "OPEN"}
        c = {"number": 3, "head": "feat/c", "base": "main", "sha": sha_c, "state": "OPEN"}
        self.assertEqual(ac.contained_tip(repo, a, [b, c], [a, b, c]), 3)
        b_stacked = dict(b, base="feat/a")
        self.assertIsNone(ac.contained_tip(repo, a, [b_stacked], [a, b_stacked]))
        self.assertIsNone(ac.contained_tip(repo, a, [dict(b, state="CLOSED")], [a, b]))


class QueueRunTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        ac.HOME = Path(self.home); ac.RUNS = ac.HOME / "runs"
        self._sh, self._sleep = ac.sh, ac.time.sleep
        ac.sh = self.fake_sh
        ac.time.sleep = lambda s: None
        self.addCleanup(self.restore)
        root = tempfile.mkdtemp()
        self.origin, self.repo = os.path.join(root, "origin.git"), os.path.join(root, "repo")
        self.root = root
        self.wt = {}
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.origin], check=True)
        os.makedirs(self.repo)
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@t"); git(self.repo, "config", "user.name", "t")
        write(self.repo, "f.txt", "base\n")
        git(self.repo, "add", "-A"); git(self.repo, "commit", "-qm", "base")
        git(self.repo, "remote", "add", "origin", self.origin)
        git(self.repo, "push", "-q", "origin", "main")
        Path(self.home, "config.json").write_text(json.dumps({
            "repo": self.repo, "base": "main", "workflow": "ci.yml", "migration_dir": "",
            "wait_for_idle_machine": False, "max_load": 1e9}))
        self.meta, self.closes, self.merged, self.calls = {}, {}, [], []
        self.conclusion, self.head_override = "success", None

    def restore(self):
        ac.sh, ac.time.sleep = self._sh, self._sleep

    def add_branch(self, name, start):
        path = os.path.join(self.root, "wt-" + name.replace("/", "-"))
        git(self.repo, "worktree", "add", "-q", "-b", name, path, start)
        self.wt[name] = path
        return path

    def sha_of(self, branch):
        r = subprocess.run(["git", "-C", self.repo, "rev-parse", branch], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def fake_sh(self, args, cwd=None, check=True, capture=True):
        if args[0] != "gh":
            return self._sh(args, cwd=cwd, check=check, capture=capture)
        self.calls.append(list(args))
        if args[1:3] == ["pr", "view"]:
            num = int(args[3])
            meta = self.meta[num]
            sha = self.head_override if (self.head_override and "-q" in args) else self.sha_of(meta["headRefName"])
            if "-q" in args:
                return sha
            return json.dumps({"headRefName": meta["headRefName"], "baseRefName": meta["baseRefName"],
                                "state": meta["state"], "isDraft": meta["isDraft"], "headRefOid": sha})
        if args[1:3] == ["pr", "merge"]:
            num = int(args[3])
            self.merged.append(num)
            self.meta[num]["state"] = "MERGED"
            for other in self.closes.get(num, []):
                self.meta[other]["state"] = "MERGED"
            return ""
        if args[1:3] == ["pr", "ready"]:
            return ""
        if args[1:3] == ["workflow", "run"]:
            return ""
        if args[1:3] == ["run", "list"]:
            if "-q" in args:
                q = args[args.index("-q") + 1]
                if "length" in q:
                    return "0"
                return "ci-ok success"
            created = ac.datetime.now(ac.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            title = " ".join(f"#{n} {self.sha_of(m['headRefName'])}" for n, m in sorted(self.meta.items()))
            return json.dumps([{"databaseId": 50, "event": "workflow_dispatch", "createdAt": created,
                                 "displayTitle": title, "status": "completed", "conclusion": self.conclusion}])
        if args[1:3] == ["run", "view"]:
            if "--log-failed" in args:
                return "FAIL test_thing"
            return "completed " + self.conclusion
        raise AssertionError("unexpected gh call " + " ".join(args))

    def queue(self, prs):
        return captured(lambda: ac.queue_run(prs))

    def state(self):
        files = list((ac.HOME / "queue").glob("*.json"))
        self.assertEqual(len(files), 1)
        return json.loads(files[0].read_text())

    def contained_fixture(self, closes):
        a = self.add_branch("feat/a", "main")
        write(a, "f.txt", "from-a\n"); git(a, "add", "-A"); git(a, "commit", "-qm", "a")
        write(self.repo, "f.txt", "from-main\n")
        git(self.repo, "add", "-A"); git(self.repo, "commit", "-qm", "main moves")
        git(self.repo, "push", "-q", "origin", "main")
        b = self.add_branch("feat/b", "feat/a")
        git(b, "fetch", "-q", "origin", "main")
        merged = subprocess.run(["git", "-C", b, "merge", "--no-edit", "origin/main"], capture_output=True, text=True)
        self.assertNotEqual(merged.returncode, 0, merged.stdout + merged.stderr)
        write(b, "f.txt", "resolved\n"); git(b, "add", "-A"); git(b, "commit", "-qm", "resolve")
        self.meta[1] = {"headRefName": "feat/a", "baseRefName": "main", "state": "OPEN", "isDraft": False}
        self.meta[2] = {"headRefName": "feat/b", "baseRefName": "main", "state": "OPEN", "isDraft": False}
        self.closes = closes

    def test_contained_pr_is_skipped_and_reported_merged(self):
        self.contained_fixture({2: [1]})
        out, err = self.queue([1, 2])
        self.assertIsNone(err, out)
        self.assertIn("PR #1: contained in #2; lands with it", out)
        self.assertIn("PR #1: merged after #2", out)
        self.assertIn("PR #2 (feat/b)", out)
        self.assertNotIn("PR #1 (feat/a)", out)
        self.assertNotIn("merge conflict", out)
        self.assertIn("QUEUE DONE", out)
        self.assertEqual(self.merged, [2])
        self.assertEqual([c for c in self.calls if c[1:3] == ["pr", "merge"]],
                         [["gh", "pr", "merge", "2", "--merge"]])
        self.assertEqual(len([c for c in self.calls if c[1:3] == ["workflow", "run"]]), 1)
        self.assertFalse(any("length" in " ".join(c) for c in self.calls))
        q = self.state()
        self.assertEqual(q["status"], "done")
        self.assertEqual(q["result"], "done")
        self.assertEqual(q["merged"], [2])
        self.assertEqual(q["skipped"], [{"pr": 1, "reason": "contained in #2; lands with it"}])
        self.assertEqual(q["landed"], [{"pr": 1, "state": "MERGED", "with": 2}])
        self.assertIsNone(q["current"])
        merge_head = subprocess.run(["git", "-C", self.wt["feat/a"], "rev-parse", "-q", "--verify", "MERGE_HEAD"],
                                     capture_output=True)
        self.assertNotEqual(merge_head.returncode, 0)

    def test_contained_pr_is_reported_open_when_github_leaves_it(self):
        self.contained_fixture({})
        out, err = self.queue([1, 2])
        self.assertIsNone(err, out)
        self.assertIn("PR #1: OPEN after #2", out)
        self.assertEqual(self.state()["landed"], [{"pr": 1, "state": "OPEN", "with": 2}])
        self.assertEqual(self.merged, [2])

    def test_base_branch_is_processed_in_ancestry_order(self):
        a = self.add_branch("feat/a", "main")
        write(a, "a.txt", "a\n"); git(a, "add", "-A"); git(a, "commit", "-qm", "a")
        b = self.add_branch("feat/b", "feat/a")
        write(b, "b.txt", "b\n"); git(b, "add", "-A"); git(b, "commit", "-qm", "b")
        self.meta[1] = {"headRefName": "feat/a", "baseRefName": "main", "state": "OPEN", "isDraft": False}
        self.meta[2] = {"headRefName": "feat/b", "baseRefName": "feat/a", "state": "OPEN", "isDraft": False}
        out, err = self.queue([2, 1])
        self.assertIsNone(err, out)
        self.assertIn("PR #2 is based on feat/a (#1)", out)
        self.assertIn("processing in ancestry order: #1 #2", out)
        self.assertLess(out.index("PR #1 (feat/a)"), out.index("PR #2 (feat/b)"))
        self.assertNotIn("contained in", out)
        self.assertEqual(self.merged, [1, 2])
        q = self.state()
        self.assertEqual(q["prs"], [2, 1])
        self.assertEqual(q["order"], [1, 2])
        self.assertEqual(q["merged"], [1, 2])
        self.assertEqual(q["status"], "done")

    def test_merge_conflict_stops_and_is_recorded(self):
        a = self.add_branch("feat/a", "main")
        write(a, "f.txt", "from-a\n"); git(a, "add", "-A"); git(a, "commit", "-qm", "a")
        write(self.repo, "f.txt", "from-main\n")
        git(self.repo, "add", "-A"); git(self.repo, "commit", "-qm", "main moves")
        git(self.repo, "push", "-q", "origin", "main")
        self.meta[1] = {"headRefName": "feat/a", "baseRefName": "main", "state": "OPEN", "isDraft": False}
        out, err = self.queue([1])
        self.assertIsNotNone(err)
        self.assertIn("merge conflict", str(err))
        self.assertIn("f.txt", str(err))
        q = self.state()
        self.assertEqual(q["status"], "stopped")
        self.assertEqual(q["step"], "merge-base")
        self.assertIn("merge conflict", q["stop_reason"])
        self.assertEqual(q["merged"], [])
        self.assertEqual(self.merged, [])
        summary, wait_err = captured(lambda: ac.wait_queue(q["id"]))
        self.assertEqual(wait_err.code, 1)
        self.assertIn("merge conflict", summary)
        self.assertIn(q["id"], summary)

    def test_ci_failure_stops_without_merging(self):
        a = self.add_branch("feat/a", "main")
        write(a, "g.txt", "g\n"); git(a, "add", "-A"); git(a, "commit", "-qm", "a")
        self.meta[1] = {"headRefName": "feat/a", "baseRefName": "main", "state": "OPEN", "isDraft": False}
        self.conclusion = "failure"
        out, err = self.queue([1])
        self.assertIsNotNone(err)
        self.assertEqual(err.code, 1)
        self.assertIn("CI failure", out)
        self.assertIn("not merged", out)
        self.assertIn("FAIL test_thing", out)
        self.assertEqual(self.merged, [])
        q = self.state()
        self.assertEqual(q["status"], "stopped")
        self.assertEqual(q["step"], "ci")
        self.assertIn("CI failure", q["result"])

    def test_moved_head_is_not_merged(self):
        a = self.add_branch("feat/a", "main")
        write(a, "g.txt", "g\n"); git(a, "add", "-A"); git(a, "commit", "-qm", "a")
        self.meta[1] = {"headRefName": "feat/a", "baseRefName": "main", "state": "OPEN", "isDraft": False}
        self.head_override = "deadbeef" * 5
        _out, err = self.queue([1])
        self.assertIsNotNone(err)
        self.assertIn("head moved", str(err))
        self.assertEqual(self.merged, [])
        self.assertEqual(self.state()["status"], "stopped")


class QueueStateTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        ac.HOME = Path(self.home); ac.RUNS = ac.HOME / "runs"
        self._sleep = ac.time.sleep
        self.addCleanup(lambda: setattr(ac.time, "sleep", self._sleep))

    def write(self, state):
        ac.save_queue(state)

    def test_status_lists_each_queue(self):
        self.assertIn("no queues", captured(ac.queue_status)[0])
        self.write({"id": "qa", "prs": [3, 4], "order": [3, 4], "status": "running", "current": 4,
                    "step": "ci", "result": "CI for #4", "merged": [3], "skipped": [], "landed": [],
                    "stop_reason": None, "pid": os.getpid(), "started": "2026-11-27T00:00:00Z",
                    "ended": None, "log": None})
        self.write({"id": "qb", "prs": [9], "order": [9], "status": "stopped", "current": 9,
                    "step": "merge-base", "result": "merge conflict with main", "merged": [],
                    "skipped": [{"pr": 8, "reason": "contained in #9; lands with it"}], "landed": [],
                    "stop_reason": "merge conflict with main\nf.txt", "pid": os.getpid(),
                    "started": "2026-11-27T01:00:00Z", "ended": "2026-11-27T01:05:00Z", "log": "/tmp/qb.log"})
        out, err = captured(ac.queue_status)
        self.assertIsNone(err)
        self.assertIn("qa", out); self.assertIn("running", out); self.assertIn("#4", out); self.assertIn("ci", out)
        self.assertIn("qb", out); self.assertIn("stopped", out)
        self.assertIn("skipped #8: contained in #9; lands with it", out)
        self.assertIn("stopped: merge conflict with main", out)
        self.assertIn("f.txt", out)
        self.assertIn("log /tmp/qb.log", out)

    def test_wait_prints_the_summary_and_exits_nonzero_when_stopped(self):
        self.write({"id": "qd", "prs": [4], "order": [4], "status": "done", "current": None, "step": "done",
                    "result": "done", "merged": [4], "skipped": [{"pr": 3, "reason": "contained in #4; lands with it"}],
                    "landed": [{"pr": 3, "state": "MERGED", "with": 4}], "stop_reason": None, "pid": None,
                    "started": "2026-11-27T00:00:00Z", "ended": "2026-11-27T00:10:00Z", "log": None})
        out, err = captured(lambda: ac.wait_queue("qd"))
        self.assertIsNone(err)
        self.assertIn("queue qd: done", out)
        self.assertIn("merged #4", out)
        self.assertIn("skipped #3: contained in #4; lands with it", out)
        self.assertIn("PR #3: merged after #4", out)
        self.assertIn("QUEUE DONE", out)
        self.write({"id": "qs", "prs": [1], "order": [1], "status": "stopped", "current": 1, "step": "ci",
                    "result": "CI red", "merged": [], "skipped": [], "landed": [], "stop_reason": "CI red",
                    "pid": os.getpid(), "started": "2026-11-27T02:00:00Z", "ended": "2026-11-27T02:01:00Z", "log": None})
        out, err = captured(lambda: ac.wait_queue("qs"))
        self.assertEqual(err.code, 1)
        self.assertIn("CI red", out)
        out, err = captured(lambda: ac.wait_queue("missing"))
        self.assertIn("no queue missing", str(err))

    def test_a_dead_process_is_reported_stopped(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"]); p.wait()
        self.assertFalse(ac.alive(p.pid))
        self.write({"id": "dead", "prs": [1], "order": [1], "status": "running", "current": 1, "step": "ci",
                    "result": "CI for #1", "merged": [], "skipped": [], "landed": [], "stop_reason": None,
                    "pid": p.pid, "started": "2026-11-27T03:00:00Z", "ended": None, "log": None})
        out, err = captured(lambda: ac.wait_queue("dead"))
        self.assertEqual(err.code, 1)
        self.assertIn("process exited", out)
        self.assertEqual(ac.load_queue("dead")["status"], "stopped")

    def test_wait_blocks_until_the_running_queue_finishes(self):
        self.write({"id": "live", "prs": [9], "order": [9], "status": "running", "current": 9, "step": "ci",
                    "result": "CI for #9", "merged": [], "skipped": [], "landed": [], "stop_reason": None,
                    "pid": os.getpid(), "started": "2026-11-27T04:00:00Z", "ended": None, "log": None})
        def finish(_s):
            st = ac.load_queue("live")
            st.update(status="done", step="done", result="done", current=None, merged=[9], ended=ac.now())
            ac.save_queue(st)
        ac.time.sleep = finish
        out, err = captured(lambda: ac.wait_queue(None))
        self.assertIsNone(err)
        self.assertIn("merged #9", out)
        self.assertIn("QUEUE DONE", out)

    def test_two_running_queues_need_an_id(self):
        for qid in ("one", "two"):
            self.write({"id": qid, "prs": [1], "order": [1], "status": "running", "current": 1, "step": "ci",
                        "result": "CI", "merged": [], "skipped": [], "landed": [], "stop_reason": None,
                        "pid": os.getpid(), "started": "2026-11-27T05:00:0" + ("1" if qid == "one" else "2") + "Z",
                        "ended": None, "log": None})
        _out, err = captured(lambda: ac.wait_queue(None))
        self.assertIn("more than one", str(err))

    def test_cli_status_wait_and_usage(self):
        qdir = Path(self.home, "queue"); qdir.mkdir()
        (qdir / "qdone.json").write_text(json.dumps({
            "id": "qdone", "prs": [4], "order": [4], "status": "done", "current": None, "step": "done",
            "result": "done", "merged": [4], "skipped": [], "landed": [], "stop_reason": None, "pid": None,
            "started": "2026-11-27T00:00:00Z", "ended": "2026-11-27T00:10:00Z", "log": None}))
        env = dict(os.environ, AIRBOSS_HOME=self.home)
        cmd = [sys.executable, str(HERE / "airboss")]
        status = subprocess.run(cmd + ["queue", "status"], env=env, capture_output=True, text=True)
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn("qdone", status.stdout); self.assertIn("done", status.stdout); self.assertIn("#4", status.stdout)
        waited = subprocess.run(cmd + ["wait", "queue", "qdone"], env=env, capture_output=True, text=True)
        self.assertEqual(waited.returncode, 0, waited.stderr)
        self.assertIn("QUEUE DONE", waited.stdout); self.assertIn("merged #4", waited.stdout)
        missing = subprocess.run(cmd + ["wait", "queue", "nope"], env=env, capture_output=True, text=True)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("no queue nope", missing.stderr)
        usage = subprocess.run(cmd + ["queue"], env=env, capture_output=True, text=True)
        self.assertNotEqual(usage.returncode, 0)
        self.assertIn("usage", usage.stderr)


class QueueDetachTest(unittest.TestCase):
    def test_detach_is_a_new_session_and_the_next_queue_waits(self):
        home = tempfile.mkdtemp()
        repo = tempfile.mkdtemp()
        Path(home, "config.json").write_text(json.dumps({
            "repo": repo, "base": "main", "workflow": "ci.yml", "wait_for_idle_machine": False}))
        bindir = tempfile.mkdtemp()
        gh_log = os.path.join(home, "gh.log")
        Path(bindir, "gh").write_text(
            "#!/usr/bin/env python3\n"
            "import os, sys, time\n"
            "path = os.environ['GH_LOG']\n"
            "prev = len([ln for ln in open(path) if ln.strip()]) if os.path.exists(path) else 0\n"
            "open(path, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
            "if prev == 0:\n"
            "    time.sleep(4)\n"
            "if len(sys.argv) >= 3 and sys.argv[1] == 'pr' and sys.argv[2] == 'view':\n"
            "    sys.stdout.write('{\"headRefName\":\"feat/x\",\"baseRefName\":\"main\",\"state\":\"CLOSED\","
            "\"isDraft\":false,\"headRefOid\":\"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\"}\\n')\n")
        os.chmod(os.path.join(bindir, "gh"), 0o755)
        env = dict(os.environ, AIRBOSS_HOME=home, GH_LOG=gh_log, PATH=bindir + os.pathsep + os.environ["PATH"])
        cmd = [sys.executable, str(HERE / "airboss")]
        started = subprocess.run(cmd + ["queue", "--detach", "1"], env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertIn(": detached, log ", started.stdout)
        qid = started.stdout.split()[1].rstrip(":")
        log = started.stdout.strip().split()[-1]
        self.assertTrue(log.endswith(qid + ".log"), started.stdout)
        pid = None
        deadline = time.time() + 10
        while time.time() < deadline:
            st = json.loads(Path(home, "queue", qid + ".json").read_text())
            if st.get("pid") and ac.alive(st["pid"]):
                pid = st["pid"]
                break
            time.sleep(0.05)
        self.assertIsNotNone(pid, "detached queue did not record a live pid")
        self.addCleanup(lambda: os.kill(pid, 15) if ac.alive(pid) else None)
        self.assertEqual(os.getsid(pid), pid)
        self.assertTrue(os.readlink(f"/proc/{pid}/fd/0").endswith("null"))
        deadline = time.time() + 10
        while time.time() < deadline and not (os.path.exists(gh_log) and Path(gh_log).read_text().strip()):
            time.sleep(0.05)
        self.assertTrue(os.path.exists(gh_log) and Path(gh_log).read_text().strip())
        second = subprocess.run(cmd + ["queue", "2"], env=env, capture_output=True, text=True, timeout=20)
        self.assertIn("another queue is running", second.stdout)
        self.assertEqual(second.returncode, 0, second.stderr + second.stdout)
        st = json.loads(Path(home, "queue", qid + ".json").read_text())
        self.assertEqual(st["status"], "done")
        self.assertEqual(st["prs"], [1])
        text = Path(log).read_text()
        self.assertIn("CLOSED, skipping", text)
        self.assertIn("QUEUE DONE", text)
        status = subprocess.run(cmd + ["queue", "status"], env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn(qid, status.stdout)
        self.assertIn("done", status.stdout)


if __name__ == "__main__":
    unittest.main()


class StopDrainIdleTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        ac.HOME = Path(self.home); ac.RUNS = ac.HOME / "runs"
        # A run that starts a child of its own: stop must take the whole group down.
        Path(self.home, "config.json").write_text(json.dumps({"repo": self.home, "agents": {
            "sleepy": {"cmd": ["sh", "-c", "sleep 60 & sleep 60"], "env": {}},
            "stubborn": {"cmd": [sys.executable, "-c",
                                 "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"],
                         "env": {}}}}))
        self.brief = Path(self.home, "brief.md"); self.brief.write_text("x")
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for p in ac.RUNS.glob("*.json") if ac.RUNS.exists() else []:
            r = json.loads(p.read_text())
            if r["status"] == "running":
                g, ps = ac.run_pids(r)
                ac.signal_run(g, ps, 9)

    def launch(self, name, agent="sleepy", force=False):
        args = type("A", (), dict(name=name, agent=agent, brief=str(self.brief), dir=self.home, model=None,
                                  effort=None, home=None, branch=None, force=force))
        ac.cmd_launch(args)

    def quiet(self, fn, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                fn(*args)
                code = 0
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else 1
        return code, out.getvalue()

    def test_stop_ends_the_run_and_its_children_and_marks_it(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.launch("s1")
        run = ac.load("s1")
        child = subprocess.run(["pgrep", "-g", str(run["pid"])], capture_output=True, text=True).stdout.split()
        self.assertGreaterEqual(len(child), 2)  # the shell and its background sleep
        code, out = self.quiet(ac.cmd_stop, type("A", (), dict(name="s1", grace=5)))
        self.assertEqual(code, 0)
        self.assertIn("stopped s1", out)
        run = ac.load("s1")
        self.assertEqual((run["status"], run["stopped_by"]), ("stopped", "you"))
        self.assertFalse(any(ac.alive(int(p)) for p in child))
        code, out = self.quiet(ac.cmd_status, type("A", (), dict(active=False, all=True)))
        self.assertIn("stopped (by you)", out)

    def test_stop_kills_after_the_grace_period_when_sigterm_is_ignored(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.launch("s2", agent="stubborn")
        time.sleep(0.5)  # let it install the SIGTERM handler
        code, out = self.quiet(ac.cmd_stop, type("A", (), dict(name="s2", grace=0.5)))
        self.assertIn("killed after", out)
        self.assertEqual(ac.load("s2")["status"], "stopped")
        self.assertFalse(ac.alive(ac.load("s2")["pid"]))

    def test_stop_refuses_a_run_that_is_not_running(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.launch("s3")
        self.quiet(ac.cmd_stop, type("A", (), dict(name="s3", grace=5)))
        with self.assertRaises(SystemExit) as e:
            ac.cmd_stop(type("A", (), dict(name="s3", grace=5)))
        self.assertIn("not running", str(e.exception))

    def test_drain_refuses_launches_until_off_and_force_overrides(self):
        code, out = self.quiet(ac.cmd_drain, type("A", (), dict(action=None, land=False, wait=False)))
        self.assertEqual(code, 0)  # nothing running: drained at once
        self.assertIn(ac.SAFE_LINE, out)
        with self.assertRaises(SystemExit) as e:
            self.launch("d1")
        self.assertIn("draining", str(e.exception))
        with contextlib.redirect_stdout(io.StringIO()):
            self.launch("d2", force=True)
        self.assertEqual(ac.load("d2")["status"], "running")
        code, out = self.quiet(ac.cmd_drain, type("A", (), dict(action=None, land=False, wait=False)))
        self.assertEqual(code, 1)
        self.assertIn("run d2 (sleepy) is running", out)
        self.quiet(ac.cmd_drain, type("A", (), dict(action="off", land=False, wait=False)))
        self.assertIsNone(ac.drain_state())
        with contextlib.redirect_stdout(io.StringIO()):
            self.launch("d3")

    def test_idle_exit_codes_for_runs_queues_and_deploys(self):
        code, out = self.quiet(ac.cmd_idle, type("A", (), dict(quiet=False)))
        self.assertEqual((code, out.strip()), (0, ac.SAFE_LINE))
        q = ac.new_queue([5]); q["pid"] = os.getpid(); ac.save_queue(q)  # a live queue process
        code, out = self.quiet(ac.cmd_idle, type("A", (), dict(quiet=False)))
        self.assertEqual(code, 1)
        self.assertIn(f"queue {q['id']} is running", out)
        ac.write_stop(q, "done", "done")
        cfgp = Path(self.home, "config.json")
        c = json.loads(cfgp.read_text()); c["deploy"] = {"workflow": "deploy.yml", "ref": "main"}
        cfgp.write_text(json.dumps(c))
        real = ac.sh
        self.addCleanup(lambda: setattr(ac, "sh", real))
        ac.sh = lambda args, **k: json.dumps([{"databaseId": 9, "status": "in_progress"}])
        code, out = self.quiet(ac.cmd_idle, type("A", (), dict(quiet=False)))
        self.assertEqual(code, 1)
        self.assertIn("deploy run 9 is in_progress", out)
        def broken(args, **k):
            raise SystemExit("command failed (1): gh run list\nHTTP 401: Bad credentials")
        ac.sh = broken
        code, out = self.quiet(ac.cmd_idle, type("A", (), dict(quiet=False)))
        self.assertEqual(code, 2)  # unknown is not idle
        self.assertIn("could not check deploys", out)


class GhRetryTest(unittest.TestCase):
    def setUp(self):
        self._run, self._sleep = ac.subprocess.run, ac.time.sleep
        self.addCleanup(lambda: (setattr(ac.subprocess, "run", self._run), setattr(ac.time, "sleep", self._sleep)))
        ac.time.sleep = lambda s: None

    def fake(self, results):
        calls = []
        def run(args, **k):
            calls.append(args)
            code, err = results[min(len(calls) - 1, len(results) - 1)]
            return subprocess.CompletedProcess(args, code, stdout="ok" if code == 0 else "", stderr=err)
        ac.subprocess.run = run
        return calls

    def test_a_github_5xx_is_retried(self):
        calls = self.fake([(1, "HTTP 502: Server Error (https://api.github.com/x)"), (0, "")])
        self.assertEqual(ac.sh(["gh", "run", "view", "1"]), "ok")
        self.assertEqual(len(calls), 2)

    def test_a_real_error_is_not_retried(self):
        calls = self.fake([(1, "HTTP 404: Not Found")])
        with self.assertRaises(SystemExit):
            ac.sh(["gh", "run", "view", "1"])
        self.assertEqual(len(calls), 1)

    def test_retries_give_up_after_the_last_wait(self):
        calls = self.fake([(1, "HTTP 503: Service Unavailable")])
        with self.assertRaises(SystemExit):
            ac.sh(["gh", "run", "view", "1"])
        self.assertEqual(len(calls), 1 + len(ac.GH_RETRY_WAITS))

    def test_other_commands_are_never_retried(self):
        calls = self.fake([(1, "HTTP 502: Server Error")])
        ac.sh(["git", "status"], check=False)
        self.assertEqual(len(calls), 1)
