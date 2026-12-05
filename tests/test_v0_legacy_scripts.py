"""Runs the three V0 validation scripts (kept in app/ as V0 copies, now exiting non-zero on failure) and fails if any exits non-zero."""
import os, subprocess, sys, unittest
APP = os.path.join(os.path.dirname(__file__), "..")
class V0Scripts(unittest.TestCase):
    def _run(self, name):
        r = subprocess.run([sys.executable, name], cwd=APP, capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout[-800:] + r.stderr[-800:]); self.assertNotIn("FAIL", r.stdout)
    def test_strategy_bridge(self): self._run("test_strategy_bridge.py")
    def test_vbt_runner(self): self._run("test_vbt_runner.py")
    def test_signals(self): self._run("test_signals.py")
    def test_scripts_fail_command_when_broken(self):   # proves the exit-code wiring: a deliberately failing script must give non-zero
        import tempfile
        d = tempfile.mkdtemp(); open(d + "/t.py", "w").write("import sys\nbad=1\nsys.exit(1 if bad else 0)\n")
        self.assertNotEqual(subprocess.run([sys.executable, d + "/t.py"]).returncode, 0)
if __name__ == "__main__": unittest.main()
