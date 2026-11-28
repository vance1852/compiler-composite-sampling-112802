"""在给定候选与现场状态下求解强制约束，并做优先级词典序优化。

求解器的约定（与 README 一致）：

* 一个任务 = 一个候选在某家实验室收到的一份实物（scoop）。
* ``received`` / ``accepted`` 的现场承诺是固定任务：已经占用候选份样与负担，
  正在送达（accepted）不能被其他安排当作自由资源。
* ``uncertain`` 的候选不进入新任务单，也不计入覆盖，但也不会被当作空闲资源。
* ``duplicates``：组内至少有一个候选，用至少 ``count`` 份实物、在 ``count`` 家
  不同实验室各收一份。
* ``cover``：组内被抽到的候选在指定维度上的不同取值数达到 ``count``。
* ``disjoint``：组内同一维度取值最多对应一个 *被抽到的* 候选；同一候选拆出的
  多份实物属于同一来源，不算两个独立来源。组里没被抽到的候选不构成来源。
* ``separate``：两组用于履约的实物集合必须不相交；``reuse`` 明确允许共用。
* ``prefer`` 按数字从小到大做词典序优化，低优先级不得降低高优先级的达成值。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations

from .compile import (CompiledPlan, CoverRule, DisjointRule, DuplicateRule,
                      LimitRule, PreferRule, RelationRule)
from .model import Candidate, PlanInput


# ---------------------------------------------------------------------------
# 任务与候选状态
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Task:
    candidate: str
    lab: str
    slot: int | None
    state: str            # received | accepted | new

    @property
    def is_new(self) -> bool:
        return self.state == "new"

    @property
    def key(self) -> str:
        slot = "" if self.slot is None else f"@{self.slot}"
        return f"{self.candidate}@{self.lab}{slot}"

    def to_dict(self, data: PlanInput | None = None) -> dict:
        out = {
            "id": self.key,
            "lot": self.candidate,
            "lab": self.lab,
            "slot": self.slot,
            "state": self.state,
        }
        if data is not None and self.candidate in data.candidates:
            c = data.candidates[self.candidate]
            out.update({"supplier": c.supplier, "route_day": c.route_day,
                        "category": c.category, "scoops": 1})
        return out


@dataclass(frozen=True)
class CandidateView:
    candidate: Candidate
    fixed: tuple[Task, ...]
    labs: tuple[str, ...]           # 仍可用于新任务的实验室
    slots: dict[str, int]           # lab -> 选定的班次槽号
    remaining_scoops: int
    blocked: bool
    blocked_reason: str = ""


def _build_views(plan: CompiledPlan, data: PlanInput,
                 forbid_candidates: frozenset[str],
                 forbid_samples: frozenset[tuple[str, str]],
                 allow_uncertain: bool = False) -> dict[str, CandidateView]:
    universe = _candidate_universe(plan, data)
    refused = data.refused_pairs() | forbid_samples
    views: dict[str, CandidateView] = {}
    for ref in universe:
        candidate = data.candidates.get(ref)
        if candidate is None:
            continue
        fixed = []
        for dispatch in data.dispatch:
            if dispatch.lot != ref:
                continue
            if dispatch.state in ("received", "accepted"):
                fixed.append(Task(ref, dispatch.lab, None, dispatch.state))
        fired = tuple(sorted(fixed, key=lambda t: (t.lab, t.state)))
        uncertain = any(d.lot == ref and d.state == "uncertain" for d in data.dispatch)
        used_labs = {t.lab for t in fired}
        remaining = max(0, candidate.scoops - len(fired))
        eligible_labs = []
        slots: dict[str, int] = {}
        for lab_id in sorted(data.labs):
            if lab_id in used_labs:
                continue
            if (ref, lab_id) in refused:
                continue
            lab = data.labs[lab_id]
            if not lab.accepts_category(candidate.category):
                continue
            common = sorted(lab.usable_slots(candidate.slots))
            if not common:
                continue
            eligible_labs.append(lab_id)
            slots[lab_id] = common[0]
        blocked = ref in forbid_candidates
        reason = ""
        if uncertain and not allow_uncertain:
            blocked = True
            reason = "存在状态为 uncertain 的现场承诺，尚未确定是否已经取出"
        elif ref in forbid_candidates:
            reason = "本次替代方案中排除了该候选"
        elif remaining <= 0:
            reason = "取样确认的份样已全部被已收到或正在送达的承诺占用"
        views[ref] = CandidateView(
            candidate=candidate, fixed=fired, labs=tuple(eligible_labs),
            slots=slots, remaining_scoops=remaining, blocked=blocked,
            blocked_reason=reason,
        )
    return views


def _candidate_universe(plan: CompiledPlan, data: PlanInput) -> set[str]:
    universe: set[str] = set()
    for rule in plan.requirements:
        universe.update(getattr(rule, "refs", ()) or ())
        universe.update(getattr(rule, "left_refs", ()) or ())
        universe.update(getattr(rule, "right_refs", ()) or ())
    for dispatch in data.dispatch:
        if dispatch.state in ("received", "accepted", "uncertain"):
            universe.add(dispatch.lot)
    return universe


# ---------------------------------------------------------------------------
# 方案
# ---------------------------------------------------------------------------

@dataclass
class Solution:
    tasks: tuple[Task, ...]
    views: dict[str, CandidateView]
    preference_values: dict[str, float] = field(default_factory=dict)
    score: tuple = ()

    def new_tasks(self) -> list[Task]:
        return [t for t in self.tasks if t.is_new]

    def by_candidate(self, ref: str) -> list[Task]:
        return [t for t in self.tasks if t.candidate == ref]

    def tasks_for(self, refs: tuple[str, ...]) -> list[Task]:
        wanted = set(refs)
        return [t for t in self.tasks if t.candidate in wanted]

    def to_dict(self, data: PlanInput) -> dict:
        return {
            "tasks": [t.to_dict(data) for t in sorted(self.tasks, key=lambda t: t.key)],
            "preferences": self.preference_values,
        }


@dataclass
class SolveOutcome:
    satisfiable: bool
    solution: Solution | None = None
    explored: int = 0


# ---------------------------------------------------------------------------
# 规则求值
# ---------------------------------------------------------------------------

def _dimension_value(candidate: Candidate, dimension: str) -> str:
    aliases = {
        "supplier": candidate.supplier,
        "route_day": candidate.route_day,
        "route": candidate.route_day,
        "day": candidate.route_day,
        "category": candidate.category,
        "risk": candidate.risk,
        "lot": candidate.ref,
        "candidate": candidate.ref,
        "sample": candidate.ref,
    }
    if dimension not in aliases:
        raise KeyError(dimension)
    return aliases[dimension]


def _dimension_values(tasks: list[Task], data: PlanInput, dimension: str) -> set[str]:
    return {_dimension_value(data.candidates[t.candidate], dimension) for t in tasks
            if t.candidate in data.candidates}


def evaluate_rule(rule, tasks: list[Task], data: PlanInput) -> bool:
    if isinstance(rule, CoverRule):
        subset = [t for t in tasks if t.candidate in set(rule.refs)]
        if rule.basis.startswith("distinct:"):
            dimension = rule.basis.split(":", 1)[1]
            if dimension in ("laboratory", "lab"):
                return len({t.lab for t in subset}) >= rule.count
            return len(_dimension_values(subset, data, dimension)) >= rule.count
        return len({t.candidate for t in subset}) >= rule.count
    if isinstance(rule, DisjointRule):
        subset = [t for t in tasks if t.candidate in set(rule.refs)]
        if not subset:
            return True
        buckets: dict[str, set[str]] = {}
        for task in subset:
            candidate = data.candidates.get(task.candidate)
            if candidate is None:
                continue
            value = _dimension_value(candidate, rule.dimension)
            buckets.setdefault(value, set()).add(task.candidate)
        # 只有被实际抽到的候选才构成来源；同一候选拆出的多份实物属于同一来源。
        return all(len(refs) <= 1 for refs in buckets.values())
    if isinstance(rule, DuplicateRule):
        subset = [t for t in tasks if t.candidate in set(rule.refs)]
        if rule.basis.startswith("distinct:"):
            dimension = rule.basis.split(":", 1)[1]
        else:
            dimension = "laboratory"
        if dimension in ("laboratory", "lab"):
            return any(len({t.lab for t in subset if t.candidate == ref}) >= rule.count
                       for ref in {t.candidate for t in subset})
        return any(len({_dimension_value(data.candidates[t.candidate], dimension)
                        for t in subset if t.candidate == ref}) >= rule.count
                   for ref in {t.candidate for t in subset})
    if isinstance(rule, LimitRule):
        subset = tasks if rule.group is None else [
            t for t in tasks if t.candidate in set(rule.refs)]
        if rule.unit in ("lab", "laboratory"):
            used = len({t.lab for t in subset})
        else:
            used = len(subset)
        return used <= rule.amount
    if isinstance(rule, RelationRule):
        if rule.kind == "reuse":
            return True
        # 一份实物 = 一个 (候选, 实验室) 任务；同一候选在不同实验室是不同实物。
        left = {t.key for t in tasks if t.candidate in set(rule.left_refs)}
        right = {t.key for t in tasks if t.candidate in set(rule.right_refs)}
        return not (left & right)
    raise TypeError(f"未知规则 {rule!r}")


def _solution_satisfies(plan: CompiledPlan, tasks: list[Task], data: PlanInput) -> bool:
    return all(evaluate_rule(rule, tasks, data) for rule in plan.requirements)


def _partial_feasible(plan: CompiledPlan, tasks: list[Task], data: PlanInput) -> bool:
    """已达成的强制规则不能被后续选择破坏；未达成的留待继续搜索。"""
    return all(evaluate_rule(rule, tasks, data) for rule in plan.requirements
               if _rule_must_hold_early(rule))


def _rule_must_hold_early(rule) -> bool:
    """这些规则一旦被违反，后续只增加任务也无法回到可行，可提前剪枝。"""
    return isinstance(rule, (DisjointRule, RelationRule, LimitRule))


# ---------------------------------------------------------------------------
# 搜索
# ---------------------------------------------------------------------------

class Searcher:
    def __init__(self, plan: CompiledPlan, data: PlanInput,
                 forbidden_candidates: frozenset[str] = frozenset(),
                 forbidden_samples: frozenset[tuple[str, str]] = frozenset(),
                 previous: tuple[Task, ...] = (),
                 max_solutions: int = 20000,
                 allow_uncertain: bool = False):
        self.plan = plan
        self.data = data
        self.max_solutions = max_solutions
        self.views = build_views(plan, data, forbidden_candidates, forbidden_samples,
                                 allow_uncertain=allow_uncertain)
        self.order = sorted(self.views)
        self.explored = 0
        self.best: Solution | None = None
        self.best_count = 0
        self.previous = previous

    # -- 负担上限 --------------------------------------------------------
    def run(self) -> SolveOutcome:
        self._dfs(0, [])
        return SolveOutcome(satisfiable=self.best is not None,
                            solution=self.best, explored=self.explored)

    def _total_limit(self) -> int | None:
        total = None
        for rule in self.plan.limits:
            if rule.unit == "scoop" and rule.group is None:
                total = rule.amount if total is None else min(total, rule.amount)
        return total

    def _dfs(self, index: int, chosen: list[Task]):
        if self.best_count >= self.max_solutions:
            return
        if self.best is not None and not self._can_beat_best(chosen):
            return
        if index == len(self.order):
            self.explored += 1
            tasks = self._all_tasks(chosen)
            if not _solution_satisfies(self.plan, tasks, self.data):
                return
            solution = self._make_solution(tasks)
            self.best_count += 1
            if self.best is None or solution.score > self.best.score:
                self.best = solution
            return

        view = self.views[self.order[index]]
        if view.blocked:
            self._dfs(index + 1, chosen)
            return

        options = self._task_options(view)
        total_limit = self._total_limit()
        fixed_total = sum(len(v.fixed) for v in self.views.values())
        for extra in options:
            if total_limit is not None and fixed_total + len(chosen) + len(extra) > total_limit:
                continue
            trial = self._all_tasks(chosen + list(extra))
            if not _partial_feasible(self.plan, trial, self.data):
                continue
            if not self._still_reachable(index + 1, trial):
                continue
            chosen.extend(extra)
            self._dfs(index + 1, chosen)
            if extra:
                del chosen[-len(extra):]

    def _task_options(self, view: CandidateView) -> list[list[Task]]:
        options: list[list[Task]] = [[]]
        labs = list(view.labs)
        if not labs or view.remaining_scoops <= 0:
            return options
        max_take = min(view.remaining_scoops, len(labs), self._max_take())
        for size in range(1, max_take + 1):
            for selection in combinations(labs, size):
                options.append([Task(view.candidate.ref, lab, view.slots[lab], "new")
                                for lab in selection])
        return options

    def _max_take(self) -> int:
        # 同一候选多取实物只在“双份留样”或“实验室覆盖”上有意义；
        # 超过这个数量的额外份样不改变任何强制规则的达成，徒增搜索。
        need = 1
        for rule in self.plan.duplicates:
            need = max(need, rule.count)
        for rule in self.plan.covers:
            if rule.basis.startswith("distinct:laboratory"):
                need = max(need, rule.count)
        return need

    def _still_reachable(self, next_index: int, tasks: list[Task]) -> bool:
        """尚未决定的候选已不足以补齐差距时提前剪枝。

        只做上界估计：剩余候选能贡献的不同取值/实验室数。估计不足才剪，
        因此不会剪掉真正可行的分支。
        """
        remaining = [self.views[ref] for ref in self.order[next_index:]
                     if not self.views[ref].blocked]
        for rule in self.plan.covers:
            if evaluate_rule(rule, tasks, self.data):
                continue
            if rule.basis.startswith("distinct:"):
                dimension = rule.basis.split(":", 1)[1]
                if dimension in ("laboratory", "lab"):
                    values = {t.lab for t in tasks if t.candidate in set(rule.refs)}
                    for view in remaining:
                        if view.candidate.ref in set(rule.refs):
                            values.update(view.labs)
                else:
                    values = {_dimension_value(self.data.candidates[t.candidate], dimension)
                              for t in tasks if t.candidate in set(rule.refs)
                              and t.candidate in self.data.candidates}
                    for view in remaining:
                        if view.candidate.ref in set(rule.refs) and view.labs:
                            values.add(_dimension_value(view.candidate, dimension))
                if len(values) < rule.count:
                    return False
            else:
                values = {t.candidate for t in tasks if t.candidate in set(rule.refs)}
                values.update(view.candidate.ref for view in remaining
                              if view.candidate.ref in set(rule.refs) and view.labs)
                if len(values) < rule.count:
                    return False
        for rule in self.plan.duplicates:
            if evaluate_rule(rule, tasks, self.data):
                continue
            ok = False
            for view in remaining:
                if view.candidate.ref not in set(rule.refs):
                    continue
                labs = {t.lab for t in tasks if t.candidate == view.candidate.ref}
                labs.update(view.labs)
                if len(labs) >= rule.count:
                    ok = True
                    break
            if not ok:
                # 也考虑已经固定、但仍在预算内的候选
                for ref in set(rule.refs):
                    count = len({t.lab for t in tasks if t.candidate == ref})
                    if count >= rule.count:
                        ok = True
                        break
            if not ok:
                return False
        return True

    def _all_tasks(self, chosen: list[Task]) -> list[Task]:
        tasks = list(chosen)
        for view in self.views.values():
            tasks.extend(view.fixed)
        return tasks

    # -- 偏好得分 --------------------------------------------------------
    def _can_beat_best(self, chosen: list[Task]) -> bool:
        """分支上界是否可能严格优于当前最优。

        词典序比较：只有还能在某个高优先级分量上做得更好，才值得继续搜索；
        如果所有分量最多只能追平，保留已有方案即可。
        """
        best = self.best
        if best is None:
            return True
        tasks = self._all_tasks(chosen)
        current: dict[int, float] = {}
        for rule in self.plan.preferences:
            current.setdefault(rule.priority, 0.0)
            current[rule.priority] += self._preference_value(rule, tasks)
        upper: list[float] = []
        for priority in sorted(current):
            upper.append(current[priority] + self._preference_cap(priority, tasks))
        # 兜底分量：已选的新任务数只会增加，上界就是当前值
        upper.append(-float(sum(1 for t in tasks if t.is_new)))
        return tuple(upper) > best.score

    def _preference_cap(self, priority: int, tasks: list[Task]) -> float:
        """在已选任务之外，这个优先级最多还能增加多少（精确上界）。"""
        cap = 0.0
        for rule in self.plan.preferences:
            if rule.priority != priority:
                continue
            if rule.target == "cover":
                if self._preference_value(rule, tasks) < 1.0:
                    # 还有未选、仍可取的候选具备该可选属性时才可能再 +1
                    taken = {t.candidate for t in tasks}
                    fields = [value for key, value in rule.params if key == "field"]
                    for ref in set(rule.refs) - taken:
                        view = self.views.get(ref)
                        candidate = self.data.candidates.get(ref)
                        if view is None or candidate is None or view.blocked or not view.labs:
                            continue
                        if all(bool(getattr(candidate, field, False)) for field in fields):
                            cap += 1.0
                            break
            elif rule.target == "keep":
                prior = {(t.candidate, t.lab) for t in self.previous}
                seen = {(t.candidate, t.lab) for t in tasks}
                cap += float(len([pair for pair in prior if pair not in seen
                                  and pair[0] in self.views
                                  and pair[1] in self.views[pair[0]].labs]))
            # minimize：新增任务只会更差，上界为 0
        return cap

    def _make_solution(self, tasks: list[Task]) -> Solution:
        values: dict[str, float] = {}
        priority_keys: dict[int, list[float]] = {}
        for rule in self.plan.preferences:
            value = self._preference_value(rule, tasks)
            values[self._preference_key(rule)] = value
            priority_keys.setdefault(rule.priority, []).append(value)
        components: list[float] = []
        for priority in sorted(priority_keys):
            # 同一优先级的多个目标合成一个分量；数值越大越好。
            # 高优先级分量排在前面，低优先级只能在其不受损的前提下改善。
            components.append(sum(priority_keys[priority]))
        # 兜底：不声明优先级时也尽量少开工，保持方案紧凑
        new_count = sum(1 for t in tasks if t.is_new)
        components.append(-float(new_count))
        return Solution(tasks=tuple(sorted(tasks, key=lambda t: (t.candidate, t.lab,
                                                                 t.slot if t.slot is not None else -1,
                                                                 t.state))),
                        views=self.views, preference_values=values,
                        score=tuple(components))

    def _preference_key(self, rule: PreferRule) -> str:
        if rule.target == "cover":
            return f"prefer {rule.priority}: {rule.group} cover"
        if rule.target == "keep":
            return f"prefer {rule.priority}: keep"
        return f"prefer {rule.priority}: minimize {dict(rule.params).get('resource', '')}"

    def _preference_value(self, rule: PreferRule, tasks: list[Task]) -> float:
        if rule.target == "cover":
            refs = set(rule.refs)
            fields = [value for key, value in rule.params if key == "field"]
            for task in tasks:
                candidate = self.data.candidates.get(task.candidate)
                if task.candidate not in refs or candidate is None:
                    continue
                if all(bool(getattr(candidate, field, False)) for field in fields):
                    return 1.0
            return 0.0
        if rule.target == "keep":
            if not self.previous:
                return 0.0
            prior = {(t.candidate, t.lab) for t in self.previous}
            return float(sum(1 for t in tasks if t.is_new and (t.candidate, t.lab) in prior))
        if rule.target == "minimize":
            params = dict(rule.params)
            resource = params.get("resource", "")
            subset = [t for t in tasks if rule.group is None
                      or t.candidate in set(rule.refs)]
            if resource in ("samples", "sample", "scoop", "scoops"):
                return -float(len([t for t in subset if t.is_new]))
            return -float(len(subset))
        return 0.0


def solve(plan: CompiledPlan, data: PlanInput,
          forbidden_candidates: frozenset[str] = frozenset(),
          forbidden_samples: frozenset[tuple[str, str]] = frozenset(),
          previous: tuple[Task, ...] = (),
          allow_uncertain: bool = False) -> SolveOutcome:
    """``allow_uncertain`` 只用于判断“若不确定的候选现已到手，任务是否可办”。"""
    return Searcher(plan, data, forbidden_candidates, forbidden_samples,
                    previous, allow_uncertain=allow_uncertain).run()


def feasible(plan: CompiledPlan, data: PlanInput,
             forbidden_candidates: frozenset[str] = frozenset()) -> bool:
    return solve(plan, data, forbidden_candidates).satisfiable


# ---------------------------------------------------------------------------
# 最小不可满足核心与部分成单
# ---------------------------------------------------------------------------

@dataclass
class UnsatCore:
    rules: list
    shortage: list[str]

    def keys(self) -> list[str]:
        return [rule.key for rule in self.rules]


def minimal_cores(plan: CompiledPlan, data: PlanInput) -> tuple[list[UnsatCore], list]:
    """反复求最小不可满足核心，返回所有互相独立的失败组与剩余可办规则。"""
    remaining = list(plan.requirements)
    cores: list[UnsatCore] = []
    while remaining:
        if _satisfiable_rules(remaining, plan, data):
            break
        core = _minimize(remaining, plan, data)
        cores.append(UnsatCore(rules=core, shortage=_shortage_notes(core, data)))
        remaining = [rule for rule in remaining if rule not in core]
    return cores, remaining


def _satisfiable_rules(rules: list, plan: CompiledPlan, data: PlanInput,
                       forbidden_candidates: frozenset[str] = frozenset()) -> bool:
    narrowed = CompiledPlan.from_requirements(rules)
    return solve(narrowed, data, forbidden_candidates).satisfiable


def _minimize(rules: list, plan: CompiledPlan, data: PlanInput) -> list:
    core = list(rules)
    for rule in list(core):
        trial = [item for item in core if item is not rule]
        if not _satisfiable_rules(trial, plan, data):
            core = trial
    return core


def _shortage_notes(core: list, data: PlanInput) -> list[str]:
    notes: list[str] = []
    for rule in core:
        if isinstance(rule, CoverRule):
            if rule.basis.startswith("distinct:"):
                dimension = rule.basis.split(":", 1)[1]
                values = {}
                for ref in rule.refs:
                    candidate = data.candidates.get(ref)
                    if candidate is None:
                        continue
                    state = data.derived(candidate)
                    label = _dimension_value(candidate, dimension) if dimension not in (
                        "laboratory", "lab") else "?"
                    values.setdefault(label, []).append(
                        (ref, "不确定" if state.blocked_for_new else f"余 {state.remaining_scoops} 份"))
                detail = "；".join(f"{key}: {', '.join(f'{r}({s})' for r, s in items)}"
                                  for key, items in values.items())
                notes.append(f"覆盖规则需要 {rule.count} 个不同的 {dimension}，实际可用：{detail or '无'}")
            else:
                if not rule.refs:
                    notes.append(f"组 {rule.group} 的选择条件在这批候选里没有命中任何批次；"
                                 "不是片段或站点写法的问题，而是候选域为空")
                else:
                    notes.append(f"覆盖规则需要 {rule.count} 个候选，"
                                 f"组 {rule.group} 只有 {len(rule.refs)} 个")
        elif isinstance(rule, DisjointRule):
            buckets: dict[str, list[str]] = {}
            for ref in rule.refs:
                candidate = data.candidates.get(ref)
                if candidate is None:
                    continue
                buckets.setdefault(_dimension_value(candidate, rule.dimension), []).append(ref)
            clashes = {k: v for k, v in buckets.items() if len(v) > 1}
            note = (f"去重条件把同一 {rule.dimension} 的候选绑在一起"
                    + ("：" + "；".join(f"{rule.dimension}={k}: {', '.join(v)}"
                                       for k, v in clashes.items()) if clashes else ""))
            locked = []
            for dispatch in data.dispatch:
                if dispatch.is_in_progress and dispatch.lot in set(rule.refs):
                    candidate = data.candidates.get(dispatch.lot)
                    if candidate is None:
                        continue
                    locked.append(
                        f"{dispatch.lot}（{_dimension_value(candidate, rule.dimension)}，"
                        f"{dispatch.lab} 正在办理）")
            if locked:
                note += "；已在途的 " + "、".join(sorted(set(locked))) + \
                        " 已经占用该维度，新的取样必须避开同一个值"
            notes.append(note)
        elif isinstance(rule, DuplicateRule):
            blocked = [ref for ref in rule.refs
                       if data.candidates.get(ref)
                       and data.derived(data.candidates[ref]).blocked_for_new]
            parts = [f"组 {rule.group} 需要同一候选在 {rule.count} 家实验室各留一份"]
            if not rule.refs:
                parts.append("该组在这批候选里没有任何成员")
            if blocked:
                parts.append(f"其中 {', '.join(blocked)} 因不确定不能用于新任务")
            counts: list[int] = []
            detail: list[str] = []
            for ref in rule.refs:
                candidate = data.candidates.get(ref)
                if candidate is None or ref in blocked:
                    continue
                state = data.derived(candidate)
                usable = []
                for lab_id, lab in data.labs.items():
                    if lab_id in state.used:
                        continue
                    if (ref, lab_id) in data.refused_pairs():
                        continue
                    if not lab.accepts_category(candidate.category):
                        continue
                    if not lab.usable_slots(candidate.slots):
                        continue
                    usable.append(lab_id)
                counts.append(len(usable))
                detail.append(f"{ref} 可用 {', '.join(sorted(usable)) or '无'}"
                              f"（{len(usable)} 家）")
            if counts and max(counts) < rule.count:
                parts.append(f"每个候选都凑不够 {rule.count} 家可用实验室：" +
                             "；".join(detail))
            notes.append("；".join(parts))
        elif isinstance(rule, LimitRule):
            used = _fixed_usage(rule, data)
            notes.append(f"负担上限只剩 {rule.amount - used} 份（上限 {rule.amount}，"
                         f"正在送达与已完成已占 {used}）")
        elif isinstance(rule, RelationRule):
            left, right = set(rule.left_refs), set(rule.right_refs)
            if rule.kind == "separate":
                shared = sorted(left & right)
                if shared and (left <= right or right <= left):
                    small, big = (rule.left, rule.right) if left <= right else (
                        rule.right, rule.left)
                    note = (f"组 {small!r} 的候选全部包含在组 {big!r} 里，"
                            f"却要求两组不得共用实物；只要给 {small!r} 取样，"
                            f"同一份就会同时落在 {big!r} 名下（{', '.join(shared)}）")
                elif shared:
                    note = (f"两组共用候选 {', '.join(shared)}，却要求分别取用不同实物")
                else:
                    note = (f"两组被要求分别取用不同实物：{rule.left} 与 {rule.right}；"
                            "剩余候选不足以覆盖两边")
            else:
                note = f"两组允许复用同一份实物：{rule.left} 与 {rule.right}"
            notes.append(note)
    return notes


def _fixed_usage(rule: LimitRule, data: PlanInput) -> int:
    if rule.unit in ("lab", "laboratory"):
        return len({d.lab for d in data.dispatch if d.is_in_progress})
    if rule.group is None:
        return sum(1 for d in data.dispatch if d.is_in_progress)
    refs = set(rule.refs)
    return sum(1 for d in data.dispatch if d.is_in_progress and d.lot in refs)


# ---------------------------------------------------------------------------
# 替代安排
# ---------------------------------------------------------------------------

@dataclass
class Alternative:
    removed: str
    feasible: bool
    keeps_independence: bool
    keeps_duplicates: bool
    tasks: list[dict]
    note: str

    def to_dict(self) -> dict:
        return {
            "removed": self.removed,
            "feasible": self.feasible,
            "keeps_independence": self.keeps_independence,
            "keeps_duplicates": self.keeps_duplicates,
            "tasks": self.tasks,
            "note": self.note,
        }


def alternatives(plan: CompiledPlan, data: PlanInput, solution: Solution) -> list[Alternative]:
    """逐个换掉方案里的一份样，看独立来源与双份留样是否还能维持。

    替代方案必须保持同样的强制规则与优先级词典序；如果换掉之后仍能完成，
    就给出完整的替代任务单，而不是只报“仍然可行”。
    """
    out: list[Alternative] = []
    seen = set()
    for task in sorted(solution.tasks, key=lambda t: t.key):
        if not task.is_new:
            continue
        tag = f"{task.candidate}@{task.lab}"
        if tag in seen:
            continue
        seen.add(tag)
        outcome = solve(plan, data, forbidden_samples=frozenset({(task.candidate, task.lab)}))
        if not outcome.satisfiable:
            out.append(Alternative(
                removed=tag, feasible=False, keeps_independence=False,
                keeps_duplicates=False, tasks=[],
                note="换掉这一份后，剩下的候选无法同时满足独立来源与双份留样",
            ))
            continue
        alt = outcome.solution
        tasks = list(alt.tasks)
        cover_ok = all(evaluate_rule(rule, tasks, data)
                       for rule in plan.covers + plan.disjoints)
        dup_ok = all(evaluate_rule(rule, tasks, data) for rule in plan.duplicates)
        deltas = _task_delta(solution, alt)
        out.append(Alternative(
            removed=tag, feasible=True,
            keeps_independence=cover_ok, keeps_duplicates=dup_ok,
            tasks=[t.to_dict(data) for t in sorted(alt.tasks, key=lambda t: t.key)],
            note=(("可以用这份替代；独立来源与双份留样都仍成立。" if cover_ok and dup_ok
                   else "可以完成，但独立来源或双份留样之一会改变。") + deltas),
        ))
    return out


def _task_delta(before: Solution, after: Solution) -> str:
    old = {t.key for t in before.tasks if t.is_new}
    new = {t.key for t in after.tasks if t.is_new}
    added = sorted(new - old)
    removed = sorted(old - new)
    parts = []
    if added:
        parts.append("新增 " + "、".join(added))
    if removed:
        parts.append("去掉 " + "、".join(removed))
    if parts:
        return "替代后：" + "；".join(parts) + "。"
    return ""


def build_views(plan: CompiledPlan, data: PlanInput,
                forbid_candidates: frozenset[str] = frozenset(),
                forbid_samples: frozenset[tuple[str, str]] = frozenset(),
                allow_uncertain: bool = False
                ) -> dict[str, CandidateView]:
    """公开入口：按现场状态建立每个候选的可用视图（含已占用份样）。"""
    return _build_views(plan, data, forbid_candidates, forbid_samples,
                        allow_uncertain=allow_uncertain)
