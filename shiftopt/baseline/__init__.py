"""Baselines for comparison (spec section 9). Sprint 5: SCRUM-45.

* greedy_schedule: a simple greedy method.
* improve: the greedy schedule improved by local search (hill climbing, then simulated annealing).
"""
from shiftopt.baseline.greedy import GreedyResult, greedy_schedule
from shiftopt.baseline.local_search import improve

__all__ = ["GreedyResult", "greedy_schedule", "improve"]
