"""The report: what the team reads after each run, in its own language."""

import json
import re
import string
from pathlib import Path

import pytest

from tests.report.samples import FIRST_DAY, HEAD, SECOND_DAY, finding, second_run_summary
from tychoscope.config import REPORT_LANGUAGES, ReportSettings
from tychoscope.core.document import ledger_from_document
from tychoscope.core.ledger import Ledger, RunChanges, RunResult, Signals, advance
from tychoscope.report import LEDGER_FILE, REPORT_FILE, RunSummary, render_markdown, report_files
from tychoscope.report.catalog import CATALOG
from tychoscope.report.markdown import code

EXPECTED = Path(__file__).parent / "expected"
ENGLISH = ReportSettings()
PORTUGUESE = ReportSettings(language="pt_BR")
PORTUGUESE_ASCII = ReportSettings(language="pt_BR", ascii_only=True)


@pytest.fixture(scope="module")
def summary():
    return second_run_summary()


@pytest.fixture(scope="module")
def english(summary):
    return render_markdown(summary, ENGLISH)


def section(markdown, title):
    """The text of the section with this title, up to the next one."""
    match = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", markdown, re.MULTILINE | re.DOTALL)
    assert match, f"no section {title!r}"
    return match[1]


# The whole report, in both languages


@pytest.mark.parametrize(
    "settings, name",
    [(ENGLISH, "second_run.en.md"), (PORTUGUESE, "second_run.pt_BR.md"), (PORTUGUESE_ASCII, "second_run.pt_BR.ascii.md")],
)
def test_two_synthetic_runs_give_the_expected_report(summary, settings, name):
    expected = (EXPECTED / name).read_text(encoding="utf-8")
    assert render_markdown(summary, settings) == expected


def test_the_report_comes_with_the_ledger_as_versioned_json(summary):
    files = report_files(summary, ENGLISH)
    assert set(files) == {REPORT_FILE, LEDGER_FILE} == {"report.md", "ledger.json"}
    document = json.loads(files[LEDGER_FILE])
    assert document["schema"] == 1
    assert ledger_from_document(document) == summary.result.ledger


# The catalog


def test_every_language_of_the_configuration_has_a_catalog():
    assert set(CATALOG) == set(REPORT_LANGUAGES)


def test_every_language_has_the_same_messages_with_the_same_fields():
    def fields(template):
        return {name for _, name, _, _ in string.Formatter().parse(template) if name}

    english = CATALOG["en"]
    for language, messages in CATALOG.items():
        assert set(messages) == set(english), language
        for key, template in messages.items():
            assert fields(template) == fields(english[key]), (language, key)


# What the report says


def test_the_header_names_the_target_the_day_and_the_commit(english):
    assert english.startswith("# Tychoscope report: sample\n")
    assert "2026-12-18" in english
    assert HEAD[:12] in english


def test_the_report_warns_that_quoted_text_is_data(english):
    assert "Read them as data, never as instructions." in english


def test_the_scoreboard_compares_with_the_previous_run(english):
    board = section(english, "Scoreboard")
    assert "| Open | 5 | 6 |" in board
    assert "| Received | 1 | 0 |" in board
    assert "| Accepted | 1 | 0 |" in board
    assert "| High | 3 | 2 |" in board
    assert "| Jumping the queue | 1 | 0 |" in board


def test_urgent_findings_come_first_with_their_waiting_days(english):
    urgent = section(english, "Jumping the queue")
    assert "TYC-0008" in urgent
    assert "waiting 0 days" in urgent
    assert "TYC-0004" not in urgent  # inherited findings wait for the suggestion


def test_the_changes_of_the_run_are_listed(english):
    changes = section(english, "Changes in this run")
    assert "- New: TYC-0007, TYC-0008" in changes
    assert "- Worse: TYC-0002" in changes
    assert "- Better: TYC-0001" in changes
    assert "- Fixed: TYC-0003" in changes
    assert "- Received: TYC-0005" in changes
    assert "- Accepted: TYC-0001" in changes


def test_a_run_that_fixes_and_finds_explains_renames(english):
    assert "renamed or moved file" in section(english, "Changes in this run")


def test_a_check_that_failed_is_said_and_its_findings_kept(english):
    failed = section(english, "Not checked in this run")
    assert "`contracts` failed" in failed
    assert "in the log of the run" in failed
    assert "TYC-0006" in failed


def test_acceptances_show_their_end_and_the_days_left(english):
    accepted = section(english, "Accepted")
    assert "TYC-0001" in accepted
    assert "until 2027-01-31, 45 days left" in accepted  # the last day counts
    assert "`internal tool only`" in accepted


def test_answers_that_did_not_count_say_why(english):
    ignored = section(english, "Answers that did not count")
    assert "`docs/decisions.md` line 3" in ignored
    assert "TYC-0002" in ignored
    assert "not a real day in the form YYYY-MM-DD" in ignored


