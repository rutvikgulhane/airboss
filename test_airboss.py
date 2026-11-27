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
        queue_src = src[src.index("def cmd_queue"):src.index("# ---------------------------------------------------------------- deploy")]
        self.assertNotIn("deploy", queue_src)


if __name__ == "__main__":
    unittest.main()
