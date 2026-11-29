"""Apply PUF1 operations with the pinned puffdiff native helper."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile


class PuffPatchError(ValueError):
    pass


def find_puffpatch():
    override = os.environ.get("PUFFPATCH")
    if override:
        candidates = [override]
    else:
        suffix = ".exe" if os.name == "nt" else ""
        candidates = [
            shutil.which("mystic-puffpatch"),
            Path(__file__).resolve().parents[2]
            / "puffpatch"
            / "target"
            / "release"
            / f"mystic-puffpatch{suffix}",
        ]
    for path in candidates:
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return str(path)
    raise PuffPatchError(
        "PUFFDIFF requires mystic-puffpatch. Install Rust, then run "
        "cargo build --release --locked --manifest-path tools/puffpatch/Cargo.toml"
    )


def apply_puffdiff(source, patch, expected_size):
    executable = find_puffpatch()
    with tempfile.TemporaryDirectory(prefix="mystic-puffpatch-") as directory:
        root = Path(directory)
        old, delta, output = (
            root / name for name in ("source", "patch", "output")
        )
        old.write_bytes(source)
        delta.write_bytes(patch)
        result = subprocess.run(
            [
                executable,
                str(old),
                str(delta),
                str(output),
                str(expected_size),
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode:
            raise PuffPatchError(f"PUFFDIFF failed: {result.stderr.strip()}")
        if not output.is_file() or output.stat().st_size != expected_size:
            raise PuffPatchError(
                "PUFFDIFF output size does not match destination"
            )
        return output.read_bytes()
