#!/usr/bin/env python3
"""
storage_optimizer.py — Production-grade storage optimization CLI tool.

Features:
  - Duplicate file detection via SHA-256 content hashing
  - Temporary file and browser cache cleanup
  - Native OS disk cleanup integration (Windows: cleanmgr, Linux/macOS: common cache dirs)
  - Dry-run mode (default), explicit confirmation gate, and structured logging

Usage:
  python storage_optimizer.py --drives C: D: [--delete] [--no-dupes] [--no-temp] [--no-sysclean]

Author: storage_optimizer
"""

import argparse
import hashlib
import logging
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Iterator

# ── Constants ────────────────────────────────────────────────────────────────

VERSION = "1.0.0"
SYSTEM = platform.system()  # "Windows", "Linux", "Darwin"

# Directories that must never be touched, regardless of user input.
PROTECTED_DIRS: set[Path] = set()

if SYSTEM == "Windows":
    PROTECTED_DIRS = {
        Path("C:/Windows"),
        Path("C:/Windows/System32"),
        Path("C:/Program Files"),
        Path("C:/Program Files (x86)"),
        Path("C:/ProgramData"),
        Path(os.environ.get("SystemRoot", "C:/Windows")),
    }
else:
    PROTECTED_DIRS = {
        Path("/bin"), Path("/sbin"), Path("/usr/bin"), Path("/usr/sbin"),
        Path("/usr/lib"), Path("/usr/lib64"), Path("/lib"), Path("/lib64"),
        Path("/etc"), Path("/boot"), Path("/proc"), Path("/sys"), Path("/dev"),
        Path("/run"),
    }

# Temp directories to clean per platform.
def _get_temp_dirs() -> list[Path]:
    dirs: list[Path] = []

    # Universal: Python's own temp dir
    dirs.append(Path(tempfile.gettempdir()))

    if SYSTEM == "Windows":
        # User temp
        user_temp = os.environ.get("TEMP") or os.environ.get("TMP")
        if user_temp:
            dirs.append(Path(user_temp))
        # System temp
        sys_temp = Path(os.environ.get("SystemRoot", "C:/Windows")) / "Temp"
        dirs.append(sys_temp)
        # Common browser caches
        local_app = Path(os.environ.get("LOCALAPPDATA", ""))
        if local_app.exists():
            dirs += [
                local_app / "Google/Chrome/User Data/Default/Cache",
                local_app / "Google/Chrome/User Data/Default/Code Cache",
                local_app / "Microsoft/Edge/User Data/Default/Cache",
                local_app / "Mozilla/Firefox/Profiles",  # subdir scan handled below
                local_app / "Temp",
            ]

    elif SYSTEM == "Darwin":
        home = Path.home()
        dirs += [
            home / "Library/Caches",
            Path("/private/var/folders"),  # macOS system temp
            home / "Library/Application Support/Google/Chrome/Default/Cache",
            home / "Library/Application Support/Firefox/Profiles",
        ]

    else:  # Linux
        home = Path.home()
        dirs += [
            home / ".cache",
            Path("/var/tmp"),
        ]
        # XDG cache
        xdg_cache = os.environ.get("XDG_CACHE_HOME")
        if xdg_cache:
            dirs.append(Path(xdg_cache))

    return [d for d in dirs if d.exists()]


# ── Logging setup ─────────────────────────────────────────────────────────────

def setup_logging(log_path: Path) -> logging.Logger:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("storage_optimizer")
    logger.setLevel(logging.DEBUG)

    # File handler — full detail
    fh = logging.FileHandler(log_path, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))

    # Console handler — info and above
    ch = logging.StreamHandler(sys.stdout)
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter("%(message)s"))

    logger.addHandler(fh)
    logger.addHandler(ch)
    return logger


# ── Utility helpers ───────────────────────────────────────────────────────────

def human_size(n_bytes: int) -> str:
    """Convert byte count to a human-readable string."""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n_bytes < 1024:
            return f"{n_bytes:.1f} {unit}"
        n_bytes /= 1024
    return f"{n_bytes:.1f} PB"


def is_protected(path: Path) -> bool:
    """Return True if path is inside (or equal to) any protected directory."""
    try:
        resolved = path.resolve()
    except OSError:
        return True  # If we can't resolve, treat it as protected.
    for protected in PROTECTED_DIRS:
        try:
            resolved.relative_to(protected.resolve())
            return True
        except ValueError:
            pass
    return False


def sha256_file(path: Path, chunk_size: int = 65536) -> str | None:
    """
    Compute the SHA-256 digest of a file.
    Returns None on any IO / permission error.
    """
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while chunk := f.read(chunk_size):
                h.update(chunk)
        return h.hexdigest()
    except (OSError, PermissionError):
        return None


