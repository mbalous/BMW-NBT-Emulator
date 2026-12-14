"""Export per-target analyzer commands from the Zig build's argument lists."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "work/bridge-v2"))
import build


def compile_inputs(command):
    flags, sources = [], []
    args = iter(command[2:])
    for arg in args:
        if arg == "-o":
            next(args)
        elif arg in ("-target", "-I", "-isystem", "-D", "-U"):
            flags.extend((arg, next(args)))
        elif arg.startswith(("-l", "-Wl,")) or arg == "-shared" or arg.endswith(".lib"):
            continue
        elif arg.endswith(".c"):
            sources.append(arg)
        else:
            flags.append(arg)
    if not sources or not all(Path(source).is_file() for source in sources):
        raise ValueError(f"Missing sources for {command}")
    return flags, sources


def frontend_options(zig, flags, source):
    # Zig injects target headers and defines that aren't in the build's driver arguments.
    with tempfile.TemporaryDirectory() as temp:
        command = [zig, "cc", *flags, "-v", "-c", source, "-o", str(Path(temp) / "probe.o")]
        env = os.environ | {"ZIG_LOCAL_CACHE_DIR": str(Path(temp) / "cache"),
                            "ZIG_GLOBAL_CACHE_DIR": str(Path(temp) / "global-cache")}
        result = subprocess.run(command, cwd=temp, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
    if result.returncode:
        raise SystemExit(f"Zig failed to compile {source}:\n{result.stdout}")
    lines = [shlex.split(line) for line in result.stdout.splitlines()
             if line.lstrip().startswith('"') and " -cc1 " in line]
    if len(lines) != 1 or lines[0][-1] != source:
        raise ValueError(f"Expected one Zig frontend command for {source}:\n{result.stdout}")
    return lines[0]


def analyzer_flags(frontend, flags, zig_headers, clang_headers):
    target = frontend[frontend.index("-triple") + 1]
    cpu = frontend[frontend.index("-target-cpu") + 1]
    options = ["-target", target, f"-march={cpu}", "-nostdinc"]
    args = iter(frontend)
    for arg in args:
        if arg in ("-I", "-isystem", "-D", "-U", "-include"):
            value = next(args)
            # Use explicit -I for both analyzers; Cppcheck's importer does not
            # consistently consume -isystem from compile databases.
            if arg in ("-I", "-isystem"):
                include = Path(value).resolve()
                # Builtins must match the analyzer's Clang version, not Zig's.
                if include == zig_headers:
                    include = clang_headers
                if include.is_dir():
                    options.append(f"-I{include}")
            elif arg in ("-D", "-U"):
                options.append(f"{arg}{value}")
            else:
                options.extend((arg, value))
        elif arg.startswith(("-std=", "-fgnuc-version=")) or arg in ("-mms-bitfields",):
            options.append(arg)

    args = iter(flags)
    for arg in args:
        if arg in ("-target", "-I", "-isystem", "-D", "-U"):
            next(args)
        elif not arg.startswith(("-mcpu=", "-I", "-D", "-U", "-std=")):
            options.append(arg)
    return options


def database(target, commands):
    entries = []
    clang_headers = Path(subprocess.check_output(
        ["clang-18", "-print-resource-dir"], text=True).strip(), "include").resolve()
    if not clang_headers.is_dir():
        raise FileNotFoundError(f"Clang builtin headers not found: {clang_headers}")
    zig_headers = Path(commands[0][0]).parent.joinpath("lib", "include").resolve()
    for command in commands:
        flags, sources = compile_inputs(command)
        # All sources in this build invocation share one preprocessing configuration.
        options = analyzer_flags(frontend_options(command[0], flags, sources[0]), flags,
                                 zig_headers, clang_headers)
        if f"-I{clang_headers}" not in options:
            raise ValueError(f"Zig builtin include directory missing for {target}: {zig_headers}")
        target_triple = options[1]
        if target == "windows":
            if not target_triple.startswith("x86_64-") or "-windows-" not in target_triple:
                raise ValueError(f"Unexpected Windows target {target_triple}")
        elif not target_triple.startswith("i386-") or "-ffreestanding" not in options:
            raise ValueError(f"Unexpected freestanding guest configuration: {options}")
        if ("-DNBT_EXPERIMENTAL_NATIVE=1" in options) != (target == "native-guest"):
            raise ValueError(f"Wrong native guest define for {target}")
        print(f"{target}: {target_triple}, {len(sources)} sources")
        for source in sources:
            entries.append({"directory": str(ROOT), "file": source,
                            "arguments": ["clang-18", *options, "-c", source]})
    return entries


def main():
    target, output = sys.argv[1:]
    with tempfile.TemporaryDirectory() as temp:
        unused = str(Path(temp) / "unused-output")
        if target == "windows":
            commands = [build.windows_command(unused), build.windows_command(unused, tests=True)]
        elif target in ("guest", "native-guest"):
            commands = [build.guest_command(unused, native=target == "native-guest")]
        else:
            raise SystemExit(f"Unknown analysis target: {target}")
        Path(output).write_text(json.dumps(database(target, commands), indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
