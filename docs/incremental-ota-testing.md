# Incremental OTA patch review and real firmware validation

Validated on 2026-11-29 on macOS arm64 with Python 3.13.18. Repository base:
`825b850` (`MysticGSI/mysticgsi`, main). The supplied ZIP's SHA-256 is
`d3938b0bb7c22ed7f4d2d41d1e7a0f96e04c0c1dba12421a8887b2b6bc61037d`.

## Verdict

The supplied patch was not ready to use. Its eight synthetic tests passed, but
the unmodified patch failed on both real incremental OTAs tested. The corrected
implementation now supports BSDIFF-based PUFFDIFF plus separate verity/FEC
generation. All 28 partitions of the tested Nothing incremental OTA match the
independent full target OTA. ZUCCHINI and LZ4DIFF remain outside this scope.

## Defects corrected

- **BSDIFF compatibility:** `(0, 0, seek)` control records are valid. The
  original decoder rejected them, failing immediately on the real Nothing
  `abl` partition with `Invalid bsdiff control triple`. The decoder now consumes
  these records, including consecutive seeks and negative source positions.
- **Previous-image size semantics:** update_engine hashes the old manifest's
  declared byte range, not necessarily the whole input image. The Pixel full
  OTA supplies a 25,677,824-byte `boot.img`, while the incremental OTA references
  the first 25,673,728 bytes. Thirteen Nothing base images also have extra
  padding, and all of their declared prefixes match the expected hashes. These
  inputs now work without modifying the originals. Source extents remain
  bounded by the declared and verified range.
- **Replacement padding:** the original patch rejected legitimate replacements
  whose last block needs zero padding. These now retain AOSP's padding semantics.
- **Validation:** source and blob operation hashes were absent from the local
  protobuf subset and ignored by the patch. They are now parsed and checked.
  Extents, lengths, metadata bounds, decoded output sizes and malformed headers
  are validated. Truncated compressed data produces an extraction error.
- **Output and source preservation:** reconstruction uses a temporary file and
  replaces the destination only after result verification. Source/output aliases
  are rejected, including aliases hidden by archive staging. A base inside the
  build's images directory is rejected before cleanup. Extracted base firmware
  uses a uniquely named temporary directory and is removed after use.
- **PUFFDIFF:** BSDIFF-backed PUF1 patches now run through a small Rust file
  adapter for `puffdiff = 0.1.0`. Cargo.lock pins the decoder and dependencies.
  The helper preserves the exact deflate bitstream rather than recompressing it
  with zlib. Temporary inputs/results are cleaned up, and size checks and the
  final manufacturer partition hash remain mandatory when provided.
- **Verity/FEC:** the original protobuf silently discarded separate integrity
  metadata. The extractor now rebuilds the salted Merkle tree in root-first
  layout with padded digest slots, then regenerates the interleaved GF(256)
  Reed-Solomon parity (polynomial 0x11d, first root 0). It verifies the complete
  target hash only after both steps. Metadata bounds, sizes, algorithms and
  overlaps are checked before reconstruction.
- **Regression tests:** replaced tests that executed extracted source strings
  with tests importing production modules and using actual serialized protobuf
  manifests, stored/compressed/nested ZIPs, and the build's base-firmware path.

The original patch also failed Ruff due to a misplaced import; Ruff passes now.

## Real OTA results

Five unmodified OTA ZIPs were downloaded from Google-hosted firmware servers.
The Nothing package SHA-1 hashes and Pixel incremental SHA-1 match their
published content-addressed URLs. Complete package sizes and SHA-1 values are
recorded in the accompanying evidence JSON. Expected partition hashes come
from the real OTA manifests, not from synthetic fixtures.

| Device and update | Validation | Result |
| --- | --- | --- |
| Google Pixel / sailfish, Android 7.1, NDE63P → NDE63V | Reconstructed `boot`, `system`, `vendor` | All three sizes and SHA-256 hashes match the incremental manifest |
| Same Pixel update through `RomPorter._extract_firmware` | Full previous OTA through the build/engine/archive path | `system` and `vendor` passed; temporary base cleaned |
| Nothing Phone (1), Nothing OS 1.1.6 → 1.1.7 GLOBAL | Reconstructed **all 28 partitions**, including all 25 PUFFDIFF operations and five verity/FEC partitions | All 28 sizes and SHA-256 hashes match the incremental manifest |
| Same Nothing update against independent 1.1.7 full OTA | Extracted all 28 partitions from the separate full target package | All 28 SHA-256 hashes match |
| Same Nothing update through `RomPorter._extract_firmware` | Matching full base OTA; normal GSI partition selection | `system`, `product`, `system_ext`, `vendor`, `odm` passed; temporary base cleaned |

The five generated integrity regions cover `system`, `product`, `system_ext`,
`vendor`, and `odm`. Both SHA-1 and SHA-256 trees are exercised by the real OTA.
PUFFDIFF operations occur in `boot`, `system`, `product`, and `system_ext`.
Successful stock reconstruction establishes extraction correctness; it does not
establish that a downstream ported GSI will boot on a particular device.

The Pixel outputs are:

| Partition | Bytes | SHA-256 |
| --- | ---: | --- |
| boot | 25,600,000 | `1def6dc2c7b3e886674dfc18e3d4f2d04b091a4a64aa2c67c968c4b8f780306b` |
| system | 2,147,483,648 | `cf92ca15d8755d37227b61b317a2f7767aed1faae4c2c8a00bd062ce2b06432c` |
| vendor | 314,572,800 | `d4f7d399dcaefaa66b53f26f4e0fbdb2082efc8191a77b5346404d4d4e278eb1` |

