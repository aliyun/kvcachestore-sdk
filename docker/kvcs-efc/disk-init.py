#!/usr/bin/env python3
"""kvcs-disk-init: first-time ussfs initialization of the EFC data disks on one node.

plan  inspects every device and writes nothing; succeeds only when all are formatted.
apply formats the devices that are safe and unformatted, and skips formatted ones.

Every device is inspected before any is written, so one unsafe device leaves the
whole node untouched. The latest report is atomically replaced in --report-dir and
echoed to stdout.
"""
from __future__ import annotations

import argparse
import datetime
import errno
import json
import math
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple, TypedDict

SPDK: str = "/usr/bin/spdk_fs_tool"
DISK_OPS: str = "/usr/bin/kvcs-disk-ops"


class Identity(TypedDict):
    realpath: str
    major_minor: str
    size_bytes: int
    serial: str
    wwid: str


class DeviceResult(TypedDict):
    device: str
    status: str
    reason: str
    identity: Optional[Identity]
    warnings: List[str]
    before_status: str
    after_status: str


class Report(TypedDict):
    node: str
    mode: str
    start: str
    end: Optional[str]
    overall_success: bool
    errors: List[str]
    devices: List[DeviceResult]


class Rejected(RuntimeError):
    pass


class ProbeUnknown(RuntimeError):
    pass


class ReportPersistenceError(OSError):
    pass


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def log(message: str) -> None:
    print(message, flush=True)


def run_command(args: Sequence[str], timeout: float) -> Tuple[int, str]:
    log("COMMAND " + shlex.join(args))
    result = subprocess.run(
        list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", timeout=timeout,
    )
    if result.stdout:
        print(result.stdout, end="" if result.stdout.endswith("\n") else "\n", flush=True)
    return result.returncode, result.stdout


