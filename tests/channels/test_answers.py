"""Reading the team's answers out of text: ids, acceptances and what is ignored.

Everything here is pure: lines and commit messages come in as values.
"""

from datetime import date

import pytest

from tychoscope.channels.answers import CommitMessage, WrittenLine, read_answers
from tychoscope.text import as_data
from tychoscope.core.ledger import Acceptance, AnswerProblem, IgnoredAnswer, Signals

MONDAY = date(2026, 12, 14)
TUESDAY = date(2026, 12, 15)
FRIDAY = date(2026, 12, 18)


def line(text, *, path="docs/story.md", number=1, written_on=MONDAY):
    return WrittenLine(path=path, number=number, text=text, written_on=written_on)


def message(text, *, commit="abc1234", written_on=MONDAY):
    return CommitMessage(commit=commit, text=text, written_on=written_on)


def answers(lines=(), messages=(), today=FRIDAY):
    return read_answers(lines, messages, today)


# Received


def test_nothing_written_gives_no_answers():
    assert answers() == Signals()


def test_an_id_in_a_commit_message_is_received_on_the_commit_date():
    signals = answers(messages=[message("Guard the shell call\n\nFixes TYC-0042.", written_on=TUESDAY)])
    assert signals.acknowledged == {"TYC-0042": TUESDAY}


def test_an_id_in_a_file_is_received_on_the_date_the_line_was_written():
    signals = answers(lines=[line("- [ ] TYC-0007: remove the shell call", written_on=MONDAY)])
    assert signals.acknowledged == {"TYC-0007": MONDAY}


def test_every_id_on_a_line_is_received():
    signals = answers(lines=[line("TYC-0001, TYC-0002 and TYC-0003 share a cause")])
    assert set(signals.acknowledged) == {"TYC-0001", "TYC-0002", "TYC-0003"}


def test_the_latest_mention_gives_the_date():
    # After a regression only an answer written after the fix counts, so
    # the freshest mention must reach the ledger.
    signals = answers(
        lines=[line("TYC-0042", written_on=MONDAY)],
        messages=[message("again TYC-0042", written_on=FRIDAY), message("TYC-0042", written_on=TUESDAY)],
    )
    assert signals.acknowledged == {"TYC-0042": FRIDAY}


@pytest.mark.parametrize(
    "text",
    ["XTYC-0042", "TYC-042", "TYC-0042a", "tyc-0042", "TYC_0042", "TYC-NNNN"],
)
def test_only_a_whole_id_counts(text):
    assert answers(lines=[line(text)]).acknowledged == {}


@pytest.mark.parametrize("text", ["TYC-" + "4" * 5000, "TYC-" + "1" * 10, "TYC-\u0660\u0660\u0664\u0662"])
def test_ids_too_long_or_in_other_digits_are_not_ids(text):
    # A huge number would also crash the conversion to int.
    signals = answers(lines=[line(text)], messages=[message(text)])
    assert signals == Signals()


def test_a_date_after_the_run_is_not_trusted():
    # A commit dated in the future would answer every regression to come.
    signals = answers(
        lines=[line("TYC-0001", written_on=date(2099, 1, 1))],
        messages=[message("TYC-0002", written_on=date(2099, 1, 1))],
        today=FRIDAY,
    )
    assert signals.acknowledged == {}


def test_a_date_on_the_day_of_the_run_is_trusted():
    assert answers(lines=[line("TYC-0001", written_on=FRIDAY)], today=FRIDAY).acknowledged == {"TYC-0001": FRIDAY}


def test_ids_with_extra_leading_zeros_are_the_same_id():
    assert answers(lines=[line("TYC-00042")]).acknowledged == {"TYC-0042": MONDAY}


def test_ids_beyond_four_digits_are_read_whole():
    assert answers(lines=[line("TYC-12345")]).acknowledged == {"TYC-12345": MONDAY}


def test_a_line_of_unknown_date_is_not_received():
    # It may predate the fix of a regression, so it cannot answer one.
    assert answers(lines=[line("TYC-0042", written_on=None)]).acknowledged == {}


# Accepted


def test_an_acceptance_line_in_a_file_accepts():
    signals = answers(lines=[line("tychoscope: accept TYC-0042 until 2027-03-01 because the vendor ships a fix in March")])
    assert signals.acceptances == {
        "TYC-0042": Acceptance(until=date(2027, 3, 1), reason="the vendor ships a fix in March")
    }
    assert signals.ignored == ()


def test_an_acceptance_may_sit_inside_a_comment_or_a_list():
    signals = answers(
        lines=[
            line("# tychoscope: accept TYC-0001 until 2027-01-31 because test fixture", number=3),
            line("- tychoscope: accept TYC-0002 until 2027-01-31 because legacy", number=4),
        ]
    )
    assert set(signals.acceptances) == {"TYC-0001", "TYC-0002"}


def test_an_acceptance_line_is_not_also_a_received():
    # An acceptance that ends sends the finding back to open, not to
    # received: only a separate mention says the team is on it.
    signals = answers(lines=[line("tychoscope: accept TYC-0042 until 2027-03-01 because see TYC-0043")])
    assert signals.acknowledged == {}


def test_an_ended_acceptance_still_reaches_the_ledger_which_decides():
    signals = answers(lines=[line("tychoscope: accept TYC-0042 until 2026-01-01 because old")])
    assert signals.acceptances["TYC-0042"].until == date(2026, 1, 1)


def test_a_line_of_unknown_date_still_accepts():
    signals = answers(lines=[line("tychoscope: accept TYC-0042 until 2027-03-01 because old", written_on=None)])
    assert set(signals.acceptances) == {"TYC-0042"}


# Ignored, and why


def ignored(text, **where):
    return answers(lines=[line(text, **where)]).ignored


