"""Configurable threshold alerts with sustained-sample and transition semantics."""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import IntEnum
from typing import Literal


class Severity(IntEnum):
    UNKNOWN = 0
    NORMAL = 1
    WARNING = 2
    CRITICAL = 3


@dataclass(frozen=True)
class AlertRule:
    name: str
    metric: str
    threshold: float
    severity: Severity = Severity.CRITICAL
    operator: Literal["gt", "gte", "lt", "lte"] = "gt"
    consecutive_samples: int = 1
    recommendation: str = "Investigate the metric and its recent history."

    def __post_init__(self) -> None:
        if not self.name.strip() or not self.metric.strip():
            raise ValueError("rule name and metric must not be blank")
        if not math.isfinite(self.threshold):
            raise ValueError("threshold must be finite")
        if self.severity not in (Severity.WARNING, Severity.CRITICAL):
            raise ValueError("alert severity must be WARNING or CRITICAL")
        if self.consecutive_samples <= 0:
            raise ValueError("consecutive_samples must be positive")

    def matches(self, value: float) -> bool:
        return {
            "gt": value > self.threshold,
            "gte": value >= self.threshold,
            "lt": value < self.threshold,
            "lte": value <= self.threshold,
        }[self.operator]


@dataclass(frozen=True)
class AlertTransition:
    rule_name: str
    previous: Severity
    current: Severity
    metric: str
    value: float | None
    recommendation: str


class AlertEngine:
    """Evaluate rules and emit events only when a rule's state changes."""

    def __init__(self, rules: tuple[AlertRule, ...] | list[AlertRule]) -> None:
        names = [rule.name for rule in rules]
        if len(set(names)) != len(names):
            raise ValueError("alert rule names must be unique")
        self.rules = tuple(rules)
        self._states = {rule.name: Severity.UNKNOWN for rule in self.rules}
        self._streaks = {rule.name: 0 for rule in self.rules}

    def state(self, rule_name: str) -> Severity:
        return self._states[rule_name]

    def evaluate(self, values: dict[str, float | None]) -> tuple[AlertTransition, ...]:
        transitions: list[AlertTransition] = []
        for rule in self.rules:
            value = values.get(rule.metric)
            if value is None or not math.isfinite(float(value)):
                self._streaks[rule.name] = 0
                current = Severity.UNKNOWN
                numeric_value = None
            else:
                numeric_value = float(value)
                if rule.matches(numeric_value):
                    self._streaks[rule.name] += 1
                    current = (
                        rule.severity
                        if self._streaks[rule.name] >= rule.consecutive_samples
                        else self._states[rule.name]
                    )
                    if (
                        current is Severity.UNKNOWN
                        and self._streaks[rule.name] < rule.consecutive_samples
                    ):
                        current = Severity.NORMAL
                else:
                    self._streaks[rule.name] = 0
                    current = Severity.NORMAL

            previous = self._states[rule.name]
            if current != previous:
                transitions.append(
                    AlertTransition(
                        rule_name=rule.name,
                        previous=previous,
                        current=current,
                        metric=rule.metric,
                        value=numeric_value,
                        recommendation=rule.recommendation,
                    )
                )
                self._states[rule.name] = current
        return tuple(transitions)
