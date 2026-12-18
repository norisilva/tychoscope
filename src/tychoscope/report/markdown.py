"""The report in Markdown, the file the team reads after each run.

Text that comes from the observed repository, such as paths, messages and
reasons, only ever appears inside code spans: there Markdown and HTML stay
plain text, so it can neither format the report nor pass for part of it.
The report also says, at the top, that such text is data.

Without accents, the quoted text is made ASCII before its code span is
built, since turning ``｀`` into a backtick afterwards would open the span.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date

from ..config import ReportSettings
from ..core.findings import Severity, check_of
from ..core.ledger import Ledger, RunChanges, Status, TrackedFinding
from ..core.priority import needs_attention
from ..text import as_data, to_ascii
from .catalog import Messages
from .summary import RunSummary

QUOTE_LIMIT = 200
COMMIT_LENGTH = 12
BACKTICKS = re.compile(r"`+")

SCOREBOARD_STATUSES = (Status.OPEN, Status.REOPENED, Status.RECEIVED, Status.ACCEPTED)
SEVERITIES = (Severity.HIGH, Severity.MEDIUM, Severity.LOW)
LISTED_CHANGES = ("new", "reopened", "worse", "better", "fixed", "received", "accepted", "acceptance_ended")


def render_markdown(summary: RunSummary, settings: ReportSettings) -> str:
    say = Messages(settings.language, ascii_only=settings.ascii_only)
    quote = _Quoter(ascii_only=settings.ascii_only)
    blocks = [
        _header(summary, say),
        _scoreboard(summary, say),
        _urgent(summary, say, quote),
        _changes(summary.result.changes, say),
        _unchecked(summary, say),
        _accepted(summary, say, quote),
        _ignored(summary, say, quote),
        _suggested(summary, say, quote),
        _still_there(summary, say, quote),
        _how_to_answer(say),
    ]
    return "\n\n".join(block for block in blocks if block) + "\n"


class _Quoter:
    def __init__(self, *, ascii_only: bool) -> None:
        self._ascii_only = ascii_only

    def __call__(self, text: str, *, in_table: bool = False) -> str:
        return code(to_ascii(text) if self._ascii_only else text, in_table=in_table)


def code(text: str, *, in_table: bool = False) -> str:
    """Quote text from the repository as a code span, whatever it holds."""
    content = as_data(text, QUOTE_LIMIT)
    if not content:
        return "-"
    longest = max((len(run) for run in BACKTICKS.findall(content)), default=0)
    fence = "`" * (longest + 1)
    if longest:
        content = f" {content} "
    if in_table:
        content = content.replace("|", "\\|")
    return f"{fence}{content}{fence}"


def _header(summary: RunSummary, say: Messages) -> str:
    return "\n\n".join(
        [
            f"# {say('title', target=summary.target)}",
            say("run", day=summary.day.isoformat(), commit=summary.head[:COMMIT_LENGTH]),
            f"> {say('data_warning')}",
        ]
    )


def _scoreboard(summary: RunSummary, say: Messages) -> str:
    now, before = summary.result.ledger, summary.previous
    has_before = before.last_run is not None
    rows = [
        (say(f"status.{status.value}"), _count(now, status), _count(before, status))
        for status in SCOREBOARD_STATUSES
    ]
    rows.append((say("still_there_total"), len(_still(now)), len(_still(before))))
    rows += [
        (say(f"severity.{severity.name.lower()}"), _by_severity(now, severity), _by_severity(before, severity))
        for severity in SEVERITIES
    ]
    rows.append((say("urgent"), len(needs_attention(now)), len(needs_attention(before))))
    lines = [f"## {say('scoreboard')}", "", f"| | {say('now')} | {say('previous')} |", "|---|---:|---:|"]
    lines += [f"| {label} | {count} | {previous if has_before else '-'} |" for label, count, previous in rows]
    return "\n".join(lines)


def _urgent(summary: RunSummary, say: Messages, quote: _Quoter) -> str:
    waiting = needs_attention(summary.result.ledger)
    items = [
        say(
            "urgent_item",
            id=tracked.id,
            kind=_kind(tracked, say),
            where=_where(tracked, say, quote),
            days=say.days(_days(tracked.since, summary.day)),
            message=quote(tracked.message),
        )
        for tracked in waiting
    ]
    return _section(say("urgent"), items, intro=say("urgent_intro"))


def _changes(changes: RunChanges, say: Messages) -> str:
    lines = []
    if changes.baseline:
        lines.append(f"- {say('change.baseline', count=len(changes.baseline))}")
    lines += [
        f"- {say(f'change.{name}')}: {', '.join(getattr(changes, name))}"
        for name in LISTED_CHANGES
        if getattr(changes, name)
    ]
    body = "\n".join(lines) if lines else say("no_changes")
    if changes.new and changes.fixed:
        body += f"\n\n{say('renames')}"
    return f"## {say('changes')}\n\n{body}"


def _unchecked(summary: RunSummary, say: Messages) -> str:
    """Name the checks that failed, never why: an error may quote the code."""
    kept = [tracked for tracked in summary.result.ledger.findings if tracked.id in summary.result.changes.unchecked]
    items = []
    for check in sorted(summary.failed_checks):
        item = say("unchecked_item", check=f"`{check}`")
        ids = [tracked.id for tracked in kept if check_of(tracked.rule) == check]
        if ids:
            item += " " + say("unchecked_kept", ids=", ".join(ids))
        items.append(item)
    return _section(say("unchecked"), items)


def _accepted(summary: RunSummary, say: Messages, quote: _Quoter) -> str:
    accepted = sorted(
        (tracked.acceptance.until, tracked.number, tracked.id, tracked.acceptance)
        for tracked in summary.result.ledger.findings
        if tracked.acceptance is not None
    )
    items = [
        say(
            "accepted_item",
            id=finding_id,
            until=until.isoformat(),
            days=say.days(_days(summary.day, until) + 1),  # the last day counts
            reason=quote(acceptance.reason),
        )
        for until, _, finding_id, acceptance in accepted
    ]
    return _section(say("accepted"), items)


def _ignored(summary: RunSummary, say: Messages, quote: _Quoter) -> str:
    items = [
        say(
            "ignored_item",
            place=quote(answer.place),
            line=answer.line,
            id=answer.finding_id,
            problem=say(f"problem.{answer.problem.value}"),
        )
        for answer in summary.signals.ignored
    ]
    return _section(say("ignored"), items)


def _suggested(summary: RunSummary, say: Messages, quote: _Quoter) -> str:
    items = [
        say(
            "suggested_item",
            id=tracked.id,
            kind=_kind(tracked, say),
            where=_where(tracked, say, quote),
            message=quote(tracked.message),
        )
        for tracked in summary.suggestions
    ]
    return _section(say("suggested"), items, intro=say("suggested_intro"))


def _still_there(summary: RunSummary, say: Messages, quote: _Quoter) -> str:
    findings = sorted(_still(summary.result.ledger), key=lambda tracked: tracked.number)
    if not findings:
        return ""
    columns = ("id", "status", "days", "severity", "category", "where", "what")
    lines = [
        f"## {say('still_there')}",
        "",
        "| " + " | ".join(say(f"column.{column}") for column in columns) + " |",
        "|---|---|---:|---|---|---|---|",
    ]
    for tracked in findings:
        status = say(f"status.{tracked.status.value}").lower()
        if tracked.baseline:
            status += f", {say('inherited')}"
        cells = (
            tracked.id,
            status,
            str(_days(tracked.since, summary.day)),
            say(f"severity.{tracked.severity.name.lower()}").lower(),
            say(f"category.{tracked.category.value}"),
            quote(f"{tracked.path}:{tracked.line}", in_table=True),
            quote(tracked.message, in_table=True),
        )
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def _how_to_answer(say: Messages) -> str:
    items = [say("answer.received"), say("answer.accepted"), say("answer.fixed")]
    return _section(say("answer"), items)


def _section(title: str, items: Iterable[str], *, intro: str = "") -> str:
    """A titled list, or nothing when there are no items."""
    items = list(items)
    if not items:
        return ""
    head = f"## {title}\n\n" + (f"{intro}\n\n" if intro else "")
    return head + "\n".join(f"- {item}" for item in items)


def _kind(tracked: TrackedFinding, say: Messages) -> str:
    return say(
        "kind",
        severity=say(f"severity.{tracked.severity.name.lower()}").lower(),
        category=say(f"category.{tracked.category.value}"),
    )


def _where(tracked: TrackedFinding, say: Messages, quote: _Quoter) -> str:
    return say("where", path=quote(tracked.path), line=tracked.line)


def _days(start: date, end: date) -> int:
    return (end - start).days


def _still(ledger: Ledger) -> list[TrackedFinding]:
    return [tracked for tracked in ledger.findings if tracked.status is not Status.FIXED]


def _count(ledger: Ledger, status: Status) -> int:
    return sum(1 for tracked in ledger.findings if tracked.status is status)


def _by_severity(ledger: Ledger, severity: Severity) -> int:
    return sum(1 for tracked in _still(ledger) if tracked.severity is severity)
