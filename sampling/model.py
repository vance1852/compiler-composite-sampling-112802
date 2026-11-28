"""业务输入：候选批次、实验室、现场承诺、反馈与各站目录。"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Candidate:
    ref: str                      # 输入内的批次号，如 "C1"
    supplier: str
    route_day: str
    risk: str = ""
    scoops: int = 0               # 目录/取样确认给出的份样上限
    category: str = ""
    coastal: bool = False
    slots: tuple[int, ...] = ()
    shipped: bool = False         # 是否属于正在办理、不可再被征用的批次

    @classmethod
    def from_dict(cls, raw: dict) -> "Candidate":
        return cls(
            ref=str(raw["lot"]),
            supplier=str(raw["supplier"]),
            route_day=str(raw["route_day"]),
            risk=str(raw.get("risk", "")),
            scoops=int(raw.get("scoops", 0)),
            category=str(raw.get("category", "")),
            coastal=bool(raw.get("coastal", False)),
            slots=tuple(int(s) for s in raw.get("available_slots", ())),
            shipped=bool(raw.get("shipped", False)),
        )

    @property
    def available_scoops(self) -> int:
        return max(0, self.scoops)


@dataclass(frozen=True)
class Lab:
    ref: str
    accepts: tuple[str, ...] = ()
    windows: tuple[int, ...] = ()

    @classmethod
    def from_dict(cls, raw: dict) -> "Lab":
        return cls(
            ref=str(raw["lab"]),
            accepts=tuple(str(a) for a in raw.get("accepts", ())),
            windows=tuple(int(w) for w in raw.get("windows", ())),
        )

    def accepts_category(self, category: str) -> bool:
        return not self.accepts or category in self.accepts

    def serves_slot(self, slot: int) -> bool:
        return slot in self.usable_slots()

    def usable_slots(self, limit: Iterable[int] | None = None) -> set[int]:
        """实验室可接的班次槽号。

        约定：``windows`` 长度为 2 时是一个闭区间 ``[首班, 末班]``，
        其余情况按离散槽号集合理解。这样 ``[3, 7]`` 表示第 3 到第 7 班。
        """
        if not self.windows:
            return set(limit) if limit is not None else set()
        if len(self.windows) == 2:
            low, high = sorted(self.windows)
            slots = set(range(low, high + 1))
        else:
            slots = set(self.windows)
        if limit is not None:
            slots &= set(limit)
        return slots


@dataclass(frozen=True)
class Dispatch:
    """已经接受 / 已实际收到 / 尚不确定的现场承诺。"""

    lot: str
    lab: str
    state: str = "accepted"   # accepted | received | uncertain | released

    @classmethod
    def from_dict(cls, raw: dict) -> "Dispatch":
        return cls(lot=str(raw["lot"]), lab=str(raw["lab"]),
                   state=str(raw.get("state", "accepted")))

    @property
    def is_in_progress(self) -> bool:
        """正在送达：不能被别的安排当作自由资源。

        已 ``received`` 的是已完成凭据，仍占用份样与负担；``released`` 明确让出。
        两者都算“已承诺”，但不等于可以被重新调度。
        """
        return self.state != "released"

    @property
    def is_settled(self) -> bool:
        """已实际收到，构成取样凭据。"""
        return self.state == "received"


@dataclass(frozen=True)
class Update:
    """现场动作反馈。"""

    lot: str
    event: str
    lab: str | None = None
    scoops: int | None = None
    replaces_lab: str | None = None

    @classmethod
    def from_dict(cls, raw: dict) -> "Update":
        return cls(
            lot=str(raw["lot"]),
            event=str(raw["event"]),
            lab=None if raw.get("lab") is None else str(raw["lab"]),
            scoops=None if raw.get("scoops") is None else int(raw["scoops"]),
            replaces_lab=None if raw.get("replaces_lab") is None else str(raw["replaces_lab"]),
        )


@dataclass(frozen=True)
class Catalog:
    """某站的局部候选目录。"""

    depot: str
    groups: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, depot: str, raw: dict) -> "Catalog":
        return cls(depot=str(depot), groups={
            str(g): tuple(str(x) for x in refs) for g, refs in raw.items()
        })


@dataclass(frozen=True)
class ConstraintRevision:
    """协调员对原计划条件的复核记录；用于事后可追溯。"""

    id: str
    text: str = ""
    scope: str = ""

    @classmethod
    def from_dict(cls, raw: dict) -> "ConstraintRevision":
        return cls(id=str(raw.get("id", "")), text=str(raw.get("text", "")),
                   scope=str(raw.get("scope", "")))


@dataclass
class PlanInput:
    candidates: dict[str, Candidate] = field(default_factory=dict)
    labs: dict[str, Lab] = field(default_factory=dict)
    dispatch: list[Dispatch] = field(default_factory=list)
    updates: list[Update] = field(default_factory=list)
    revisions: list[ConstraintRevision] = field(default_factory=list)
    catalogs: dict[str, Catalog] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict) -> "PlanInput":
        data = cls()
        for item in raw.get("lots", ()):
            candidate = Candidate.from_dict(item)
            data.candidates[candidate.ref] = candidate
        for item in raw.get("labs", ()):
            lab = Lab.from_dict(item)
            data.labs[lab.ref] = lab
        data.dispatch = [Dispatch.from_dict(item) for item in raw.get("dispatch", ())]
        data.updates = [Update.from_dict(item) for item in raw.get("updates", ())]
        data.revisions = [ConstraintRevision.from_dict(item)
                          for item in raw.get("constraint_revisions", ())]
        data.catalogs = {str(depot): Catalog.from_dict(depot, groups)
                         for depot, groups in raw.get("depot_catalogs", {}).items()}
        return data

    # -- 补样/反馈后重新生成下一轮时使用 -----------------------------------
    def copy(self) -> "PlanInput":
        import copy as _copy
        return _copy.deepcopy(self)

    def apply_update(self, update: Update) -> None:
        """把一条现场反馈并入输入：只改变后续轮次可见的资源，不改凭据。"""
        self.updates.append(update)
        self._apply_one(update)

    def _apply_one(self, update: Update) -> None:
        from dataclasses import replace
        candidate = self.candidates.get(update.lot)
        existing = [d for d in self.dispatch if d.lot == update.lot]
        already_received = any(d.lab == update.lab and d.state == "received"
                               for d in existing)
        if update.event == "available_verified" and update.scoops is not None and candidate:
            # 现场只确认可取的份数；已收到的凭据不会因此变少
            least = sum(1 for d in existing if d.state == "received")
            self.candidates[update.lot] = replace(
                candidate, scoops=max(update.scoops, least))
        elif update.event == "only_one_scoop" and candidate:
            least = sum(1 for d in existing if d.state == "received")
            self.candidates[update.lot] = replace(candidate, scoops=max(1, least))
        elif update.event == "seal_refused" and update.lab:
            # 只释放被拒收的那一份，其余在途样本继续占用资源
            self.dispatch = [replace(d, state="released")
                             if d.lot == update.lot and d.lab == update.lab
                             and d.state != "received" else d
                             for d in self.dispatch]
        elif update.event in ("received", "accept", "accepted") and update.lab:
            if already_received:
                return
            ref = update.replaces_lab or update.lab
            state = "received" if update.event == "received" else "accepted"
            replaced = False
            updated = []
            for d in self.dispatch:
                if d.lot == update.lot and d.lab == ref and d.state != "received":
                    updated.append(Dispatch(update.lot, update.lab, state))
                    replaced = True
                else:
                    updated.append(d)
            if not replaced:
                updated.append(Dispatch(update.lot, update.lab, state))
            self.dispatch = updated

    def reconciled(self) -> "PlanInput":
        """在副本上应用全部现场反馈；反馈可重复应用而不改变结果。

        ``received`` 的已完成凭据不会被任何反馈改写；``seal_refused`` 只释放
        被拒收的那一份，其余在途样本继续占用资源。
        """
        data = self.copy()
        for update in self.updates:
            data._apply_one(update)
        return data

    def lab_ids(self) -> list[str]:
        return sorted(self.labs)

    def refused_pairs(self) -> frozenset[tuple[str, str]]:
        """被接收端明确拒收过的 (批次, 实验室)：补样不应再送回同一处。"""
        return frozenset(
            (u.lot, u.lab) for u in self.updates
            if u.event == "seal_refused" and u.lab
        )

    def derived(self, candidate: Candidate) -> "CandidateState":
        received = {d.lab for d in self.dispatch
                    if d.lot == candidate.ref and d.state == "received"}
        in_flight = {d.lab for d in self.dispatch
                     if d.lot == candidate.ref and d.is_in_progress and d.state != "received"}
        uncertain = {d.lab for d in self.dispatch
                     if d.lot == candidate.ref and d.state == "uncertain"}
        used = received | in_flight
        scoops = candidate.available_scoops
        return CandidateState(
            candidate=candidate,
            received=frozenset(received),
            in_flight=frozenset(in_flight),
            uncertain=frozenset(uncertain),
            used=frozenset(used),
            # 已收到与正在送达都占了实物；只有它们之外的份数还能开新任务
            remaining_scoops=max(0, scoops - len(used)),
            blocked_for_new=bool(uncertain),
        )


@dataclass(frozen=True)
class CandidateState:
    candidate: Candidate
    received: frozenset[str]
    in_flight: frozenset[str]
    uncertain: frozenset[str]
    used: frozenset[str]
    remaining_scoops: int
    blocked_for_new: bool

    @property
    def ref(self) -> str:
        return self.candidate.ref
