#!/usr/bin/env python3
"""Watch Thesis___Template__Copy_ source files with debounce and auto-rebuild PDF.

Watches LaTeX (.tex, .bib, .cls, .sty, .bst), figure assets under figures/,
and PlantUML sources (.puml, .iuml) under diagrams/. Generated outputs such as
thesis.pdf and diagrams/*.pdf are ignored to prevent rebuild loops.
"""

from __future__ import annotations

import argparse
import glob
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time


REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_THESIS_DIR = REPO_ROOT / "Thesis___Template__Copy_"
DEFAULT_ENTRY_FILE = "thesis.tex"
DEFAULT_DEBOUNCE_SECONDS = 2.0
DEFAULT_POLL_INTERVAL_SECONDS = 0.2

IGNORED_DIR_NAMES = frozenset({"verification", "__pycache__", ".git"})
IGNORED_SUFFIXES = ("~", ".swp", ".swo", ".tmp", ".part", ".bak")
LATEX_EXTENSIONS = frozenset({".tex", ".bib", ".cls", ".sty", ".bst"})
DIAGRAM_SOURCE_EXTENSIONS = frozenset({".puml", ".iuml"})
FIGURE_ASSET_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".pdf", ".eps", ".svg", ".tex"})


def timestamp_now() -> str:
    return time.strftime("%H:%M:%S")


def log_message(message: str) -> None:
    print(f"[{timestamp_now()}] {message}", flush=True)


def is_ignored_name(name: str) -> bool:
    if name.startswith("."):
        return True
    for suffix in IGNORED_SUFFIXES:
        if name.endswith(suffix):
            return True
    return False


def is_watched_source(relative_path: Path) -> bool:
    parts = relative_path.parts
    if not parts:
        return False

    for part in parts[:-1]:
        if part in IGNORED_DIR_NAMES or part.startswith("."):
            return False

    file_name = parts[-1]
    if is_ignored_name(file_name):
        return False

    suffix = relative_path.suffix.lower()
    top_dir = parts[0] if len(parts) > 1 else ""

    if top_dir == "diagrams":
        return suffix in DIAGRAM_SOURCE_EXTENSIONS
    if top_dir == "figures":
        return suffix in FIGURE_ASSET_EXTENSIONS
    return suffix in LATEX_EXTENSIONS


