"""Compare scheduling sequences against a simple dependency model."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine
from hypothesis.stateful import invariant
from hypothesis.stateful import precondition
from hypothesis.stateful import rule

from _pytask.dag_graph import DAG
from _pytask.scheduler import SimpleScheduler
from pytask import Task
from tests.conftest import noop


class Scheduling(RuleBasedStateMachine):
    def __init__(self):
        super().__init__()
        self.graph = DAG()
        self.parents = {}
        self.running = set()
        self.finished = set()
        self.scheduler = SimpleScheduler.from_dag(self.graph)

    @rule(mask=st.integers(min_value=0, max_value=65535))
    def add_task(self, mask):
        task = Task(base_name=str(len(self.parents)), path=Path(), function=noop)
        key = task.signature
        self.graph.add_node(key, task)
        parents = {k for i, k in enumerate(self.parents) if mask & (1 << i)}
        for parent in parents:
            self.graph.add_edge(parent, key)
        self.parents[key] = parents
        self.scheduler = self.scheduler.rebuild(self.graph)

    @rule(size=st.integers(min_value=1, max_value=5))
    def dispatch(self, size):
        ready = (
            {k for k, deps in self.parents.items() if deps <= self.finished}
            - self.running
            - self.finished
        )
        batch = self.scheduler.get_ready(size)
        assert len(batch) == len(set(batch)) == min(size, len(ready))
        assert set(batch) <= ready
        self.running.update(batch)

    @precondition(lambda self: bool(self.running))
    @rule(data=st.data())
    def finish(self, data):
        key = data.draw(st.sampled_from(sorted(self.running)))
        self.running.remove(key)
        self.finished.add(key)
        self.scheduler.done(key)

    @precondition(lambda self: bool(self.parents))
    @rule()
    def reject_cycle(self):
        invalid = deepcopy(self.graph)
        key = next(iter(self.parents))
        invalid.add_edge(key, key)
        with pytest.raises(ValueError, match="cycles"):
            self.scheduler.rebuild(invalid)

    @invariant()
    def remaining_tasks_match(self):
        assert self.scheduler.is_active() == (len(self.finished) < len(self.parents))
        assert set(self.scheduler.dag.nodes) == self.parents.keys() - self.finished


TestScheduling = Scheduling.TestCase
TestScheduling.settings = settings(
    max_examples=40, stateful_step_count=20, deadline=None
)
