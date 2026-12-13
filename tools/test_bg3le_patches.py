"""patches/bg3le applies to the pinned bg3le commit, and tools/build_bg3le.sh applies it idempotently.

Works on a scratch export of the submodule's HEAD (`git archive`), never on the submodule itself.
Run: python3 -m unittest tools/test_bg3le_patches.py
"""
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SUBMODULE = REPO / "third_party" / "bg3le"
PATCHES = sorted((REPO / "patches" / "bg3le").glob("*.patch"))
SCRIPT = REPO / "tools" / "build_bg3le.sh"
# The externals the released libbg3le.so was built with (2026-11-06, in third_party/bg3le/external/third_party);
# bg3le's fetch-externals.sh clones them unpinned, and imgui's HEAD stopped compiling on 2026-11-11.
KNOWN_GOOD = {
    "imgui": ("https://github.com/Norbyte/imgui", "f0e177b80ed7525cf60fdbd552cebb7c58f8320f"),
    "lua": ("https://github.com/Norbyte/lua-dos", "4fff4e19954f927a0478055306dadaf71bba02b2"),
    "rapidjson": ("https://github.com/tencent/rapidjson", "24b5e7a8b27f42fa16b96fc70aade9106cf7102f"),
    "tinycrypt": ("https://github.com/intel/tinycrypt", "cf24c907a61c01bc2c4e1ee0ae24457c27a840a2"),
    "optick": ("https://github.com/Norbyte/optick", "a84a9ac6b23a4cf4ab21ac3d98e05aa475dab34c"),
}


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
        archive = subprocess.run(["git", "archive", "HEAD", "CMakeLists.txt", *touched],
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

    def build_with_fake_docker(self, env=None, docker="exit 1"):
        # Everything up to the build; a fake docker on PATH records that it was reached, then runs `docker` (sh).
        bin_dir = Path(self.tmp.name) / "bin"
        bin_dir.mkdir(exist_ok=True)
        (bin_dir / "docker").write_text(f'#!/bin/sh\ntouch "{self.tmp.name}/docker-reached"\n{docker}\n')
        (bin_dir / "docker").chmod(0o755)
        env = dict(os.environ, BG3LE_SRC=str(self.src), BG3LE_BUILD_WHILE_GAME="1",
                   PATH=f"{bin_dir}:{os.environ['PATH']}", **(env or {}))
        res = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)
        return res, (Path(self.tmp.name) / "docker-reached").exists()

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
        pinned = {m[0]: (m[1], m[2]) for m in re.findall(r'^\s+"(\S+) (\S+) ([0-9a-f]{40})"$', text, re.M)}
        self.assertEqual(pinned, KNOWN_GOOD)
        # Every clone bg3le's fetch-externals.sh makes without a tag or branch is one of them.
        fetch = (SUBMODULE / "tools" / "fetch-externals.sh").read_text()
        unpinned = dict(re.findall(r"^clone\s+(\S+)\s+(\S+)\s*$", fetch, re.M))
        self.assertEqual(unpinned, {k: v[0] for k, v in KNOWN_GOOD.items()})

    def test_pinned_externals_reach_the_build(self):
        for name, (_, commit) in KNOWN_GOOD.items():
            self.fake_external(name, commit)
        res, reached = self.build_with_fake_docker()
        self.assertTrue(reached, res.stderr)
        self.assertNotIn("external fetched", res.stdout)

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
        for name, (_, commit) in KNOWN_GOOD.items():
            if name != "imgui":
                self.fake_external(name, commit)
        moved = self.fake_external("imgui")
        res, reached = self.build_with_fake_docker()
        self.assertEqual(res.returncode, 1)
        self.assertFalse(reached)
        self.assertIn(f"imgui is at {moved}, not at the pinned {KNOWN_GOOD['imgui'][1]}", res.stderr)
        self.assertIn("Move that folder aside and rerun", res.stderr)

    def test_external_that_is_not_a_checkout_is_refused(self):
        for name, (_, commit) in KNOWN_GOOD.items():
            if name != "optick":
                self.fake_external(name, commit)
        (self.src / "external" / "third_party" / "optick").mkdir()
        res, reached = self.build_with_fake_docker()
        self.assertFalse(reached)
        self.assertIn("optick is at not a git checkout, not at the pinned", res.stderr)

    def test_missing_external_is_fetched_at_its_pin_only(self):
        # Offline: github.com is redirected to a local repo that lacks the pinned commit, so the fetch fails
        # and nothing is left in place of the missing folder.
        for name, (_, commit) in KNOWN_GOOD.items():
            if name != "rapidjson":
                self.fake_external(name, commit)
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
