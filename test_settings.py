"""A new shared server (the RPM's settings file) searches with the same settings as a new personal install (install.sh): python test_settings.py"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

here = Path(__file__).parent
SHOW = """import json, sys; sys.path.insert(0, "src")
import confidence, correction, categories, multi, pad, passages, short_forms, start_task
print("@" + json.dumps({f"{m.__name__}.{k}": repr(float(v) if isinstance(v, int) and not isinstance(v, bool) else v) for m in (confidence, correction, categories, multi, pad, passages, short_forms, start_task)
                  for k, v in vars(m).items() if k.isupper() and isinstance(v, (int, float, str, list, tuple))}))"""


def read(path: Path) -> dict:
    return dict(line.split("=", 1) for line in path.read_text().splitlines() if "=" in line and not line.startswith("#"))


def seen(settings: dict) -> dict:
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": os.environ.get("PYTHONPATH", ""), **settings, "KB_DATA": data, "NOTES_REMOTE": ""}
    out = subprocess.run([sys.executable, "-c", SHOW], cwd=here, env=env, capture_output=True, text=True, check=True).stdout
    return json.loads(out[out.rindex("@") + 1:])


data = tempfile.mkdtemp()
personal = {"CORE_MODE": "small", **read(here / "src/settings-category.env")}
server = read(here / "deploy/gnops-kb-mcp.sysconfig")
a, b = seen(personal), seen(server)
assert len(a) > 40 and a["passages.ONE"] == "True", a
assert a == b, {k: (a[k], b.get(k)) for k in a if a[k] != b.get(k)}
assert server["CORE_MODE"] == "small" and server["REFRESH_SECONDS"] == "300" and not server["GITHUB_TOKEN"]
assert a != seen({}), "the comparison sees a difference"
print("ok")
