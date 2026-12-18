"""Add-ons used by the tests: good ones and every way one can be broken."""

from tychoscope.core.findings import Category, Finding, Severity
from tychoscope.core.ledger import Signals


class SampleCheck:
    tychoscope_api = 1

    def run(self, context):
        return [
            Finding(
                rule="sample",
                fingerprint="one",
                category=Category.ARCHITECTURE,
                severity=Severity.LOW,
                path="app.py",
                line=1,
                message=f"seen in {context.target.name}",
            )
        ]


class SampleChannel:
    tychoscope_api = 1

    def answers(self, context):
        return Signals()

    def publish(self, context, files):
        self.published = dict(files)


class NewerCheck(SampleCheck):
    tychoscope_api = 2


class CheckWithoutVersion:
    def run(self, context):
        return []


class CheckWithTextVersion(SampleCheck):
    tychoscope_api = "1"


class ChannelThatCannotPublish:
    tychoscope_api = 1

    def answers(self, context):
        return Signals()


def failing_factory():
    raise RuntimeError("cannot start")


NOT_CALLABLE = 42
