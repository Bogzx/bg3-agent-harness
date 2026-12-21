# Releasing

This page is for maintainers. It says how a package version is bumped, how a benchmark suite is released, and how
a released suite's code pin is moved. The versioning rules themselves are at the top of
[CHANGELOG.md](../CHANGELOG.md). What a release pins, and why, is in [BENCHMARK.md](BENCHMARK.md), "What stays
fixed".

## What carries a version

| Version | Written in | Read by | Tagged |
|---|---|---|---|
| harness | `packages/harness/pyproject.toml` (`bg3-agent-harness`) | `bg3harness.__version__` | no |
| benchmark | `packages/bench/pyproject.toml` (`bg3bench`) | `bg3bench.__version__` | no |
| benchmark suite | derived: `bench-vX.Y` from bg3bench `X.Y.Z` | `bg3bench.suite.suite_version()` | `bench-vX.Y`, `bench-vX.Y.N` |
| playthrough app | `packages/playthrough/pyproject.toml` (`bg3play`) | the package metadata | no |

The pyproject is the only place a version is written. Run records, manifests and release files cite the harness, bench
and suite versions, so a result says what it was measured with even without a tag. The only git tags are the suite's
(`bench-v0.8`, `bench-v0.12`, `bench-v0.12.3`, ...) and the community arena's (`community-arena-v1`,
`community-arena-v2`, `community-arena-v3`).

## Bumping a version

1. Decide the bump (CHANGELOG.md, "How versions and tags work"):
   - harness: minor for any change to what the agent sees or can do (tools, tool descriptions, rules text,
     fairness filters), patch for fixes that change none of that;
   - benchmark: minor for anything that can move a score (a scenario file, a grader, the conditions, the
     statistics, the invalid-run rule), patch for anything else;
   - app: no rule yet; its version changes no result.
2. Edit the `version` in that package's `pyproject.toml`, then refresh the lock, which records the workspace
   members' versions:

   ```bash
   uv lock
   ```

3. For a benchmark bump, pin the suite files' digest in `packages/bench/suite.json`. Print it with

   ```bash
   uv run --project packages/bench python -c "from bg3bench import suite; print(suite.digest())"
   ```

   - minor bump: add the new `bench-vX.Y` with that digest;
   - patch bump (no score moves): append the digest to the current version's list;
   - minor bump for a change outside these files (the mod or the bg3 tools a release pins): add the new
     `bench-vX.Y` with the same digest and name the pair in `shared` (`{"bench-vX.Y": "<previous>"}`). A digest
     pinned for two versions fails unless `shared` pairs them.

   Never edit an existing entry: it is what published results were graded with.
   `packages/bench/tests/test_suite.py` fails until the pin matches.

   The new suite gets its own release file, built with
   `uv run --project packages/bench python -m bg3bench.submission.release --suite bench-vX.Y ...` (its docstring
   lists the flags), and its start saves get a `bench-vX.Y` entry in `saves.json`
   (`tools/saves/package_saves.py --suite bench-vX.Y` packages them). The previous suite's release file is then
   frozen: add its sha256 to `FROZEN` in `packages/bench/tests/test_submission_release.py`.
4. In CHANGELOG.md, move the finished items from "Unreleased" into a section headed with the new versions and the
   date, and update the version table at the top.
5. Commit on a branch and open a PR to `main`. `main` is protected: no direct push.

## Moving the current suite's code pin

The current suite's release file pins the harness code (`pins.code_sha1`, a digest of the code the agent and the
runner use), and every run must cite that pin. So any change to that code, even a fix that moves no score, needs the
release file rebuilt with the new pin. Otherwise every new run from `main` fails the check.

1. Rebuild the release file for the same suite (`python -m bg3bench.submission.release --suite bench-vX.Y ...`).
2. Add the old pin under the suite in `suite.json` `code`, with one line on what changed and that it touches no
   gameplay code. Runs played from an earlier clone keep counting.
3. `packages/bench/tests/test_release_code_pin.py` checks that the checkout's code is the pinned code and that the
   earlier pins are listed.
4. Once merged, the owner tags the commit `bench-vX.Y.N` (for example `bench-v0.12.3`). bg3bench's version does not
   change.

## Publishing the prebuilt bg3le

Linux players download bg3le and the input shim with `tools/bg3le_prebuilt.py fetch` instead of building them. The
package has to hold the exact bg3le the release pins, or its runs don't count.

1. Build both at the release's commit ([SETUP.md](SETUP.md#or-build-bg3le-yourself)), then strip the shim's debug info,
   which names the build folder: `strip -g build/bg3sdl/libbg3sdl.so`.
2. Put one licence text per project in a folder, under the names `tools/dev/pack_bg3le_release.py` lists (`LICENSES`).
   `third_party/bg3le/tools/package.sh` says where each one is. lz4's is at the top of `lz4.h`, and SDL's at the top of
   `SDL.h`.
3. Pack it: `python3 tools/dev/pack_bg3le_release.py --licenses <folder> --want <the release's bg3le_sha256>`. It
   refuses another library, a missing licence and a file that names a home folder, and prints the package's sha256. The
   same files always pack to the same bytes.
4. Attach the package to the GitHub release (`gh release upload <tag> <package>`), and put its URL and sha256 in
   `patches/bg3le-prebuilt.toml`. That file is outside the code pin, so the release files don't change.
5. In a fresh clone, run `uv run python tools/bg3le_prebuilt.py fetch`, then the doctor.

bg3le is MIT and holds Norbyte's Script Extender, whose licence adds the Commons Clause: the package may be shared, not
sold.

## Tagging a benchmark release

A release is the tag `bench-vX.Y` on the commit its runs were played from, with bg3bench at `X.Y.0` there.

1. Check that the commit is on `main` and every CI job is green on it ([CONTRIBUTING.md](../CONTRIBUTING.md) lists
   the jobs). Then check the suite:

   ```bash
   gh run list --branch main --limit 1
   uv run python -c "import bg3bench; from bg3bench import suite; print(bg3bench.__version__, suite.suite_version(), suite.check())"
   ```

   The last line must print `X.Y.0 bench-vX.Y []`.
2. Run the matrix from that commit. Every run's pins cite it, and a release holds runs of one suite version only.
3. Build the release folder (`results.json` from `bg3bench.results`, the leaderboard from `bg3bench.site.build`,
   the Inspect logs from `bg3bench.export_inspect`) and write what would be published, for review, without
   uploading:

   ```bash
   uv run --project packages/bench python -m bg3bench.publish <release_dir> --tag bench-vX.Y --hf-repo OWNER/NAME --dry-run <out_dir>
   ```

   A holdout scenario's run refuses the whole release. Before anything is public, scrub `<out_dir>` for personal
   paths and keys.
4. Tag and push the tag (the owner does this):

   ```bash
   git tag -a bench-vX.Y <commit> -m "bench-vX.Y"
   git push origin bench-vX.Y
   ```

`bg3bench.publish` only writes the dry-run tree: no uploader is wired in, and no script in this repo makes the
GitHub release.
