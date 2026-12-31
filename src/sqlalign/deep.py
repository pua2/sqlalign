"""Run a function with room for a deeply nested statement.

sqlglot parses and prints an expression by recursing, a few frames per nesting
level, so a `WHERE` of 1,200 `AND` terms or 40 nested parentheses exceeds
Python's default limit of 1,000 frames. Raising the limit in the caller's own
thread is not safe (an interpreter before 3.11 spends C stack on every Python
call, and a Windows main thread has 1 MB of it), so the retry runs in a thread
that is given a large stack, with the limit raised only while it runs.

The limit and the stack size of new threads belong to the whole process, and several
threads of a host program may be in `run` at once, so the limit is raised for the first
to enter and put back when the last has left.
"""
import contextvars
import sys
import threading

# Frames the retry may use, and the stack that pays for them. Reserved address
# space, not memory: a thread touches only what it recurses into.
RECURSION_LIMIT = 60_000
STACK_BYTES = 256 * 1024 * 1024

_local = threading.local()

_lock = threading.Lock()      # over what follows and `threading.stack_size`, never over work
_running = 0                  # the calls of `run` under way
_limit_before = 0             # the limit to put back
_limit_raised = 0             # the limit they set: any other was set by the host since


def _raise_limit() -> None:
    global _running, _limit_before, _limit_raised
    with _lock:
        current = sys.getrecursionlimit()
        if not _running or current != _limit_raised:
            _limit_before, _limit_raised = current, max(current, RECURSION_LIMIT)
            sys.setrecursionlimit(_limit_raised)
        _running += 1


def _restore_limit() -> None:
    global _running
    with _lock:
        _running -= 1
        if not _running and sys.getrecursionlimit() == _limit_raised:
            sys.setrecursionlimit(_limit_before)


def inside() -> bool:
    """Whether the caller is already running under `run`."""
    return getattr(_local, "deep", False)


def run(function, *args, **kwargs):
    """`function(*args, **kwargs)` in a thread with a deep stack. Whatever it
    returns or raises is returned or raised here."""
    outcome: list = []
    context = contextvars.copy_context()      # what the caller set is seen in its thread

    def target():
        _local.deep = True
        try:
            outcome.append((True, context.run(function, *args, **kwargs)))
        except BaseException as exc:      # handed back to the caller's thread
            outcome.append((False, exc))

    _raise_limit()
    try:
        thread = threading.Thread(target=target)
        with _lock:                       # until the thread has its stack
            previous_stack = threading.stack_size()
            try:
                threading.stack_size(STACK_BYTES)
                thread.start()
            finally:
                threading.stack_size(previous_stack)
        thread.join()
    finally:
        _restore_limit()
    ok, value = outcome[0]
    if ok:
        return value
    raise value
