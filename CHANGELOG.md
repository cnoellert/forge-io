# Changelog

## Unreleased

## v0.10.0

**Open-once sources for scrubbing and proxy builds: `forge_io.open()`** (#5).

`read()` is one decode per call — a new ffmpeg process plus PNG round-trip per movie frame (~0.16 s), a new ART-CMD export per raw frame. `forge_io.open(path_or_pattern)` returns a `Source` that keeps the decoder alive and serves frames by 0-based index: `src.metadata`, `src.frame_count`, `src.frame(i, *, max_size=None)`, `src.frames(start=0, count=None, *, max_size=None)` (lazy iterator), `src.close()`, context manager.

- **Movies** (`.mov/.mp4/.m4v/.avi/.mkv`, editorial `.mxf`): one **PyAV** decoder per source (new optional extra `forge-io[av]`, `av>=17`). Forward steps within 2 s decode through; other jumps seek to the previous keyframe (backing off if a seek lands past the target). Measured at 1080p: **2.6–4.3 ms per forward step**, 8–28 ms random access, vs 140–190 ms per `read()`. PyAV's YUV→RGB (rgb48) matches the ffmpeg CLI path to ~1e-11 on untagged/BT.709/full-range H.264 and 10/12-bit ProRes, so frames equal `read()` frames. Without PyAV, movies fall back to per-frame `read()` decoding.
- **Raw clips** (ARRIRAW `.mxf`, `.r3d`): `frame(i)` is one vendor decode; `frames()` decodes in **one ART-CMD / REDline call per 16 frames** (new `Reader.read_range`, chunked to bound temp EXRs). ALEXA 35 at `max_size=1152`: 262 → 87 ms/frame; full-res ≈157 ms/frame. V-RAPTOR R3D full-res: 6 frames 5.95 → 1.80 s.
- **Sequences**: a printf (`plate.%04d.exr`) or Flame (`plate.[1001-1100].exr`) pattern, indexed over the frame files that exist, in frame-number order (`frame_numbers`, `first_frame`, `frame_path(i)`). Opening any `.ari`/`.arx` frame opens its whole clip as a sequence.
- **Stills**: a one-frame source.
- Same pixels, colour and `max_size` as `read()` (shared `_assemble.assemble_image`); `working_space` / `assume_source` / `ocio_config` set at `open()`. `src.metadata.metadata["frame_count"]` is the number of frames served.
- `open` is exported as `forge_io.open` but deliberately **not** in `__all__`, so `from forge_io import *` can't shadow the builtin.

## v0.9.0

**Reduced-resolution reads: `max_size` on `read()` / `read_frame()`** (#7).

- `max_size=N` caps the longest edge at `N`: aspect kept (short edge rounded, min 1), never upscaled, `None` (default) is unchanged full resolution. Validated: positive `int` only (`0`/negative → `ValueError`; `bool`/`float`/`str` → `TypeError`).
- Backends reduce in their own decode where they can:
  - **OIIO**: reads the smallest MIP level whose longest edge is still ≥ `max_size` (tiled/mipmapped EXR, TIFF), then box-resizes the remainder on the `ImageBuf`.
  - **ffmpeg**: `scale=W:H:flags=area` appended to the frame-select filter, so the decode and PNG round-trip happen at the target size. 1080p H.264 → 1152: 0.15 → 0.11 s.
  - **ART-CMD**: `--output-width` (landscape) / `--output-height` (portrait). ART-CMD would upscale a smaller clip, so the clip's native size is looked up once via a `--duration 1` metadata export and cached per (input, size, mtime). ALEXA 35 4608×3164 MXF → 1152×791: 0.32 → 0.20 s per frame; 24 frames 3.07 → 1.96 s.
  - **REDline**: no reduced decode yet (its `--res` decimation needs the native size up front); full decode then box fit.
- New `forge_io._resize` (`fit_size`, `fit_pixels`): a shared area-average **box** fit run by `read()` after every decode, so the contract holds for every reader. Box has no negative lobes — no ringing or negative values around scene-linear highlights — and takes ~10 ms for 4608×3164 → 1152×791 (OIIO's default filter: ~240 ms).
- With `max_size`, `Image.resolution` and `metadata["resolution"]` describe the returned pixels; `read_metadata()` still reports the source size. Colour rules unchanged (resize happens before any `working_space` transform).
- `Image.resolution` is now always taken from the returned pixel array (identical to before for full-resolution reads).

## v0.8.0

**Clip timecode, frame count and clip identity for camera originals** (#6).

Checked against ALEXA 35 ARRIRAW-in-MXF from the GV90 job: `B_0007C015_260705_124713_a1F4M` (start `09:06:03:23`, 1965 frames — camera ALE, MXF header and editorial's XML agree) and `B_0008C002_260705_150506_a1F4M` (`09:13:15:00`, 2607 frames). Both now report exactly that; v0.7.0 returned `timecode=None`.

- **New canonical key `frame_count`** (additive, always present): ffmpeg containers and MXF from ffprobe (`nb_frames`, else duration × rate); RED from REDline `Total Frames`; `.ari`/`.arx` from the count of sibling frame files; `None` for OIIO single files.
- **ARRIRAW `timecode`**: start timecode from ART-CMD `Clip Info.clipStartFrameNumber` at the `Project Rate` timebase (nearest integer base, `dropframe` honoured), MXF header `timecode` (ffprobe) as fallback. ALEXA 35's per-frame `frameBasedMetadata` timecode is ignored — it runs 984 frames (41 s) ahead of the clip start on these clips. New `forge_io._timecode.frames_to_timecode` (SMPTE drop-frame for 29.97/59.94).
- **ARRI `read_metadata` is ~800× faster on MXF over NFS**: ART-CMD's `export` now runs with `--start 0 --duration 1`. A full export walked every frame (3 min 55 s and 2.7 MB of per-frame JSON for the 82 s clip); now ≈0.3 s. Consequence: `raw_header["art_cmd_export"]` holds the clip-level sets plus **only the first frame's** dynamic metadata, and its `Clip Info.clipDuration` is `1` — use canonical `frame_count`.
- **ARRI `read()`** metadata now carries `timecode` / `framerate` / `frame_count` / `pixel_aspect` for MXF (one extra ffprobe, ~20 ms) and `frame_count` for `.ari`/`.arx`.
- **`raw_header["clip_identity"]`** = `{clip_name, reel_name, camera_index, camera_serial}` (all keys present, `None` when unknown) — ARRI from `Slate Info` + `Camera Device` (ALE `Name` / `Reel_name` / `Camera_index` / `Camera_sn` equivalents); RED from `Clip Name` (REDline alternates between the camera clip name and the first segment's filename, so a `_NNN.R3D` suffix is stripped), `CamReelID` (else `Reel`), `Camera`, `Camera PIN`; ffmpeg containers: `reel_name` tag only. ARRI MXF also gets `raw_header["mxf_timecode"]` (the header TC, for cross-checking).

## v0.7.0

**Decoder binaries found without environment setup** (#8).

Processes started by Flame or a hook don't inherit an activated conda env's `PATH`, so ffmpeg/ffprobe sitting in `~/miniconda3/envs/forge/bin` were invisible (`FFmpegUnavailableError`), and an installed ART-CMD bundle was ignored unless `FORGE_ARRI_ART_PATH` was exported (`ArriSdkUnavailableError`). New shared `forge_io._discovery.find_binary` searches, in order:

1. the override env var (`FORGE_FFMPEG_PATH` / `FORGE_FFPROBE_PATH` / `FORGE_ARRI_ART_PATH`) — **authoritative when set**: a missing or non-executable target yields "unavailable" rather than silently picking up a different copy;
2. `PATH`;
3. next to the running interpreter — `Path(sys.executable).parent` and `sys.prefix/bin` (`Library/bin`, `Scripts` on Windows);
4. art-cmd only, macOS: `/Applications/art-cmd_*/bin/art-cmd`, highest version first.

- `FFmpegUnavailableError` / `ArriSdkUnavailableError` now list every location searched (and the env var state).
- Verified with the forge env's Python under a Flame-like environment (`PATH=/usr/bin:/bin`, no `FORGE_*` vars): ffmpeg/ffprobe resolve from the env `bin`, art-cmd from `/Applications/art-cmd_1.0.0_macos_universal`, and a `.mov` decodes.
- Behavior change only where something previously failed: callers that relied on `FFmpegUnavailableError` / `ArriSdkUnavailableError` being raised with the env var unset will now get a decode if the binary is installed in one of the new locations. REDline discovery is unchanged (`FORGE_RED_REDLINE_PATH`).

## v0.6.0

**`assume_source` is now fill-unknown-only — authoritative declared colorspace wins.**

`assume_source` previously **overrode** the reader's `source_colorspace` unconditionally. That contradicted the documented contract and silently corrupted authoritative decodes: a caller passing a host segment's colorspace as a hint would reinterpret already-canonical raw pixels (ARRIRAW → `ACES2065-1`) as the camera log encoding, producing the wrong OCIO transform.

- `effective_source_colorspace(declared, assume_source)` now returns `declared` whenever the reader declared a real colorspace; `assume_source` fills the gap **only when `declared == "unknown"`**. `apply_working_space` is unchanged (still raises `UnknownColorspaceTransformError` when the effective CS stays `unknown`).
- **Behavior change (2 rows):** `declared=ACES2065-1 + assume_source=ARRI LogC4` → now `ACES2065-1` (was `ARRI LogC4`); `declared=Rec.709 + assume_source=ACEScg` → now `Rec.709` (was `ACEScg`). Both become *more* correct — authoritative decodes stop being silently overridden.
- **Unchanged:** raw reads with `assume_source=None`; `unknown`-declaring containers/DPX filled by a hint; `unknown` with no hint still raises.
- Callers can now pass a host segment's colorspace **uniformly**: it fills editorial containers/DPX and is safely ignored for authoritative raw decodes — no per-essence CS-stripping needed downstream.
- The one dropped capability — *forcing* reinterpretation of a file that declares a real (possibly mis-tagged) colorspace — is intentionally not served by `assume_source`; if ever needed it belongs in an explicit `force_source_colorspace=` (out of scope).

Non-breaking for the common paths (raw-with-`None`, `unknown`-fill). Behavior-changing only for callers that passed an `assume_source` conflicting with an authoritative declared colorspace — where the old result was wrong.

## v0.5.0

**MXF decode — editorial (ffmpeg) + ARRIRAW-in-MXF (ART-CMD), essence-routed.**

v0.4.0 deliberately excluded `.mxf` because the extension alone can't tell editorial essence from camera-raw. v0.5.0 resolves this by **classifying MXF essence with ffprobe** and dispatching accordingly — restoring a capability forge-align previously had (and unblocking a real ALEXA 35 ARRIRAW-in-MXF facility workflow that nothing decoded).

- **Essence classification** (`ffmpeg_reader._classify_mxf`, ffprobe-only, deterministic, backend-independent):
  - a video stream with a **known codec + real dimensions** → **editorial** (ProRes/DNxHD/XDCAM) → `FFmpegReader`;
  - else, format tag **`company_name` naming ARRI** → **ARRIRAW** → `ArriRawReader`;
  - else (Sony X-OCN carries Sony tags; empty/corrupt has none) → **`UnsupportedFileError`**.
  - The known-codec check wins first, so an ARRI clip delivered as ProRes routes to ffmpeg, not ART-CMD.
- **Editorial MXF** needs no new decode code — `FFmpegReader`'s existing codec-agnostic ffmpeg path handles it; `.mxf` is claimed via classification in `can_read`. Reports `source_colorspace="unknown"`, same as `.mov/.mp4`.
- **ARRIRAW-in-MXF** is a **single multi-frame file**, unlike `.ari/.arx` sequences (one file per frame). `ArriRawReader` gains a single-file decode path (`--start N --duration 1` on the file directly, driven by intra-clip `frame_index` — the RED `.r3d` model) and a matching single-file metadata path. Same decode contract as `.ari/.arx`: `--target-colorspace AP0/D60/linear` → **`source_colorspace="ACES2065-1"`**. Negative `frame_index` raises `ValueError`.
- **Dispatch** stays extension-first; `.mxf` is the one content-classified extension. `get_reader` is unchanged — readers claim `.mxf` in `can_read` only when classification matches, so an unclassifiable/X-OCN `.mxf` is claimed by no reader and still raises `UnsupportedFileError` (the Sony policy is preserved, now essence-based rather than blanket).
- Verified end-to-end against a real 4608×3164 ALEXA 35 ARRIRAW-MXF (LogC4, ~23 GB): decodes to ACES2065-1 scene-linear, metadata `resolution=(4608,3164)`, `framerate=24000/1001`.
- Requires ffprobe for MXF classification (part of the same ffmpeg toolchain v0.4.0 already needs). ART-CMD (`FORGE_ARRI_ART_PATH`) is required to *decode* ARRIRAW-MXF, same as `.ari/.arx`.

Non-breaking: no change to existing `.mov/.mp4`, OIIO, RED, or `.ari/.arx` reads, or to `read()` / `read_metadata()` signatures.

## v0.4.0

**Editorial/delivery container reader (ffmpeg) — `.mov` / `.mp4` / `.m4v` / `.avi` / `.mkv`.**

`forge_io.read()` and `read_metadata()` now decode common editorial and delivery containers (QuickTime ProRes / H.264 `.mov`, `.mp4`, etc.). Previously these fell through to `UnsupportedFileError`; consumers (forge-align, forge-flow) worked around it by shelling `ffmpeg` themselves. That decode now lives in forge-io so every consumer gets it with consistent colorspace + metadata handling.

- **New `FFmpegReader`** (`priority=8`, after camera-raw ARRI/RED, before OIIO). Registers `.mov`, `.mp4`, `.m4v`, `.avi`, `.mkv`.
- **Backend:** a single `ffmpeg` subprocess decodes one frame to a 16-bit RGB PNG in a temp dir, read back via OIIO → `float32 (H, W, 3)`. `ffprobe` supplies header metadata (no pixel decode for `read_metadata`). forge-io does **not** bundle ffmpeg — both binaries are discovered on `PATH`, or via `FORGE_FFMPEG_PATH` / `FORGE_FFPROBE_PATH`; if neither is found, the new **`FFmpegUnavailableError`** names the options.
- **Frame-accurate seeking:** `read(path, frame_index=N)` selects frame N by **frame number** (`-vf select='gte(n\,N)' -frames:v 1`, decode-from-head), which is exact for long-GOP codecs (H.264/H.265). This deliberately avoids input-side time seeking (`-ss` before `-i` computed from a caller-supplied fps), which can land ±1 frame off on fractional rates or when the assumed fps is wrong. Negative `frame_index` raises `ValueError`.
- **Colorspace posture:** editorial containers report **`source_colorspace="unknown"`** — the same posture `OIIOReader` takes for PNG/JPEG/DPX. forge-io does not infer a colorspace from container tags or filenames; callers apply `working_space` with an explicit `assume_source`. The raw ffprobe color tags (`color_primaries` / `color_transfer` / `color_space` / `color_range`) are preserved in `raw_header`.
- **Metadata:** canonical `resolution`, `framerate` (from `r_frame_rate` rational), `pixel_aspect` (SAR), and `timecode` (stream then container tag) are populated. Source bit depth is reported from `bits_per_raw_sample` (else inferred from `pix_fmt`, else 8). Frame count + fps + codec/pixel-format + color tags are stashed in `raw_header`.
- **`.mxf` is intentionally not registered.** It cannot be disambiguated at the extension level between editorial MXF (DNxHD/XDCAM, ffmpeg-decodable) and Sony X-OCN raw (not ffmpeg-decodable), and forge-io's Sony policy keeps `.mxf` unregistered so X-OCN raises `UnsupportedFileError` (see README §7). Editorial-MXF support is a future item pending that reconciliation.
- New public export: `FFmpegUnavailableError`. Live e2e tests synthesize clips with ffmpeg (ffv1 lossless exactness, ffprobe metadata, libx264 long-GOP frame accuracy) and run whenever ffmpeg is on `PATH`.

Non-breaking: no change to existing OIIO/ARRI/RED reads or the public `read()` / `read_metadata()` signatures.

## v0.3.2

**OCIO-canonical source_colorspace names for ARRI and RED.**

Decoders still produce the same pixels, but the reported `source_colorspace` string now matches names that real-world OCIO configs actually use, so downstream callers no longer need an `assume_source` translation table to make `working_space=` transforms resolve.

- `ArriRawReader.source_colorspace`: `"AP0/D60/linear"` → **`"ACES2065-1"`** (OCIO-canonical for AP0 primaries + D60 white + linear transfer — exactly what ART-CMD decodes to). The ART-CMD argument string (`--target-colorspace AP0/D60/linear`) is unchanged; only the public reporting name changed.
- `RedRawReader.source_colorspace`: `"REDWideGamutRGB/linear"` → **`"Linear REDWideGamutRGB"`** (OCIO 2.x studio-config canonical name). REDline CLI codes (`--colorSpace 25 --gammaCurve -1`) are unchanged.
- Live and unit tests updated. Other reader internals untouched.

Caveat for RED: most Flame-bundled OCIO configs (including `flame_core_config` and `aces2.0_config` as of 2026.0) do not yet ship a `Linear REDWideGamutRGB` colorspace. Facilities using forge-io for RED reads should add one to their `project_custom_config.ocio` overlay, or alias it to `ACEScg` for a CV-acceptable approximation if exact color isn't required.

Breaking for callers that assert on the literal old strings; non-breaking for any caller that feeds `source_colorspace` directly to OCIO (it now resolves where it didn't before).

## v0.3.1

**RED R3D per-frame decode.**

- `read()` gains `frame_index: int = 0` — forwarded to the active reader via the new `**opts` plumbing on `Reader.read_pixels`. OIIO and ARRI readers ignore it; `RedRawReader` consumes it.
- `_decode_via_redline` now takes `frame_index` and renders REDline's `--start N --end N` from it, replacing the hardcoded `--start 0 --end 0` of v0.3.0. Negative values raise `ValueError`. Out-of-range values surface as REDline subprocess failures via `ImageDecodeError` (REDline rejects them).
- Reader Protocol: `Reader.read_pixels(self, path, **opts)` is the new contract. Subclasses that don't recognize a key should ignore it. Backwards-compatible for callers using only `read()` / `read_frame()` / `read_metadata()`.
- For image sequences continue using `read_frame(pattern, frame_idx, ...)` (resolves a pattern + frame number to a path). `frame_index` on `read()` is for single-file clip semantics.

## v0.3.0

**RED R3D decode via REDline subprocess backend.**

- `RedRawReader` now has **two backends**, mirroring the ARRI v0.2.1 pattern:
  - **Option 1 (scaffold):** `FORGE_RED_SDK_PATH` — coarse `ctypes.CDLL` gate, real decode pending the `forge-io-red` sibling per `RED_BINDING_PLAN.md`.
  - **Option 2 (working):** `FORGE_RED_REDLINE_PATH` points at the `REDline` binary bundled with REDCINE-X PRO. forge-io shells out per call, decoding one frame to REDWideGamutRGB scene-linear half-float EXR (`--format 2 --res 1 --colorSpace 25 --gammaCurve -1 --useMeta`), reads it back via OIIO, returns `source_colorspace="REDWideGamutRGB/linear"`.
- Backend selection: SDK gate (option 1) takes precedence when configured; REDline (option 2) is the fallback; `RedSdkUnavailableError` names both env vars when neither is set.
- `read_metadata` for `.r3d` uses `--printMeta 1` for header-only reads (no pixel decode, ~0.7s wall). Canonical fields (resolution, framerate, timecode, pixel_aspect) parsed from REDline's `Key:\tValue` output; full field dump retained under `raw_header["redline_meta"]`. REDline returns exit code 1 for metadata-only invocations — `_run_redline` accepts that explicitly via `accept_codes=(0, 1)`.
- `read` path uses a single REDline invocation; canonical metadata is harvested from the EXR's `extra_attribs` REDline forwards (`FrameWidth`, `FrameHeight`, EXR-standard `framesPerSecond` rational, `PixelAspectRatio`, `TOD TC Start`). Decode pins primaries + transfer regardless of source IPP2/Legacy — trusts RED's authoritative color science, parallels ARRI's `AP0/D60/linear` posture.
- Decode contract verified live against an 8192×4320 V-RAPTOR XE IPP2 clip: full-res half-float EXR in ~1.34s wall (cold) on Apple Silicon; canonical metadata: resolution `(8192, 4320)`, framerate `24000/1001` from EXR rational, timecode from TOD TC.
- Empirically confirmed: `REDR3D.dylib` shipped inside every consumer host app (REDCINE-X, Resolve, Nuke, Mocha, Fusion, SynthEyes, BLG) is symbol-stripped — only 179–195 obfuscated `R3D_AAA` trampolines export, zero `R3DSDK::*`. The SDK gate's coarse `ctypes.CDLL` would false-positive on those; documented in `red_reader.py` and README §7.
- `RED_BINDING_PLAN.md` re-framed: subprocess path ships now, pybind11/SDK shim is future `forge-io-red` work for lower decode latency. Plan also gained §6 with the 133-key `RMD_*` catalog from the v7.0 mirror of `R3DSDKMetadata.h`.
- Tests: REDline gate detection (set/unset/non-executable), backend selection precedence, parser unit tests (`_parse_redline_keyvalue`, `_canonical_from_redline_fields`, `_canonical_from_exr_attribs` including the `framesPerSecond` rational preference), live e2e tests that skip cleanly when `tests/fixtures/private/red/` is absent.
- README §7 documents both env vars, IPP2/Legacy decode contract, and the partner-vs-consumer dylib distinction.

## v0.2.2

**Fix: ARRI canonical metadata extraction from real ART-CMD exports.**

The v0.2.1 ``_canonical_from_metadata_json`` heuristic walked a flat tree and matched zero keys against ART-CMD's actual export, which nests named sets under ``clipBasedMetadataSets`` / ``descriptiveMetadataSets`` with ``{metadataSetName, metadataSetPayload}`` entries. v0.2.1 callers got ``resolution`` / ``framerate`` / ``pixel_aspect`` all ``None`` from ``read_metadata`` for ARRIRAW.

v0.2.2 verifies against a real ALEXA 35 ARRIRAW HDE ``.arx`` fixture:

- ``resolution``: ``(width, height)`` from ``Image Size.storedSize``.
- ``framerate``: parsed from ``Project Rate.timebase`` (e.g. ``"24/1"`` → ``24.0``).
- ``pixel_aspect``: ``1.0`` (ARRIRAW pixels are square; lens squeeze remains in ``raw_header``).
- ``timecode``: still ``None`` for single-frame ``.ari`` / ``.arx`` — typically sourced from a sidecar; the full ART-CMD export sits under ``raw_header["art_cmd_export"]`` if callers need to dig.

New ``_parse_fraction`` and ``_index_named_sets`` helpers cover ART-CMD's recurring ``"N/D"`` strings and named-set shape. Synthetic unit tests guard the parser without requiring the private fixture; the live metadata test now asserts populated values.

## v0.2.1

**ARRIRAW decode via ART-CMD subprocess backend.**

- `ArriRawReader` now claims **both `.ari` and HDE-compressed `.arx`** extensions (case-insensitive). HDE decompression is provided by ART-CMD's bundled `libcodexhdedecoder`.
- Added second backend: `FORGE_ARRI_ART_PATH` points at the `art-cmd` binary from ARRI Reference Tools. forge-io shells out per call, decoding one frame to ACES AP0 scene-linear EXR (`AP0/D60/linear`, `exr_uncompressed/f16`, `--render-platform cpu`), reads it back via OIIO, and returns `source_colorspace="AP0/D60/linear"` for OCIO transforms downstream.
- `read_metadata` for ARRIRAW uses `art-cmd export --skip-audio --skip-look` for header-only reads (no pixel decode). Canonical metadata extracted best-effort from the JSON; full ART-CMD export retained under `raw_header["art_cmd_export"]`.
- Backend selection: SDK gate (option 1) takes precedence when configured; ART-CMD (option 2) is the fallback; `ArriSdkUnavailableError` names both env vars when neither is set.
- ART-CMD's `--start N` is offset from the clip's first frame, not the absolute frame number — `arri_reader` scans the clip directory once to compute the offset for the requested frame.
- Tests: `.arx` dispatch, ART-CMD env-var gate (set/unset/non-executable), backend selection precedence, sequence offset helpers, live end-to-end e2e tests that skip cleanly when `tests/fixtures/private/arri/` is absent.
- README §7 documents both env vars, the macOS quarantine gotcha (`xattr -dr com.apple.quarantine`), and the EULA stance (subprocess invocation permitted; no redistribution).
- `.gitignore`: `tests/fixtures/private/` for facility-licensed clips.

## v0.2.0

Vendor reader scaffolds + Sony policy + CinemaDNG dispatch fix + OCIO test infrastructure.

**New readers (gate-only, decode pending):**

- RED R3D (`.r3d`, case-insensitive) — `RedRawReader`, `FORGE_RED_SDK_PATH`, `RedSdkUnavailableError`. Dispatched after ARRI, before OIIO. Real decode lives in the **forge-io-red** sibling package per `RED_BINDING_PLAN.md` (see repo root) — pending RED Developer Support replies and SDK install.

**Documented non-features:**

- Sony X-OCN — new `SonyUnsupportedError`. Sony Partner Program SDK access is NDA-gated and not publicly available; no `.mxf` reader is registered (ARRI MXF remains future work). Recommended path: transcode upstream via Sony RAW Viewer's RAW Exporter.

**Format support:**

- CinemaDNG (`.dng`) now dispatches through `OIIOReader` (was previously `UnsupportedFileError`). LibRaw-backed when the OIIO build includes the raw plugin (ASWF `ci-vfxall` ships it). The committed `solid_rgb.dng` smoke fixture is a TIFF-in-DNG hybrid for deterministic CI; a real Bayer-DNG golden remains an open TODO for true LibRaw version pinning.

**Tests / infrastructure:**

- OCIO golden test no longer depends on `CreateFromBuiltinConfig`; uses a committed minimal config (`tests/fixtures/ocio/minimal.ocio`).
- Added `RED_BINDING_PLAN.md` — pybind11 binding strategy for the eventual forge-io-red sibling package, with seven open questions for RED Developer Support.

**Open items (not in this release):**

- Real R3D decode — blocked on RED Developer Support replies + SDK install + `forge-io-red` sibling package scaffolding.
- Real ARRIRAW decode — blocked on ARRI Partner Program processing.
- Bayer-DNG golden fixture for true LibRaw version pin.

## v0.1.1

- Relax `requires-python` to `>=3.11` (remove `<3.14` cap) so Python 3.14+ can install without `--ignore-requires-python`.
- ARRIRAW (`.ari`) reader scaffold: dispatch registered before OIIO; `read` / `read_metadata` raise `ArriSdkUnavailableError` until the ARRI Image SDK decode path is wired.
- SDK discovery via `FORGE_ARRI_SDK_PATH` (coarse `ctypes.CDLL` load gate; symbol / ABI verification deferred to the SDK adapter).
- New public exception: `ArriSdkUnavailableError`.

## v0.1.0

Initial release: OIIO-backed `read` / `read_frame` / `read_metadata` / `resolve_pattern`, optional OCIO `working_space` / `assume_source`, EXR beauty selection rules, and contract tests.
