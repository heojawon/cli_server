"""Bounded in-memory metric history and counter-rate sampling."""

from __future__ import annotations

import json
import math
import os
import stat
from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile


@dataclass(frozen=True)
class MetricSample:
    metric: str
    value: float
    timestamp: datetime


class MetricHistory:
    """Keep a bounded number of samples for a bounded set of metric names."""

    def __init__(
        self,
        *,
        samples_per_metric: int = 120,
        max_metrics: int = 256,
        path: str | Path | None = None,
    ) -> None:
        if samples_per_metric <= 0 or max_metrics <= 0:
            raise ValueError("history limits must be positive")
        self.samples_per_metric = samples_per_metric
        self.max_metrics = max_metrics
        self.path = Path(path) if path is not None else None
        self._samples: OrderedDict[str, deque[MetricSample]] = OrderedDict()
        self._stored_records = 0
        if self.path is not None:
            self._load()

    def record(
        self,
        metric: str,
        value: float,
        timestamp: datetime | None = None,
        *,
        _persist: bool = True,
    ) -> MetricSample:
        if not isinstance(metric, str) or not metric.strip():
            raise ValueError("metric name must not be blank")
        numeric_value = float(value)
        if not math.isfinite(numeric_value):
            raise ValueError("metric value must be finite")
        sampled_at = timestamp or datetime.now(UTC)
        if sampled_at.tzinfo is None or sampled_at.utcoffset() is None:
            raise ValueError("sample timestamp must be timezone-aware")

        if metric not in self._samples:
            if len(self._samples) >= self.max_metrics:
                self._samples.popitem(last=False)
            self._samples[metric] = deque(maxlen=self.samples_per_metric)
        else:
            self._samples.move_to_end(metric)
        sample = MetricSample(metric, numeric_value, sampled_at)
        self._samples[metric].append(sample)
        if self.path is not None and _persist:
            self._append(sample)
        return sample

    def samples(self, metric: str) -> tuple[MetricSample, ...]:
        return tuple(self._samples.get(metric, ()))

    def rate(self, metric: str) -> float | None:
        """Return the latest non-negative per-second counter rate, if measurable."""
        history = self._samples.get(metric)
        if history is None or len(history) < 2:
            return None
        previous, current = history[-2], history[-1]
        elapsed = (current.timestamp - previous.timestamp).total_seconds()
        difference = current.value - previous.value
        if elapsed <= 0 or difference < 0:
            return None
        return difference / elapsed

    def _load(self) -> None:
        assert self.path is not None
        if not self.path.exists():
            return
        with self.path.open(encoding="utf-8") as stream:
            for line_number, line in enumerate(stream, start=1):
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                    self.record(
                        item["metric"],
                        item["value"],
                        datetime.fromisoformat(item["timestamp"]),
                        _persist=False,
                    )
                except (AttributeError, KeyError, TypeError, ValueError) as error:
                    raise ValueError(
                        f"Invalid history record on line {line_number} in {self.path}"
                    ) from error
                self._stored_records += 1
        if self._stored_records > self.samples_per_metric * self.max_metrics:
            self._compact()

    def _append(self, sample: MetricSample) -> None:
        assert self.path is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            self.path.parent.chmod(stat.S_IRWXU)
        descriptor = os.open(
            self.path,
            os.O_WRONLY | os.O_CREAT | os.O_APPEND,
            stat.S_IRUSR | stat.S_IWUSR,
        )
        try:
            if os.name == "posix":
                os.fchmod(descriptor, stat.S_IRUSR | stat.S_IWUSR)
            with os.fdopen(descriptor, "a", encoding="utf-8", newline="\n") as stream:
                descriptor = -1
                stream.write(
                    json.dumps(
                        {
                            "metric": sample.metric,
                            "value": sample.value,
                            "timestamp": sample.timestamp.isoformat(),
                        },
                        separators=(",", ":"),
                    )
                    + "\n"
                )
        finally:
            if descriptor >= 0:
                os.close(descriptor)
        self._stored_records += 1
        if self._stored_records > self.samples_per_metric * self.max_metrics:
            self._compact()

    def _compact(self) -> None:
        assert self.path is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        samples = sorted(
            (sample for values in self._samples.values() for sample in values),
            key=lambda sample: sample.timestamp,
        )
        temporary_path: Path | None = None
        try:
            # Keep the replacement beside the history file so os.replace stays atomic.
            with NamedTemporaryFile(
                "w",
                encoding="utf-8",
                newline="\n",
                dir=self.path.parent,
                delete=False,
            ) as stream:
                temporary_path = Path(stream.name)
                if os.name == "posix":
                    os.chmod(temporary_path, stat.S_IRUSR | stat.S_IWUSR)
                for sample in samples:
                    stream.write(
                        json.dumps(
                            {
                                "metric": sample.metric,
                                "value": sample.value,
                                "timestamp": sample.timestamp.isoformat(),
                            },
                            separators=(",", ":"),
                        )
                        + "\n"
                    )
            os.replace(temporary_path, self.path)
        finally:
            if temporary_path is not None and temporary_path.exists():
                temporary_path.unlink()
        if os.name == "posix":
            self.path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        self._stored_records = len(samples)
