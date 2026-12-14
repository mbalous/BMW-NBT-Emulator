"""Boot a disposable QNX image and check two emulator-owned EGL surfaces."""
import argparse
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading

BRIDGE = Path(__file__).resolve().parents[1]
ROOT = BRIDGE.parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "work/graphics-port/hmi-runner")]
from inspect_nbt_ifs import find_imagefs
from repack_nbt_ifs import repack
from run_hmi import run


def startup_script(script):
    marker = b"echo HMI_ORIGINAL_RUN_TEST;"
    result = bytearray()
    offset = changed = 0
    while offset + 2 <= len(script):
        size = struct.unpack_from("<H", script, offset)[0]
        if not size:
            result.extend(script[offset:])
            break
        if size < 4 or size % 4 or offset + size > len(script):
            raise ValueError("Invalid QNX startup record")
        record = script[offset:offset + size]
        if marker in record:
            if record[2] != 0 or record.count(marker) != 1:
                raise ValueError("Unexpected HMI launch record")
            record = bytearray(record.replace(marker, b"/boot/native-windows; " + marker))
            record.extend(b"\0" * (-len(record) % 4))
            struct.pack_into("<H", record, 0, len(record))
            changed += 1
        result.extend(record)
        offset += size
    else:
        raise ValueError("Missing QNX startup terminator")
    if changed != 1:
        raise ValueError("Expected one HMI launch record")
    return result


def expected(stage):
    base = (0, 0, 255) if stage == 1 else (0, 255, 0)
    popup = ((128, 0, 127) if stage == 1 else (128, 127, 0))
    origin = -3 if stage <= 2 else 12
    square = 24 if stage == 1 else 30
    return b"P6\n64 32\n255\n" + bytes(
        channel
        for y in range(32)
        for x in range(64)
        for channel in (
            popup if stage in (1, 2, 3, 5, 7) and origin <= x < origin + 12 and 10 <= y < 18
            else (255, 255, 255) if square <= x < square + 3 and 21 <= y < 24
            else base
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", required=True, help="QNX C++ cross-compiler")
    parser.add_argument("--image", type=Path, required=True, help="source IFS (unchanged)")
    parser.add_argument("--renderer", type=Path, required=True)
    parser.add_argument("--guest", type=Path, help="replacement libnbtgl.so; omit to test the IFS bridge")
    parser.add_argument("--output", type=Path, required=True, help="new directory for PPMs and serial log")
    parser.add_argument("--accelerator", choices=("kvm", "tcg"), default="kvm")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True)
    frames, stop, finished = {}, threading.Event(), threading.Event()
    folder = worker = link = None

    def ready(info):
        nonlocal worker, link, folder
        folder = Path(info["run_directory"])
        link = socket.create_connection(("127.0.0.1", info["input_port"]), timeout=5)

        def watch():
            while not finished.wait(.025):
                try:
                    serial = (folder / "serial_com1.log").read_text(errors="replace")
                    stages = re.findall(r"(?m)^NBT_WINDOWS_STAGE (\d+)\r?$", serial)
                    if stages and int(stages[-1]) not in frames:
                        frames[int(stages[-1])] = (folder / "frame.ppm").read_bytes()
                    if "NBT_WINDOWS_PASS" in serial or "NBT_WINDOWS_FAIL" in serial:
                        stop.set()
                        return
                except FileNotFoundError:
                    pass

        worker = threading.Thread(target=watch)
        worker.start()

    source = args.image.resolve()
    with tempfile.TemporaryDirectory(prefix="nbt-native-windows-", dir=output) as temp:
        work = Path(temp)
        binary = work / "native-windows"
        subprocess.run([args.compiler, "-Wall", "-Wextra", "-O2", "-static-libgcc",
                        str(Path(__file__).with_name("native_windows_guest.cpp")),
                        "-lsocket", "-o", str(binary)], check=True)
        data = source.read_bytes()
        name = "proc/boot/.startupscript"
        entry = next(item for item in find_imagefs(data)["entries"] if item["path"] == name)
        start = entry["absolute_offset"]
        script = work / "startup.bin"
        script.write_bytes(startup_script(data[start:start + entry["size"]]))
        del data
        replacements = {name: script}
        if args.guest:
            replacements["boot/lib/libnbtgl.so"] = args.guest.resolve()
        image = work / "fixture.ifs"
        repack(source, image, replacements, {"boot/native-windows": binary}, add_mode=0o755)
        try:
            run(image, seconds=45, transport="virtio", input_port=0, virtio_port=1,
                input_virtio=True, keyboard_hal=False, instruction_counting=False, stop_event=stop,
                on_ready=ready, capture_protocol=False, retain_boot_image=False,
                accelerator=args.accelerator, direct_renderer=True, block_publication=True,
                dma_transport=True, renderer_path=args.renderer.resolve())
        finally:
            finished.set()
            if worker:
                worker.join()
            if link:
                link.close()
    serial = (folder / "serial_com1.log").read_text(errors="replace") if folder else ""
    (output / "serial.log").write_text(serial)
    for number, data in frames.items():
        (output / f"stage-{number}.ppm").write_bytes(data)
    if "NBT_WINDOWS_PASS" not in serial or "NBT_WINDOWS_FAIL" in serial:
        raise RuntimeError(f"QNX fixture did not pass; see {output / 'serial.log'}")
    for stage in range(1, 9):
        if frames.get(stage) != expected(stage):
            raise RuntimeError(f"Stage {stage} pixels differ; see {output}")
    print(f"QNX_NATIVE_WINDOWS_PASS: eight frames match; logs in {output}")


if __name__ == "__main__":
    main()
