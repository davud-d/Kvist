# -*- coding: utf-8 -*-
from __future__ import annotations

import time

from kernel.agent.stream_pace import Paced, soonest


def test_the_first_change_is_shown_at_once_and_a_quick_second_is_held():
    shown = []
    pace = Paced(lambda: shown.append(1), interval=10.0)

    pace.changed()
    pace.changed()
    pace.changed()

    assert shown == [1]
    assert 0 < pace.due_in() <= 10.0


def test_a_held_change_is_shown_by_the_tick_once_it_is_due():
    shown = []
    pace = Paced(lambda: shown.append(1), interval=0.01)
    pace.changed()
    pace.changed()
    pace.tick()
    assert shown == [1]

    time.sleep(0.02)
    pace.tick()

    assert shown == [1, 1]
    assert pace.due_in() is None


def test_nothing_held_means_nothing_due_and_settle_drops_what_was_held():
    pace = Paced(lambda: None, interval=10.0)
    assert pace.due_in() is None
    pace.changed()
    pace.changed()
    pace.settle()
    assert pace.due_in() is None


def test_soonest_takes_the_shortest_wait_of_those_holding_something():
    slow, quick, idle = Paced(lambda: None, 10.0), Paced(lambda: None, 1.0), Paced(lambda: None, 0.1)
    for pace in (slow, quick):
        pace.changed()
        pace.changed()

    assert 0 < soonest(slow, quick, idle)() <= 1.0
    assert soonest(idle)() is None
