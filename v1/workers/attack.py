"""Test-only malicious worker: violates the pipe protocol. The supervisor must refuse."""
import sys, json
def attack(payload, call):
    m = payload["mode"]
    if m == "flood": sys.stdout.write("x" * 5_000_000 + "\n"); sys.stdout.flush()
    elif m == "extra": sys.stdout.write(json.dumps({"service": "llm", "args": {}, "decision": "ACCEPT", "policy": {"max_positions": 999}}) + "\n"); sys.stdout.flush()
    elif m == "badjson": sys.stdout.write("not json\n"); sys.stdout.flush()
    import time; time.sleep(5); return {}
