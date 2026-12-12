"""Lower bound on shortage by a network-flow relaxation (SCRUM-83; docs/model.md section 10).

No valid schedule can have less shortage than this bound. It lets the experiment report show
how far a schedule is, at most, from the least possible shortage, also when no method proved
optimality.

Relaxation. Keep, per day, only "at most one shift per available employee". Drop the weekly
rules (4-5 shifts, 40 hours), and let a shift cover its whole interval, breaks included. A
schedule that is valid in the real problem is also valid here, with at least the same coverage,
so the optimum here is a lower bound on the real shortage.

Each day is then a min-cost flow (polynomial, integral):

* Nodes are the half-hour boundaries of the day, t_0 < t_1 < ... < t_n.
* A_d units of flow, one per employee available that day, go from t_0 to t_n.
* A template of the day is an arc start -> end: a unit on it is working.
* The arc t_i -> t_(i+1) is "idle during slot i". All A_d units cross every slot, so
  coverage(i) = A_d - idle(i), and shortage(i) = max(0, required(i) - A_d + idle(i)).
  That cost is convex in idle(i), so it becomes two parallel arcs: up to A_d - required(i)
  idle units cost 0, every further unit costs 1, plus a constant max(0, required(i) - A_d).

In the relaxation one employee may take two shifts of one day that do not overlap. That only
widens the relaxation, so the bound stays valid.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from ortools.graph.python import min_cost_flow

from shiftopt.domain import SLOT_MINUTES, InputData, day_of_week


@dataclass
class ShortageBound:
    total: int
    per_day: dict = field(default_factory=dict)   # date -> bound for that day
    seconds: float = 0.0


def _day_bound(data: InputData, d) -> int:
    hours = data.allowed_hours(d)
    if not hours:
        return 0
    req = {}
    for hour in hours:
        for s in (hour, hour + SLOT_MINUTES):
            req[s] = data.demand[(d, hour)].required
    first, last = min(req), max(req) + SLOT_MINUTES
    times = list(range(first, last + 1, SLOT_MINUTES))       # every boundary, missing hours included
    node = {t: i for i, t in enumerate(times)}
    dow = day_of_week(d)
    units = sum(1 for e in data.employees.values() if dow not in e.unavailable_days)

    const = 0
    smcf = min_cost_flow.SimpleMinCostFlow()
    for t in times[:-1]:
        r = req.get(t, 0)                     # a half-hour with no demand row has no shortage
        free = max(0, units - r)
        const += max(0, r - units)
        if free:
            smcf.add_arc_with_capacity_and_unit_cost(node[t], node[t + SLOT_MINUTES], free, 0)
        if units - free:
            smcf.add_arc_with_capacity_and_unit_cost(node[t], node[t + SLOT_MINUTES], units - free, 1)
    if units:
        for t in data.templates_on(dow):
            whole_shift_in_demand_hours = all((s - s % 60) in hours for s in range(t.start, t.end, SLOT_MINUTES))
            if whole_shift_in_demand_hours:
                smcf.add_arc_with_capacity_and_unit_cost(node[t.start], node[t.end], units, 0)
    if not units:
        return const                          # nobody can work: every required half-hour is short
    smcf.set_node_supply(node[times[0]], units)
    smcf.set_node_supply(node[times[-1]], -units)
    status = smcf.solve()
    if status != smcf.OPTIMAL:
        raise RuntimeError(f"lower-bound flow on {d} ended with status {status}")
    return const + smcf.optimal_cost()


def shortage_lower_bound(data: InputData) -> ShortageBound:
    """A lower bound on the total shortage (half-hours) of every valid schedule for this input."""
    t0 = time.perf_counter()
    per_day = {d: _day_bound(data, d) for d in data.week_dates}
    return ShortageBound(sum(per_day.values()), per_day, time.perf_counter() - t0)