def scan_watched_files(thesis_dir: Path) -> dict[Path, tuple[int, int]]:
    """Return a snapshot mapping relative_path -> (mtime_ns, size)."""
    snapshot: dict[Path, tuple[int, int]] = {}
    stack: list[Path] = [thesis_dir]

    while stack:
        current_dir = stack.pop()
        try:
            entries = list(os.scandir(current_dir))
        except OSError:
            continue

        for entry in entries:
            entry_path = Path(entry.path)
            relative_path = entry_path.relative_to(thesis_dir)

            try:
                if entry.is_dir(follow_symlinks=False):
                    if entry.name not in IGNORED_DIR_NAMES and not entry.name.startswith("."):
                        stack.append(entry_path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                if not is_watched_source(relative_path):
                    continue
                stat_result = entry.stat(follow_symlinks=False)
                snapshot[relative_path] = (stat_result.st_mtime_ns, stat_result.st_size)
            except OSError:
                continue

    return snapshot


def diff_snapshots(
    previous: dict[Path, tuple[int, int]],
    current: dict[Path, tuple[int, int]],
) -> set[Path]:
    changed: set[Path] = set()
    for path, metadata in current.items():
        if previous.get(path) != metadata:
            changed.add(path)
    for path in previous:
        if path not in current:
            changed.add(path)
    return changed


def resolve_tectonic(explicit_path: str | None) -> Path:
    if explicit_path:
        candidate = Path(explicit_path).expanduser().resolve()
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
        raise FileNotFoundError(f"Configured tectonic binary is not executable: {candidate}")

    on_path = shutil.which("tectonic")
    if on_path:
        return Path(on_path)

    local_tool = REPO_ROOT / ".tools" / "thesis" / "tectonic"
    if local_tool.is_file() and os.access(local_tool, os.X_OK):
        return local_tool

    for tmp_match in sorted(glob.glob("/tmp/ct-thesis-build.*/tectonic"), reverse=True):
        candidate = Path(tmp_match)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate

    raise FileNotFoundError(
        "Could not find 'tectonic' in PATH, .tools/thesis/tectonic, or /tmp/ct-thesis-build.*/tectonic."
    )


def resolve_plantuml_command(explicit_path: str | None) -> list[str] | None:
    if explicit_path:
        candidate = Path(explicit_path).expanduser().resolve()
        if candidate.suffix == ".jar":
            java_bin = resolve_java()
            return [str(java_bin), "-jar", str(candidate)] if java_bin else None
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return [str(candidate)]
        raise FileNotFoundError(f"Configured plantuml path is invalid: {candidate}")

    on_path = shutil.which("plantuml")
    if on_path:
        return [on_path]

    java_bin = resolve_java()
    if java_bin is None:
        return None

    local_jar = REPO_ROOT / ".tools" / "thesis" / "plantuml.jar"
    if local_jar.is_file():
        return [str(java_bin), "-jar", str(local_jar)]

    for tmp_match in sorted(glob.glob("/tmp/ct-thesis-build.*/plantuml.jar"), reverse=True):
        candidate = Path(tmp_match)
        if candidate.is_file():
            return [str(java_bin), "-jar", str(candidate)]

    return None


def resolve_java() -> Path | None:
    on_path = shutil.which("java")
    if on_path:
        return Path(on_path)
    local_java = REPO_ROOT / ".tools" / "temurin11" / "bin" / "java"
    if local_java.is_file() and os.access(local_java, os.X_OK):
        return local_java
    return None


def atomic_install_file(source_path: Path, destination_path: Path) -> None:
    """Copy source_path into a hidden staging file in destination's dir and replace atomically."""
    staging_path = destination_path.parent / f".{destination_path.name}.tmp.{os.getpid()}"
    try:
        shutil.copyfile(source_path, staging_path)
        os.replace(staging_path, destination_path)
    finally:
        if staging_path.exists():
            try:
                staging_path.unlink()
            except OSError:
                pass


def rebuild_diagrams(
    thesis_dir: Path,
    puml_files: list[Path],
    plantuml_cmd: list[str] | None,
) -> bool:
    if not puml_files:
        return True

    if plantuml_cmd is None:
        log_message("[WARN] PlantUML not found; skipping diagram rebuild.")
        return False

    rsvg_convert = shutil.which("rsvg-convert")
    if rsvg_convert is None:
        log_message("[WARN] rsvg-convert not found; skipping diagram rebuild.")
        return False

    names = ", ".join(str(path) for path in puml_files)
    log_message(f"Rebuilding PlantUML diagram(s): {names}")

    with tempfile.TemporaryDirectory(prefix="thesis-diagrams-") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        absolute_inputs = [str(thesis_dir / rel_path) for rel_path in puml_files]
        command = [
            *plantuml_cmd,
            "-charset",
            "UTF-8",
            "-failfast2",
            "-tsvg",
            "-o",
            str(tmp_dir),
            *absolute_inputs,
        ]
        result = subprocess.run(
            command,
            cwd=thesis_dir,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            log_message(f"[FAIL] PlantUML exited with code {result.returncode}")
            print_error_excerpt(result.stdout, result.stderr)
            return False

        for rel_path in puml_files:
            svg_path = tmp_dir / f"{rel_path.stem}.svg"
            if not svg_path.is_file():
                log_message(f"[FAIL] Expected SVG not generated: {svg_path.name}")
                return False

            pdf_tmp_path = tmp_dir / f"{rel_path.stem}.pdf"
            convert_result = subprocess.run(
                [rsvg_convert, "--format=pdf1.5", str(svg_path), "-o", str(pdf_tmp_path)],
                capture_output=True,
                text=True,
            )
            if convert_result.returncode != 0:
                log_message(f"[FAIL] rsvg-convert failed for {svg_path.name}")
                print_error_excerpt(convert_result.stdout, convert_result.stderr)
                return False

            target_pdf = thesis_dir / rel_path.with_suffix(".pdf")
            atomic_install_file(pdf_tmp_path, target_pdf)

    return True


def select_diagrams_to_rebuild(thesis_dir: Path, changed_files: set[Path], force_all: bool) -> list[Path]:
    diagrams_dir = thesis_dir / "diagrams"
    if not diagrams_dir.is_dir():
        return []

    if force_all:
        return sorted(
            path.relative_to(thesis_dir)
            for path in diagrams_dir.glob("*.puml")
            if path.is_file()
        )

    needs_all = any(
        len(rel_path.parts) >= 2
        and rel_path.parts[0] == "diagrams"
        and rel_path.suffix.lower() == ".iuml"
        for rel_path in changed_files
    )
    if needs_all:
        return sorted(
            path.relative_to(thesis_dir)
            for path in diagrams_dir.glob("*.puml")
            if path.is_file()
        )

    selected: list[Path] = []
    for rel_path in sorted(changed_files):
        if (
            len(rel_path.parts) >= 2
            and rel_path.parts[0] == "diagrams"
            and rel_path.suffix.lower() == ".puml"
            and (thesis_dir / rel_path).is_file()
        ):
            selected.append(rel_path)
    return selected


def print_error_excerpt(stdout: str, stderr: str, max_lines: int = 25) -> None:
    combined = "\n".join(part.strip() for part in (stderr, stdout) if part and part.strip())
    if not combined:
        return
    lines = combined.splitlines()
    excerpt = lines[-max_lines:]
    for line in excerpt:
        print(f"    {line}", flush=True)


def run_build(
    thesis_dir: Path,
    entry_file: str,
    tectonic_bin: Path,
    plantuml_cmd: list[str] | None,
    changed_files: set[Path],
    force_diagrams: bool = False,
) -> bool:
    start_time = time.monotonic()

    diagrams_to_build = select_diagrams_to_rebuild(
        thesis_dir=thesis_dir,
        changed_files=changed_files,
        force_all=force_diagrams,
    )
    if diagrams_to_build:
        if not rebuild_diagrams(thesis_dir, diagrams_to_build, plantuml_cmd):
            return False

    entry_path = thesis_dir / entry_file
    if not entry_path.is_file():
        log_message(f"[FAIL] Entry file not found: {entry_path}")
        return False

    log_message(f"Building {entry_file} with {tectonic_bin.name}...")
    with tempfile.TemporaryDirectory(prefix="thesis-tectonic-") as tmp_out_str:
        tmp_out = Path(tmp_out_str)
        result = subprocess.run(
            [str(tectonic_bin), "--outdir", str(tmp_out), entry_file],
            cwd=thesis_dir,
            capture_output=True,
            text=True,
        )
        elapsed = time.monotonic() - start_time

        if result.returncode != 0:
            log_message(f"[FAIL] Build failed (exit {result.returncode}) in {elapsed:.2f}s")
            print_error_excerpt(result.stdout, result.stderr)
            return False

        built_pdf = tmp_out / f"{Path(entry_file).stem}.pdf"
        if not built_pdf.is_file():
            log_message(f"[FAIL] Expected output PDF missing: {built_pdf.name}")
            return False

        target_pdf = thesis_dir / f"{Path(entry_file).stem}.pdf"
        atomic_install_file(built_pdf, target_pdf)
        size_kb = target_pdf.stat().st_size / 1024.0
        log_message(f"[OK] Built {target_pdf.name} ({size_kb:.1f} KB) in {elapsed:.2f}s")
        return True


def write_pid_file(pid_file: Path) -> None:
    if pid_file.exists():
        try:
            existing_pid = int(pid_file.read_text(encoding="utf-8").strip())
            os.kill(existing_pid, 0)
        except (ValueError, ProcessLookupError, PermissionError, OSError):
            pass
        else:
            raise RuntimeError(
                f"Watcher already running with PID {existing_pid} (pid file: {pid_file})"
            )
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    pid_file.write_text(f"{os.getpid()}\n", encoding="utf-8")


def remove_pid_file(pid_file: Path | None) -> None:
    if pid_file is None:
        return
    try:
        if pid_file.exists() and pid_file.read_text(encoding="utf-8").strip() == str(os.getpid()):
            pid_file.unlink()
    except OSError:
        pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Watch Thesis___Template__Copy_ with debounce and auto-rebuild thesis.pdf."
    )
    parser.add_argument(
        "--dir",
        type=Path,
        default=DEFAULT_THESIS_DIR,
        help=f"Thesis directory to watch (default: {DEFAULT_THESIS_DIR})",
    )
    parser.add_argument(
        "--entry",
        default=DEFAULT_ENTRY_FILE,
        help=f"Main LaTeX file inside --dir (default: {DEFAULT_ENTRY_FILE})",
    )
    parser.add_argument(
        "--debounce",
        type=float,
        default=DEFAULT_DEBOUNCE_SECONDS,
        help=f"Debounce delay in seconds before rebuilding (default: {DEFAULT_DEBOUNCE_SECONDS})",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=DEFAULT_POLL_INTERVAL_SECONDS,
        help=f"Polling interval in seconds (default: {DEFAULT_POLL_INTERVAL_SECONDS})",
    )
    parser.add_argument(
        "--build-on-start",
        action="store_true",
        help="Trigger one build immediately on startup.",
    )
    parser.add_argument(
        "--build-once",
        action="store_true",
        help="Run a single build and exit.",
    )
    parser.add_argument(
        "--rebuild-diagrams",
        action="store_true",
        help="Also rebuild all diagrams/*.puml on --build-once or --build-on-start.",
    )
    parser.add_argument(
        "--tectonic",
        default=None,
        help="Explicit path to tectonic binary.",
    )
    parser.add_argument(
        "--plantuml",
        default=None,
        help="Explicit path to plantuml binary or plantuml.jar.",
    )
    parser.add_argument(
        "--pid-file",
        type=Path,
        default=None,
        help="Optional PID file path to guard against duplicate watcher instances.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    thesis_dir = args.dir.expanduser().resolve()
    if not thesis_dir.is_dir():
        log_message(f"[ERROR] Thesis directory does not exist: {thesis_dir}")
        return 1
    if args.debounce < 0:
        log_message("[ERROR] --debounce must be >= 0")
        return 1
    if args.poll_interval <= 0:
        log_message("[ERROR] --poll-interval must be > 0")
        return 1

    try:
        tectonic_bin = resolve_tectonic(args.tectonic)
        plantuml_cmd = resolve_plantuml_command(args.plantuml)
    except FileNotFoundError as exc:
        log_message(f"[ERROR] {exc}")
        return 1

    if args.build_once:
        success = run_build(
            thesis_dir=thesis_dir,
            entry_file=args.entry,
            tectonic_bin=tectonic_bin,
            plantuml_cmd=plantuml_cmd,
            changed_files=set(),
            force_diagrams=args.rebuild_diagrams,
        )
        return 0 if success else 1

    pid_file: Path | None = args.pid_file.expanduser().resolve() if args.pid_file else None
    if pid_file is not None:
        try:
            write_pid_file(pid_file)
        except RuntimeError as exc:
            log_message(f"[ERROR] {exc}")
            return 1

    should_stop = False

    def handle_signal(signum: int, _frame: object) -> None:
        nonlocal should_stop
        should_stop = True
        log_message(f"Received signal {signum}; stopping watcher...")

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    try:
        snapshot = scan_watched_files(thesis_dir)
        log_message(
            f"Watching {thesis_dir} ({len(snapshot)} source files, debounce={args.debounce:.1f}s)"
        )
        log_message(f"Tectonic: {tectonic_bin}")
        if plantuml_cmd:
            log_message(f"PlantUML: {' '.join(plantuml_cmd)}")
        else:
            log_message("PlantUML: not available (.puml changes will fail diagram rebuild)")

        if args.build_on_start:
            run_build(
                thesis_dir=thesis_dir,
                entry_file=args.entry,
                tectonic_bin=tectonic_bin,
                plantuml_cmd=plantuml_cmd,
                changed_files=set(),
                force_diagrams=args.rebuild_diagrams,
            )
            snapshot = scan_watched_files(thesis_dir)

        pending_changes: set[Path] = set()
        debounce_deadline: float | None = None

        while not should_stop:
            time.sleep(args.poll_interval)
            if should_stop:
                break

            current_snapshot = scan_watched_files(thesis_dir)
            new_changes = diff_snapshots(snapshot, current_snapshot)
            snapshot = current_snapshot

            if new_changes:
                pending_changes.update(new_changes)
                debounce_deadline = time.monotonic() + args.debounce
                changed_display = ", ".join(str(path) for path in sorted(new_changes))
                log_message(
                    f"Changed: {changed_display} -> waiting {args.debounce:.1f}s debounce"
                )

            if debounce_deadline is not None and time.monotonic() >= debounce_deadline:
                changes_to_build = set(pending_changes)
                pending_changes.clear()
                debounce_deadline = None

                run_build(
                    thesis_dir=thesis_dir,
                    entry_file=args.entry,
                    tectonic_bin=tectonic_bin,
                    plantuml_cmd=plantuml_cmd,
                    changed_files=changes_to_build,
                )
    finally:
        remove_pid_file(pid_file)

    log_message("Watcher stopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
