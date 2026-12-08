# forge-io

Shared **read-only** imaging for the Forge stack: **OpenImageIO** decodes pixels into a single predictable shape, with **optional OpenColorIO** transforms when callers opt in. Vendor raw SDKs (ARRI, RED, Sony, CinemaDNG) are planned as separate reader milestones.

## Install

**Use the Forge team Conda environment** (the `forge` env) for local work so OpenImageIO, OpenColorIO, and NumPy match the rest of the Forge stack.

```bash
conda activate forge
cd /path/to/forge-io
pip install -e ".[dev]"
```

If `OpenImageIO` / `opencolorio` are already satisfied in `forge`, `pip` still installs the `dev` extras (`pytest`, `ruff`, etc.) and links this package in editable mode.

The published package depends only on **NumPy**; **`import OpenImageIO`** and **`import PyOpenColorIO`** must work in your environment (the `forge` Conda env, a venv with the `[dev]` PyPI wheels, etc.). **`pip install forge-io` does not install OIIO or OCIO**—you will get `ImportError` on first read if they are missing.

### Versioned installs (downstream deps)

forge-io is not on a package index; pin a **git tag** (add `[av]` for `forge_io.open()` movie decode). Each release also attaches a wheel to its GitHub release for offline machines. How releases are cut: [RELEASING.md](RELEASING.md).

```bash
pip install "forge-io[av] @ git+https://github.com/cnoellert/forge-io.git@v0.10.0"
```

**Recent highlights:**
- `v0.3.0` — RED `.r3d` decode via REDline subprocess backend.
- `v0.3.1` — Per-frame R3D selection: `read(path, frame_index=N)` forwards to REDline `--start N --end N`. Reader protocol gained `**opts` plumbing.
- `v0.3.2` — Reader-emitted `source_colorspace` strings switched to OCIO-canonical names: ARRI → `ACES2065-1`, RED → `Linear REDWideGamutRGB`. Decoded pixels unchanged; transforms now resolve in real-world OCIO configs without an `assume_source` translation table.
- `v0.4.0` — Editorial/delivery container reader (`FFmpegReader`): `.mov` / `.mp4` / `.m4v` / `.avi` / `.mkv` decode via `ffmpeg` + `ffprobe`, frame-accurate (`read(path, frame_index=N)`), `source_colorspace="unknown"`. New `FFmpegUnavailableError`.
- `v0.5.0` — `.mxf` decode, essence-routed via ffprobe: editorial (ProRes/DNxHD) → `FFmpegReader`; ARRIRAW-in-MXF (ALEXA 35) → `ArriRawReader` single-file path → `ACES2065-1`; Sony X-OCN / unclassifiable → `UnsupportedFileError`.
- `v0.6.0` — `assume_source` is **fill-unknown-only**: an authoritative declared `source_colorspace` (raw, embedded) wins over a caller hint; `assume_source` only fills when the file declares `unknown`. Consumers can pass a host colorspace uniformly without corrupting raw decodes.
- `v0.7.0` — Decoder binaries found **without environment setup**: ffmpeg/ffprobe/art-cmd are looked up on `PATH`, next to the running interpreter (a conda env's `bin`, which Flame/hook processes don't have on `PATH`), and — for art-cmd on macOS — the newest `/Applications/art-cmd_*/bin/art-cmd`. `FORGE_FFMPEG_PATH` / `FORGE_FFPROBE_PATH` / `FORGE_ARRI_ART_PATH` remain authoritative overrides. `*UnavailableError` messages list every location searched.
- `v0.8.0` — Clip timecode + length for camera originals: new canonical key **`frame_count`**; ARRIRAW `timecode` filled from the clip's start frame (verified on ALEXA 35 MXF against the camera ALE and MXF header); ARRI `read_metadata` exports only the first frame's metadata (≈4 min → ≈0.3 s for an 82 s clip over NFS); `raw_header["clip_identity"]` (`clip_name`, `reel_name`, `camera_index`, `camera_serial`) for ARRI, RED and (reel only) ffmpeg containers.
- `v0.9.0` — **`max_size`** on `read()` / `read_frame()`: reduced-resolution reads for previews and proxies (longest edge ≤ N, aspect kept, never upscaled). Reduced inside each backend where it can be — OIIO MIP level, ffmpeg `scale=…:flags=area`, ART-CMD `--output-width` — with a box-filter fit as the common final step.
- `v0.10.0` — **`forge_io.open()`**: open a movie, raw clip, sequence or still once and serve frames by index (`src.frame(i, max_size=…)`, `src.frames(start, count)`). Movies keep one PyAV decoder alive (`forge-io[av]`): ~3 ms per forward step vs ~160 ms per `read()`. Raw clips batch `frames()` into one ART-CMD/REDline call per 16 frames (ALEXA 35 @1152: 262 → 87 ms/frame).

