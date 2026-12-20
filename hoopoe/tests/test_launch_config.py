from tempfile import TemporaryDirectory
import unittest

from chief_time.bridge import HCError
from chief_time.launch_config import refusal, resolve


class LaunchConfigTests(unittest.TestCase):
    def test_default_keeps_the_workspace_entry_and_configuration(self):
        with TemporaryDirectory() as directory:
            argv, receipt = resolve(["/opt/codex", "--no-daemon"], directory)
        self.assertEqual(argv, ["/opt/codex", "--no-daemon"])
        self.assertEqual(receipt["effective_entry_point"], "/opt/codex")
        self.assertEqual(receipt["model"], None)
        self.assertEqual(receipt["sandbox_provenance"], "workspace")
        self.assertEqual(receipt["approval_provenance"], "workspace")
        self.assertEqual(receipt["overrides"], {})

    def test_explicit_model_override_records_value_and_source(self):
        with TemporaryDirectory() as directory:
            argv, receipt = resolve(["/opt/codex", "--no-daemon", "--model", "old"], directory,
                                    source="runtime:development", model="new", model_source="pipeline")
        self.assertEqual(argv, ["/opt/codex", "--no-daemon", "--model", "new"])
        self.assertEqual(receipt["model"], "new")
        self.assertEqual(receipt["overrides"], {"model": {"value": "new", "source": "pipeline"}})

    def test_host_refusal_is_retained_without_a_policy_retry(self):
        error = HCError("repository refused launch", "repository_refused")
        evidence = refusal(error, {"effective_entry_point": "/opt/codex", "cwd": "/repo"})
        self.assertEqual(evidence["error"], "repository refused launch")
        self.assertEqual(evidence["source"], "host")
        self.assertEqual(evidence["kind"], "repository_refused")
        self.assertEqual(evidence["launch"]["cwd"], "/repo")


if __name__ == "__main__":
    unittest.main()
