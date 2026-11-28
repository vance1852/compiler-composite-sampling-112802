"""端到端行为：语言、片段绑定、候选域、求解、诊断与发布。"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fixture_tool import load
from sampling import compile_directory, compile_source, publish
from sampling.model import PlanInput
from sampling.solve import Task


def fixture_inputs(**overrides) -> PlanInput:
    _, records = load("fixtures")
    records = json.loads(json.dumps(records))
    records.update(overrides)
    return PlanInput.from_dict(records)


def basic_program() -> str:
    """与交接样本同语言、但去掉会冲突的 D2 引用，使基本计划可办。"""
    return "\n".join([
        'group rain = lot where risk == "high"',
        "require rain cover 2 distinct supplier",
        "require rain disjoint by route_day",
        "require rain duplicates 2 distinct laboratory",
        "limit field-team total 5 scoop",
        "prefer 1 rain cover coastal",
        "prefer 2 keep previous assignment",
        "fragment duplicate_check(G) { require G duplicates 2 distinct laboratory }",
        "use duplicate_check(D1::rain)",
    ]) + "\n"


class FixtureCompilationTests(unittest.TestCase):
    def test_handoff_fixture_is_infeasible_only_for_this_batch(self):
        result = compile_directory("fixtures")
        report = result.report
        self.assertIn(report.status, {"infeasible", "blocked"})
        # 规则本身没有语义冲突；失败是这批候选与现场状态造成的
        self.assertEqual(report.rule_conflicts, [])
        self.assertTrue(report.shortages)
        summary = " ".join(item["summary"] for item in report.shortages)
        self.assertIn("D2::rain", summary)
        # 相互牵制的两条要求都要出现，且能指到片段与本次引用
        rules = [rule for item in report.shortages for rule in item["rules"]]
        kinds = {rule["kind"] for rule in rules}
        self.assertIn("disjoint", kinds)
        self.assertIn("duplicates", kinds)
        fragment_sites = [rule["sites"] for rule in rules if rule.get("fragment")]
        self.assertTrue(any("D2::rain" in " ".join(sites) for sites in fragment_sites))
        self.assertTrue(any(rule.get("bindings", {}).get("G") == "D2::rain"
                            for rule in rules if rule.get("fragment")))

    def test_publish_states_failure_and_in_flight_batches(self):
        result = compile_directory("fixtures")
        with TemporaryDirectory() as directory:
            info = publish(result, directory)
            report = json.loads((Path(directory) / "report.json").read_text("utf-8"))
            self.assertEqual(info["status"], report["status"])
            lines = "\n".join(report["release"]["lines"])
            self.assertIn("发布失败", lines)
            self.assertIn("C1", lines)          # 在途接受
            self.assertIn("received", lines)
            self.assertTrue(report["release"]["in_progress"])

    def test_uncertain_samples_do_not_enter_new_task_list(self):
        result = compile_directory("fixtures")
        # C4 的 L2 被拒收后，C4 只剩 L1；不应出现任何 C4@L2 的新任务
        if result.report.solution:
            for task in result.report.solution.new_tasks():
                self.assertNotEqual((task.candidate, task.lab), ("C4", "L2"))

    def test_completed_receipts_are_preserved(self):
        result = compile_directory("fixtures")
        revision = "\n".join(result.report.revision["lines"])
        self.assertIn("C1 → L2", revision)


class SolvedPlanTests(unittest.TestCase):
    def setUp(self):
        self.result = compile_source(basic_program(), fixture_inputs())

    def test_plan_solves(self):
        self.assertEqual(self.result.report.status, "ok", self.result.report.render())
        solution = self.result.report.solution
        self.assertIsNotNone(solution)

    def test_duplicates_are_on_distinct_labs(self):
        solution = self.result.report.solution
        by_candidate: dict[str, set[str]] = {}
        for task in solution.tasks:
            by_candidate.setdefault(task.candidate, set()).add(task.lab)
        self.assertTrue(any(len(labs) >= 2 for labs in by_candidate.values()),
                        "双份留样应至少有一份候选落到两家实验室")

    def test_cover_and_disjoint(self):
        from sampling.solve import evaluate_rule
        tasks = list(self.result.report.solution.tasks)
        for rule in self.result.plan.requirements:
            self.assertTrue(evaluate_rule(rule, tasks, self.result.data),
                            f"规则未满足：{rule.key}")

    def test_alternatives_explain_tradeoff(self):
        alternatives = self.result.report.alternatives
        self.assertTrue(alternatives)
        for alt in alternatives:
            self.assertTrue(alt.note)
            self.assertIsInstance(alt.keeps_independence, bool)
            self.assertIsInstance(alt.keeps_duplicates, bool)

    def test_preferences_do_not_override_higher_priority(self):
        # prefer 1 (coastal cover) 必须优先于 prefer 2 (keep previous)
        solution = self.result.report.solution
        coastal_refs = {ref for ref, c in self.result.data.candidates.items() if c.coastal}
        selected = {task.candidate for task in solution.tasks
                    if task.state == "new" or task.candidate in coastal_refs}
        self.assertTrue(coastal_refs & selected)


class LanguageTests(unittest.TestCase):
    def test_fragment_parameter_is_call_local(self):
        program = "\n".join([
            'group rain = lot where risk == "high"',
            "require rain cover 2 distinct supplier",
            "fragment need_two(G) { require G cover 2 distinct supplier }",
            "use need_two(D1::rain)",
        ]) + "\n"
        # D1 只有 C1、C3、C4，覆盖两家供货方仍可办；把参数换成 D2（只有 B、C）也可办
        result = compile_source(program, fixture_inputs())
        self.assertEqual(result.report.status, "ok", result.report.render())

    def test_fragment_parameter_shadows_global_name(self):
        program = "\n".join([
            'group rain = lot where risk == "high"',
            'group narrow = lot where risk == "high" and supplier == "B"',
            "fragment need_two(G) { require G cover 2 distinct supplier }",
            "use need_two(narrow)",
        ]) + "\n"
        # narrow 只有一个供货方 B，片段内要求两家 → 这批候选下资源不足，
        # 而不是悄悄改用全局 rain
        result = compile_source(program, fixture_inputs())
        self.assertNotEqual(result.report.status, "ok")
        text = result.report.render(result.data)
        self.assertIn("narrow", text)

    def test_unbound_parameter_is_name_error(self):
        program = "\n".join([
            'group rain = lot where risk == "high"',
            "fragment need_two(G) { require H cover 2 distinct supplier }",
            "use need_two(rain)",
        ]) + "\n"
        result = compile_source(program, fixture_inputs())
        self.assertEqual(result.report.status, "invalid")
        codes = {item.code for item in result.report.errors}
        self.assertIn("unknown-group", codes)
        text = result.report.render(result.data)
        self.assertIn("第 2 行", text)      # 片段定义行

    def test_duplicate_members_count_once(self):
        data = fixture_inputs()
        data.catalogs["D1"] = type(data.catalogs["D1"])(
            depot="D1", groups={"rain": ("C1", "C1", "C3")})
        program = "\n".join([
            'group rain = lot where risk == "high"',
            "fragment need_two(G) { require G cover 2 distinct supplier }",
            "use need_two(D1::rain)",
        ]) + "\n"
        result = compile_source(program, data)
        self.assertTrue(any(item.code == "duplicate-member"
                            for item in result.report.warnings + result.report.errors))
        # 去重后 C1(A) 与 C3(B) 两个供货方，仍然可办
        self.assertEqual(result.report.status, "ok", result.report.render())

    def test_group_level_unit_mismatch(self):
        program = "\n".join([
            'group rain = lot where risk == "high"',
            "require rain cover 2 distinct supplier",
            "limit field-team rain total 5 lab",
        ]) + "\n"
        result = compile_source(program, fixture_inputs())
        self.assertEqual(result.report.status, "invalid")
        self.assertTrue(any(item.code == "unit-mismatch" for item in result.report.errors))

    def test_global_lab_budget_is_not_a_unit_mismatch(self):
        program = "\n".join([
            'group rain = lot where risk == "high"',
            "require rain cover 2 distinct supplier",
            "limit field-team total 2 lab",
        ]) + "\n"
        result = compile_source(program, fixture_inputs())
        self.assertFalse(any(item.code == "unit-mismatch"
                             for item in result.report.errors))

    def test_rule_internal_conflict_vs_batch_shortage(self):
        conflict = "\n".join([
            'group rain = lot where risk == "high"',
            "require rain cover 2 distinct route_day",
            "require rain disjoint by route_day",
        ]) + "\n"
        result = compile_source(conflict, fixture_inputs())
        self.assertEqual(result.report.status, "invalid")
        self.assertTrue(result.report.rule_conflicts)
        shortage = "\n".join([
            'group rain = lot where risk == "high"',
            "require rain cover 4 distinct supplier",
        ]) + "\n"
        result2 = compile_source(shortage, fixture_inputs())
        self.assertEqual(result2.report.status, "infeasible")
        self.assertFalse(result2.report.rule_conflicts)
        self.assertTrue(result2.report.shortages)

    def test_unknown_depot_is_reported(self):
        program = "\n".join([
            "fragment need_two(G) { require G cover 2 distinct supplier }",
            "use need_two(D9::rain)",
        ]) + "\n"
        result = compile_source(program, fixture_inputs())
        self.assertEqual(result.report.status, "invalid")
        self.assertTrue(any(item.code == "unknown-depot" for item in result.report.errors))


class ReportStructureTests(unittest.TestCase):
    def test_independent_groups_survive_unsat(self):
        result = compile_directory("fixtures")
        groups = {item["group"] for item in result.report.independent_groups}
        self.assertIn("D1::rain", groups)

    def test_json_shape(self):
        result = compile_directory("fixtures")
        payload = result.report.to_dict(result.data)
        for key in ("status", "errors", "rule_conflicts", "shortages",
                    "independent_groups", "alternatives", "release", "revision"):
            self.assertIn(key, payload)
        json.dumps(payload, ensure_ascii=False)


if __name__ == "__main__":
    unittest.main()


class SlotAndCategoryTests(unittest.TestCase):
    def _inputs(self):
        return PlanInput.from_dict({
            "lots": [
                {"lot": "C1", "supplier": "A", "route_day": "R1", "risk": "high",
                 "scoops": 2, "category": "veg", "available_slots": [2]},
                {"lot": "C2", "supplier": "B", "route_day": "R2", "risk": "high",
                 "scoops": 2, "category": "fruit", "available_slots": [2]},
            ],
            "labs": [
                {"lab": "L1", "accepts": ["veg"], "windows": [1, 4]},
                {"lab": "L2", "accepts": ["veg"], "windows": [2, 7]},
            ],
        })

    def test_lab_must_accept_category_and_slot(self):
        program = "\n".join([
            'group g = lot where risk == "high"',
            "require g cover 2 distinct supplier",
        ]) + "\n"
        result = compile_source(program, self._inputs())
        # C2 是 fruit，两家实验室都不接收；因此两个供货方只能覆盖到一个
        self.assertEqual(result.report.status, "infeasible")
        text = result.report.render(result.data)
        self.assertIn("C2", text)

    def test_task_slots_respect_both_windows(self):
        program = "\n".join([
            'group g = lot where risk == "high" and category == "veg"',
            "require g duplicates 2 distinct laboratory",
        ]) + "\n"
        result = compile_source(program, self._inputs())
        self.assertEqual(result.report.status, "ok", result.report.render())
        tasks = [t for t in result.report.solution.new_tasks()]
        self.assertEqual({t.lab for t in tasks}, {"L1", "L2"})
        for task in tasks:
            self.assertIn(task.slot, {2})
            lab = result.data.labs[task.lab]
            self.assertTrue(lab.serves_slot(task.slot))


class PriorityTests(unittest.TestCase):
    def test_lower_priority_never_lowers_higher(self):
        data = PlanInput.from_dict({
            "lots": [
                {"lot": "N", "supplier": "A", "route_day": "R1", "risk": "high",
                 "scoops": 1, "category": "veg", "coastal": False, "available_slots": [2]},
                {"lot": "P", "supplier": "A", "route_day": "R2", "risk": "high",
                 "scoops": 1, "category": "veg", "coastal": True, "available_slots": [2]},
            ],
            "labs": [{"lab": "L1", "accepts": ["veg"], "windows": [2, 2]}],
            "dispatch": [],
        })
        program = "\n".join([
            'group g = lot where risk == "high"',
            "require g cover 1 candidate",
            "prefer 1 g cover coastal",
            "prefer 2 keep previous assignment",
        ]) + "\n"
        result = compile_source(program, data)
        self.assertEqual(result.report.status, "ok", result.report.render())
        values = result.report.solution.preference_values
        self.assertEqual(values["prefer 1: g cover"], 1.0)

    def test_minimize_prefers_fewer_new_tasks(self):
        data = PlanInput.from_dict({
            "lots": [
                {"lot": "C1", "supplier": "A", "route_day": "R1", "risk": "high",
                 "scoops": 2, "category": "veg", "available_slots": [2]},
                {"lot": "C2", "supplier": "B", "route_day": "R2", "risk": "high",
                 "scoops": 2, "category": "veg", "available_slots": [2]},
            ],
            "labs": [{"lab": "L1", "accepts": ["veg"], "windows": [2, 2]}],
        })
        program = "\n".join([
            'group g = lot where risk == "high"',
            "require g cover 1 candidate",
            "prefer 1 minimize scoop",
        ]) + "\n"
        result = compile_source(program, data)
        self.assertEqual(len(result.report.solution.new_tasks()), 1)
