"""Test worker: shows what a sandbox sees of /scratch and that only /scratch persists."""
import os
def run(payload, call):
    out = {"scratch_entries_before": sorted(os.listdir("/scratch")) if os.path.isdir("/scratch") else None}
    open("/scratch/state.txt", "a").write("x")
    out["scratch_size"] = os.path.getsize("/scratch/state.txt")
    for name, path in (("tmp", "/tmp/zz"), ("app", "/app/v1/zz"), ("home", "/home/zz")):
        try: open(path, "w").write("x"); out[name] = "WROTE"
        except Exception as e: out[name] = "blocked"
    return out
