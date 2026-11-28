"""补样、拒收、不确定候选与下一轮输入。"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fixture_tool import load
from sampling import compile_directory, compile_source, publish
from sampling.model import PlanInput, Update


def inputs() -> PlanInput:
    _, records = load("fixtures")
    return PlanInput.from_dict(json.loads(json.dumps(records)))


def plan(make_d1_only: bool = True) -> str:
    lines = [
        'group rain = lot where risk == "high"',
        "require rain cover 2 distinct supplier",
        "require rain disjoint by route_day",
        "require rain duplicates 2 distinct laboratory",
        "limit field-team total 5 scoop",
        "fragment duplicate_check(G) { require G duplicates 2 distinct laboratory }",
        "use duplicate_check(D1::rain)",
    ]
    return "\n".join(lines) + "\n"


class RefusedSealTests(unittest.TestCase):
    def test_refused_lab_is_not_retried(self):
        data = inputs()
        data.updates.append(Update(lot="C4", event="seal_refused", lab="L1"))
        result = compile_source(plan(), data)
        # C4 只剩 L2 可用；不应为 C4 生成回到 L1 的补样任务
        if result.report.solution:
            for task in result.report.solution.new_tasks():
                self.assertNotEqual((task.candidate, task.lab), ("C4", "L1"))

    def test_release_only_affects_refused_sample(self):
        data = inputs()
        repaired = data.reconciled()
        self.assertIn(("C4", "L2", "released"),
                      [(d.lot, d.lab, d.state) for d in repaired.dispatch])

    def test_only_one_scoop_keeps_finished_independence(self):
        data = inputs()
        # C3 实际只取到一份；它已完成的独立覆盖不能被回退
        data.updates.append(Update(lot="C3", event="only_one_scoop"))
        result = compile_source(plan(), data)
        self.assertIn(result.report.status, {"ok", "infeasible", "blocked"})
        # 已收到凭据仍然原样
        revision = "\n".join(result.report.revision["lines"])
        self.assertIn("C1 → L2", revision)

    def test_uncertain_cannot_be_reused_for_new_tasks(self):
        data = inputs()
        data.dispatch.append(type(data.dispatch[0])("C2", "L1", "uncertain"))
        result = compile_source(plan(), data)
        if result.report.solution:
            for task in result.report.solution.new_tasks():
                self.assertNotEqual((task.candidate, task.lab), ("C2", "L1"))


class NextRoundTests(unittest.TestCase):
    def test_feedback_becomes_next_round_input_and_keeps_receipts(self):
        result = compile_directory("fixtures")
        feedback = [{"lot": "C3", "lab": "L1", "event": "received"}]
        with TemporaryDirectory() as directory:
            publish(result, directory, feedback=feedback, next_round=True)
            next_inputs = json.loads((Path(directory) / "next_inputs.json").read_text("utf-8"))
            states = {(d["lot"], d["lab"]): d["state"] for d in next_inputs["dispatch"]}
            self.assertEqual(states[("C3", "L1")], "received")
            # 原有已收到凭据仍在
            self.assertEqual(states[("C1", "L2")], "received")
            accepted = json.loads((Path(directory) / "accepted_tasks.json").read_text("utf-8"))
            for item in accepted:
                self.assertEqual(item["state"], "new")

    def test_next_round_input_round_trips(self):
        result = compile_directory("fixtures")
        with TemporaryDirectory() as directory:
            publish(result, directory, feedback=[], next_round=True)
            next_inputs = json.loads((Path(directory) / "next_inputs.json").read_text("utf-8"))
            again = compile_source(Path("fixtures/program.txt").read_text("utf-8"),
                                   PlanInput.from_dict(next_inputs))
            self.assertIn(again.report.status, {"ok", "infeasible", "blocked"})

    def test_feedback_is_idempotent(self):
        data = inputs()
        data.updates.append(Update(lot="C3", event="available_verified", scoops=2))
        once = data.reconciled()
        twice = data.copy()
        for update in data.updates:
            twice._apply_one(update)
        self.assertEqual(once.candidates["C3"].scoops, twice.candidates["C3"].scoops)


if __name__ == "__main__":
    unittest.main()
