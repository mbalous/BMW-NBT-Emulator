"""Retain real compiler-driver commands, not Bear's nested clang -cc1 captures."""
import json
from pathlib import Path

path = Path("compile_commands.json")
commands = json.loads(path.read_text(encoding="utf-8"))
drivers = [command for command in commands if "-cc1" not in command["arguments"]]
for suffix in ("/host/render.c", "/tests/ring_harness.c"):
    if not any(command["file"].endswith(suffix) for command in drivers):
        raise SystemExit(f"Missing compiler-driver command for {suffix}")
path.rename("compile_commands.raw.json")
path.write_text(json.dumps(drivers, indent=2) + "\n", encoding="utf-8")
print(f"Retained {len(drivers)} driver commands; removed "
      f"{len(commands) - len(drivers)} nested frontend captures")