class DeviceOps:
    def __init__(
        self, timeout: float, *, sys_root: Path = Path("/sys"), proc_root: Path = Path("/proc"),
    ) -> None:
        self.timeout: float = timeout
        self.force: bool = False
        self.sys_root: Path = sys_root
        self.proc_root: Path = proc_root
        self.tools: Dict[str, str] = {
            "spdk": SPDK, "disk_ops": DISK_OPS, "wipefs": "wipefs", "blkdiscard": "blkdiscard",
        }

    def command(self, args: Sequence[str]) -> Tuple[int, str]:
        return run_command(args, self.timeout)

    def dependencies(self) -> None:
        for name, executable in self.tools.items():
            resolved = executable if os.path.isabs(executable) else shutil.which(executable)
            if not resolved or not Path(resolved).is_file() or not os.access(resolved, os.X_OK):
                raise Rejected(f"missing executable dependency: {executable}")
            self.tools[name] = resolved

    def stat_device(self, device: str) -> os.stat_result:
        return os.stat(device)

    def sys_device(self, identity: Identity) -> Path:
        return (self.sys_root / "dev/block" / identity["major_minor"]).resolve(strict=True)

    def identity(self, device: str) -> Identity:
        path = Path(device)
        if not path.is_absolute() or ".." in path.parts or not str(path).startswith("/dev/"):
            raise Rejected("device must be an absolute path beneath /dev without traversal")
        realpath = os.path.realpath(device)
        if not realpath.startswith("/dev/"):
            raise Rejected("device resolves outside /dev")
        info = self.stat_device(device)
        if not stat.S_ISBLK(info.st_mode):
            raise Rejected("not a block device")
        major_minor = f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"
        sysdev = (self.sys_root / "dev/block" / major_minor).resolve(strict=True)
        if (sysdev / "partition").exists():
            raise Rejected("partition rather than whole disk")
        size = int((sysdev / "size").read_text().strip()) * 512
        if size <= 0:
            raise Rejected("invalid device size")
        serial = self.read_token(sysdev, ("device/serial",))
        wwid = self.read_token(sysdev, ("device/wwid", "wwid"))
        return Identity(realpath=realpath, major_minor=major_minor, size_bytes=size, serial=serial, wwid=wwid)

    def read_token(self, sysdev: Path, fields: Sequence[str]) -> str:
        for field in fields:
            try:
                token = (sysdev / field).read_text().strip()
            except FileNotFoundError:
                continue
            if token:
                return token
        return "-"

    def lvm_uuid(self, sysdev: Path) -> Optional[str]:
        try:
            uuid = (sysdev / "dm" / "uuid").read_text().strip()
        except (FileNotFoundError, NotADirectoryError):
            return None
        return uuid if uuid.startswith("LVM-") else None

    def validate_physical(self, sysdev: Path) -> None:
        try:
            relative = sysdev.relative_to((self.sys_root / "devices").resolve(strict=True))
        except ValueError as exc:
            raise Rejected("block sysfs path is not beneath /sys/devices") from exc
        if self.lvm_uuid(sysdev) is not None:
            return
        if (
            "virtual" in relative.parts
            or re.fullmatch(r"(?:loop\d+|dm-\d+|md\d+)", sysdev.name)
            or any((sysdev / name).exists() for name in ("loop", "dm", "md"))
            or not (sysdev / "device").exists()
        ):
            raise Rejected("not a physical whole disk or LVM logical volume; loop/md/non-LVM dm devices are forbidden")
        slaves = sysdev / "slaves"
        if slaves.exists() and any(slaves.iterdir()):
            raise Rejected("stacked block device has slaves")

    def require_unclaimed(self, device: str) -> None:
        # Btrfs mountinfo uses an anonymous devno; O_EXCL checks the kernel block-device claim.
        try:
            descriptor = os.open(device, os.O_RDONLY | os.O_EXCL)
        except OSError as exc:
            if exc.errno == errno.EBUSY:
                raise Rejected("device mounted or claimed by another subsystem") from exc
            raise
        os.close(descriptor)

    def require_idle(self, device: str, identity: Identity) -> None:
        sysdev = self.sys_device(identity)
        self.validate_physical(sysdev)
        partitions = [entry.parent for entry in sysdev.glob("*/partition")]
        if (sysdev / "partition").exists() or (partitions and not self.force):
            raise Rejected("disk has partitions")
        device_numbers = {identity["major_minor"]}
        devnos = {self.stat_device(device).st_rdev}
        for member in [sysdev, *partitions]:
            if (member / "ro").read_text().strip() != "0":
                raise Rejected("read-only device")
            if any((member / "holders").iterdir()):
                raise Rejected("device has holders; a partition/dm/md layer is stacked on it")
            if member != sysdev:
                major_minor = (member / "dev").read_text().strip()
                major, minor = major_minor.split(":")
                device_numbers.add(major_minor)
                devnos.add(os.makedev(int(major), int(minor)))
        if self.force:
            self.require_unclaimed(device)
        for proc in self.proc_root.iterdir():
            if not proc.name.isdigit():
                continue
            try:
                comm = (proc / "comm").read_text().strip()
                cmdline = (proc / "cmdline").read_bytes().split(b"\0")[0]
                executable = os.path.basename(os.fsdecode(cmdline))
                if comm == "kvcs_efc_server" or executable == "kvcs_efc_server":
                    raise Rejected(f"EFC is running on this node (pid {proc.name})")
                try:
                    mounts = (proc / "mountinfo").read_text()
                except OSError as exc:
                    # A zombie has no mount namespace left and the kernel answers EINVAL.
                    if exc.errno != errno.EINVAL:
                        raise
                    status = (proc / "status").read_text()
                    if re.search(r"^State:\s+[ZXx]\b", status, re.MULTILINE):
                        continue
                    raise
                for line in mounts.splitlines():
                    fields = line.split()
                    if len(fields) < 6 or "-" not in fields:
                        raise Rejected(f"malformed mountinfo for pid {proc.name}")
                    if fields[2] in device_numbers:
                        raise Rejected(f"device mounted in pid {proc.name} mount namespace")
                descriptors = list((proc / "fd").iterdir())
            except FileNotFoundError:
                if not proc.exists():
                    continue
                raise Rejected(f"incomplete /proc safety view for pid {proc.name}")
            for descriptor in descriptors:
                try:
                    info = descriptor.stat()
                except FileNotFoundError:
                    continue
                if stat.S_ISBLK(info.st_mode) and info.st_rdev in devnos:
                    raise Rejected(f"pid {proc.name} has the raw block device open")
        for line in (self.proc_root / "swaps").read_text().splitlines()[1:]:
            fields = line.split()
            if not fields:
                continue
            source = re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), fields[0])
            # Swap paths are host paths; resolve them through the host root (requires hostPID).
            info = self.stat_device(str(self.proc_root / "1/root" / source.lstrip("/")))
            if (stat.S_ISBLK(info.st_mode) and info.st_rdev in devnos) or (
                stat.S_ISREG(info.st_mode)
                and f"{os.major(info.st_dev)}:{os.minor(info.st_dev)}" in device_numbers
            ):
                raise Rejected("device is active swap or backs an active swapfile")

    def format_state(self, device: str) -> str:
        rc, _ = self.command([
            self.tools["disk_ops"], "is-formatted", "--spdk-tool", self.tools["spdk"], device,
        ])
        if rc == 0:
            return "SKIPPED"
        if rc == 1:
            return "UNFORMATTED"
        raise ProbeUnknown(f"is-formatted returned {rc}; state unknown")

    def inspect(self, device: str, identity: Identity, warnings: List[str]) -> str:
        self.require_idle(device, identity)
        state = self.format_state(device)
        if state == "UNFORMATTED":
            rc, output = self.command([
                self.tools["wipefs"], "--no-act", "--noheadings", "--output", "TYPE", device,
            ])
            if rc != 0:
                raise ProbeUnknown(f"wipefs --no-act failed with exit {rc}")
            if output.strip():
                if not self.force:
                    raise Rejected(f"non-ussfs signature exists; refuse to erase: {output.strip()}")
                warning = f"WILL_ERASE {device}: {output.strip()}"
                if warning not in warnings:
                    warnings.append(warning)
                log(warning)
        return state

    def assert_unchanged(self, device: str, before: Identity) -> None:
        if self.identity(device) != before:
            raise Rejected("device identity changed before write")

    def erase_signatures(self, device: str, identity: Identity) -> None:
        sysdev = self.sys_device(identity)
        targets: List[Tuple[str, str]] = []
        for entry in sorted(sysdev.glob("*/partition")):
            partition = entry.parent
            path = str(self.proc_root / "1/root/dev" / partition.name)
            targets.append((path, (partition / "dev").read_text().strip()))
        for target, expected_devno in [*targets, (device, identity["major_minor"])]:
            self.assert_unchanged(device, identity)
            self.require_idle(device, identity)
            info = self.stat_device(target)
            major_minor = f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"
            if not stat.S_ISBLK(info.st_mode) or major_minor != expected_devno:
                raise Rejected("partition device identity mismatch")
            rc, _ = self.command([self.tools["wipefs"], "--all", "--force", target])
            if rc != 0:
                raise RuntimeError(f"signature erase failed with exit {rc}: {target}")
            rc, output = self.command([
                self.tools["wipefs"], "--no-act", "--noheadings", "--output", "TYPE", target,
            ])
            if rc != 0 or output.strip():
                raise ProbeUnknown(f"post-erase verification did not confirm no signatures: {target}")
        if any(sysdev.glob("*/partition")):
            raise ProbeUnknown("kernel partition table remains after signature erase")
        self.require_idle(device, identity)

    def discard(self, device: str) -> Tuple[int, str]:
        return self.command([self.tools["blkdiscard"], device])

    def format(self, device: str) -> Tuple[int, str]:
        return self.command([
            self.tools["spdk"], "--format", f"--addr={device}", "--access_mode=2",
            "--alloc_block_size=256", "--partition=0", "--force", "--enable_lvm_start",
        ])