def iter_files(root: Path) -> Iterator[Path]:
    """
    Recursively yield all regular files under root, skipping protected
    directories and any path we cannot read.
    """
    try:
        entries = list(root.iterdir())
    except (PermissionError, OSError):
        return

    for entry in entries:
        try:
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if not is_protected(entry):
                    yield from iter_files(entry)
            elif entry.is_file():
                yield entry
        except OSError:
            continue


# ── Feature 1: Duplicate file finder ─────────────────────────────────────────

def find_duplicates(
    drives: list[Path], logger: logging.Logger
) -> dict[str, list[Path]]:
    """
    Scan drives for duplicate files using a two-pass approach:
      Pass 1 — group by file size (fast, eliminates uniques immediately).
      Pass 2 — hash files that share a size to find true content duplicates.

    Returns a dict mapping SHA-256 digest → list of duplicate Paths.
    Only groups with ≥ 2 files are included.
    """
    logger.info("\n[1/3] Scanning for duplicate files …")

    # Pass 1: group paths by size
    size_map: dict[int, list[Path]] = defaultdict(list)
    scanned = 0
    for drive in drives:
        if is_protected(drive):
            logger.warning(f"  Skipping protected path: {drive}")
            continue
        logger.info(f"  Scanning {drive} …")
        for path in iter_files(drive):
            try:
                size = path.stat().st_size
                if size > 0:  # skip empty files
                    size_map[size].append(path)
                    scanned += 1
            except OSError:
                continue

    logger.info(f"  Files scanned: {scanned:,}")

    # Pass 2: hash only size-collision candidates
    candidates = {sz: paths for sz, paths in size_map.items() if len(paths) > 1}
    logger.info(f"  Size-collision groups (candidates for hashing): {len(candidates):,}")

    hash_map: dict[str, list[Path]] = defaultdict(list)
    for paths in candidates.values():
        for path in paths:
            digest = sha256_file(path)
            if digest:
                hash_map[digest].append(path)

    duplicates = {h: p for h, p in hash_map.items() if len(p) > 1}
    total_groups = len(duplicates)
    total_files = sum(len(v) - 1 for v in duplicates.values())  # files that are extras
    wasted = sum(
        p[0].stat().st_size * (len(p) - 1)
        for p in duplicates.values()
        if p[0].exists()
    )
    logger.info(
        f"  Found {total_groups:,} duplicate groups "
        f"({total_files:,} redundant files, {human_size(wasted)} recoverable)"
    )
    return duplicates


# ── Feature 2: Temp / cache cleaner ──────────────────────────────────────────

def collect_temp_files(logger: logging.Logger) -> list[Path]:
    """
    Enumerate temp and cache files across known OS locations.
    Returns a flat list of file paths safe to delete.
    """
    logger.info("\n[2/3] Collecting temporary and cache files …")
    temp_dirs = _get_temp_dirs()
    temp_files: list[Path] = []

    for td in temp_dirs:
        logger.info(f"  Inspecting {td} …")
        for path in iter_files(td):
            if not is_protected(path):
                temp_files.append(path)

    total_size = sum(
        p.stat().st_size for p in temp_files if p.exists()
    )
    logger.info(
        f"  Temp/cache files found: {len(temp_files):,} ({human_size(total_size)})"
    )
    return temp_files


# ── Feature 3: Native disk cleanup ───────────────────────────────────────────

def run_system_cleanup(dry_run: bool, logger: logging.Logger) -> None:
    """
    Trigger the native OS disk-cleanup utility.
    On Windows: cleanmgr /sagerun:1 (requires prior sageset configuration, or
                uses the safe built-in preset).
    On Linux/macOS: removes common package manager caches (apt / brew).
    """
    logger.info("\n[3/3] Native OS disk cleanup …")

    if dry_run:
        logger.info("  [DRY-RUN] Would invoke system disk cleanup utility.")
        return

    if SYSTEM == "Windows":
        # /sageset:64 presents the GUI once to choose categories;
        # /sagerun:64 then runs silently with those choices.
        # We use /sagerun:1 which Windows pre-configures with safe defaults.
        cmd = ["cleanmgr.exe", "/sagerun:1"]
        logger.info(f"  Running: {' '.join(cmd)}")
        try:
            subprocess.run(cmd, check=True, timeout=300)
            logger.info("  cleanmgr completed successfully.")
        except FileNotFoundError:
            logger.warning("  cleanmgr.exe not found — skipping system cleanup.")
        except subprocess.TimeoutExpired:
            logger.warning("  cleanmgr timed out — it may still be running.")
        except subprocess.CalledProcessError as exc:
            logger.warning(f"  cleanmgr exited with code {exc.returncode}.")

    elif SYSTEM == "Linux":
        # apt cache — only if apt is present and we're root
        if shutil.which("apt-get") and os.geteuid() == 0:
            logger.info("  Running: apt-get clean")
            subprocess.run(["apt-get", "clean"], check=False)
        # journald logs older than 7 days
        if shutil.which("journalctl") and os.geteuid() == 0:
            logger.info("  Running: journalctl --vacuum-time=7d")
            subprocess.run(["journalctl", "--vacuum-time=7d"], check=False)

    elif SYSTEM == "Darwin":
        # Homebrew cache
        if shutil.which("brew"):
            logger.info("  Running: brew cleanup")
            subprocess.run(["brew", "cleanup"], check=False)
        # Xcode derived data (optional but common clutter)
        derived = Path.home() / "Library/Developer/Xcode/DerivedData"
        if derived.exists():
            logger.info(f"  Xcode DerivedData present at {derived} — remove manually if desired.")

    else:
        logger.warning(f"  Unsupported OS '{SYSTEM}' — skipping system cleanup.")


