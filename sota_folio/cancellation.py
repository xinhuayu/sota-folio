"""Cooperative cancellation scoped to a single conversion thread."""

from contextlib import contextmanager
from contextvars import ContextVar
import subprocess
import time


class ConversionCancelled(Exception):
    """User stopped work before the output was committed."""


_request = ContextVar("conversion_cancel_request", default=None)


def checkpoint():
    event = _request.get()
    if event is not None and event.is_set():
        raise ConversionCancelled()


@contextmanager
def cancellable(event):
    token = _request.set(event)
    try:
        checkpoint()
        yield
    finally:
        _request.reset(token)


def checked(items):
    for item in items:
        checkpoint()
        yield item


def run_worker(args, *, timeout, capture_output=False, check=False, **options):
    """Poll only the OCR or writer we started. Reap it before removing its files."""
    if _request.get() is None:
        return subprocess.run(args, timeout=timeout, capture_output=capture_output,
                              check=check, **options)
    checkpoint()
    if capture_output:
        options.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    with subprocess.Popen(args, **options) as child:
        deadline = time.monotonic() + timeout
        try:
            while True:
                checkpoint()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(args, timeout)
                try:
                    out, err = child.communicate(timeout=min(remaining, 0.2))
                    break
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            child.kill()
            child.communicate()
            raise
        checkpoint()
        result = subprocess.CompletedProcess(args, child.returncode, out, err)
        if check:
            result.check_returncode()
        return result
