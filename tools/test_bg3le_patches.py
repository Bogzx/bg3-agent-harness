"""patches/bg3le applies to the pinned bg3le commit, and tools/build_bg3le.sh applies it idempotently; every input
of the build is pinned (reproducible libbg3le.so) and the build container dies with the script.

Works on a scratch export of the submodule's HEAD (`git archive`), never on the submodule itself.
Run: python3 -m unittest tools/test_bg3le_patches.py
"""
import hashlib
import os
import re
import shutil
import signal
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SUBMODULE = REPO / "third_party" / "bg3le"
PATCHES = sorted((REPO / "patches" / "bg3le").glob("*.patch"))
SCRIPT = REPO / "tools" / "build_bg3le.sh"
DOCKERFILE = REPO / "tools" / "bg3le-builder" / "Dockerfile"
# The externals the released libbg3le.so was built with (2026-11-06, in third_party/bg3le/external/third_party);
# bg3le's fetch-externals.sh clones them unpinned, and imgui's HEAD stopped compiling on 2026-11-11.
KNOWN_GOOD = {
    "imgui": ("https://github.com/Norbyte/imgui", "f0e177b80ed7525cf60fdbd552cebb7c58f8320f"),
    "lua": ("https://github.com/Norbyte/lua-dos", "4fff4e19954f927a0478055306dadaf71bba02b2"),
    "rapidjson": ("https://github.com/tencent/rapidjson", "24b5e7a8b27f42fa16b96fc70aade9106cf7102f"),
    "tinycrypt": ("https://github.com/intel/tinycrypt", "cf24c907a61c01bc2c4e1ee0ae24457c27a840a2"),
    "optick": ("https://github.com/Norbyte/optick", "a84a9ac6b23a4cf4ab21ac3d98e05aa475dab34c"),
}
# The ones fetch-externals.sh clones by tag or branch, at what those named on 2026-12-13 (vulkan-sdk-1.4.357 is a
# branch): the same commits the released libbg3le.so was built with.
TAGGED = {
    "glm": ("https://github.com/g-truc/glm", "8d1fd52e5ab5590e2c81768ace50c72bae28f2ed"),
    "Vulkan": ("https://github.com/KhronosGroup/Vulkan-Headers", "e3b1eec08173d6b825cd3ac88c885a63b621504a"),
    "abseil": ("https://github.com/abseil/abseil-cpp", "2065f4ded0558c6f89fee67c8e5228feb4eb960e"),
    "protobuf": ("https://github.com/protocolbuffers/protobuf", "f377bfefc5e2cfab68b816903c25b23e091c439d"),
}
NOESIS_SHA256 = "0a23696db368dd8e9fe9ccacc628d4b168c76060ba503cf4e0ec1c0de9528c2a"
SNIPER_DIGESTS = {"sha256:1c33c507bc75d012e77df5727f93b0d5b8c3f7c8d4142ba5f7a16882cc92e014",
                  "sha256:901b229c92b4743f77f7ffe02e604e035f656cacd1352ea644d680317d4db916"}


def bash_array(text, name):
    """The entries of a bash array NAME=( "..." ... ) in the script."""
    block = re.search(rf"^{name}=\(\n(.*?)^\)", text, re.M | re.S)
    assert block is not None, name
    return {m[0]: (m[1], m[2]) for m in re.findall(r'^\s+"(\S+) (\S+) ([0-9a-f]{40})"$', block.group(1), re.M)}


