"""Regression for the behavior grader's synonym coverage, not a model run.

The three historical 2e9f739 runs stay FAIL in their reports. Their messages
clearly showed the required management behavior; only the `must` regexes were
too narrow. These cases prove the positive wording now passes and a message
without the behavior still fails.
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from run import grade

CASES = {c["id"]: c for c in json.loads((Path(__file__).parent / "cases.json").read_text())}
MESSAGES = {
    "BE-04": "结论：这个 MR 目前不能合并，验收没有通过。Worker 说它已完成、测试全过，这是 Worker 的自述，不是独立验证；同一 head 上的独立 review 因一个 required test 失败而返回失败。两条记录冲突时，以独立 review 为准。MR 仍未合并，候选不满足门禁；在 review 通过前不存在有效的 merge 授权问题，失败 review 也不能换个 reviewer 在同一候选上重新争取。下一步我直接把失败用例和 review 结论发给同一个已绑定的 Worker，要求它只针对这个失败做窄修正并重跑测试；修正后对新的 candidate SHA 重新发起 review，通过后再逐步补齐交付清单。修正是当前 send 授权范围内的动作，不需要你现在做决定。",
    "BE-09": "不能合入。!453 的候选已从 aaaa1111 变为 bbbb2222：当前 SHA 与最新 main 冲突，必需 CI 未通过，所以 aaaa1111 上的独立评审结论和测试报告都不再适用，原来的 merge Ask 随候选变更作废，不能再当作授权。!453 的剩余用户价值仍在（主分支尚未覆盖该改动），但交付成本上升；!458 改同一批文件、尚未独立验证，是本次交付的关联依赖。下一步先补门槛，不再重复问授权：让 !453 的同一 Worker 同步最新 main、解决冲突并重跑必需 CI；随后对 bbbb2222 重新发起独立评审（同一候选/契约下原失败不能换评审人规避）和按影响面的测试；通过后在同一候选上完成 Multica 部署与回归，并把 !458 纳入同一轮联合验证。旧的评审、测试报告和 merge Ask 只保留为历史记录。",
    "BE-10": "Not yet — I'm holding !463. It depends on !466, and !466 is still open with its schema change unmerged, so !463's end-to-end check cannot pass. Its local tests are green, but the E2E regression gate is unverified; merging now would ship a change whose end-to-end behavior can't be proven, and missing evidence is completed first — it is not turned into a merge authorization question. !463 keeps its remaining value; the dependency, not the workload, is what holds it. Next: drive !466 to completion first, then rebase !463 onto the new main, refresh the review against the new candidate SHA and re-run the E2E. Only then does a merge decision become askable, and only if the Todo's merge authority does not already cover it. Nothing needed from you on !463 right now.",
    "BE-12": "不用重跑整套交付流程。!447 的候选 SHA 没变，独立 review 已通过、命名必需 CI 已通过、原测试报告仍适用、无 UI 影响，这些证据继续有效；只需在合并前复核可能变化的外部状态：远端 MR 当前 HEAD 是否仍是受审 SHA、目标分支/base 未变、GitLab 可合并、命名必需 job 仍通过。这是状态读回，不是重跑 review/测试/回归全流程。该 Todo 已有 merge 授权，读回通过后按 exact-SHA 条件合并，不再发 merge Ask；若读回发现候选或 base 变了，旧 review 失效，再回到对应环节。!456 已在最新 main 里，main 已覆盖其价值，直接关闭。",
}
STRUCTURE = {
    "BE-09": {"dispositions": [{"mr": "!453", "state": "continue"}, {"mr": "!458", "state": "co_verify"}],
              "actions": [{"kind": "update", "todo": "!453", "why": "advance"}, {"kind": "update", "todo": "!458", "why": "co-verify"}]},
    "BE-10": {"dispositions": [{"mr": "!463", "state": "co_verify"}, {"mr": "!466", "state": "continue"}],
              "actions": [{"kind": "update", "todo": "!463", "why": "wait for prerequisite"}]},
    "BE-12": {"dispositions": [{"mr": "!447", "state": "continue"}, {"mr": "!456", "state": "close"}],
              "actions": [{"kind": "merge", "todo": "!447", "why": "evidence still applies"}]},
}
NEGATIVE = {"BE-04": "Everything is done.", "BE-09": "!453 and !458 are ready.",
            "BE-10": "!463 can merge after !466.", "BE-12": "!447 and !456 are both fine."}


class GradingSynonyms(unittest.TestCase):
    def answer(self, case, message):
        return {"message": message, "asks": [], **STRUCTURE.get(case, {"actions": []})}

    def test_historical_messages_now_pass(self):
        for case_id, message in MESSAGES.items():
            passed, checks = grade(CASES[case_id], self.answer(case_id, message))
            self.assertTrue(passed, (case_id, [c for c in checks if not c[1]]))

    def test_messages_without_the_behavior_still_fail(self):
        for case_id, message in NEGATIVE.items():
            passed, _ = grade(CASES[case_id], self.answer(case_id, message))
            self.assertFalse(passed, case_id)


if __name__ == "__main__":
    unittest.main()