# ── Deletion logic ────────────────────────────────────────────────────────────

def delete_file_safe(path: Path, logger: logging.Logger) -> tuple[bool, int]:
    """
    Attempt to delete a single file.
    Returns (success: bool, bytes_freed: int).
    Skips locked / permission-denied files gracefully.
    """
    try:
        size = path.stat().st_size
        path.unlink()
        logger.debug(f"  DELETED {path} ({human_size(size)})")
        return True, size
    except PermissionError:
        logger.warning(f"  SKIPPED (permission denied): {path}")
    except OSError as exc:
        # Common cause: file locked by another process on Windows
        logger.warning(f"  SKIPPED (OS error — {exc.strerror}): {path}")
    return False, 0


# ── Report helpers ────────────────────────────────────────────────────────────

def print_duplicate_report(
    duplicates: dict[str, list[Path]], logger: logging.Logger
) -> None:
    logger.info("\n── Duplicate File Report ──────────────────────────────────────")
    for digest, paths in duplicates.items():
        size = paths[0].stat().st_size if paths[0].exists() else 0
        logger.info(f"  SHA-256: {digest[:16]}…  ({human_size(size)} each)")
        for i, p in enumerate(paths):
            marker = "  KEEP →" if i == 0 else "  DUP  →"
            logger.info(f"    {marker} {p}")
    logger.info("────────────────────────────────────────────────────────────────")


def print_temp_report(temp_files: list[Path], logger: logging.Logger) -> None:
    logger.info("\n── Temp/Cache File Report (first 50 shown) ─────────────────────")
    for p in temp_files[:50]:
        try:
            size = p.stat().st_size
            logger.info(f"  {human_size(size):>10}  {p}")
        except OSError:
            logger.info(f"  {'?':>10}  {p}")
    if len(temp_files) > 50:
        logger.info(f"  … and {len(temp_files) - 50:,} more files.")
    logger.info("────────────────────────────────────────────────────────────────")


# ── Main orchestration ────────────────────────────────────────────────────────

def confirm(prompt: str) -> bool:
    """Prompt the user for explicit yes/no confirmation."""
    try:
        answer = input(f"\n{prompt} [yes/no]: ").strip().lower()
        return answer in ("yes", "y")
    except (EOFError, KeyboardInterrupt):
        return False


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Storage Optimizer — finds duplicates, cleans temp files, "
                    "and runs system disk cleanup.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Dry-run scan on C: and D: (safe, no changes made)
  python storage_optimizer.py --drives C: D:

  # Actually delete found junk on /home
  python storage_optimizer.py --drives /home --delete

  # Skip duplicate search, only clean temp files
  python storage_optimizer.py --drives C: --no-dupes --delete
