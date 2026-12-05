"""Secure-config resolution for the provider key. The key FILE PATH comes from the environment (NVIDIA_API_KEY_FILE); no path or key is shipped in code or config, and the path is never printed."""
import os, sys
def nvidia_keyfile():
    p = os.environ.get("NVIDIA_API_KEY_FILE")
    if not p or not os.path.isfile(p): sys.exit("set NVIDIA_API_KEY_FILE to a file containing your NVIDIA API key (file contents are never logged)")
    return p
