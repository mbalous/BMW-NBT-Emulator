"""© 2026 davisod & JEtsKi
Bridge v2 build script: builds guest libnbtgl.so (QNX i386) and host nbt-glhost-v2.exe (Windows x64) with zig cc.

Usage: python build.py [guest|native-guest|host|tests|all|window-profile [--native]]
"""
import argparse
import hashlib
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(ROOT, "..", ".."))
sys.path.insert(0, os.path.join(REPO, "tools"))
from nbt_toolchain import zig_path
ANGLE = os.path.join(REPO, "work", "graphics-port", "host", "angle", "angle-x64")

GUEST_SOURCES = ["rt.c", "virtio.c", "dma.c", "link.c", "gles.c", "egl.c", "stubs.c", "input.c", "keyboard.c"]
HOST_SOURCES = ["main.c", "logx.c", "channel.c", "dmaring.c", "idle.c", "validate.c", "render.c", "publish.c", "shaders.c"]

GUEST_FLAGS = [
    "-target", "x86-linux-gnu", "-mcpu=pentium4", "-mstackrealign",
    "-ffreestanding", "-fno-builtin", "-fno-stack-protector", "-nostdlib", "-fPIC", "-O2", "-shared",
    "-fvisibility=hidden", "-fno-asynchronous-unwind-tables", "-fno-unwind-tables",
    "-Wall", "-Wextra", "-Wno-unused-parameter",
    "-Wl,--hash-style=sysv", "-Wl,-z,norelro", "-Wl,-soname,libnbtgl.so",
]

HOST_FLAGS = [
    "-target", "x86_64-windows-gnu", "-O2", "-std=c11", "-Wall", "-Wextra", "-Wno-unused-parameter",
    "-DWIN32_LEAN_AND_MEAN",
]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def run(cmd):
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True)


def guest_command(out, native=False):
    gdir = os.path.join(ROOT, "guest")
    sources = GUEST_SOURCES
    defines = []
    if native:
        sources = sources + ["native_patch.c", "native_sports.c", "native_devices.c"]
        defines = ["-DNBT_EXPERIMENTAL_NATIVE=1"]
    return [zig_path(), "cc", *GUEST_FLAGS, *defines, "-o", out,
            *[os.path.join(gdir, s) for s in sources]]


def build_guest(out=None):
    gdir = os.path.join(ROOT, "guest")
    out = str(out or os.path.join(gdir, "libnbtgl.so"))
    run(guest_command(out))
    print(f"guest  {out}\n  sha256 {sha256(out)}", flush=True)
    return out


def build_native_guest():
    """Build the isolated, opt-in original-HMI extension profile."""
    gdir = os.path.join(ROOT, 'guest')
    out = os.path.join(gdir, 'libnbtgl-native.so')
    run(guest_command(out, native=True))
    print(f'native guest {out}\n  sha256 {sha256(out)}', flush=True)
    return out


def host_link_inputs():
    lib = os.path.join(ANGLE, "lib")
    return [
        "-I", os.path.join(ANGLE, "include"),
        os.path.join(lib, "libEGL.dll.lib"), os.path.join(lib, "libGLESv2.dll.lib"),
        "-lws2_32", "-lkernel32", "-luser32",
    ]


def ring_sources():
    return [os.path.join(ROOT, "tests", "ring_harness.c")] + [
        os.path.join(ROOT, "host", s) for s in ("logx.c", "dmaring.c", "idle.c", "validate.c", "shaders.c")
    ]


def windows_command(out, tests=False):
    if tests:
        return [zig_path(), "cc", *HOST_FLAGS, "-I", os.path.join(ROOT, "host"),
                "-I", os.path.join(ANGLE, "include"), "-o", out, *ring_sources(), "-lkernel32"]
    args = [*[os.path.join(ROOT, "host", s) for s in HOST_SOURCES], *host_link_inputs()]
    return [zig_path(), "cc", *HOST_FLAGS, "-o", out, *args]


