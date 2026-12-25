"""Which cores a test can use. Some tests pin a process to named cores, as the registered run does."""
import os


def can_pin(cores) -> bool:
    """True when this process can run on every core of `cores`. The affinity is restored."""
    before = os.sched_getaffinity(0)
    try:
        os.sched_setaffinity(0, cores)  # succeeds when only some of the cores exist
        return os.sched_getaffinity(0) == set(cores)
    except OSError:
        return False
    finally:
        os.sched_setaffinity(0, before)