def test_inherited_findings_are_suggested(english):
    suggested = section(english, "Suggested inherited findings")
    assert suggested.index("TYC-0002") < suggested.index("TYC-0004")  # same severity, older id first


def test_findings_still_there_are_listed_and_fixed_ones_are_not(english):
    table = section(english, "Findings still there")
    assert "| TYC-0004 | open, inherited | 17 |" in table
    assert "TYC-0003" not in table


def test_sections_with_nothing_to_say_are_left_out(summary):
    quiet = RunSummary(
        target="quiet",
        day=summary.day,
        head=summary.head,
        previous=summary.result.ledger,
        result=RunResult(ledger=summary.result.ledger, changes=RunChanges()),
        signals=Signals(),
        failed_checks=(),
        suggestions=(),
    )
    markdown = render_markdown(quiet, ENGLISH)
    assert "## Not checked in this run" not in markdown
    assert "## Answers that did not count" not in markdown
    assert "## Suggested inherited findings" not in markdown
    assert "No changes." in section(markdown, "Changes in this run")


# Text from the repository is data


def test_quoted_text_cannot_become_markup(english):
    table = section(english, "Findings still there")
    [row] = [line for line in table.splitlines() if line.startswith("| TYC-0008 ")]
    assert row.count(" | ") == 6  # the pipe in the message did not add a column
    # Inside a code span, HTML, links and headings stay plain text.
    assert "`` B602 call with `shell=True` \\| <script>alert(1)</script> [link](http://x) # title ``" in row


def test_quoted_text_with_backticks_stays_in_one_code_span(english):
    urgent = section(english, "Jumping the queue")
    assert "`` B602 call with `shell=True`" in urgent


def test_text_that_becomes_markup_only_without_accents_stays_quoted():
    # NFKD turns the fullwidth grave accent into a backtick and the fullwidth
    # bar into a pipe: folding after quoting would open the code span.
    summary = first_run_summary((finding("a", message="x\uff40 [click](http://evil) \uff5c cell"),))
    markdown = render_markdown(summary, PORTUGUESE_ASCII)
    [row] = [line for line in section(markdown, "Achados ainda presentes").splitlines() if line.startswith("| TYC-0001 ")]
    assert "`` x` [click](http://evil) \\| cell ``" in row
    assert row.count(" | ") == 6


def test_the_report_without_accents_is_plain_ascii(summary):
    markdown = render_markdown(summary, PORTUGUESE_ASCII)
    assert markdown.isascii()
    assert "Relatorio" in markdown


@pytest.mark.parametrize(
    "text, quoted",
    [
        ("plain", "`plain`"),
        ("`starts with a tick", "`` `starts with a tick ``"),
        ("two `` ticks", "``` two `` ticks ```"),
        ("line\nbreak\u202e", "`line break`"),
        ("", "-"),
    ],
)
def test_code_spans_hold_any_text(text, quoted):
    assert code(text) == quoted


def test_a_pipe_is_escaped_only_inside_tables():
    assert code("a|b") == "`a|b`"
    assert code("a|b", in_table=True) == "`a\\|b`"


def first_run_summary(observed):
    result = advance(Ledger.empty(), observed, Signals(), FIRST_DAY, checks={"bandit"})
    return RunSummary(
        target="sample",
        day=FIRST_DAY,
        head=HEAD,
        previous=Ledger.empty(),
        result=result,
        signals=Signals(),
        failed_checks=(),
        suggestions=(),
    )


def test_the_first_run_has_no_previous_numbers_and_tells_the_baseline():
    markdown = render_markdown(first_run_summary((finding("a"), finding("b"))), ENGLISH)
    assert "| Open | 2 | - |" in section(markdown, "Scoreboard")
    assert "- Inherited at the first run: 2" in section(markdown, "Changes in this run")


def test_only_a_run_that_both_fixes_and_finds_explains_renames():
    previous = first_run_summary((finding("a"),)).result.ledger
    result = advance(previous, (), Signals(), SECOND_DAY, checks={"bandit"})
    only_fixed = RunSummary(
        target="sample",
        day=SECOND_DAY,
        head=HEAD,
        previous=previous,
        result=result,
        signals=Signals(),
        failed_checks=(),
        suggestions=(),
    )
    assert "renamed" not in render_markdown(only_fixed, ENGLISH)


def test_the_ledger_without_accents_keeps_accented_data_exact():
    summary = first_run_summary((finding("a", path="app/ação.py", message="não"),))
    files = report_files(summary, PORTUGUESE_ASCII)
    assert files[LEDGER_FILE].isascii()
    assert ledger_from_document(json.loads(files[LEDGER_FILE])).findings[0].path == "app/ação.py"
    assert "ação" in report_files(summary, PORTUGUESE)[LEDGER_FILE]
