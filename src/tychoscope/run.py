"""One run of one target: from the working copy to the published report.

1. Read the state kept from the last run. The nightly run stops here when
   nothing changed (D20).
2. Copy the target, and read the team's answers through its channel. A
   channel that cannot read them stops the target with its ledger as it
   was: a run without the answers would undo what the team said.
3. Run each check on its own. One that breaks, or returns what its
   contract forbids, counts as failed; the others go on. Why it broke goes
   to the log only, since an error may quote the code (RNF5).
4. Advance the ledger, write the report and keep the new state.
5. Deliver the report. A failed delivery stops nothing, and the next
   night tries again (RF10).
6. Alert on new findings that jump the queue (RF11).

Each target runs apart from the others: one that fails never stops the
next.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from enum import Enum
from pathlib import Path

from .addon_settings import AddonSettingsError
from .addons import AddonContext, AddonError, Channel, Check, PublishError, load_channel, load_check
from .config import Target
from .core.findings import Finding
from .core.freshness import LastRun, reason_to_run
from .core.ledger import RunResult, Signals, advance
from .core.priority import is_urgent, suggest_inherited
from .notifier import Notifier
from .report import RunSummary, report_files
from .report.catalog import Messages
from .state import StateError, StateStore, TargetBusy, TargetState
from .text import as_data
from .workspace import WorkingCopy, WorkspaceError, file_churn, remote_head, working_copy

ASKED = "asked for"
REASON_LIMIT = 500


class RunError(Exception):
    """The target cannot run; the message says why, with no text of the target."""


class Outcome(Enum):
    DONE = "done"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass(frozen=True)
class Services:
    """What a run needs from outside: where the state is kept, how to alert
    and log, and how to load the add-ons."""

    store: StateStore
    notifier: Notifier
    log: logging.Logger
    version: str
    load_check: Callable[[str], Check] = load_check
    load_channel: Callable[[str], Channel] = load_channel
    temp_root: Path | None = None


@dataclass(frozen=True)
class TargetRun:
    """How the run of one target ended.

    ``reason`` says why it ran, was skipped or failed.
    """

    target: str
    outcome: Outcome
    reason: str
    failed_checks: tuple[str, ...] = ()
    published: bool = False
    new: int = 0
    fixed: int = 0
    urgent: int = 0
    notes: tuple[str, ...] = ()

    @property
    def complete(self) -> bool:
        """Ran or skipped, with every check and the delivery done."""
        if self.outcome is Outcome.DONE:
            return self.published and not self.failed_checks
        return self.outcome is Outcome.SKIPPED


def run_targets(
    targets: Iterable[Target],
    today: date,
    services: Services,
    *,
    only_if_changed: bool = False,
) -> list[TargetRun]:
    """Run each target in turn; an unexpected error stops only its target."""
    outcomes = []
    for target in targets:
        try:
            outcome = run_target(target, today, services, only_if_changed=only_if_changed)
        except Exception:
            services.log.exception("%s: unexpected error", target.name)
            outcome = TargetRun(target.name, Outcome.FAILED, "unexpected error; see the log")
        outcomes.append(outcome)
    return outcomes


def run_target(target: Target, today: date, services: Services, *, only_if_changed: bool = False) -> TargetRun:
    """Run ``target``; with ``only_if_changed``, only if it has a reason to (D20).

    A target another run holds is skipped: both would hand out the same ids.
    """
    log = services.log
    try:
        with services.store.lock(target.name):
            return _run_held(target, today, services, only_if_changed=only_if_changed)
    except TargetBusy as error:
        log.warning("%s: skipped: %s", target.name, error)
        return TargetRun(target.name, Outcome.SKIPPED, "another run is in progress")
    except (StateError, WorkspaceError, RunError) as error:
        # Git's errors may carry what a server wrote: shown as plain text only.
        reason = as_data(str(error), REASON_LIMIT)
        log.error("%s: failed: %s", target.name, reason)
        return TargetRun(target.name, Outcome.FAILED, reason)


def _run_held(target: Target, today: date, services: Services, *, only_if_changed: bool) -> TargetRun:
    state = services.store.load(target.name)
    reason = _reason_to_run(target, state, today, services) if only_if_changed else ASKED
    if reason is None:
        return TargetRun(target.name, Outcome.SKIPPED, "nothing changed")
    services.log.info("%s: running, %s", target.name, reason)
    with working_copy(target.source, target.branch, today, temp_root=services.temp_root) as copy:
        outcome = _run_in_copy(target, copy, state, today, services)
    return replace(outcome, reason=reason)


def _reason_to_run(target: Target, state: TargetState, today: date, services: Services) -> str | None:
    try:
        head = remote_head(target.source, target.branch) if state.last else None
    except WorkspaceError as error:
        services.log.warning("%s: %s", target.name, error)
        head = None
    reason = reason_to_run(
        state.last,
        state.ledger,
        head=head,
        fingerprint=target.fingerprint(),
        version=services.version,
        today=today,
    )
    return reason.value if reason else None


def _run_in_copy(target: Target, copy: WorkingCopy, state: TargetState, today: date, services: Services) -> TargetRun:
    def context(addon: str) -> AddonContext:
        return AddonContext.for_addon(target, addon, root=copy.root, head=copy.head, today=today)

    channel = _channel(target, services)
    signals = _answers(target, channel, context(target.channel), services)
    observed, failed, notes = _observe(target, context, services)
    try:
        result = advance(state.ledger, observed, signals, today, checks=target.checks, failed=failed)
    except ValueError as error:
        raise RunError(str(error)) from error
    summary = RunSummary(
        target=target.name,
        day=today,
        head=copy.head,
        previous=state.ledger,
        result=result,
        signals=signals,
        failed_checks=tuple(sorted(failed)),
        suggestions=suggest_inherited(result.ledger, target.report.suggestions, _churn(target, copy, today, services)),
    )
    files = report_files(summary, target.report)
    last = LastRun(copy.head, target.fingerprint(), services.version, today, complete=False)
    services.store.save(target.name, TargetState(result.ledger, last))
    delivery = _publish(target, channel, context(target.channel), files, services)
    published = delivery is None
    if published and not failed:
        services.store.save(target.name, TargetState(result.ledger, replace(last, complete=True)))
    urgent = _alert(target, result, services)
    return TargetRun(
        target.name,
        Outcome.DONE,
        "",
        failed_checks=summary.failed_checks,
        published=published,
        new=len(result.changes.new),
        fixed=len(result.changes.fixed),
        urgent=urgent,
        notes=(*notes, *([] if published else [f"not published: {delivery}"])),
    )


def _channel(target: Target, services: Services) -> Channel:
    try:
        return services.load_channel(target.channel)
    except AddonError as error:
        raise RunError(f"the channel {target.channel} cannot be used: {error}") from error


def _answers(target: Target, channel: Channel, context: AddonContext, services: Services) -> Signals:
    try:
        return channel.answers(context)
    except Exception as error:
        services.log.exception("%s: the channel %s could not read the answers", target.name, target.channel)
        raise RunError(f"the channel {target.channel} could not read the answers; see the log") from error


def _observe(
    target: Target,
    context: Callable[[str], AddonContext],
    services: Services,
) -> tuple[list[Finding], set[str], list[str]]:
    """Run each check on its own; return the findings, the checks that
    failed, and what the console may say about them.

    A check that cannot start, or whose settings are wrong, says why: the
    message is Tychoscope's own. Any other failure may quote the code, so
    its reason goes to the log only.
    """
    observed: list[Finding] = []
    failed: set[str] = set()
    notes: list[str] = []
    for name in target.checks:
        try:
            findings = _within_contract(name, services.load_check(name).run(context(name)))
        except (AddonError, AddonSettingsError) as error:
            message = as_data(str(error), REASON_LIMIT)
            services.log.error("%s: the check %s cannot run: %s", target.name, name, message)
            failed.add(name)
            notes.append(f"{name}: {message}")
        except Exception:
            services.log.exception("%s: the check %s failed", target.name, name)
            failed.add(name)
            notes.append(f"{name}: failed; see the log")
        else:
            observed.extend(findings)
    return observed, failed, notes


def _within_contract(check: str, findings: Iterable[object]) -> list[Finding]:
    """The findings of ``check``, if they keep its contract: real findings,
    each once, with rules named ``<check>.<rule>``."""
    kept: list[Finding] = []
    keys: set[str] = set()
    for finding in findings:
        if not isinstance(finding, Finding):
            raise RunError(f"the check {check} returned a {type(finding).__name__}, not a Finding")
        if not finding.rule.startswith(f"{check}."):
            raise RunError(f"the check {check} returned the rule {finding.rule!r}, which must start with '{check}.'")
        if finding.key in keys:
            raise RunError(f"the check {check} returned {finding.key} twice")
        keys.add(finding.key)
        kept.append(finding)
    return kept


def _churn(target: Target, copy: WorkingCopy, today: date, services: Services) -> dict[str, int]:
    try:
        return file_churn(copy.root, today)
    except WorkspaceError as error:
        services.log.warning("%s: %s; the suggestion ignores how often files change", target.name, error)
        return {}


def _publish(
    target: Target,
    channel: Channel,
    context: AddonContext,
    files: dict[str, str],
    services: Services,
) -> str | None:
    """Deliver the report; return why it was not delivered, or ``None``."""
    try:
        channel.publish(context, files)
    except PublishError as error:
        reason = as_data(str(error), REASON_LIMIT)
        services.log.error("%s: the report was not delivered, the next run tries again: %s", target.name, reason)
        return reason
    except Exception:
        services.log.exception("%s: the report was not delivered; the next run tries again", target.name)
        return "unexpected error; see the log"
    return None


def _alert(target: Target, result: RunResult, services: Services) -> int:
    """Alert on findings new or back that jump the queue; return how many."""
    fresh = {*result.changes.new, *result.changes.reopened}
    count = sum(1 for tracked in result.ledger.findings if tracked.id in fresh and is_urgent(tracked))
    if count:
        say = Messages(target.report.language, ascii_only=target.report.ascii_only)
        body = say("alert.one") if count == 1 else say("alert.other", count=count)
        try:
            services.notifier.notify(say("alert.title", target=target.name), body)
        except Exception:
            services.log.exception("%s: the alert could not be shown", target.name)
    return count


def describe(outcomes: Sequence[TargetRun]) -> list[str]:
    """One line per target, for the console."""
    lines = []
    for item in outcomes:
        if item.outcome is not Outcome.DONE:
            lines.append(f"{item.target}: {item.outcome.value}, {item.reason}")
            continue
        parts = [f"{item.new} new", f"{item.fixed} fixed", f"{item.urgent} urgent"]
        if item.failed_checks:
            parts.append(f"failed checks: {', '.join(item.failed_checks)}")
        parts.append("published" if item.published else "NOT published")
        lines.append(f"{item.target}: done ({item.reason}), {', '.join(parts)}")
        lines += [f"  {note}" for note in item.notes]
    return lines
