"""Install the documented Windows ANGLE distribution, never inherited binaries."""
import hashlib
import io
from pathlib import Path
import urllib.request
import zipfile

URL = ("https://github.com/mmozeiko/build-angle/releases/download/"
       "2026-10-25/angle-x64-2026-10-25.zip")
SHA256 = "811dd6060695f8484adecb72c8fae63c6591b95aec9d02be58faebeeebf4b117"
DEST = Path("work/graphics-port/host/angle/angle-x64")

with urllib.request.urlopen(URL, timeout=120) as response:
    data = response.read()
if hashlib.sha256(data).hexdigest() != SHA256:
    raise SystemExit("ANGLE archive SHA-256 mismatch")
with zipfile.ZipFile(io.BytesIO(data)) as archive:
    for member in archive.infolist():
        path = Path(member.filename)
        if path.is_absolute() or ".." in path.parts:
            raise SystemExit(f"Unsafe ANGLE archive member: {member.filename}")
    names = archive.namelist()
    prefix = next(name[:-len("include/EGL/egl.h")]
                  for name in names if name.endswith("include/EGL/egl.h"))
    for member in archive.infolist():
        if member.is_dir() or not member.filename.startswith(prefix):
            continue
        target = DEST / member.filename[len(prefix):]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(archive.read(member))
for name in ("include/EGL/egl.h", "include/GLES2/gl2.h",
             "lib/libEGL.dll.lib", "lib/libGLESv2.dll.lib",
             "bin/libEGL.dll", "bin/libGLESv2.dll"):
    if not (DEST / name).is_file():
        raise SystemExit(f"ANGLE archive is missing {name}")
print(f"ANGLE installed from {URL}; sha256={SHA256}")