For private forks, substitute the repo URL; SSH works the same way (`git+ssh://git@github.com/...`). Internal indices (devpi, Artifactory, GitHub Packages) are fine if your org already uses one—this package does not require a specific host.

**Other setups:** a plain `venv` plus `pip install -e ".[dev]"` is fine if wheels exist for your Python version. **CI** uses a plain runner with the `[dev]` PyPI wheels (see `.github/workflows/ci.yml`), not Conda.

## Public API

- `read(path, *, working_space=None, assume_source=None, ocio_config=None, frame_index=0, max_size=None) -> Image`
- `read_frame(pattern, frame_idx, *, working_space=None, assume_source=None, ocio_config=None, max_size=None) -> Image`
- `read_metadata(path) -> ImageMetadata`
- `open(path_or_pattern, *, working_space=None, assume_source=None, ocio_config=None) -> Source` (v0.10.0+; call as `forge_io.open`)
- `resolve_pattern(pattern, frame_idx) -> str`

`read()` operates on single files. `frame_index` (v0.3.1+) is the 0-based intra-clip frame for single-file raw clips that contain multiple frames internally (e.g. RED `.r3d` → forwarded to REDline `--start N --end N`); readers that don't support intra-clip selection (OIIO, ARRI single-frame `.ari/.arx`) ignore it.

`read_frame()` is for image sequences — it resolves `pattern + frame_idx` to a path via `resolve_pattern` and calls `read()`. Use it for EXR/DPX/PNG sequences and for **ARRI `.ari/.arx`** (which are one-file-per-frame on disk despite being raw — the filename carries the frame number).

`max_size` (v0.9.0+) caps the **longest edge** of the returned image for previews and proxy builds: aspect ratio is kept (short edge rounded, min 1), and an image that already fits is returned untouched — never upscaled. Each backend reduces as cheaply as it can, then a shared **box-filter** (area-average) fit guarantees the size for every reader:

| backend | reduction | measured, 1152 px target |
|---|---|---|
| OIIO (EXR/DPX/TIFF…) | smallest **MIP level** still ≥ target, else box resize (~10 ms at 4608×3164) | MIP-mapped EXR: only the 1152×791 level is read |
| ffmpeg | `scale=W:H:flags=area` inside the decode, so the PNG round-trip is small | 1080p H.264: 0.15 → 0.11 s |
| ART-CMD (ARRIRAW) | `--output-width` / `--output-height`; the clip's native size comes from a cached one-frame metadata export, so a small clip is never upscaled | ALEXA 35 4608×3164 MXF: 0.32 → 0.20 s, 1152×791 |
| REDline | none yet — full decode, then box fit | — |

The box filter has no negative lobes, so scene-linear highlights don't ring or go negative. The resize happens before any `working_space` transform; `source_colorspace` and colour rules are unchanged. With `max_size`, `Image.resolution` and `metadata["resolution"]` describe the **returned** pixels — use `read_metadata()` for the source size.

**Open-once sources (v0.10.0+)** — for players and proxy builders that read many frames of the same clip. `read()` starts a fresh decode per call; `forge_io.open()` keeps one decoder per source:

```python
import forge_io

with forge_io.open("/shots/ref.mov") as src:            # or "plate.%04d.exr", "plate.[1001-1100].exr", clip.mxf, clip.R3D
    src.frame_count, src.metadata.metadata["timecode"]
    img = src.frame(120, max_size=1152)                  # same Image as read(path, frame_index=120, max_size=1152)
    for img in src.frames(0, 48, max_size=1152):         # lazy, in order, batched for raw
        ...
```

| source | backend | frame(i) | frames(start, count) |
|---|---|---|---|
| `.mov` `.mp4` `.m4v` `.avi` `.mkv`, editorial `.mxf` | **PyAV** (`pip install "forge-io[av]"`), one decoder per source | forward step decodes one frame (~3 ms at 1080p); a jump seeks to the previous keyframe (~10–30 ms) | sequential decode |
| — same, PyAV not installed | ffmpeg CLI | as `read()` (~160 ms) | per frame |
| ARRIRAW `.mxf` | ART-CMD | one ART-CMD decode | one ART-CMD call per 16 frames |
| `.r3d` | REDline | one REDline decode | one REDline call per 16 frames |
| sequence pattern, or any `.ari`/`.arx` frame (opens its clip) | per-file reader | one file | per file |
| single image | OIIO | `frame(0)` only | — |

- Frames are **identical to `read()`** for the same index — verified pixel-exact (≤1e-6) on long-GOP H.264 with B-frames, ProRes 422/4444, full-range H.264, ARRIRAW MXF and R3D, in random and backward order. Colour rules and `max_size` are the same; `working_space` / `assume_source` / `ocio_config` are fixed at `open()`.
- Indices are **0-based** over the clip. For sequences, index `i` is the `i`-th frame file that **exists** (gaps are skipped); `src.frame_numbers` / `src.first_frame` / `src.frame_path(i)` map back to file frame numbers.
- `src.metadata` is the clip header (`read_metadata`) with `frame_count` set to the number of frames served. Out-of-range indices raise `IndexError`; a closed source raises `ValueError`.
- Movies map index ↔ timestamp at the stream's frame rate (constant-frame-rate assumption, as editorial/delivery media are).
- One source is one decoder: calls are serialised (thread-safe, not parallel). A player that wants parallel decode opens one source per worker.

`Image` / `ImageMetadata` carry **`metadata`** (canonical, semver-stable keys, always present; use `None` when a field does not apply) and **`raw_header`** (best-effort OIIO/vendor passthrough; **not** semver-stable).

## Public contract (summary)

### §1 `source_colorspace` — file-declared only

- No filename or path heuristics.
- **v0.1:** only explicit string attributes (e.g. `oiio:ColorSpace`, `colorspace` on the spec) count as “declared.” OpenEXR **chromaticities** blobs are **not** mapped to OCIO roles yet; if you need that, track it as a follow-up.
- If nothing unambiguous is declared in headers → `source_colorspace == "unknown"` (exact lowercase string; no `None`, `""`, or `"Unknown"`).
- `read(..., working_space=...)` with effective source `unknown` and no `assume_source` → **`UnknownColorspaceTransformError`** (OCIO path is not guessed).
- **`assume_source` is fill-unknown-only (v0.6.0+):** it supplies the source colorspace **only when the file declares `unknown`**. A reader that declares an authoritative `source_colorspace` (raw → `ACES2065-1` / `Linear REDWideGamutRGB`; OIIO from embedded metadata) is **not** overridden by a caller hint — the declared CS wins. Callers can therefore pass a host segment's colorspace uniformly: it fills editorial containers/DPX and is safely ignored for authoritative raw decodes. (Pre-v0.6.0, `assume_source` overrode always. Forcing reinterpretation of a file that declares a real CS is intentionally not offered via `assume_source`; it would belong in an explicit `force_source_colorspace=`.)

### §2 DPX