def test_a_date_that_is_not_a_real_day_is_ignored_and_said():
    assert ignored("tychoscope: accept TYC-0042 until 2027-02-30 because x", path="a.md", number=9) == (
        IgnoredAnswer(place="a.md", line=9, finding_id="TYC-0042", problem=AnswerProblem.BAD_DATE),
    )


@pytest.mark.parametrize("until", ["next-week", "01/03/2027", "2027-3-1", "20270301"])
def test_a_date_in_another_form_is_ignored_and_said(until):
    [answer] = ignored(f"tychoscope: accept TYC-0042 until {until} because x")
    assert answer.problem is AnswerProblem.BAD_DATE


@pytest.mark.parametrize(
    "text",
    [
        "tychoscope: accept TYC-0042 until 2027-03-01",
        "tychoscope: accept TYC-0042 until 2027-03-01 because",
        "tychoscope: accept TYC-0042 until 2027-03-01 because   \t",
    ],
)
def test_an_acceptance_without_a_reason_is_ignored_and_said(text):
    signals = answers(lines=[line(text)])
    assert signals.acceptances == {}
    assert [answer.problem for answer in signals.ignored] == [AnswerProblem.NO_REASON]


@pytest.mark.parametrize(
    "text",
    [
        "tychoscope: accept TYC-0042 because it is fine",
        "tychoscope: accept TYC-0042",
        "tychoscope: accept until 2027-03-01 because TYC-0042 is fine",
    ],
)
def test_a_malformed_acceptance_naming_an_id_is_ignored_and_said(text):
    signals = answers(lines=[line(text)])
    assert signals.acceptances == {}
    assert signals.acknowledged == {}
    assert [(answer.finding_id, answer.problem) for answer in signals.ignored] == [
        ("TYC-0042", AnswerProblem.BAD_FORMAT)
    ]


@pytest.mark.parametrize(
    "text",
    ["Tychoscope: Accept TYC-0042 until 2027-03-01 because x", "TYCHOSCOPE: ACCEPT TYC-0042 UNTIL 2027-03-01 BECAUSE x"],
)
def test_a_marker_in_other_letter_case_is_ignored_and_said(text):
    signals = answers(lines=[line(text)])
    assert signals.acceptances == {}
    assert signals.acknowledged == {}
    assert [answer.problem for answer in signals.ignored] == [AnswerProblem.BAD_FORMAT]


def test_the_protocol_written_as_an_example_is_left_alone():
    # Documentation that explains the marker names no real id.
    signals = answers(lines=[line("Write `tychoscope: accept TYC-NNNN until AAAA-MM-DD because <reason>`")])
    assert signals == Signals()


def test_an_acceptance_in_a_commit_message_is_ignored_and_said():
    # Acceptances live in files, where the owner can see and undo them.
    signals = answers(
        messages=[message("Skip it\n\ntychoscope: accept TYC-0042 until 2027-03-01 because x", commit="abc1234")]
    )
    assert signals.acceptances == {}
    assert signals.acknowledged == {}
    assert signals.ignored == (
        IgnoredAnswer(place="abc1234", line=3, finding_id="TYC-0042", problem=AnswerProblem.IN_COMMIT_MESSAGE),
    )


def test_lines_of_a_commit_message_are_counted_as_git_counts_them():
    text = "Subject\fwith a form feed\n\ntychoscope: accept TYC-0042 until 2027-03-01 because x"
    [answer] = answers(messages=[message(text)]).ignored
    assert answer.line == 3


def test_two_acceptances_of_one_finding_keep_the_earliest_end_and_say_so():
    signals = answers(
        lines=[
            line("tychoscope: accept TYC-0042 until 2027-06-01 because later", path="a.md", number=1),
            line("tychoscope: accept TYC-0042 until 2027-03-01 because sooner", path="b.md", number=5),
        ]
    )
    assert signals.acceptances["TYC-0042"] == Acceptance(until=date(2027, 3, 1), reason="sooner")
    assert signals.ignored == (
        IgnoredAnswer(place="a.md", line=1, finding_id="TYC-0042", problem=AnswerProblem.DUPLICATE),
    )


def test_ignored_answers_come_in_a_stable_order():
    signals = answers(
        lines=[
            line("tychoscope: accept TYC-0002 until x because y", path="b.md", number=2),
            line("tychoscope: accept TYC-0001 until x because y", path="b.md", number=1),
            line("tychoscope: accept TYC-0003 until x because y", path="a.md", number=7),
        ]
    )
    assert [(answer.place, answer.line) for answer in signals.ignored] == [("a.md", 7), ("b.md", 1), ("b.md", 2)]


# Text from the target is data


def test_a_reason_loses_control_and_direction_characters():
    reason = "fine\x1b[31m red‮ txet​ here\x00"
    signals = answers(lines=[line(f"tychoscope: accept TYC-0042 until 2027-03-01 because {reason}")])
    assert signals.acceptances["TYC-0042"].reason == "fine[31m red txet here"


def test_a_long_reason_is_cut():
    signals = answers(lines=[line("tychoscope: accept TYC-0042 until 2027-03-01 because " + "x" * 5000)])
    reason = signals.acceptances["TYC-0042"].reason
    assert len(reason) <= 200
    assert reason.endswith("...")


def test_a_reason_of_only_hidden_characters_is_no_reason():
    [answer] = ignored("tychoscope: accept TYC-0042 until 2027-03-01 because ​‮\x07")
    assert answer.problem is AnswerProblem.NO_REASON


def test_as_data_keeps_ordinary_text_in_any_language():
    assert as_data("  aguardando a correção   do fornecedor, 修复 ", 200) == "aguardando a correção do fornecedor, 修复"
