"""Print cppcheck findings and fail on error-severity diagnostics."""
import sys
import xml.etree.ElementTree as ET

report = ET.parse(sys.argv[1]).getroot()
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
sys.exit(1 if errors else 0)