- **`source_colorspace` is always `"unknown"`** for DPX (header fields are unreliable). Use `assume_source=` when applying `working_space`.

### §3 EXR beauty selection (parts vs layers)

- Walk **subimages** (parts) in order. Within each part:
  1. If unprefixed channels **`R`**, **`G`**, **`B`** exist → beauty candidate for that part.
  2. Else, if exactly one allowlisted layer (`rgba`, `rgb`, `beauty`, case-insensitive layer name) has **`.R` / `.G` / `.B`** → that triple is the candidate.
  3. If more than one allowlisted layer qualifies in the **same** part → **`AmbiguousExrError`**.
- Across the file: **exactly one** `(subimage, triple)` must qualify; otherwise **`AmbiguousExrError`**. Arbitrary AOV layers are ignored unless the layer name is in the allowlist.

### §4 Canonical metadata

Frozen keys: `resolution`, `pixel_aspect`, `timecode`, `framerate`, `frame_count` (v0.8.0+) — **always present**; value is **`None`** when the format cannot supply it (e.g. JPEG timecode).

- **`timecode`** is the clip's **start** timecode (`HH:MM:SS:FF`, `;` before frames when drop-frame): ffmpeg containers from the stream/format `timecode` tag; RED from `Abs TC`; ARRIRAW (v0.8.0+) from ART-CMD's `Clip Info.clipStartFrameNumber` at the `Project Rate` timebase, with the MXF header timecode (ffprobe) as fallback. ARRI's per-frame timecode is not used — on ALEXA 35 it runs ahead of the clip start.
- **`frame_count`** is the length of the clip the file belongs to: ffmpeg/MXF from ffprobe (`nb_frames`, else duration × rate); RED from `Total Frames`; `.ari`/`.arx` from the number of sibling frame files. `None` for single still files (OIIO) — a sequence's length belongs to its pattern, not one frame.
- **`raw_header["clip_identity"]`** (v0.8.0+, camera originals and containers): `{clip_name, reel_name, camera_index, camera_serial}`, every key present, `None` when unknown. ARRI: `Slate Info.clipName/reelName/cameraIndex` + `Camera Device.cameraSerialNumber`. RED: `Clip Name` (segment `_NNN.R3D` suffix stripped), `CamReelID` (else `Reel`), `Camera`, `Camera PIN`. ffmpeg: `reel_name` tag only. `raw_header` stays outside the semver contract, but these keys are kept stable.

### §5 Readers

- OIIO-backed formats use **`ImageInput` + `spec`** for `read_metadata` / `read_header_only` (no full-frame pixel decode for metadata).

### §6 OCIO config resolution

1. `ocio_config=` argument if passed  
2. else `OCIO` environment variable  
3. else **error** (`OCIOConfigError`)

Where the canonical OCIO config lives (per-project vs machine vs repo) is an **operational** choice for each pipeline; this library only requires that **`OCIO` is set**, **`ocio_config=` is passed**, or callers stay on the decode-only path (`working_space=None`).

### §7 Formats

EXR, DPX, PNG, JPEG, TIFF via OIIO. ARRIRAW + RED R3D via vendor backends (subprocess today, pybind11 future).

**ARRIRAW (`.ari`, HDE-compressed `.arx`, and MXF-wrapped):** a reader is **registered** (before OIIO in the dispatch list) with **two backends**. It handles two packagings: `.ari/.arx` **sequences** (one file per frame, frame number in the filename) and **single-file MXF-wrapped ARRIRAW** (v0.5.0+, e.g. ALEXA 35 — see the MXF essence-routing note below; decoded via intra-clip `frame_index` like RED `.r3d`, not the sequence path).

1. **ARRI Image SDK (pybind11)** — `FORGE_ARRI_SDK_PATH` points at the SDK shared library; real decode lives in the eventual **forge-io-arri** sibling package. **Pending Partner Program SDK access** — the gate here is currently a coarse `ctypes.CDLL` load only.

