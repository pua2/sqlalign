"""`deep.run` from several threads: the recursion limit and the stack size of new threads
belong to the whole process, so one call must not take them from under another."""
import sys
import threading
import types

import pytest

from sqlalign import deep

# A safety net only: every wait below is for an event that another thread sets.
WAIT = 3


@pytest.fixture(autouse=True)
def limits(monkeypatch):
    # A lock of its own: a call that never returns fails its test, not every one after it.
    monkeypatch.setattr(deep, "_lock", threading.Lock())
    before = sys.getrecursionlimit(), threading.stack_size()
    try:
        yield before
        assert (sys.getrecursionlimit(), threading.stack_size()) == before
    finally:
        sys.setrecursionlimit(before[0])
        threading.stack_size(before[1])


def _down(n):
    return 0 if n == 0 else 1 + _down(n - 1)


class _Held:
    """A `deep.run` in a thread of its own, held inside until `leave`, which then
    recurses `frames` deep or raises."""

    def __init__(self, frames=5000, error=None):
        self._inside, self._go, self.out = threading.Event(), threading.Event(), None

        def work():
            self._inside.set()
            assert self._go.wait(WAIT)
            if error:
                raise error
            return _down(frames)

        def call():
            try:
                self.out = deep.run(work)
            except BaseException as exc:
                self.out = exc

        self._thread = threading.Thread(target=call)
        self._thread.start()
        assert self._inside.wait(WAIT)

    def leave(self):
        self._go.set()
        self._thread.join(WAIT)
        assert not self._thread.is_alive()
        return self.out


@pytest.mark.parametrize("order", [(0, 1, 2), (0, 2, 1), (1, 0, 2), (1, 2, 0), (2, 0, 1),
                                   (2, 1, 0)])
def test_calls_that_leave_in_any_order_keep_the_limit_until_the_last(order, limits):
    calls = [_Held() for _ in range(3)]
    for k in order:
        assert sys.getrecursionlimit() == deep.RECURSION_LIMIT
        assert calls[k].leave() == 5000
    assert sys.getrecursionlimit() == limits[0]


def test_a_call_that_raises_leaves_the_others_their_limit(limits):
    failing, other = _Held(error=KeyError("x")), _Held()
    assert isinstance(failing.leave(), KeyError)
    assert other.leave() == 5000
    assert sys.getrecursionlimit() == limits[0]


def test_a_call_from_inside_a_call_leaves_the_outer_one_its_limit(limits):
    def outer():
        assert deep.run(_down, 5000) == 5000
        return _down(5000), sys.getrecursionlimit()

    out = []
    # A daemon, so a `run` that waits for itself fails the test instead of hanging it.
    caller = threading.Thread(target=lambda: out.append(deep.run(outer)), daemon=True)
    caller.start()
    caller.join(WAIT)
    assert out == [(5000, deep.RECURSION_LIMIT)]
    assert sys.getrecursionlimit() == limits[0]


def test_a_limit_the_host_sets_meanwhile_is_left_as_set(limits):
    call = _Held(frames=10)
    sys.setrecursionlimit(3000)
    assert call.leave() == 10
    assert sys.getrecursionlimit() == 3000
    sys.setrecursionlimit(limits[0])


def test_a_call_after_the_host_lowered_the_limit_raises_it_again(limits):
    first = _Held(frames=10)
    sys.setrecursionlimit(3000)
    second = _Held()
    assert second.leave() == 5000
    assert first.leave() == 10
    assert sys.getrecursionlimit() == 3000        # the host's, not the one before it
    sys.setrecursionlimit(limits[0])


def test_a_higher_limit_of_the_host_is_not_lowered(limits):
    sys.setrecursionlimit(deep.RECURSION_LIMIT + 5)
    assert deep.run(sys.getrecursionlimit) == deep.RECURSION_LIMIT + 5
    assert sys.getrecursionlimit() == deep.RECURSION_LIMIT + 5
    sys.setrecursionlimit(limits[0])


def test_two_calls_starting_together_both_get_the_large_stack(monkeypatch):
    """The first is paused between setting the stack size and starting its thread; the
    second must not read or restore the size in that gap."""
    second_read, first_restored = threading.Event(), threading.Event()
    sizes = {}

    def stack_size(size=None):
        name = threading.current_thread().name
        if size is None:
            if name == "second":
                second_read.set()
            return threading.stack_size()
        was = threading.stack_size(size)
        if name == "first" and size == deep.STACK_BYTES:
            second.start()
            second_read.wait(0.3)          # runs out unless the second got into the gap
        elif name == "first":
            first_restored.set()
        return was

    class Thread(threading.Thread):
        def start(self):
            name = threading.current_thread().name
            if name == "second":
                assert first_restored.wait(WAIT)
            sizes[name] = threading.stack_size()
            super().start()

    first = threading.Thread(target=deep.run, args=(int,), name="first")
    second = threading.Thread(target=deep.run, args=(int,), name="second")
    monkeypatch.setattr(deep, "threading",
                        types.SimpleNamespace(Thread=Thread, stack_size=stack_size))
    first.start()
    first.join(WAIT)
    second.join(WAIT)
    assert sizes == {"first": deep.STACK_BYTES, "second": deep.STACK_BYTES}


def test_a_thread_that_cannot_start_gives_both_back(monkeypatch):
    class Thread(threading.Thread):
        def start(self):
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(deep, "threading",
                        types.SimpleNamespace(Thread=Thread, stack_size=threading.stack_size))
    with pytest.raises(RuntimeError):
        deep.run(int)
