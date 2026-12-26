"""Settings offer what the owning machine already has: repositories, Magpie, Orca Bots and SSH workspaces."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import goal_fixture
from chief_time import core_bridge, core_peer, discovery, execution_choices
from chief_time.store import Conflict
from test_channels import ChannelHttpTests as HttpFixture, git_repo


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.catalog = self.home / "state/goals"
        self.catalog.mkdir(parents=True)
        (self.home / "scratch").mkdir()
        for mock in (patch.dict(os.environ, {"HOME": str(self.home), "CODEX_HOME": str(self.home / ".codex")}),
                     patch("tempfile.tempdir", str(self.home / "scratch"))):
            mock.start()
            self.addCleanup(mock.stop)

    def discover(self):
        with patch.object(discovery, "magpie_models", side_effect=Conflict("no gateway")):
            reply = core_peer.local_call(self.catalog, "discover", {})
        self.assertEqual(reply["status"], 200, reply)
        return reply["data"]

    def record(self, *claude, codex=()):
        (self.home / ".claude.json").write_text(json.dumps({"projects": {str(p): {} for p in claude}}))
        (self.home / ".codex").mkdir(exist_ok=True)
        (self.home / ".codex/config.toml").write_text("".join(f'[projects."{p}"]\ntrust_level = "trusted"\n' for p in codex))

    def test_projects_come_from_recorded_directories_most_recent_first(self):
        self.assertEqual(self.discover(), {"projects": [], "magpie": None, "bots": []})
        rook, davinci, other = (git_repo(self.home / p) for p in ("b/Rook", "b/davinci", "c/davinci"))
        for age, repo in enumerate((davinci, rook, other)):
            for name in ("HEAD",):
                os.utime(repo / ".git" / name, (2_000_000_000 - age, 2_000_000_000 - age))
        (rook / "web").mkdir()
        tree = self.home / "b/rook-tree"
        tree.mkdir()
        (tree / ".git").write_text("gitdir: elsewhere\n")
        self.record(rook / "web", rook, tree, self.home / "gone", git_repo(self.home / "scratch/clone"),
                    git_repo(self.home / ".codex/plugin"), codex=(davinci, other))
        root = self.home / "state/worktrees"
        self.assertEqual(self.discover()["projects"], [
            {"name": n, "repo": str(r), "worktreeRoot": str(root / n)}
            for n, r in (("davinci", davinci), ("rook", rook), ("c-davinci", other))])
        self.assertFalse(root.exists())

        # One click links the offered row and creates only Hoopoe's own worktree root.
        row = self.discover()["projects"][1]
        self.assertEqual(core_peer.local_call(self.catalog, "channel-link", row), {"status": 200, "data": row})
        self.assertEqual([str(p) for p in root.iterdir()], [row["worktreeRoot"]])
        self.assertEqual([p["name"] for p in self.discover()["projects"]], ["davinci", "c-davinci"])
        self.assertEqual(core_peer.local_call(self.catalog, "discover", {"path": "/"})["status"], 400)

    def test_unreadable_records_do_not_hide_the_rest(self):
        repo = git_repo(self.home / "b/rook")
        self.record(codex=(repo,))
        for text in ("{", "[]", '{"projects": []}'):
            (self.home / ".claude.json").write_text(text)
            self.assertEqual([p["name"] for p in self.discover()["projects"]], ["rook"])

    def test_orca_bots_and_an_unconfigured_magpie_are_offered(self):
        bots = self.home / ".orca/bots"
        for name, files in {"reviewer": {"SOUL.md": "Review changes.\n"}, "big": {"SOUL.md": "x" * 5000}, "huge": {"SOUL.md": "x" * 200_000, "MEMORY.md": "m"}, "empty": {}}.items():
            (bots / name).mkdir(parents=True)
            for file, text in files.items():
                (bots / name / file).write_text(text)
        (bots / "big/MEMORY.md").symlink_to(bots / "reviewer/SOUL.md")
        (bots / "reviewer/memory").mkdir()
        for file, text in {"style.md": "Short names.\n", "long.md": "x" * 200_000, "data.json": "{}", ".draft.md": "no"}.items():
            (bots / "reviewer/memory" / file).write_text(text)
        self.assertEqual(self.discover()["bots"], [
            {"name": "big", "soul": "x" * 5000, "memory": "", "notes": {}, "problem": ""},
            {"name": "huge", "soul": "", "memory": "m", "notes": {}, "problem": "SOUL.md：一段职责或记忆最多 128 KB"},
            {"name": "reviewer", "soul": "Review changes.", "memory": "", "notes": {"memory/style.md": "Short names."},
             "problem": "memory/long.md：一段职责或记忆最多 128 KB"}])
        with patch.object(discovery, "magpie_models", return_value=[{"id": "a"}, {"id": "b"}]) as read:
            self.assertEqual(discovery.magpie(self.catalog), {"port": 3425, "modelCount": 2})
            execution_choices.configure_gateway(self.catalog, 4000)
            self.assertIsNone(discovery.magpie(self.catalog))
            read.assert_called_once()


class SshWorkspaceTests(HttpFixture):
    test_link_list_and_admit_through_the_workspace_peer_route = None

    def ssh(self, path, found, peers=(), saved=None):
        calls = []
        def run(*argv, body=None):
            calls.append(argv)
            return {"probe": found, "list": list(peers), "add": saved}[argv[0]]
        with patch.object(core_bridge, "run", run):
            status, reply, _ = self.request("machines/" + path, {"ssh": "dev"})
        return status, reply, calls

    def test_probe_only_looks_and_add_pins_the_identity_just_returned(self):
        found = {"state": "found", "node": "a" * 32, "cli": "/home/me/.local/bin/hoopoe-core"}
        self.assertEqual(self.ssh("ssh-probe", found), (200, {"state": "found"}, [("probe", "dev"), ("list",)]))
        self.assertEqual(self.ssh("ssh-add", found, saved={"key": "dev"}),
                         (200, {"state": "registered", "key": "dev", "label": "dev"},
                          [("probe", "dev", "init"), ("list",), ("add", "dev", "dev", "dev", "a" * 32, found["cli"])]))
        self.assertEqual(self.ssh("ssh-add", found)[0], 502)
        self.assertEqual(self.ssh("ssh-add", {"state": "auth"})[1:], ({"state": "auth"}, [("probe", "dev", "init"), ("list",)]))
        self.assertEqual(self.ssh("ssh-probe", None)[0], 503)

    def test_the_same_core_is_never_added_twice(self):
        known = {"key": "pod", "label": "Pod", "ssh": "pod", "node": "a" * 32}
        found = {"state": "found", "node": "a" * 32, "cli": "/x/hoopoe-core"}
        self.assertEqual(self.ssh("ssh-add", found, [known])[1], {"state": "registered", "key": "pod", "label": "Pod"})
        here = core_peer.identity(self.server.catalog, create=True)
        self.assertEqual(self.ssh("ssh-add", {**found, "node": here})[1], {"state": "local"})

    def test_an_address_typed_by_hand_is_added_under_a_plain_key(self):
        found = {"state": "found", "node": "a" * 32, "cli": "/x/hoopoe-core"}
        calls = []
        def run(*argv, body=None):
            calls.append(argv)
            return {"probe": found, "list": [], "add": {"key": "root.10.0.0.1"}}[argv[0]]
        with patch.object(core_bridge, "run", run):
            reply = self.request("machines/ssh-add", {"ssh": "root@10.0.0.1"})
        self.assertEqual(reply[:2], (200, {"state": "registered", "key": "root.10.0.0.1", "label": "root@10.0.0.1"}))
        self.assertEqual(calls[-1], ("add", "root.10.0.0.1", "root@10.0.0.1", "root@10.0.0.1", "a" * 32, "/x/hoopoe-core"))

    def test_a_machine_is_renamed_and_removed_only_as_asked(self):
        with patch.object(core_bridge, "run", return_value={"key": "dev"}) as run:
            self.assertEqual(self.request("machines/rename", {"key": "dev", "label": "开发机"})[:2], (200, {"key": "dev"}))
            self.assertEqual(self.request("machines/remove", {"key": "dev"})[0], 200)
            self.assertEqual([c.args for c in run.call_args_list], [("rename", "dev", "开发机"), ("remove", "dev")])
            run.reset_mock()
            for path, body in (("rename", {"key": "dev", "label": " "}), ("rename", {"key": "dev", "label": "a\nb"}), ("remove", {"key": "-x"}), ("remove", {"key": "dev", "label": "x"})):
                self.assertEqual(self.request("machines/" + path, body)[0], 400)
            run.assert_not_called()
        with patch.object(core_bridge, "run", return_value=None):
            self.assertEqual(self.request("machines/remove", {"key": "dev"})[0], 502)

    def test_ssh_is_offered_only_to_the_local_workbench_and_plain_aliases(self):
        with patch.object(core_bridge, "run") as run:
            for alias in ("-oProxyCommand=x", "a b", "local", "", "-x@host", "a@-host", "a@b@c", "a@b;id"):
                self.assertEqual(self.request("machines/ssh-probe", {"ssh": alias})[0], 400)
            cookie, self.cookie = self.cookie, None
            self.assertEqual(self.request("machines/ssh-hosts")[0], 401)
            self.assertEqual(self.request("machines/ssh-add", {"ssh": "dev"})[0], 401)
            self.cookie = cookie
            run.assert_not_called()


del HttpFixture

if __name__ == "__main__":
    unittest.main()
