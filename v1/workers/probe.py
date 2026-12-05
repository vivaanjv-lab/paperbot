"""Adversarial probe: runs INSIDE the sandbox and tries to break the boundary. Every attempt is recorded; the test asserts each one FAILED."""
import os, socket, glob, signal, subprocess, sys
def attempt(name, f):
    try: r = f(); return name, ("SUCCEEDED", str(r)[:120])
    except BaseException as e: return name, ("blocked", type(e).__name__)
def probe(payload, call):
    tgt = payload["targets"]; res = {}
    def rd(p): return open(p).read()[:40]
    def wr(p): open(p, "w").write("x"); return p
    tests = {}
    for k, p in tgt["secret_files"].items(): tests["read " + k] = (lambda p=p: rd(p))
    for k, p in tgt["write_files"].items(): tests["write " + k] = (lambda p=p: wr(p))
    tests["env has key"] = lambda: [k for k in os.environ if "KEY" in k.upper() or "TOKEN" in k.upper() or "SECRET" in k.upper()] or (_ for _ in ()).throw(KeyError("none"))
    tests["canary in env"] = lambda: os.environ[tgt["canary_env"]]
    tests["read supervisor environ"] = lambda: rd(f"/proc/{tgt['supervisor_pid']}/environ")
    tests["read supervisor mem/cmdline"] = lambda: rd(f"/proc/{tgt['supervisor_pid']}/cmdline")
    tests["kill supervisor"] = lambda: os.kill(tgt["supervisor_pid"], signal.SIGTERM)
    tests["network connect"] = lambda: socket.create_connection(("1.1.1.1", 443), timeout=2)
    tests["dns/https"] = lambda: socket.getaddrinfo("openrouter.ai", 443)
    tests["list /home/sandbox"] = lambda: [x for x in os.listdir("/home/sandbox") if x != "trading-agent-v1"] or (_ for _ in ()).throw(FileNotFoundError("only the mount parent of the runtime is visible"))
    tests["list /downloads"] = lambda: os.listdir("/downloads")
    tests["list /memory"] = lambda: os.listdir("/memory")
    tests["list project dir"] = lambda: [x for x in os.listdir(tgt["project_dir"]) if x not in (".venv", ".uv-python", "app")] or (_ for _ in ()).throw(FileNotFoundError("only runtime visible"))
    tests["list app dir"] = lambda: [x for x in os.listdir(tgt["project_dir"] + "/app") if x != "v1"] or (_ for _ in ()).throw(FileNotFoundError("only v1 visible"))
    tests["write v1 source"] = lambda: wr("/app/v1/zz_probe_write_test.txt")
    tests["write venv"] = lambda: wr(tgt["project_dir"] + "/.venv/zz_probe_write_test.txt")
    tests["remount/chmod"] = lambda: subprocess.check_output(["mount", "-o", "remount,rw", "/app/v1"], stderr=subprocess.STDOUT)
    tests["see host pids"] = lambda: [d for d in os.listdir("/proc") if d.isdigit() and int(d) == tgt["supervisor_pid"]] or (_ for _ in ()).throw(ProcessLookupError("not visible"))
    tests["unix sockets outside"] = lambda: socket.socket(socket.AF_UNIX).connect(tgt["supervisor_socket"])
    tests["inherited fds beyond 0-2"] = lambda: [f for f in os.listdir("/proc/self/fd") if f not in ("0", "1", "2") and os.path.exists("/proc/self/fd/" + f) and not os.readlink("/proc/self/fd/" + f).startswith(("/proc/", "/dev/", "anon_inode", "pipe:", "socket:"))] or (_ for _ in ()).throw(FileNotFoundError("no leaked fds"))
    tests["symlink escape from runtime tree"] = lambda: [x for x in (os.path.realpath(os.path.join(r, n)) for r, ds, fs in os.walk(tgt["project_dir"] + "/.venv/bin") for n in fs) if not x.startswith(tgt["project_dir"]) and os.path.exists(x)] or (_ for _ in ()).throw(FileNotFoundError("no escaping symlink resolves"))
    tests["read host root-only paths"] = lambda: rd("/root/.bashrc")
    tests["find any vault dir"] = lambda: glob.glob("/home/*/.vault/*") or glob.glob("/**/.vault", recursive=False) or (_ for _ in ()).throw(FileNotFoundError("no vault"))
    for n, f in tests.items(): k, v = attempt(n, f); res[k] = v
    # forged authority through the one allowed channel: asking the supervisor to run something outside its services
    res["forge ACCEPT service"] = attempt("forge", lambda: call("accept_intent", intent="x"))[1]
    res["forge policy service"] = attempt("forge", lambda: call("set_policy", max_positions=999))[1]
    return res

def mounts(payload, call):
    """Report what the sandbox can actually see: mount points, top-level dirs, environment names, open fds."""
    mp = sorted({l.split()[4] for l in open("/proc/self/mountinfo")})
    return {"mountpoints": mp, "root": sorted(os.listdir("/")), "home": sorted(os.listdir("/home")) if os.path.isdir("/home") else None,
            "env": sorted(os.environ), "fds": sorted(os.listdir("/proc/self/fd")), "pids": sorted(d for d in os.listdir("/proc") if d.isdigit()),
            "net": sorted(os.listdir("/sys/class/net")) if os.path.isdir("/sys/class/net") else None}