def atomic_report(directory: Path, report: Report) -> None:
    fd, name = tempfile.mkstemp(prefix=".report-", suffix=".tmp", dir=str(directory))
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, directory / "report.json")
    finally:
        temporary.unlink(missing_ok=True)


class ReportStore:
    def __init__(self, directory: Path) -> None:
        self.directory: Path = directory

    def save(self, report: Report) -> None:
        try:
            atomic_report(self.directory, report)
        except OSError as exc:
            raise ReportPersistenceError(f"report persistence failed at {self.directory}: {exc}") from exc


def block_pending(report: Report, reason: str) -> None:
    for row in report["devices"]:
        if row["status"] in ("UNFORMATTED", "BLOCKED"):
            row.update(status="BLOCKED", reason=reason)


def validate_arguments(args: argparse.Namespace) -> None:
    if not args.node_name or not args.node_name.strip():
        raise Rejected("--node-name/NODE_NAME is required")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        raise Rejected("--timeout must be finite and positive")
    if not args.devices:
        raise Rejected("device list must not be empty")


def preflight(report: Report, ops: DeviceOps, store: ReportStore) -> None:
    seen: Dict[str, str] = {}
    for row in report["devices"]:
        device = row["device"]
        try:
            identity = ops.identity(device)
            row["identity"] = identity
            alias = seen.get(identity["major_minor"])
            if alias is not None:
                raise Rejected(f"duplicate device alias of {alias}: {identity['major_minor']}")
            seen[identity["major_minor"]] = device
            state = ops.inspect(device, identity, row["warnings"])
            row.update(status=state, before_status=state,
                       reason="already ussfs" if state == "SKIPPED" else "safe to format")
        except (ProbeUnknown, subprocess.TimeoutExpired) as exc:
            row.update(status="UNKNOWN", before_status="UNKNOWN", reason=str(exc))
        except (OSError, ValueError, Rejected) as exc:
            row.update(status="REJECTED", before_status="REJECTED", reason=str(exc))
        store.save(report)


