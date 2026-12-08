# Releasing forge-io

forge-io releases on its own. It is not part of the forge-federation
release, and nothing here waits on another tool. Consumers pin forge-io
themselves and move their pin when they are ready.

## How consumers pin

By git tag. The repo is public, so this installs on any machine without
credentials:

```
forge-io @ git+https://github.com/cnoellert/forge-io.git@vX.Y.Z
forge-io[av] @ git+https://github.com/cnoellert/forge-io.git@vX.Y.Z   # with forge_io.open() movie decode
```

There is no package index. A machine that cannot reach GitHub installs the
wheel attached to the GitHub release:
`pip install forge_io-X.Y.Z-py3-none-any.whl`.

Known consumers: `cnoellert/forge-align` and `cnoellert/forge-converge`.

## Version

Semver, per the README. While forge-io is 0.x, a new feature **or** a
behavior change is a minor bump (`0.N.0`); a fix that keeps the contract is a
patch (`0.N.P`).

## Checks before a release

1. **CI is green** on the commit to be tagged: ruff and the full suite with
   the `[dev]` PyPI wheels and ffmpeg (`.github/workflows/ci.yml`).
2. **Local run in the `forge` conda env**: `python -m ruff check .` and
   `python -m pytest`.
3. **Live decode tests**, when the change touches a vendor backend. These need
   private fixtures and vendor binaries, so they never run in CI (see the
   README's Tests section). The release commit says whether they ran.

## Steps

1. Bump `version` in `pyproject.toml`.
2. Add a `## vX.Y.Z` block to `CHANGELOG.md` (move anything under
   `Unreleased`), and a highlight line under "Versioned installs" in
   `README.md`, plus the relevant README sections.
3. Commit on `master` as `release: vX.Y.Z — <summary>`; the body ends
   `Closes #N` for the issue it answers.
4. Push, and wait for CI to pass on that commit.
5. Tag and push: `git tag -a vX.Y.Z -m "vX.Y.Z — <summary>"`,
   `git push origin vX.Y.Z`.
6. Build the wheel and publish a GitHub release with it:

   ```sh
   rm -rf dist && python -m pip wheel . --no-deps -w dist
   gh release create vX.Y.Z dist/forge_io-X.Y.Z-py3-none-any.whl \
     --title "vX.Y.Z — <summary>" --notes "<the CHANGELOG block>"
   ```

7. Comment the release summary on the closed forge-io issue.
8. File an adoption issue on each consumer that the change concerns. Each
   issue gives the exact pin line to change and what code it can delete or
   route through forge-io. One issue per release, per consumer.

A release is done after step 8.

## Settings

forge-io reads no shared settings: not `forge_site.json` and not anything
else from forge-federation. Callers pass configuration as arguments. The only
environment it reads:

- `OCIO`, the standard OpenColorIO config variable, when no `ocio_config` is
  passed;
- decoder paths: `FORGE_FFMPEG_PATH`, `FORGE_FFPROBE_PATH` and
  `FORGE_ARRI_ART_PATH` are overrides; without them forge-io finds ffmpeg,
  ffprobe and art-cmd on its own (`PATH`, next to the interpreter, and
  art-cmd's macOS install folder). `FORGE_RED_REDLINE_PATH` is required for
  R3D, since REDline is not searched for. `FORGE_ARRI_SDK_PATH` and
  `FORGE_RED_SDK_PATH` name the vendor SDKs.

A settings change elsewhere in the forge tools never needs a forge-io release.
