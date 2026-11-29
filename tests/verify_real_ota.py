"""Reconstruct real OTA partitions and record their manifest hashes.

Run from the repository root:
  PYTHONPATH=. .venv/bin/python tests/verify_real_ota.py --help
Downloads and flashing are deliberately left to the caller.
"""

import argparse
import hashlib
import json
from pathlib import Path
import struct

from tools.extractor.archive import stored_payload_offset
from tools.extractor.formats import payload
from tools.extractor.formats import update_metadata_pb2 as pb


def manifest(path):
    offset = stored_payload_offset(str(path))
    if offset is None:
        offset = 0
    with path.open("rb") as stream:
        stream.seek(offset)
        header = stream.read(24)
        if len(header) != 24 or header[:4] != b"CrAU":
            raise ValueError(
                "Expected a v2 payload or ZIP with stored payload.bin"
            )
        version, length, _ = struct.unpack(">QQI", header[4:])
        if version != 2:
            raise ValueError("Expected a v2 payload")
        result = pb.DeltaArchiveManifest.FromString(stream.read(length))
    return result, offset


def reconstruct(archive, output, targets, sources=None):
    _, offset = manifest(archive)
    return payload.extract_payload(
        str(archive),
        str(output),
        targets,
        print,
        offset=offset,
        source_images=sources,
    )


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.digest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base",
        type=Path,
        required=True,
        help="Full OTA or directory of raw images",
    )
    parser.add_argument("--update", type=Path, required=True)
    parser.add_argument(
        "--reference", type=Path, help="Independent full target OTA"
    )
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--partitions", nargs="+", required=True)
    args = parser.parse_args()
    args.work_dir.mkdir(parents=True, exist_ok=True)
    targets = set(args.partitions)
    if args.base.is_dir():
        base_dir = args.base
    else:
        base_dir = args.work_dir / "base"
        reconstruct(args.base, base_dir, targets)
    sources = {name: str(base_dir / f"{name}.img") for name in targets}
    outputs = reconstruct(
        args.update, args.work_dir / "target", targets, sources
    )
    update, _ = manifest(args.update)
    info = {
        part.partition_name: part.new_partition_info
        for part in update.partitions
    }
    if {Path(path).stem for path in outputs} != targets:
        raise ValueError("Not all requested partitions were reconstructed")
    reference_dir = args.work_dir / "reference"
    if args.reference:
        reconstruct(args.reference, reference_dir, targets)
    rows = []
    for output in outputs:
        path = Path(output)
        digest = sha256(path)
        expected = info[path.stem]
        if not expected.hash:
            raise ValueError(f"No expected partition hash for {path.stem}")
        if digest != expected.hash or path.stat().st_size != expected.size:
            raise ValueError(f"Result differs from OTA manifest: {path.stem}")
        row = {
            "partition": path.stem,
            "bytes": path.stat().st_size,
            "sha256": digest.hex(),
            "matches_manifest": True,
        }
        if args.reference:
            reference_hash = sha256(reference_dir / path.name)
            if digest != reference_hash:
                raise ValueError(
                    f"Result differs from independent full OTA: {path.stem}"
                )
            row["matches_full_ota"] = True
        rows.append(row)
    report = args.work_dir / "results.json"
    report.write_text(json.dumps(rows, indent=2) + "\n")
    print(f"Verified {len(rows)} partitions; results: {report}")


if __name__ == "__main__":
    main()
