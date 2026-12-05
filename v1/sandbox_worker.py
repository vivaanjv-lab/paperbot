"""Runs INSIDE the sandbox. Reads one JSON line {fn, payload}, runs an allowlisted function, prints one JSON result line. Service calls go over stdout/stdin."""
import sys, json, importlib, threading
_LOCK = threading.Lock()
def call_service(name, **args):
    with _LOCK:
        sys.stdout.write(json.dumps({"service": name, "args": args}) + "\n"); sys.stdout.flush()
        r = json.loads(sys.stdin.readline())
    if "error" in r: raise RuntimeError(r["error"])
    return r["ok"]
def main():
    req = json.loads(sys.stdin.readline()); fn = req["fn"]
    if not fn.startswith("v1.workers."): print(json.dumps({"error": "not allowlisted"})); return
    mod, name = fn.split(":"); f = getattr(importlib.import_module(mod), name)
    try: out = f(req["payload"], call_service)
    except Exception as e: print(json.dumps({"error": f"{type(e).__name__}: {e}"})); return
    print(json.dumps({"result": out}))
main()
