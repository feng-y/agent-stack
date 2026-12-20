from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import check


class LocalGoalContractTest(unittest.TestCase):
    def test_live_skill_and_operations_can_change_without_rewriting_history(self):
        fixtures = {name: name.encode() for name in check.LOCAL_GOAL_SOURCES}
        result = {"sources": {name: sha256(blob).hexdigest() for name, blob in fixtures.items()}}
        with TemporaryDirectory() as d, patch.object(check, "blob", side_effect=fixtures.__getitem__):
            skill = Path(d)
            (skill/"references").mkdir()
            (skill/"SKILL.md").write_text("New role text: reconcile evidence without polling.")
            (skill/"references"/"operations.md").write_text("Use `claim`, then `settle`. New command: `inspect`.")
            check.check_local_goal_provenance(result)
            check.check_current_contract(skill, b"const commands = ['claim', 'settle']",
                                         b"const commands = ['claim', 'settle', 'inspect']")
            fixtures["skills/chief-time/SKILL.md"] = b"changed historical bytes"
            with self.assertRaisesRegex(AssertionError, "does not describe"):
                check.check_local_goal_provenance(result)

    def test_losing_an_operation_is_not_a_valid_skill_edit(self):
        with TemporaryDirectory() as d:
            skill = Path(d)
            (skill/"references").mkdir()
            (skill/"SKILL.md").write_text("Edited role.")
            (skill/"references"/"operations.md").write_text("Read `claim`.")
            historical = b"const commands = ['claim', 'settle']"
            with self.assertRaisesRegex(AssertionError, "omits scoped commands: settle"):
                check.check_current_contract(skill, historical, historical)
            with self.assertRaisesRegex(AssertionError, "dropped covered commands: settle"):
                check.check_current_contract(skill, historical, b"const commands = ['claim']")
