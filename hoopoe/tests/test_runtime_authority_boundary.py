"""CI contract: orchestration owns progression, not native permission policy."""
import tempfile
from pathlib import Path
from unittest import TestCase

import goal_fixture
from chief_time import core_peer, development_bot, handoff, pipeline, runtime_catalog
from chief_time.store import Store
from contextlib import closing


class RuntimeAuthorityBoundary(TestCase):
    def test_registered_command_is_not_rewritten_for_worker(self):
        with tempfile.TemporaryDirectory() as d:
            catalog=Path(d)/"goals"
            wrapper=Path(d)/"iscc"
            wrapper.write_text("#!/bin/sh\nexit 0\n")
            wrapper.chmod(0o700)
            args=["--profile", "workspace-owner", "--setting-sources", "user,project"]
            record=runtime_catalog.register(catalog,"iscc","claude-code",str(wrapper),args)
            root=handoff.create(catalog,"target","Fixture","Test native contract")
            runtime_catalog.pin(root,"development",record["ref"])
            selected=runtime_catalog.select(root,"development")
            self.assertEqual([str(wrapper),*args],selected["argv"])
            self.assertEqual([str(wrapper),*args],development_bot.bootstrap(selected))

    def test_development_pipeline_has_routine_scope_without_merge_or_release(self):
        with tempfile.TemporaryDirectory() as d:
            catalog=Path(d)/"goals"
            op={"requestId":"e"*32,"title":"Delegated fixture","project":"Rook","goal":"Fix a routine bug",
                "acceptance":"review and stage evidence","pipeline":pipeline.ROOK,"scope":"develop"}
            result=core_peer.local_call(catalog,"task-create",op)
            self.assertEqual(result["status"],200)
            root=catalog/result["data"]["thread"]
            with closing(Store(root)) as s:
                authority=set(s.todo("work")["authority"])
                self.assertTrue({"worktree","launch","send"}.issubset(authority))
                self.assertTrue(authority.isdisjoint({"merge","release","publish","production"}))