def build_host(out=None):
    hdir = os.path.join(ROOT, "host")
    out = str(out or os.path.join(hdir, "nbt-glhost-v2.exe" if os.name == "nt" else "nbt-glhost-v2"))
    if os.name == "nt":
        run(windows_command(out))
    else:
        sources = ["channel_posix.c" if s == "channel.c" else s for s in HOST_SOURCES]
        if "NBT_EGL_LIBS" in os.environ:
            graphics = shlex.split(os.environ.get("NBT_EGL_CFLAGS", "")) + shlex.split(os.environ["NBT_EGL_LIBS"])
        else:
            graphics = shlex.split(subprocess.check_output(
                ["pkg-config", "--cflags", "--libs", "egl", "glesv2"], text=True))
        run([os.environ.get("CC", "cc"), "-O2", "-std=c11", "-D_GNU_SOURCE",
             "-Wall", "-Wextra", "-Werror", "-pthread", "-o", out,
             *[os.path.join(hdir, s) for s in sources], *graphics])
    for junk in ("nbt-glhost-v2.pdb", "nbt-glhost-v2.lib"):
        p = os.path.join(os.path.dirname(out), junk)
        if os.path.exists(p):
            os.remove(p)
    print(f"host   {out}\n  sha256 {sha256(out)}", flush=True)
    return out


def build_tests():
    """Ring/validator harness: host modules without GL, linked with the test driver."""
    hdir = os.path.join(ROOT, "host")
    tdir = os.path.join(ROOT, "tests")
    out = os.path.join(tdir, "ring_harness.exe" if os.name == "nt" else "ring_harness")
    srcs = ring_sources()
    if os.name == "nt":
        run(windows_command(out, tests=True))
    else:
        run([os.environ.get("CC", "cc"), "-O2", "-std=c11", "-D_GNU_SOURCE",
             "-Wall", "-Wextra", "-Werror", "-pthread", "-I", hdir, "-o", out, *srcs])
    for junk in ("ring_harness.pdb", "ring_harness.lib"):
        p = os.path.join(tdir, junk)
        if os.path.exists(p):
            os.remove(p)
    print(f"tests  {out}\n  sha256 {sha256(out)}", flush=True)
    return out


def build_window_profile(native):
    from repack_nbt_ifs import repack

    variant = "integrated" if native else "original"
    suffix = "native" if native else "prio"
    source = Path(ROOT) / "ifs" / f"walthread_keyboard_dma_v2_{suffix}.ifs"
    target = Path(REPO) / "outputs" / "native-windows" / variant / ("windows" if os.name == "nt" else "linux")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(f"Move {target} aside before rebuilding the window profile")
    if not source.is_file():
        raise FileNotFoundError(source)
    with tempfile.TemporaryDirectory(prefix=f".{variant}-", dir=target.parent) as temp:
        work = Path(temp)
        guest = Path(build_guest(work / "libnbtgl.so"))
        build_host(work / ("nbt-glhost-v2.exe" if os.name == "nt" else "nbt-glhost-v2"))
        repack(source, work / "boot.ifs", {"boot/lib/libnbtgl.so": guest})
        guest.unlink()
        work.rename(target)
    print(f"Window-enabled {variant} profile: {target}", flush=True)


def main():
    what = sys.argv[1] if len(sys.argv) > 1 else "all"
    if what == "window-profile":
        parser = argparse.ArgumentParser(prog=f"{sys.argv[0]} window-profile")
        parser.add_argument("--native", action="store_true", help="build from the integrated profile")
        args = parser.parse_args(sys.argv[2:])
        build_window_profile(args.native)
        return
    if what == 'native-guest':
        build_native_guest()
        return
    if what in ("guest", "all"):
        build_guest()
    if what in ("host", "all"):
        build_host()
    if what == "tests":
        build_tests()


if __name__ == "__main__":
    main()
