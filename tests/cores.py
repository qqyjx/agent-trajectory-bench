"""Which cores a test can use. Some tests pin a process to named cores, as the registered run does."""
import os


def can_pin(cores) -> bool:
    """True when the caller lets this process use every core of `cores` and it can pin itself to them."""
    before = os.sched_getaffinity(0)
    if not set(cores) <= before:
        return False
    try:
        os.sched_setaffinity(0, cores)
    except OSError:
        return False
    os.sched_setaffinity(0, before)
    return True
