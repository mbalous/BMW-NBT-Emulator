"""Print cppcheck findings and fail on error-severity diagnostics."""
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

report_path, database_path, log_path = map(Path, sys.argv[1:])
report = ET.parse(report_path).getroot()
findings = report.find("errors")
if report.tag != "results" or report.get("version") != "2" or findings is None:
    raise SystemExit("Expected a cppcheck XML v2 report")

errors = 0
for finding in findings.findall("error"):
    severity = finding.attrib["severity"]
    location = finding.find("location")
    where = (
        f"{location.get('file')}:{location.get('line')}:" if location is not None
        else "cppcheck:"
    )
    print(f"{where} {severity}: {finding.attrib['msg']} [{finding.attrib['id']}]")
    errors += severity == "error"

print(f"cppcheck: {len(findings)} finding(s), {errors} blocking")

commands = json.loads(database_path.read_text(encoding="utf-8"))
expected = {Path(command["directory"], command["file"]).resolve() for command in commands}
checked = {
    Path(line.removeprefix("Checking ").removesuffix(" ...")).resolve()
    for line in log_path.read_text(encoding="utf-8").splitlines()
    if line.startswith("Checking ") and line.endswith(" ...")
}
missing = expected - checked
if not expected or missing:
    for path in sorted(missing):
        print(f"cppcheck did not check {path}", file=sys.stderr)
    raise SystemExit("Incomplete cppcheck translation-unit coverage")
print(f"cppcheck: checked all {len(expected)} distinct translation units")
sys.exit(1 if errors else 0)