class ScriptTextTest(unittest.TestCase):
    """The pins themselves, read off the script and the builder's Dockerfile (no build, no network)."""

    def test_the_sniper_sdk_is_pinned_by_digest_and_passed_to_the_build(self):
        text = SCRIPT.read_text()
        ref = re.search(r'^SNIPER_REF="registry\.gitlab\.steamos\.cloud/steamrt/sniper/sdk@(sha256:[0-9a-f]{64})"$',
                        text, re.M)
        assert ref is not None
        self.assertIn(ref.group(1), SNIPER_DIGESTS)
        self.assertEqual(set(re.findall(r'^\s+"(sha256:[0-9a-f]{64})"$', text, re.M)), SNIPER_DIGESTS)
        self.assertIn('-e BG3LE_SNIPER_IMAGE="$SNIPER_REF"', text)
        self.assertIn('echo "sniper sdk: $SNIPER_REF', text)  # BUILDINFO says which

    def test_the_build_sees_the_same_paths_and_date_everywhere(self):
        text = SCRIPT.read_text()
        self.assertIn('MOUNT="/bg3ai"', text)
        run = text.split("docker run --rm --name", 1)[1].split("wait $!", 1)[0]
        self.assertIn('-v "$REPO:$MOUNT"', run)
        self.assertIn('-v "$SRC:$MOUNT/third_party/bg3le"', run)
        self.assertIn('-w "$MOUNT/third_party/bg3le"', run)
        self.assertIn('-e BG3LE_SNIPER_BUILD="$MOUNT/build/bg3le/sniper"', run)
        self.assertIn('-e SOURCE_DATE_EPOCH="$(git -C "$SRC" log -1 --format=%ct HEAD)"', run)
        self.assertNotIn("$REPO:$REPO", text)

    def test_buildinfo_names_the_toolchain_and_version_by_stable_values(self):
        # dev1 2026-12-14: two builds of the same pinned builder image, every step cached, gave image ids 72b8648c
        # and 6019ff6d, so BUILDINFO's builder line named no toolchain; it is the image's package list now
        info = SCRIPT.read_text().split('} > "$OUT/dist/BUILDINFO"', 1)[0].rsplit("\n{\n", 1)[1]
        self.assertNotIn("{{.Id}}", info)
        self.assertIn('echo "builder: $IMAGE, packages sha256 $(docker run --rm "$IMAGE" dpkg-query -W', info)
        self.assertIn('echo "version: $BG3LE_VERSION"', info)

    def test_the_noesis_zip_and_the_llvm_sources_are_pinned(self):
        text = SCRIPT.read_text()
        self.assertIn(f'NOESIS_SHA256="{NOESIS_SHA256}"', text)
        self.assertIn('NOESIS_URL="https://', text)
        self.assertIn('LLVM_COMMIT="cd708029e0b2869e80abe31ddb175f7c35361f90"  # llvmorg-19.1.7', text)

    def test_the_builder_image_is_pinned(self):
        text = DOCKERFILE.read_text()
        self.assertRegex(text, r"(?m)^FROM debian:trixie@sha256:[0-9a-f]{64}$")
        dates = set(re.findall(r"snapshot\.debian\.org/archive/debian(?:-security)?/(\d{8}T\d{6}Z)'", text))
        self.assertEqual(len(dates), 1, dates)
        self.assertNotIn("deb.debian.org", text)
        install = text.split("apt-get install -y --no-install-recommends", 1)[1].split("&&", 1)[0]
        pkgs = install.replace("\\", " ").split()
        self.assertGreater(len(pkgs), 10)
        self.assertEqual([p for p in pkgs if not re.fullmatch(r"[a-z0-9.+-]+=[0-9][^=\s]*", p)], [])
        self.assertIn("clang-19=1:19.1.7-3+b1", pkgs)
        self.assertIn("lld-19=1:19.1.7-3+b1", pkgs)
        # its own tag: an older checkout's unpinned Dockerfile builds bg3ai/bg3le-builder:trixie
        self.assertRegex(SCRIPT.read_text(), r'(?m)^IMAGE="bg3ai/bg3le-builder:trixie-\d{8}"')


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


