"""Tests for agentctl's renumbering and run registry. Run: python3 -m unittest -v test_agentctl"""
import importlib.machinery, importlib.util, json, os, subprocess, sys, tempfile, time, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
loader = importlib.machinery.SourceFileLoader("agentctl", str(HERE / "agentctl"))
spec = importlib.util.spec_from_loader("agentctl", loader)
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

    def test_already_above_base_is_left_alone(self):
        write(self.repo, f"{M}/V75__ours.sql")
        self.commit()
        mapping, _ = ac.renumber(self.repo, "base", M, T)
        self.assertEqual(mapping, {})
        self.assertIn("V75__ours.sql", self.names())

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


if __name__ == "__main__":
    unittest.main()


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
                                  home=None, branch="feat/x"))
        ac.cmd_launch(args)
        run = ac.load("t1")
        self.assertEqual((run["agent"], run["branch"], run["status"]), ("dummy", "feat/x", "running"))
        for _ in range(50):
            if ac.refresh(ac.load("t1"))["status"] != "running":
                break
            time.sleep(0.1)
        self.assertEqual(ac.load("t1")["status"], "exited")
        self.assertIn("brief was: do the thing", Path(run["log"]).read_text())