2. **ART-CMD subprocess** — the `art-cmd` binary from [ARRI Reference Tools](https://www.arri.com/en/learn-help/learn-help-camera-system/tools/arri-reference-tool). forge-io shells out per call: decodes one frame to ACES AP0 scene-linear EXR (ART-CMD is invoked with `--target-colorspace AP0/D60/linear --video-codec exr_uncompressed/f16 --render-platform cpu` for determinism), reads it back via OIIO, returns **`source_colorspace="ACES2065-1"`** (v0.3.2+ — the OCIO-canonical name for AP0 primaries + D60 white + linear transfer; pre-v0.3.2 used the literal ART-CMD string `"AP0/D60/linear"`). Downstream OCIO transforms operate on that known intermediate. `read_metadata` uses `art-cmd export --skip-audio --skip-look` for header-only reads (no pixel decode). **Discovery (v0.7.0+):** `FORGE_ARRI_ART_PATH` if set (authoritative — a bad value is reported, not silently replaced), else `PATH`, else next to the running interpreter, else the highest-versioned `/Applications/art-cmd_*/bin/art-cmd` on macOS.

When **both** backends are configured, the SDK path takes precedence (faster, no disk roundtrip). When **neither** is available, `ArriSdkUnavailableError` names both env vars and lists every location searched for art-cmd.

**Sequence semantics:** `.ari/.arx` are **one file per frame on disk** (the frame number is in the filename), so callers use `read_frame(pattern, frame_idx)` — or `read(specific_frame_path)` directly. ART-CMD's `--start N` is offset within the clip; forge-io scans the clip directory to find the lowest frame index and computes the offset internally so callers always pass the absolute frame number they want. The `frame_index` kwarg on `read()` is **not** used for ARRI (it's for single-file multi-frame clips like R3D).

**macOS gotcha:** Safari-downloaded ART-CMD bundles are quarantined; if `art-cmd` fails to load its dylibs with "code signature ... not valid", clear the quarantine:

```bash
xattr -dr com.apple.quarantine /Applications/art-cmd_*
```

