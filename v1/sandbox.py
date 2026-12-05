"""Trusted-side runner for UNTRUSTED components (research / strategy / LLM-facing code).
Boundary: the untrusted component runs in a bubblewrap sandbox built from a MINIMAL MOUNT ALLOWLIST (not a read-only copy of the host): no network, own PID/IPC/UTS/user/cgroup namespaces,
empty environment, empty tmpfs home and /tmp. It can see only: the Python runtime and venv (read-only), the v1 package source (read-only) and a read-only scratch input dir the caller names.
It cannot see: the policy file, the portfolio DB, API keys, the vault, supervisor memory/environment (/proc is the sandbox's own), /downloads, /memory, other projects.
Its only channel is JSON lines on stdin/stdout to this process, which keeps the risk governor, policy, DB handle, provider key and budget ledger.
Threat model (from the brief): the strategy/research/LLM components must not bypass the governor, raise their own limits or change policy. NOT a defence against a human with a host shell as the same OS user."""
import json, os, subprocess, sys, threading, time
HERE = os.path.dirname(os.path.abspath(__file__)); APP = os.path.dirname(HERE); PROJECT = os.path.dirname(APP)
VENV = os.path.join(PROJECT, ".venv"); PYROOT = os.path.join(PROJECT, ".uv-python")
SYSTEM_RO = ["/usr", "/bin", "/lib", "/lib64", "/sbin"]
ALLOWED_FN_PREFIX = "v1.workers."

class SandboxError(RuntimeError): pass

def scratch_for(root, key):
    """Dedicated per-run scratch dir named by a hash of the run identity (symbol, date, model, prompt/config version...). The supervisor NEVER reads or deserializes its contents."""
    import hashlib
    d = os.path.join(root, hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:24]); os.makedirs(d, exist_ok=True); return d

def bwrap_cmd(ro_input_dir=None, extra_ro=(), scratch_dir=None):
    c = ["bwrap", "--die-with-parent", "--unshare-all", "--clearenv", "--new-session", "--cap-drop", "ALL", "--tmpfs", "/home", "--tmpfs", "/tmp"]
    for p in SYSTEM_RO:
        if os.path.exists(p): c += ["--ro-bind", p, p]
    c += ["--ro-bind", "/etc/ssl", "/etc/ssl"] if os.path.exists("/etc/ssl") else []
    for src, dst in ((VENV, VENV), (PYROOT, PYROOT), (os.path.join(APP, "v1"), "/app/v1")): c += ["--ro-bind", src, dst]
    for p in extra_ro: c += ["--ro-bind", p, p]
    if ro_input_dir: c += ["--ro-bind", ro_input_dir, "/input"]
    if scratch_dir: c += ["--bind", scratch_dir, "/scratch"]   # the ONLY writable host path: untrusted checkpoint scratch, never policy/DB
    c += ["--proc", "/proc", "--dev", "/dev", "--chdir", "/tmp", "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "PYTHONPATH", "/app",
          "--setenv", "HOME", "/tmp", "--setenv", "PYTHONDONTWRITEBYTECODE", "1", "--setenv", "PYTHONHASHSEED", "0"]
    return c + [os.path.join(VENV, "bin", "python"), "-B", "-m", "v1.sandbox_worker"]

def run_sandboxed(fn, payload, services=None, ro_input_dir=None, timeout=120, scratch_dir=None):
    """fn: 'v1.workers.<module>:<function>' (allowlisted prefix). services: {name: callable(dict)->dict} that the untrusted side may call over the pipe (e.g. 'llm').
    Returns the worker's JSON result. The services run HERE, on the trusted side."""
    if not fn.startswith(ALLOWED_FN_PREFIX): raise SandboxError("worker function not allowlisted")
    services = services or {}
    p = subprocess.Popen(bwrap_cmd(ro_input_dir, scratch_dir=scratch_dir), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1, close_fds=True)
    timer = threading.Timer(timeout, p.kill); timer.start()
    try:
        p.stdin.write(json.dumps({"fn": fn, "payload": payload}) + "\n"); p.stdin.flush()
        MAXLINE = 4_000_000
        while True:
            line = p.stdout.readline(MAXLINE + 1)
            if not line: break
            if len(line) > MAXLINE: raise SandboxError('worker protocol violation (oversized message)')
            try: m = json.loads(line)
            except Exception: raise SandboxError("worker protocol violation (non-JSON line)")
            if not isinstance(m, dict): raise SandboxError("worker protocol violation")
            if "result" in m: return m["result"]
            if m.get("error"): raise SandboxError("worker error: " + str(m["error"])[:500])
            if set(m) - {"service", "args"} or not isinstance(m.get("args", {}), dict): raise SandboxError("worker protocol violation (unexpected fields)")
            svc = m.get("service")
            if svc not in services: p.stdin.write(json.dumps({"error": f"service {svc!r} not available"}) + "\n"); p.stdin.flush(); continue
            try: resp = {"ok": services[svc](m.get("args", {}))}
            except Exception as e: resp = {"error": f"{type(e).__name__}: {str(e)[:300]}"}
            p.stdin.write(json.dumps(resp) + "\n"); p.stdin.flush()
        raise SandboxError("worker exited without a result: " + (p.stderr.read() or "")[-500:])
    finally:
        timer.cancel()
        try: p.kill()
        except Exception: pass