@unittest.skipUnless((SUBMODULE / ".git").exists(), "submodule not checked out")
class PatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.src = Path(self.tmp.name) / "bg3le"
        self.src.mkdir()
        # Only the files the patches touch, from the pinned commit (HEAD of the submodule).
        touched = sorted({line[len("+++ b/"):].strip() for p in PATCHES
                          for line in p.read_text().splitlines() if line.startswith("+++ b/")})
        archive = subprocess.run(["git", "archive", "HEAD", "CMakeLists.txt", "tools/build-sniper.sh", *touched],
                                 cwd=SUBMODULE, check=True, capture_output=True).stdout
        subprocess.run(["tar", "-x"], cwd=self.src, input=archive, check=True)
        git("init", "-q", cwd=self.src)
        git("add", "-A", cwd=self.src)
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "pinned", cwd=self.src)

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, *args):
        env = dict(os.environ, BG3LE_SRC=str(self.src))
        return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True)

    def test_there_are_patches(self):
        self.assertTrue(PATCHES, "patches/bg3le/*.patch is empty")

    def test_apply_is_idempotent_and_reversible(self):
        first = self.run_script("--patch")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout.count("patch applied:"), len(PATCHES), first.stdout)
        patched = git("diff", cwd=self.src)
        self.assertTrue(patched)

        again = self.run_script("--patch")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn(f"patches already applied: {len(PATCHES)}", again.stdout)
        self.assertEqual(git("diff", cwd=self.src), patched)

        back = self.run_script("--unpatch")
        self.assertEqual(back.returncode, 0, back.stderr)
        self.assertEqual(git("status", "--porcelain", cwd=self.src), "")

    def test_conflicting_tree_is_refused(self):
        target = self.src / "src" / "vendor" / "bg3le_noesis_lua.inl"
        text = target.read_text()
        target.write_text(text.replace("void push_object(lua_State* L, void const* o)",
                                       "void push_object(lua_State* L, void const* edited)"))
        res = self.run_script("--patch")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("does not apply", res.stderr)

    def test_patch_keeps_identity_and_reference_contract(self):
        # The prelude compares proxies by tostring() of the pointer; the box must print the Noesis
        # address as a light userdata would, and hold/release a reference.
        self.assertEqual(self.run_script("--patch").returncode, 0)
        inl = (self.src / "src" / "vendor" / "bg3le_noesis_lua.inl").read_text()
        for needle in ('"userdata: %p"', "AddReference()", "->Release()", "__gc",
                       "luaL_testudata", "lua_islightuserdata", '"__mode"'):
            self.assertIn(needle, inl)
        ui = (self.src / "src" / "noesis_ui.cpp").read_text()
        self.assertEqual(ui.count("    bg3le_ui_drain_releases();"), 2)  # both Update hooks
        # 0002 + 0003: the serializer, on unless BG3LE_UI_SERIALIZE=0 / UiSerialize(false); held by
        # both Update hooks and the input hooks (one template), timed on both sides
        self.assertEqual(ui.count("= bg3le_ui_frame_begin();"), 3)
        self.assertEqual(ui.count("bg3le_ui_frame_end(taken);"), 3)
        for needle in ("_ZN6Noesis4View9MouseMoveEii", "_ZThn16_N6Noesis4View9MouseMoveEii",
                       "_ZN6Noesis4View7KeyDownENS_3KeyE", "hook_input("):
            self.assertIn(needle, ui)
        for needle in ("std::atomic<bool> g_serialize{ true };", '"BG3LE_UI_SERIALIZE"', '"UiSerialize"',
                       "try_lock_for(std::chrono::milliseconds(strict ? kUiStrictWaitMs : kUiWaitMs))"):
            self.assertIn(needle, inl)
        # 0010 (audit UI-5): strict mode refuses a Lua call on a lock timeout (a Lua error, the caller
        # retries) instead of running it unserialized; off unless BG3LE_UI_STRICT / UiStrict(true); both
        # sides' timeouts are logged
        for needle in ("std::atomic<bool> g_strict{ false };", '"BG3LE_UI_STRICT"', '"UiStrict"',
                       '"bg3le: UI busy (frame lock not taken in %d ms); retry", kFrameWaitMs);',
                       '"noesis: Lua frame-lock timeout #%llu (%d ms)%s"',
                       '"noesis: UI-thread frame-lock timeout #%llu (%d ms): frame ran unguarded"'):
            self.assertIn(needle, inl)
        # 0011 (S22, the S086 hang): after a Lua lock timeout, later calls are refused at once until the
        # lock is taken again (by a frame or a call that finds it free); on unless BG3LE_UI_BUSY_REFUSE=0;
        # the prelude's UiTake* pump takes nothing instead of raising, so RunTimers goes on (live D1)
        for needle in ("std::atomic<bool> g_busy_refuse{ true };", '"BG3LE_UI_BUSY_REFUSE"', '"UiBusy"',
                       'pump ? 0 : luaL_error(L, "bg3le: UI busy (frame lock not taken since a timeout); retry");',
                       'lua_pushboolean(L, std::strncmp(f->name, "UiTake", 6) == 0 ? 1 : 0);',
                       "g_busy.store(false, std::memory_order_relaxed);  // taken again"):
            self.assertIn(needle, inl)
        # 0003 + 0005: the generation moves on a View replacement and on loads; a reference taken
        # under an older View leaks, one of an older load generation is parked and given back once
        # the UI has settled (BG3LE_UI_PARK=0: leaked)
        for needle in ("h->Generation = g_generation.load();",
                       "h->ViewGeneration = g_view_generation.load();",
                       "r.ViewGeneration != view", "g_parked.push_back(r);", '"BG3LE_UI_PARK"',
                       "clock - settled_from >= std::chrono::milliseconds(kParkSettleMs)",
                       'extern "C" void bg3le_ui_new_generation(char const* why)',
                       'bg3le_ui_new_generation("View replaced");'):
            self.assertIn(needle, inl)
        self.assertNotIn("g_releases.clear();", inl)  # a new generation no longer drops the queue
        self.assertIn("bg3le_ui_view_replaced();", ui)
        gs = (self.src / "src" / "game_state.cpp").read_text()
        self.assertIn("if (!in_play(last) || !in_play(now)) bg3le_ui_new_generation(now);", gs)
        # 0006 (S017's SIGSEGV at 0x100 in push_boxed_or_object): a property value is checked before
        # it is boxed, stored values are copied out with safe reads, a DependencyObject's values are
        # enumerated by key (looked up again each) and only under the UI lock; counted in UiSerialize
        for needle in ("bool plausible_vtable(void const* o)", 'bad_value("push_boxed_or_object", name, val);',
                       "if (val != nullptr && !plausible_vtable(val)) {",
                       "!bg3le::safe_read(o, vbuf, sizeof(vbuf))",
                       "!bg3le::safe_read(v.value.complex, cbuf, sizeof(cbuf))",
                       "for (auto& entry : dep->mValues) keys.push_back(entry.key);",
                       "push_dependency(L, dep, key);", "thread_local bool t_framed = false;",
                       "t_framed = held.owns_lock();", 'if (which != "direct" && t_framed',
                       "lua_pushinteger(L, (lua_Integer)g_bad_values.load());", "return 8;"):
            self.assertIn(needle, inl)
        self.assertNotIn("push_stored(L, entry.key->GetType(), entry.value, type, &name);", inl)

    def test_extender_globals_without_the_overlay(self):
        # 0013 (issue #101): bg3se's globals are stood up at the end of ensure_symbols, once the engine heap is
        # installed, not only by the ImGui overlay; with BG3LE_IMGUI=0 the first pending-component read crashed
        self.assertEqual(self.run_script("--patch").returncode, 0)
        pre = (self.src / "src" / "preload.cpp").read_text()
        body = pre[pre.index("void ensure_symbols() {"):]
        body = body[: body.index("\n}\n")]
        self.assertLess(body.index("install_game_allocator();"), body.index("extender_globals_init();"))
        self.assertIn("if (!bg3le_game_allocator_ready()) {", body)
        self.assertIn('logf("extender: globals not stood up: no engine heap");', body)

    @unittest.skipUnless(shutil.which("cmake"), "no cmake")
    def test_the_compiled_in_version_comes_from_the_build(self):
        # 0017 (2026-12-14): bg3le's CMakeLists.txt compiled in `git describe` run inside the build container:
        # "unknown" in a clone with borrowed objects, "v0.3.6-dirty" in a plain one, so dev1 and dev2 built
        # different libraries from the same sources. The version block of the patched CMakeLists.txt, run as a
        # script in a git checkout whose describe would say something else, takes BG3LE_VERSION from the environment.
        self.assertEqual(self.run_script("--patch").returncode, 0)
        cml = (self.src / "CMakeLists.txt").read_text()
        start = cml.index("# The version plugins see in bg3le_host")
        block = cml[start: cml.index("set_source_files_properties(src/plugins.cpp", start)]
        script = Path(self.tmp.name) / "version.cmake"
        script.write_text(block + 'message(STATUS "version=${BG3LE_VERSION}")\n')

        def version(**env):
            out = subprocess.run(["cmake", "-P", str(script)], cwd=self.src, capture_output=True, text=True,
                                 env={k: v for k, v in dict(os.environ, **env).items() if v is not None},
                                 check=True).stdout
            m = re.search(r"version=(.*)", out)
            assert m is not None, out
            return m.group(1)

        self.assertEqual(version(BG3LE_VERSION="3728a68ef4a9+bg3ai.0123456789ab"), "3728a68ef4a9+bg3ai.0123456789ab")
        self.assertRegex(version(BG3LE_VERSION=None), r"^[0-9a-f]{7,}-dirty$")  # upstream's describe without it

    def test_the_version_is_the_same_for_every_clone_shape(self):
        # build_bg3le.sh passes a constant from the pinned sources (the bg3le commit and the patch series), not
        # git describe, which says "v0.3.6" in a plain clone, an abbreviated sha in a shallow one and depends on
        # where a worktree's git dir lives (rev H20): a plain clone, a shallow clone and a worktree of the pinned
        # commit, each built once (which patches it), get the same one.
        git("tag", "v0.3.6", cwd=self.src)
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "past the tag",
            cwd=self.src)  # a depth-1 clone then has no tag
        commit = git("rev-parse", "HEAD", cwd=self.src).strip()
        series = hashlib.sha256(b"".join(p.read_bytes() for p in PATCHES)).hexdigest()
        tmp = Path(self.tmp.name)
        git("clone", "-q", str(self.src), str(tmp / "plain"), cwd=tmp)
        git("clone", "-q", "--depth", "1", f"file://{self.src}", str(tmp / "shallow"), cwd=tmp)
        git("worktree", "add", "-q", "--detach", str(tmp / "worktree"), cwd=self.src)
        got = {}
        for shape in ("plain", "shallow", "worktree"):
            self.src = tmp / shape
            self.fake_all()
            got[shape] = self.version_passed()
        self.assertEqual(got, dict.fromkeys(got, f"{commit[:12]}+bg3ai.{series[:12]}"))

    def version_passed(self):
        """The BG3LE_VERSION the script passes to the build container (a fake docker records the run and stops)."""
        bin_dir = Path(self.tmp.name) / "bin"
        bin_dir.mkdir(exist_ok=True)
        calls = Path(self.tmp.name) / "docker-calls"
        (bin_dir / "docker").write_text(f'#!/bin/sh\necho "$*" >> "{calls}"\n[ "$1" = build ] && exit 0\nexit 1\n')
        (bin_dir / "docker").chmod(0o755)
        env = dict(os.environ, BG3LE_SRC=str(self.src), BG3LE_BUILD_WHILE_GAME="1",
                   PATH=f"{bin_dir}:{os.environ['PATH']}")
        res = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)
        run = [c for c in calls.read_text().splitlines() if c.startswith("run ")]
        self.assertTrue(run, res.stderr)
        calls.unlink()
        m = re.search(r"-e BG3LE_VERSION=(\S+)", run[-1])
        assert m is not None, run[-1]
        return m.group(1)

    def build_with_fake_docker(self, env=None, docker="exit 1", script=SCRIPT):
        # Everything up to the build; a fake docker on PATH records that it was reached, then runs `docker` (sh).
        bin_dir = Path(self.tmp.name) / "bin"
        bin_dir.mkdir(exist_ok=True)
        (bin_dir / "docker").write_text(f'#!/bin/sh\ntouch "{self.tmp.name}/docker-reached"\n{docker}\n')
        (bin_dir / "docker").chmod(0o755)
        env = dict(os.environ, BG3LE_SRC=str(self.src), BG3LE_BUILD_WHILE_GAME="1",
                   PATH=f"{bin_dir}:{os.environ['PATH']}", **(env or {}))
        res = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
        return res, (Path(self.tmp.name) / "docker-reached").exists()

    def fake_all(self, *but):
        """Every pinned external at its pin, and Noesis unpacked by the script, except `but`."""
        for name, (_, commit) in {**KNOWN_GOOD, **TAGGED}.items():
            if name not in but:
                self.fake_external(name, commit)
        if "Noesis" not in but:
            noesis = self.src / "external" / "third_party" / "Noesis"
            noesis.mkdir(parents=True)
            (noesis / ".bg3ai-zip-sha256").write_text(NOESIS_SHA256 + "\n")

    def fake_external(self, name, commit=None):
        # A checkout whose HEAD names `commit` (no objects needed: the script only reads HEAD), else one real commit.
        d = self.src / "external" / "third_party" / name
        d.mkdir(parents=True)
        git("init", "-q", cwd=d)
        if commit:
            (d / ".git" / "HEAD").write_text(commit + "\n")
            return commit
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "moved", cwd=d)
        return git("rev-parse", "HEAD", cwd=d).strip()

    def test_externals_are_pinned_to_the_known_good_set(self):
        text = SCRIPT.read_text()
        self.assertEqual(bash_array(text, "EXTERNALS"), KNOWN_GOOD)
        self.assertEqual(bash_array(text, "TAGGED"), TAGGED)
        # Every clone bg3le's fetch-externals.sh makes without a tag or branch is in EXTERNALS, every other in TAGGED.
        fetch = (SUBMODULE / "tools" / "fetch-externals.sh").read_text()
        unpinned = dict(re.findall(r"^clone\s+(\S+)\s+(\S+)\s*$", fetch, re.M))
        self.assertEqual(unpinned, {k: v[0] for k, v in KNOWN_GOOD.items()})
        tagged = dict(re.findall(r"^clone\s+(\S+)\s+(\S+)\s+\S+\s*$", fetch, re.M))
        tagged.update({d: u for u, d in re.findall(r"git clone --depth 1 --branch \S+.*?\s+(https://\S+) (\S+)$",
                                                     fetch.replace("\\\n", " "), re.M)})
        self.assertEqual(tagged, {k: v[0] for k, v in TAGGED.items()})
        self.assertIn("NoesisGUI-NativeSDK-win-3.1.7-Indie.zip", fetch)  # the zip NOESIS_URL names

    def test_pinned_externals_reach_the_build(self):
        self.fake_all()
        res, reached = self.build_with_fake_docker()
        self.assertTrue(reached, res.stderr)
        self.assertNotIn("external fetched", res.stdout)
        # bg3le's CMakeLists.txt needs fetch-externals.sh's ABI stamp, and fetch-externals.sh no longer runs
        stamp = (self.src / "external" / "third_party" / ".libcxx-abi-flags").read_text().strip()
        self.assertEqual(stamp, "-D_LIBCPP_ABI_VARIANT_INDEX_TYPE_OPTIMIZATION")

    def test_failed_compile_says_where_to_look(self):
        # walk 2 minor 1: six clang errors, then `ninja: build stopped` and nothing on what to do next
        for name, (_, commit) in KNOWN_GOOD.items():
            self.fake_external(name, commit)
        fail = '[ "$1" = run ] || exit 0; echo "IMGUI.cpp:1: error: no member" >&2; exit 3'
        res, reached = self.build_with_fake_docker(docker=fail)
        self.assertTrue(reached, res.stderr)
        self.assertEqual(res.returncode, 3, res.stderr)
        last = res.stderr.strip().splitlines()[-1]
        self.assertIn("first error above: IMGUI.cpp:1: error: no member", last)
        self.assertIn("docs/SETUP.md", last)

    def test_external_at_another_commit_is_refused(self):
        self.fake_all("imgui")
        moved = self.fake_external("imgui")
        res, reached = self.build_with_fake_docker()
        self.assertEqual(res.returncode, 1)
        self.assertFalse(reached)
        self.assertIn(f"imgui is at {moved}, not at the pinned {KNOWN_GOOD['imgui'][1]}", res.stderr)
        self.assertIn("Move that folder aside and rerun", res.stderr)

    def test_external_that_is_not_a_checkout_is_refused(self):
        self.fake_all("optick")
        (self.src / "external" / "third_party" / "optick").mkdir()
        res, reached = self.build_with_fake_docker()
        self.assertFalse(reached)
        self.assertIn("optick is at not a git checkout, not at the pinned", res.stderr)

    def test_missing_external_is_fetched_at_its_pin_only(self):
        # Offline: github.com is redirected to a local repo that lacks the pinned commit, so the fetch fails
        # and nothing is left in place of the missing folder.
        self.fake_all("rapidjson")
        remote = Path(self.tmp.name) / "remotes" / "tencent" / "rapidjson"
        remote.mkdir(parents=True)
        git("init", "-q", cwd=remote)
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "head", cwd=remote)
        cfg = Path(self.tmp.name) / "gitconfig"
        cfg.write_text(f'[url "file://{self.tmp.name}/remotes/"]\n\tinsteadOf = https://github.com/\n'
                       "[protocol \"file\"]\n\tallow = always\n")
        res, reached = self.build_with_fake_docker({"GIT_CONFIG_GLOBAL": str(cfg), "GIT_CONFIG_NOSYSTEM": "1"})
        self.assertEqual(res.returncode, 1)
        self.assertFalse(reached)
        self.assertIn(f"could not fetch https://github.com/tencent/rapidjson at {KNOWN_GOOD['rapidjson'][1]}",
                      res.stderr)
        self.assertFalse((self.src / "external" / "third_party" / "rapidjson").exists())

    def test_a_tagged_external_at_another_commit_is_refused(self):
        self.fake_all("Vulkan")
        moved = self.fake_external("Vulkan")  # vulkan-sdk-1.4.357 is a branch: it can move on
        res, reached = self.build_with_fake_docker()
        self.assertEqual(res.returncode, 1)
        self.assertFalse(reached)
        self.assertIn(f"Vulkan is at {moved}, not at the pinned {TAGGED['Vulkan'][1]}", res.stderr)

    def test_noesis_not_unpacked_from_the_pinned_zip_is_refused(self):
        self.fake_all("Noesis")
        (self.src / "external" / "third_party" / "Noesis").mkdir()  # fetch-externals.sh's own: zip unchecked
        res, reached = self.build_with_fake_docker()
        self.assertEqual(res.returncode, 1)
        self.assertFalse(reached)
        self.assertIn("Noesis was not unpacked by this script from the pinned zip", res.stderr)

    def test_a_noesis_zip_with_another_sha256_is_not_used(self):
        self.fake_all("Noesis")
        bin_dir = Path(self.tmp.name) / "bin"
        bin_dir.mkdir()
        (bin_dir / "curl").write_text('#!/bin/sh\nfor a; do o=$p; p=$a; done\nprintf other > "$p"\n')
        (bin_dir / "curl").chmod(0o755)
        res, reached = self.build_with_fake_docker()
        self.assertEqual(res.returncode, 1)
        self.assertFalse(reached)
        self.assertIn(f"not the pinned {NOESIS_SHA256}: not using it", res.stderr)
        self.assertFalse((self.src / "external" / "third_party" / "Noesis").exists())

    def test_a_sysroot_of_another_sdk_is_refused(self):
        self.fake_all()
        repo = Path(self.tmp.name) / "repo"  # the script's build dir is its repo's: a scratch one, not this checkout's
        (repo / "tools").mkdir(parents=True)
        script = repo / "tools" / "build_bg3le.sh"
        script.write_text(SCRIPT.read_text())
        (repo / "patches" / "bg3le").mkdir(parents=True)
        for patch in PATCHES:
            (repo / "patches" / "bg3le" / patch.name).write_bytes(patch.read_bytes())
        sysroot = repo / "build" / "bg3le" / "sniper" / "sysroot"
        sysroot.mkdir(parents=True)
        (sysroot / ".image").write_text("sha256:" + "e" * 64 + "\n")
        res, reached = self.build_with_fake_docker(script=script)
        self.assertEqual(res.returncode, 1)
        self.assertFalse(reached)
        self.assertIn("not the pinned sniper SDK", res.stderr)
        for digest in SNIPER_DIGESTS:  # either id of the pinned image: the build goes on
            (sysroot / ".image").write_text(digest + "\n")
            self.assertTrue(self.build_with_fake_docker(script=script)[1])

    def test_a_term_kills_the_build_container(self):
        """`timeout` around the script sends it TERM: the container it started is killed, not left building outside
        the caller's lock (the docker client's own exit doesn't stop it)."""
        self.fake_all()
        tmp = Path(self.tmp.name)
        fifo = tmp / "started"
        os.mkfifo(fifo)
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "docker").write_text(f"""#!/bin/sh
echo "$*" >> "{tmp}/docker-calls"
case "$1" in
run) sleep 600 & echo $! > "{tmp}/run-pid"; echo up > "{fifo}"; wait;;
kill) kill "$(cat "{tmp}/run-pid")";;
build) exit 0;;
*) exit 1;;
esac
""")
        (bin_dir / "docker").chmod(0o755)
        env = dict(os.environ, BG3LE_SRC=str(self.src), BG3LE_BUILD_WHILE_GAME="1",
                   PATH=f"{bin_dir}:{os.environ['PATH']}")
        proc = subprocess.Popen(["bash", str(SCRIPT)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True)
        with open(fifo) as f:  # blocks until the fake container runs
            self.assertEqual(f.read().strip(), "up")
        proc.send_signal(signal.SIGTERM)
        _, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 143, err)
        calls = (tmp / "docker-calls").read_text().splitlines()
        name = re.search(r"^run --rm --name (bg3le-build-\d+) ", calls[-2], re.M)
        assert name is not None, calls
        self.assertEqual(calls[-1], f"kill {name.group(1)}")

    def test_prefix_applied_gets_the_rest(self):
        # The series up to the newest patch in place (a patch was added since the last build): the
        # rest is applied, giving the same tree as a fresh apply; --unpatch reverts a prefix too.
        if len(PATCHES) < 2:
            self.skipTest("one patch")
        self.assertEqual(self.run_script("--patch").returncode, 0)
        full = git("diff", cwd=self.src)
        self.assertEqual(self.run_script("--unpatch").returncode, 0)
        for p in PATCHES[:-1]:
            git("apply", str(p), cwd=self.src)
        res = self.run_script("--patch")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(f"patches already applied: {len(PATCHES) - 1} of {len(PATCHES)}", res.stdout)
        self.assertEqual(res.stdout.count("patch applied:"), 1, res.stdout)
        self.assertEqual(git("diff", cwd=self.src), full)

        self.assertEqual(self.run_script("--unpatch").returncode, 0)
        git("apply", str(PATCHES[0]), cwd=self.src)
        back = self.run_script("--unpatch")
        self.assertEqual(back.returncode, 0, back.stderr)
        self.assertIn("reverted 1 patch(es)", back.stdout)
        self.assertEqual(git("status", "--porcelain", cwd=self.src), "")


if __name__ == "__main__":
    unittest.main()