forge-io does **not** redistribute either the ARRI Image SDK or ART-CMD. The SDK is gated behind the [ARRI Camera Partner Program](https://www.arri.com/en/company/the-arri-philosophy/camera-partner-program); ART-CMD is a free download under its own EULA (which permits subprocess invocation by third-party tools — no copying / modification / transfer required).

**RED R3D (`.r3d`):** a reader is **registered** (after ARRI, before OIIO) with **two backends**:

1. **R3D SDK pybind11** — `FORGE_RED_SDK_PATH` points at the SDK shared library; real decode lives in the eventual **forge-io-red** sibling package (see [`RED_BINDING_PLAN.md`](RED_BINDING_PLAN.md)). **Pending RED Developer Program SDK access** — the gate here is currently a coarse `ctypes.CDLL` load only. Note: the `REDR3D.dylib` shipped inside consumer host apps (REDCINE-X, DaVinci Resolve, Nuke, Mocha, Fusion, SynthEyes, BLG) is symbol-stripped — the coarse gate would pass but the eventual sibling will fail to bind. Point this env var at the actual SDK download, not a host-app dylib.

2. **REDline subprocess** — `FORGE_RED_REDLINE_PATH` points at the `REDline` binary bundled with [REDCINE-X PRO](https://www.red.com/downloads) (free download). On macOS the path is typically `/Applications/REDCINE-X Professional/REDCINE-X PRO.app/Contents/MacOS/REDline`. forge-io shells out per call: decodes one frame to REDWideGamutRGB scene-linear half-float EXR (REDline is invoked with `--format 2 --res 1 --colorSpace 25 --gammaCurve -1 --useMeta --start N --end N`), reads it back via OIIO, returns **`source_colorspace="Linear REDWideGamutRGB"`** (v0.3.2+ — OCIO 2.x studio-config canonical name; pre-v0.3.2 used `"REDWideGamutRGB/linear"`). Downstream OCIO transforms operate on that known intermediate. `read_metadata` uses `--printMeta 1` for header-only reads (no pixel decode).

**Per-frame selection (v0.3.1+):** `.r3d` is a single-file multi-frame clip. Pass `read(path, frame_index=N)` (or via downstream wrappers) to select the 0-based intra-clip frame; forge-io forwards N as REDline `--start N --end N`. Negative values raise `ValueError`; out-of-range values surface as `ImageDecodeError` via REDline's own rejection. Pre-v0.3.1 always decoded frame 0.

**Facility OCIO note:** `Linear REDWideGamutRGB` is the OCIO 2.x studio-config canonical name, but most Flame-bundled OCIO configs (`flame_core_config`, `aces2.0_config`) **do not ship that colorspace** as of Flame 2026.0. For OCIO transforms `Linear REDWideGamutRGB → working_space` to resolve, add the colorspace to your facility's `project_custom_config.ocio` overlay (real RWG → ACES2065-1 math) or alias it to `ACEScg` for a CV-acceptable approximation (small gamut shift, transfer is correct). ARRI's emitted `ACES2065-1` is in every ACES-shipped config.

When **both** backends are configured, the SDK path takes precedence. When **neither** is configured, `RedSdkUnavailableError` names both env vars so the user knows their options.

**Decode contract:** the REDline backend pins output to REDWideGamutRGB primaries + linear transfer regardless of the source clip's color science. For IPP2 clips this is the natural default; for Legacy clips REDline applies its internal Legacy→IPP2 transform. forge-io trusts RED's authoritative color science here, paralleling the ARRI ART-CMD backend's `ACES2065-1` posture — both readers land downstream OCIO on a known wide-gamut linear intermediate.

forge-io does **not** redistribute the R3D SDK or REDline. The SDK is gated behind the [RED Developer Program](https://www.red.com/developers); REDline is bundled inside the free REDCINE-X PRO download under its EULA (which permits subprocess invocation by third-party tools — no copying / modification / transfer required).

**Editorial/delivery containers (`.mov` / `.mp4` / `.m4v` / `.avi` / `.mkv`) (v0.4.0+):** a reader is **registered** (`FFmpegReader`, after camera-raw, before OIIO) for common gamma-encoded containers — QuickTime ProRes / H.264 `.mov`, `.mp4`, etc. A single **`ffmpeg`** subprocess decodes one frame to a 16-bit RGB PNG, read back via OIIO → `float32 (H, W, 3)`; **`ffprobe`** supplies header metadata for `read_metadata` (no pixel decode). forge-io does **not** bundle ffmpeg — both binaries are discovered via `FORGE_FFMPEG_PATH` / `FORGE_FFPROBE_PATH` (authoritative when set), else `PATH`, else next to the running interpreter (`Path(sys.executable).parent`, `sys.prefix/bin` — v0.7.0+, so a conda env's ffmpeg works from Flame/hook processes whose `PATH` lacks the env); if none is found, **`FFmpegUnavailableError`** names the options and lists every location searched.

- **Frame-accurate (v0.4.0+):** `read(path, frame_index=N)` selects frame N by **frame number** (`-vf select='gte(n\,N)' -frames:v 1`, decode-from-head), exact for long-GOP codecs. This avoids input-side `-ss` time seeking (which can land ±1 frame off on fractional rates or a wrong assumed fps). Negative values raise `ValueError`; out-of-range surfaces as `ImageDecodeError` from ffmpeg.
- **Colorspace:** reported as **`source_colorspace="unknown"`** — same posture as PNG/JPEG/DPX. forge-io does not infer colorspace from container tags or filenames; apply `working_space` with an explicit `assume_source` (e.g. the host segment's colorspace). Raw ffprobe color tags (`color_primaries` / `color_transfer` / `color_space` / `color_range`) are kept in `raw_header`.
- **Metadata:** canonical `resolution`, `framerate` (`r_frame_rate`), `pixel_aspect` (SAR), `timecode`; source bit depth from `bits_per_raw_sample` (else `pix_fmt`, else 8); frame count + fps + codec in `raw_header`.

**MXF — essence-routed (v0.5.0+):** `.mxf` is a container, not a codec, so it's the one extension forge-io classifies by **content**. `ffprobe` (deterministic, backend-independent) decides the route:

- video stream with a **known codec + real dimensions** → **editorial** (ProRes/DNxHD/XDCAM) → `FFmpegReader` (same path/contract as `.mov/.mp4`, `source_colorspace="unknown"`);
- else, format tag **`company_name` naming ARRI** → **ARRIRAW-in-MXF** (e.g. ALEXA 35) → `ArriRawReader` single-file path (`--start N --duration 1`, intra-clip `frame_index`) → **`source_colorspace="ACES2065-1"`**;
- else (Sony X-OCN carries Sony tags; empty/corrupt has none) → **`UnsupportedFileError`**.

The known-codec check wins first, so an ARRI clip delivered as ProRes routes to ffmpeg, not ART-CMD. Classification lives in `can_read`, so `get_reader` is unchanged and an unclassifiable `.mxf` is claimed by no reader (see Sony note). Requires `ffprobe` for classification; ARRIRAW-MXF decode additionally needs ART-CMD (`FORGE_ARRI_ART_PATH`), same as `.ari/.arx`.

**Sony X-OCN:** forge-io has **no** X-OCN decode path — decode requires [Sony Partner Program](https://pro.sony) SDK access (NDA-gated) or a facility-licensed partner path (e.g. nablet AMA). An X-OCN `.mxf` carries Sony (not ARRI) identity and no ffmpeg-decodable stream, so essence classification routes it to **neither** reader and `get_reader` raises **`UnsupportedFileError`** (the policy is preserved, now essence-based rather than a blanket `.mxf` exclusion). Transcode X-OCN to EXR/DPX upstream with **Sony RAW Viewer's RAW Exporter** (or similar), then read those with OIIO. The public type **`SonyUnsupportedError`** documents this policy for downstream code that may raise it when a future optional path is absent.

**CinemaDNG (`.dng`):** forge-io routes `.dng` through **`OIIOReader`** → OpenImageIO → **LibRaw** (or the Adobe DNG SDK path) when the build includes a raw/DNG input plugin. **LibRaw version bumps can change decoded pixels** for real camera Bayer DNGs; pin versions in production and consider **[`rawtoaces`](https://github.com/AcademySoftwareFoundation/rawtoaces)** for ACES pipelines. The committed test fixture **`solid_rgb.dng`** is intentionally a **small TIFF float RGB bitstream** under a `.dng` suffix (≤ 1 KiB) so CI stays deterministic; it does **not** exercise LibRaw demosaic variance — add a separate golden when a tiny Bayer sample is available.

### §8 CI

GitHub Actions runs on a plain Ubuntu runner (Python 3.11) with the PyPI wheels from the `[dev]` extra (OpenImageIO, opencolorio, av, numpy) plus apt's ffmpeg, then `ruff check` and the full suite. The vendor-raw live tests (ARRI, RED) skip there; they need private fixtures and vendor binaries and run locally. The studio's own OIIO/OCIO versions are exercised in the `forge` conda env. Green CI on the release commit is required before tagging (see [RELEASING.md](RELEASING.md)).

## Tests

With **`conda activate forge`** (or any env where `OpenImageIO` imports):

```bash
python tests/fixtures/generate_fixtures.py
pytest
```

Contract tests live under `tests/contract/`.

## Semver (library)

- **Patch:** decode/metadata bugfixes preserving the same contract.
- **Minor:** new optional kwargs, new **canonical** keys (additive), new optional readers.
- **Major:** breaking canonical keys or public types/functions.
- **`raw_header` is unstable** across releases.

## Non-goals

No writers, display/view transforms, resize, generic container demux (MOV/MXF via ffmpeg), or catalog persistence — see `forge-io-SKETCH.md`.