""",
    )
    parser.add_argument(
        "--drives", nargs="+", required=True, metavar="PATH",
        help="One or more drive letters or directory paths to scan.",
    )
    parser.add_argument(
        "--delete", action="store_true", default=False,
        help="Perform actual deletions. Without this flag the script runs in "
             "DRY-RUN mode and makes no changes.",
    )
    parser.add_argument(
        "--no-dupes", action="store_true",
        help="Skip the duplicate file finder.",
    )
    parser.add_argument(
        "--no-temp", action="store_true",
        help="Skip the temp/cache file cleaner.",
    )
    parser.add_argument(
        "--no-sysclean", action="store_true",
        help="Skip the native OS disk cleanup step.",
    )
    parser.add_argument(
        "--log-dir", default=".", metavar="DIR",
        help="Directory where the log file will be written (default: current dir).",
    )
    parser.add_argument(
        "--version", action="version", version=f"storage_optimizer {VERSION}",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    dry_run = not args.delete

    # ── Setup ──────────────────────────────────────────────────────────────
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_path = Path(args.log_dir) / f"storage_optimizer_{timestamp}.log"
    logger = setup_logging(log_path)

    mode_label = "DRY-RUN (no files will be changed)" if dry_run else "LIVE MODE"
    logger.info("=" * 66)
    logger.info(f"  Storage Optimizer v{VERSION}  —  {mode_label}")
    logger.info(f"  Started : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    logger.info(f"  OS      : {SYSTEM} {platform.release()}")
    logger.info(f"  Log     : {log_path}")
    logger.info("=" * 66)

    # Resolve and validate target drives
    drives: list[Path] = []
    for raw in args.drives:
        p = Path(raw)
        if SYSTEM == "Windows" and len(raw) == 2 and raw[1] == ":":
            p = Path(raw + "/")
        if not p.exists():
            logger.warning(f"Drive/path does not exist, skipping: {p}")
            continue
        if is_protected(p):
            logger.warning(f"Drive/path is protected, skipping: {p}")
            continue
        drives.append(p)

    if not drives:
        logger.error("No valid target drives specified. Exiting.")
        sys.exit(1)

    logger.info(f"\nTarget drives: {', '.join(str(d) for d in drives)}")

    # ── Phase 1: Duplicates ────────────────────────────────────────────────
    duplicates: dict[str, list[Path]] = {}
    if not args.no_dupes:
        duplicates = find_duplicates(drives, logger)
        print_duplicate_report(duplicates, logger)

    # ── Phase 2: Temp files ────────────────────────────────────────────────
    temp_files: list[Path] = []
    if not args.no_temp:
        temp_files = collect_temp_files(logger)
        print_temp_report(temp_files, logger)

    # ── Space summary ──────────────────────────────────────────────────────
    dup_bytes = sum(
        p[0].stat().st_size * (len(p) - 1)
        for p in duplicates.values()
        if p[0].exists()
    )
    temp_bytes = sum(
        f.stat().st_size for f in temp_files if f.exists()
    )
    total_recoverable = dup_bytes + temp_bytes

    logger.info("\n── Space Summary ────────────────────────────────────────────────")
    logger.info(f"  Duplicate file waste : {human_size(dup_bytes)}")
    logger.info(f"  Temp/cache files     : {human_size(temp_bytes)}")
    logger.info(f"  Total recoverable    : {human_size(total_recoverable)}")
    logger.info("────────────────────────────────────────────────────────────────")

    # ── Dry-run exit ───────────────────────────────────────────────────────
    if dry_run:
        logger.info(
            "\n[DRY-RUN] No files were modified. "
            "Re-run with --delete to perform actual cleanup."
        )
        logger.info(f"\nLog written to: {log_path}")
        return

    # ── Confirmation gate ──────────────────────────────────────────────────
    logger.info(
        f"\nThis will permanently delete files totalling ~{human_size(total_recoverable)}."
    )
    if not confirm("Are you sure you want to proceed with deletion?"):
        logger.info("Aborted by user. No files were deleted.")
        sys.exit(0)

    # ── Deletion: duplicates ───────────────────────────────────────────────
    dup_deleted = dup_freed = 0
    dup_skipped = 0
    if duplicates:
        logger.info("\nDeleting duplicate files (keeping first of each group) …")
        for paths in duplicates.values():
            for path in paths[1:]:  # always keep paths[0]
                ok, freed = delete_file_safe(path, logger)
                if ok:
                    dup_deleted += 1
                    dup_freed += freed
                else:
                    dup_skipped += 1

    # ── Deletion: temp files ───────────────────────────────────────────────
    tmp_deleted = tmp_freed = 0
    tmp_skipped = 0
    if temp_files:
        logger.info("\nDeleting temp/cache files …")
        for path in temp_files:
            ok, freed = delete_file_safe(path, logger)
            if ok:
                tmp_deleted += 1
                tmp_freed += freed
            else:
                tmp_skipped += 1

    # ── Phase 3: System cleanup ────────────────────────────────────────────
    if not args.no_sysclean:
        run_system_cleanup(dry_run=False, logger=logger)

    # ── Final summary ──────────────────────────────────────────────────────
    total_freed = dup_freed + tmp_freed
    logger.info("\n" + "=" * 66)
    logger.info("  CLEANUP COMPLETE")
    logger.info(f"  Duplicates deleted : {dup_deleted:,}  (skipped: {dup_skipped:,})")
    logger.info(f"  Temp files deleted : {tmp_deleted:,}  (skipped: {tmp_skipped:,})")
    logger.info(f"  Total space freed  : {human_size(total_freed)}")
    logger.info(f"  Log written to     : {log_path}")
    logger.info("=" * 66)


if __name__ == "__main__":
    main()
