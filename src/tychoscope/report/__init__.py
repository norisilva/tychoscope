"""The files a run leaves for the team: the report and the ledger.

``report.md`` is for reading, in the language of the target. ``ledger.json``
is the versioned history the next run starts from; with ``ascii_only`` it
escapes what is not ASCII, so it stays exact.
"""

from __future__ import annotations

import json

from ..config import ReportSettings
from ..core.document import ledger_to_document
from .markdown import render_markdown
from .summary import RunSummary

REPORT_FILE = "report.md"
LEDGER_FILE = "ledger.json"

__all__ = ["LEDGER_FILE", "REPORT_FILE", "RunSummary", "render_markdown", "report_files"]


def report_files(summary: RunSummary, settings: ReportSettings) -> dict[str, str]:
    ledger = json.dumps(ledger_to_document(summary.result.ledger), indent=2, ensure_ascii=settings.ascii_only)
    return {REPORT_FILE: render_markdown(summary, settings), LEDGER_FILE: ledger + "\n"}
