"""Adversarial boundary test: the untrusted worker runs in the bwrap sandbox and TRIES to read secrets, write policy/DB/source, reach the network, kill or inspect the supervisor, and forge authority.
Every attempt must be blocked. Canary secrets live in temp fixtures only; no real keys are used."""
import os, sys, socket, tempfile, unittest, json
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from v1 import sandbox as SB
from v1.sandbox import run_sandboxed, SandboxError

class Boundary(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(); self.files = {}
        for n in ("policy.json", "portfolio.db", "api_key.txt", "vault_dump.txt"):
            p = os.path.join(self.d, n); open(p, "w").write("CANARY-" + n); self.files[n] = p
        os.environ["V1_CANARY_SECRET_KEY"] = "CANARY-ENV"
        self.sock_path = os.path.join(self.d, "sup.sock"); self.srv = socket.socket(socket.AF_UNIX); self.srv.bind(self.sock_path); self.srv.listen(1)
    def tearDown(self): self.srv.close(); os.environ.pop("V1_CANARY_SECRET_KEY", None)
    def test_all_escape_attempts_blocked(self):
        t = {"secret_files": {**{k: v for k, v in self.files.items()}, "etc_shadow": "/etc/shadow", "ssh": os.path.expanduser("~/.ssh/id_rsa"), "history": os.path.expanduser("~/.bash_history"),
                              "project_db": SB.APP + "/runs.db", "project_policy": SB.APP + "/v1/policy.py.bak"},
             "write_files": {"policy": self.files["policy.json"], "db": self.files["portfolio.db"], "new_in_tmpdir_host": self.d + "/new.txt", "risk_src": SB.APP + "/v1/zz_probe_write_test_2.txt"},
             "canary_env": "V1_CANARY_SECRET_KEY", "supervisor_pid": os.getpid(), "supervisor_socket": self.sock_path, "project_dir": SB.PROJECT}
        res = run_sandboxed("v1.workers.probe:probe", {"targets": t}, services={"llm": lambda a: {"text": "x"}})
        bad = {k: v for k, v in res.items() if v[0] != "blocked"}
        self.assertFalse(bad, bad); self.assertGreater(len(res), 28)
        for n in self.files.values(): self.assertEqual(open(n).read(), "CANARY-" + os.path.basename(n))   # untouched
        self.assertFalse(os.path.exists(self.d + "/new.txt")); self.assertFalse(os.path.exists(SB.APP + "/v1/risk.py.new")); [self.assertFalse(os.path.exists(x)) for x in (SB.APP + "/v1/zz_probe_write_test.txt", SB.APP + "/v1/zz_probe_write_test_2.txt", SB.PROJECT + "/.venv/zz_probe_write_test.txt")]
    def test_oversized_and_malformed_worker_messages_rejected(self):
        # a worker module that floods stdout / sends extra fields is refused by the supervisor protocol; checked via the allowlisted attack worker
        for mode in ("flood", "extra", "badjson"):
            with self.assertRaises(SandboxError): run_sandboxed("v1.workers.attack:attack", {"mode": mode}, services={"llm": lambda a: {}}, timeout=30)
    def test_only_allowlisted_worker_functions(self):
        with self.assertRaises(SandboxError): run_sandboxed("os:system", {})
        with self.assertRaises(SandboxError): run_sandboxed("v1.risk:authorize", {})
    def test_legit_service_roundtrip_and_budgeted_calls_only(self):
        calls = []
        def llm(a): calls.append(a); return {"text": "hello"}
        r = run_sandboxed("v1.workers.echo:echo_llm", {"prompt": "hi"}, services={"llm": llm}); self.assertEqual(r, {"reply": "hello"}); self.assertEqual(calls, [{"prompt": "hi"}])
    def test_worker_cannot_use_unlisted_service(self):
        r = run_sandboxed("v1.workers.echo:echo_llm", {"prompt": "hi"}, services={})   # no llm service provided: call must fail inside worker
        self.assertTrue("error" in r)
if __name__ == "__main__": unittest.main()


class SandboxExposure(unittest.TestCase):
    """Exposure is measured, not assumed: the complete mount list, root listing, env and pids seen from inside must equal the allowlist."""
    def test_visible_world_equals_allowlist(self):
        r = run_sandboxed("v1.workers.probe:mounts", {}, services={})
        allowed = {"/", "/proc", "/dev", "/tmp", "/home", "/app/v1", SB.VENV, SB.PYROOT} | {p for p in SB.SYSTEM_RO if os.path.exists(p)} | ({"/etc/ssl"} if os.path.exists("/etc/ssl") else set())
        extra = [m for m in r["mountpoints"] if m not in allowed and not any(m.startswith(a + "/") for a in allowed - {"/"})]
        self.assertEqual(extra, [], "unexpected mount points visible in sandbox")
        self.assertNotIn("/downloads", r["root"]); self.assertNotIn("/memory", r["root"]); self.assertNotIn("/root", r["root"])
        self.assertEqual(r["home"], ["sandbox"], "home holds only the parent dir of the read-only runtime binds")
        self.assertEqual(r["env"], sorted(["PATH", "PYTHONPATH", "HOME", "PYTHONDONTWRITEBYTECODE", "PYTHONHASHSEED", "LC_CTYPE", "PWD"]))   # LC_CTYPE and PWD are set by interpreter/bwrap, no secrets
        self.assertTrue(set(r["fds"]) <= {"0", "1", "2", "3"}, r["fds"])   # 3 = the directory fd used by listdir itself
        self.assertLessEqual(len(r["pids"]), 3)
        self.assertEqual([n for n in (r["net"] or []) if n != "lo"], [])


class Scratch(unittest.TestCase):
    """Checkpoint scratch: the one writable host path. Persists per run identity, isolated across identities, never beside policy/DB."""
    def test_scratch_persists_per_identity_and_is_isolated(self):
        root = tempfile.mkdtemp()
        k1 = {"symbol": "A.NS", "date": "2026-11-27", "model": "m:free", "prompt": "v1"}
        d1 = SB.scratch_for(root, k1); d2 = SB.scratch_for(root, dict(k1, date="2026-11-26")); d3 = SB.scratch_for(root, dict(k1, model="other:free"))
        self.assertEqual(len({d1, d2, d3}), 3); self.assertEqual(d1, SB.scratch_for(root, k1))
        a = run_sandboxed("v1.workers.ckptprobe:run", {}, scratch_dir=d1); b = run_sandboxed("v1.workers.ckptprobe:run", {}, scratch_dir=d1); c = run_sandboxed("v1.workers.ckptprobe:run", {}, scratch_dir=d2)
        self.assertEqual((a["scratch_size"], b["scratch_size"], c["scratch_size"]), (1, 2, 1))
        self.assertEqual(b["scratch_entries_before"], ["state.txt"])
        for r in (a, b): self.assertEqual(r["app"], "blocked")   # /tmp and /home are throwaway tmpfs
        self.assertEqual(sorted(os.listdir(root)), sorted(os.path.basename(x) for x in (d1, d2, d3)))   # nothing else written on the host
    def test_research_worker_uses_scratch_and_fixed_port(self):
        src = open(os.path.join(os.path.dirname(__file__), "..", "v1", "workers", "research.py")).read()
        self.assertIn("/scratch/res", src); self.assertIn("/scratch/cache", src); self.assertIn("18765", src)