## Firmware sources

- [Pixel NDE63P full OTA](https://dl.google.com/dl/android/aosp/sailfish-ota-nde63p-688a930b.zip)
- [Pixel NDE63P → NDE63V incremental OTA](https://android.googleapis.com/packages/ota/google_sailfish_sailfish/3e9983d30f8e7541815bcff20209b0a4a2fa65b4.zip)
- [Nothing 1.1.6 GLOBAL full OTA](https://android.googleapis.com/packages/ota-api/package/99a4c814632616b365017129fa9f7e9e0080fb59.zip)
- [Nothing 1.1.6 → 1.1.7 GLOBAL incremental OTA](https://android.googleapis.com/packages/ota-api/package/6d5f9ec32b7c80e07859cdf74daaefd612ac652f.zip)
- [Nothing 1.1.7 GLOBAL full OTA](https://android.googleapis.com/packages/ota-api/package/254815bb72cdbddd5c9dd7cde6d10c95becc6542.zip)

Download discovery used the Nothing Archive index and a historical Pixel index;
all tested firmware bytes came from the Google-hosted URLs above.

## Reproduce

The downloaded packages and extracted images remain locally under
`tmp/ota-review/` (ignored by Git). The test utility accepts a previous full
OTA or raw image directory and records per-partition evidence in `results.json`.
It does not download or flash firmware.

```sh
# Rust/Cargo 1.83+ is required to build the PUFFDIFF helper.
cargo build --release --locked --manifest-path tools/puffpatch/Cargo.toml
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/ruff check .
git diff --check

PYTHONPATH=. .venv/bin/python tests/verify_real_ota.py \
  --base tmp/ota-review/pixel-nde63p-full.zip \
  --update tmp/ota-review/pixel-nde63p-to-nde63v.zip \
  --partitions boot system vendor \
  --work-dir tmp/ota-review/pixel-validation

PYTHONPATH=. .venv/bin/python tests/verify_real_ota.py \
  --base tmp/ota-review/nothing-1.1.6-full.zip \
  --update tmp/ota-review/nothing-1.1.6-to-1.1.7.zip \
  --reference tmp/ota-review/nothing-1.1.7-full.zip \
  --partitions abl aop bluetooth boot cpucp devcfg dsp dtbo featenabler hyp \
    imagefv keymaster modem multiimgoem odm product qupfw shrm system \
    system_ext tz uefisecapp vbmeta vbmeta_system vendor vendor_boot xbl \
    xbl_config \
  --work-dir tmp/ota-review/nothing-validation
```

All 38 regression tests, Ruff, Rust formatting, Clippy, and diff whitespace
checks passed. No PUFFDIFF tests were skipped with the helper built. Tests cover
BSDIFF40 and mixed-compressor BSDF2, control seeks, source padding, operation
hashes, final hash failure, bounds and truncation, ZERO ordering, archive
routing, source preservation, unsupported features, and temporary-base cleanup. New PUFFDIFF fixtures use
non-firmware stored/fixed/dynamic raw deflate streams. Verity tests compare
against the bundled AOSP avbtool; FEC tests use an independent scalar polynomial
encoder with known generator coefficients, including interleaving boundaries,
padding, multiple roots, nonzero offsets and combined tree/FEC target hashing.

## Scope and remaining limits

Validation covers extraction and cryptographic reconstruction of stock
partition images, including the build's firmware extraction stage. It does not
validate downstream ROM porting, a complete GSI build, flashing, or booting on
physical hardware. ZUCCHINI install operations, ZUCCHINI-backed PUF1 patches,
LZ4DIFF, sparse-hole source extents and legacy payload major version 1 remain
unsupported. BSDIFF/PUFFDIFF processing buffers operations in memory; at most
four are decoded concurrently, but a single unusually large operation can
require substantial RAM. PUFFDIFF additionally uses temporary disk space for
its source, patch and result. Native-helper execution was tested on macOS arm64;
other host platforms were not exercised. Partition/blob hash checks do not
establish OEM signature authenticity.

Build the PUFFDIFF helper with Rust/Cargo 1.83+ using the command above, or use
`./setup_host.py --dev --puffdiff` after installing Rust. The other operations
and verity/FEC do not require Rust at runtime. An existing compatible helper can
be supplied with `PUFFPATCH=/absolute/path/to/mystic-puffpatch`.

Format decisions were checked against AOSP's
[update metadata schema](https://android.googlesource.com/platform/system/update_engine/+/refs/heads/main/update_metadata.proto),
[BSDIFF reader](https://android.googlesource.com/platform/external/bsdiff/+/refs/heads/main/patch_reader.cc),
[BSDIFF application](https://android.googlesource.com/platform/external/bsdiff/+/refs/heads/main/bspatch.cc),
[PUFFDIFF decoder](https://github.com/ril3y/puffdiff-rs),
[hash-tree builder](https://android.googlesource.com/platform/system/extras/+/refs/heads/android12-release/verity/hash_tree_builder.cpp),
[Reed-Solomon parameters](https://android.googlesource.com/platform/system/extras/+/refs/heads/main/libfec/include/fec/ecc.h),
and [verity writer](https://android.googlesource.com/platform/system/update_engine/+/refs/heads/main/payload_consumer/verity_writer_android.cc).