def apply_one(row: DeviceResult, ops: DeviceOps, report: Report, store: ReportStore) -> None:
    device = row["device"]
    before = row["identity"]
    if before is None:
        raise Rejected("missing preflight identity")
    ops.assert_unchanged(device, before)
    state = ops.inspect(device, before, row["warnings"])
    row["after_status"] = state
    if state == "SKIPPED":
        row.update(status="SKIPPED", reason="already ussfs at write-time recheck")
        return
    if state != "UNFORMATTED":
        raise ProbeUnknown(f"device no longer safe to format: {state}")
    if ops.force:
        store.save(report)
        ops.erase_signatures(device, before)
    rc, _ = ops.discard(device)
    if rc != 0:
        warning = f"WARN: {device}: TRIM failed (exit {rc}); continuing with format"
        row["warnings"].append(warning)
        log(warning)
    rc, _ = ops.format(device)
    if rc != 0:
        raise RuntimeError(f"format failed with exit {rc}")
    state = ops.format_state(device)
    row["after_status"] = state
    if state != "SKIPPED":
        raise RuntimeError("post-format verification did not confirm ussfs")
    row.update(status="FORMATTED", reason="format succeeded and postcheck confirmed ussfs")


def summarize(report: Report) -> None:
    for row in report["devices"]:
        log(f"DEVICE {row['device']} {row['status']}: {row['reason']}")
    log(f"RESULT node={report['node']} mode={report['mode']} success={report['overall_success']}")
    log("REPORT " + json.dumps(report, ensure_ascii=False, separators=(",", ":")))


def execute(args: argparse.Namespace, ops_factory: Callable[[float], DeviceOps]) -> int:
    report: Report = {
        "node": args.node_name or "", "mode": args.mode, "start": now(), "end": None,
        "overall_success": False, "errors": [],
        "devices": [DeviceResult(
            device=device, status="BLOCKED", reason="not inspected", identity=None,
            warnings=[], before_status="UNKNOWN", after_status="UNKNOWN",
        ) for device in args.devices],
    }
    store = ReportStore(args.report_dir)
    can_save: bool = False
    try:
        if not args.report_dir.is_absolute() or not args.report_dir.is_dir():
            raise Rejected("report-dir must be an existing absolute directory")
        can_save = True
        validate_arguments(args)
        store.save(report)
        ops = ops_factory(args.timeout)
        ops.force = args.force
        ops.dependencies()
        preflight(report, ops, store)
        if any(row["status"] not in ("SKIPPED", "UNFORMATTED") for row in report["devices"]):
            block_pending(report, "node preflight failed; no disk on this node is written")
            store.save(report)
        elif args.mode == "apply":
            for row in report["devices"]:
                if row["status"] != "UNFORMATTED":
                    continue
                try:
                    apply_one(row, ops, report, store)
                except ReportPersistenceError:
                    raise
                except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
                    row.update(status="FAILED", reason=str(exc))
                store.save(report)
        for row in report["devices"]:
            if row["status"] == "UNFORMATTED":
                report["errors"].append(f"{row['device']}: UNFORMATTED: apply would format it")
            elif row["status"] not in ("SKIPPED", "FORMATTED"):
                report["errors"].append(f"{row['device']}: {row['status']}: {row['reason']}")
        report["overall_success"] = not report["errors"]
    except Exception as exc:
        reason = str(exc)
        report["errors"].append(reason)
        report["overall_success"] = False
        block_pending(report, reason)
        log("ERROR: " + reason)
    finally:
        report["end"] = now()
        if can_save:
            try:
                store.save(report)
            except OSError as exc:
                report["overall_success"] = False
                report["errors"].append(str(exc))
                log("ERROR: " + str(exc))
        summarize(report)
    return 0 if report["overall_success"] else 1


def main(argv: Optional[Sequence[str]] = None, ops_factory: Callable[[float], DeviceOps] = DeviceOps) -> int:
    parser = argparse.ArgumentParser(
        prog="kvcs-disk-init",
        description="Inspect (plan) or ussfs-format (apply) the EFC data disks of this node.",
    )
    parser.add_argument("--mode", choices=("plan", "apply"), required=True)
    parser.add_argument("--force", action="store_true", help="erase non-ussfs signatures and idle partition tables before apply; existing ussfs is skipped")
    parser.add_argument("--node-name", default=os.environ.get("NODE_NAME") or os.uname().nodename)
    parser.add_argument("--report-dir", type=Path, default=Path("/var/lib/kvcs-disk-init"))
    parser.add_argument("--timeout", type=float, default=900.0, help="per-command timeout in seconds (default: 900)")
    parser.add_argument("devices", nargs="*")
    return execute(parser.parse_args(argv), ops_factory)


if __name__ == "__main__":
    sys.exit(main())
