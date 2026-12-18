"""Errors of the platform adapters."""


class NotifyError(Exception):
    """The system alert could not be shown; the message says why."""


class SchedulerError(Exception):
    """The nightly task could not be set up or removed; the message says why."""
