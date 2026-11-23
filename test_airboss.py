"""Tests for airboss's renumbering and run registry. Run: python3 -m unittest -v test_airboss"""
import importlib.machinery, importlib.util, json, os, subprocess, sys, tempfile, time, unittest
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


if __name__ == "__main__":
    unittest.main()
