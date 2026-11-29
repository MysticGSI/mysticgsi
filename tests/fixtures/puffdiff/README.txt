These fixtures contain no firmware data.

Input: b"The quick brown fox jumps over the lazy dog. " repeated 50 times.
Target: replace every 97th byte, starting at index 0, with ASCII X.
Compress both as raw deflate (zlib wbits=-15), with three configurations:
  stored: level 0, default strategy
  fixed: level 6, Z_FIXED
  dynamic: level 6, default strategy

PUF1 patches were generated using puffdiff 0.1.0's _debug_locate and
_debug_stream_puff to locate/puff each stream, then bsdiff-android 0.0.2's
diff_bsdf2_uniform with Bz2 compression to construct the embedded patch.
The PUF1 header encodes deflate bit extents, puff bit extents and stream sizes
using AOSP external/puffin's PatchHeader schema. Source, patch and expected
compressed target are stored as base64 in roundtrips.json.

Reference library: https://github.com/ril3y/puffdiff-rs (BSD-3-Clause).
Real OTA tests additionally compare complete partition hashes against
manufacturer manifests and an independent full target OTA.
