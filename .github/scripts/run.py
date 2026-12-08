"""Run one CI check with retained output, an exit status, and a process-tree bound."""
import os
from pathlib import Path
import signal
import subprocess
import sys

seconds, name, *command = sys.argv[1:]
logs = Path("ci-logs")
logs.mkdir(exist_ok=True)
path = logs / f"{name}.log"
print("+", subprocess.list2cmdline(command), flush=True)
with path.open("wb") as output:
    child = subprocess.Popen(
        command, stdout=output, stderr=subprocess.STDOUT,
        start_new_session=os.name != "nt",
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
    )
    try:
        result = child.wait(timeout=int(seconds))
    except subprocess.TimeoutExpired:
        print(f"::error::{name} exceeded {seconds}s; terminating its process tree")
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(child.pid), "/T", "/F"], check=True)
        else:
            os.killpg(child.pid, signal.SIGKILL)
        child.wait()
        result = 124
print(path.read_text(encoding="utf-8", errors="replace"), end="", flush=True)
step_output = os.environ.get("GITHUB_OUTPUT")
if step_output:
    with open(step_output, "a", encoding="utf-8") as output:
        output.write(f"exit_code={result}\n")
summary = os.environ.get("GITHUB_STEP_SUMMARY")
if summary:
    with open(summary, "a", encoding="utf-8") as output:
        output.write(f"- `{name}`: {'PASS' if result == 0 else f'FAIL (exit {result})'}\n")
sys.exit(result if result >= 0 else 1)
