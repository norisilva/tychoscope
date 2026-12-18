# Tychoscope

*[Leia em português](README.pt-BR.md)*

> Tycho Brahe watched the sky every night, with a rigour no one had before, and wrote everything down. Decades of those records let Kepler find the laws of planetary motion. Tychoscope does the same for code: it observes your repositories every night, keeps the record, and turns drift into findings your team can act on.

**Status:** proof of concept, in progress. Nothing here is ready for use yet.

## What it does

Tychoscope runs on your own machine, on a schedule, against one or more Python repositories. For each one it:

1. takes a temporary copy of the branch you choose, by URL or local folder;
2. checks it without running it:
   - architecture contracts written as rules over the import graph;
   - code security;
3. compares the result with the previous run, so inherited issues become a baseline and only what gets worse is raised;
4. publishes a report that your team reads and answers.

No CI, no server, no paid service by default: git is the default channel between Tychoscope and the team.

## The findings loop

The team can be people, AI agents or both: the loop is the same. Every finding has a stable id, `TYC-` and four or more digits, that does not change when the code moves around. Through the default git channel, the team answers in its own repository, and Tychoscope reads the answers on the next run:

| The team writes | Tychoscope marks the finding as |
|---|---|
| The id in a commit message or in any text file of the branch, such as a story | received |
| `tychoscope: accept TYC-NNNN until YYYY-MM-DD because <reason>`, on a line of a text file of the branch | accepted, until that date |
| A fix | fixed, confirmed by the code itself, not by anyone's word |

A finding that comes back is marked reopened, and only an answer written after the fix makes it received again. An acceptance counts only in a file, where the owner can see it and remove it. When it ends, the finding goes back to open, unless the team also named the id somewhere else. An acceptance with no valid date or no reason does not count, and the report says why; its line does not count as received either. To explain the marker in your own documents, write `TYC-NNNN`, as above, which names no finding.

Tychoscope never tells anyone to run anything: it informs, and the team decides.

## The report

Each run leaves two files for the team:

- `report.md`: what jumps the queue, what changed, the state of every finding and for how long, the acceptances with their end, the answers that did not count, and a few inherited findings worth fixing next.
- `ledger.json`: the whole history, in a versioned format.

The report is in English by default. Each target can choose otherwise in its configuration:

```toml
[targets.my-app.report]
language = "pt_BR"   # "en" or "pt_BR"
ascii_only = true    # no accents, for tools that mangle them
suggestions = 3      # inherited findings to suggest
```

When a check fails, its findings are not taken as fixed, and the report names it. Why it failed stays in the log of the run, because an error can quote the code.

## Running it

The targets live in one TOML file, best kept in a private repository of its own:

```toml
schema = 1

[targets.my-app]
source = "git@github.com:me/my-app.git"   # a URL or a local folder
branch = "main"
checks = ["contracts", "bandit"]
channel = "git"                           # optional: git is the default

[targets.my-app.settings.git]             # optional: where the report goes
repository = "git@github.com:me/tychoscope-reports.git"
```

By default the report goes to the branch `tychoscope` of the target itself, a branch with no history in common with the code. With `repository`, it goes to that repository instead, in a folder named after the target. Either way, Tychoscope first asks the destination, with no credentials, whether it opens without signing in, and publishes only on a clear "sign in first". It never publishes to the branch it observes, and never overwrites a branch it did not make.

```bash
tychoscope run --config targets.toml                   # every target, now
tychoscope run --config targets.toml --target my-app   # one target
tychoscope schedule --config targets.toml --at 02:00   # every night
tychoscope unschedule
```

The nightly run is `run --if-changed`: a target with no new commit is skipped, unless its configuration or Tychoscope changed, an acceptance ended, the last run did not finish everything, or a week passed. On Windows the night is a task of the Task Scheduler: if the computer was off, it runs when it is back. When a new finding jumps the queue, Windows shows an alert with the target and how many, nothing more. On Linux and macOS the alert is off and the night is a cron line, for now.

A report that cannot be delivered stops nothing: the next night tries again. Its changes then show only in the state of each finding, not in the list of changes. Only one run of a target happens at a time; a second one is skipped.

Each target's ledger, and the log of every run, are kept on the machine: in `%LOCALAPPDATA%\Tychoscope` on Windows, or the folder given with `--state-dir`. To move to another machine, copy that folder. If it is lost, Tychoscope refuses to replace the published ledger with one started afresh, which would give its ids to other findings: copy the published `ledger.json` into `<state folder>/<target>/ledger.json` and run again. Do not edit the published files: a branch with a commit Tychoscope did not make is refused, and so is a ledger changed by hand. To recover, move the branch back to the last commit Tychoscope made.

The exit code is 0 when every target ran completely or was skipped; 1 when a target, a check or the delivery of a report failed; and 2 for a mistake in the configuration file or the command, such as a check that is not installed. Wrong settings of an add-on are found when it runs: that target gives 1, with the reason on the console.

### Settings of the built-in add-ons

Each add-on reads its own table, `[targets.<name>.settings.<add-on>]`. An unknown key is refused, so a typo never turns a setting off.

```toml
[targets.my-app.settings.bandit]
exclude = ["tests", "docs"]   # folders, relative to the repository
skip = ["B101"]               # bandit test ids
min_confidence = "medium"     # low, medium or high; low by default
honor_nosec = false           # "# nosec" marks are ignored by default

[targets.my-app.settings.contracts]
source_roots = ["src"]        # where module names start, as in a src layout
exclude = ["tests"]

[[targets.my-app.settings.contracts.rules]]
id = "C1"
name = "the core does not import the adapters"
kind = "forbidden"            # modules under "from" must not import anything under "to"
from = ["my_app.core"]        # ["*"] means every module of the repository
except_from = []              # optional
to = ["my_app.adapters"]
severity = "medium"           # low, medium or high; medium by default
absent_ok = []                # names that may not exist yet; any other missing name is a mistake

[[targets.my-app.settings.contracts.rules]]
id = "C2"
name = "the apps do not import each other"
kind = "independent"          # none of the modules may import another of them
modules = ["my_app.web", "my_app.cli"]

[targets.my-app.settings.git]
repository = "git@github.com:me/tychoscope-reports.git"   # optional, as above
branch = "tychoscope"         # the branch the report goes to; "tychoscope" by default
```

A name such as `my_app.core` covers that module and everything under it. A contract that is broken jumps the queue, whatever its severity.

## Add-ons

Checks and channels are add-ons, and the built-in ones plug in the same way as yours.

- **A check** reads the copy of the repository and returns findings.
- **A channel** delivers the report to the team and brings its answers back. Answers are only "received" and "accepted", never commands.

Git is the built-in channel. Others, such as GitHub issues for a team of people or a message queue for an agentic squad, can be added without touching the core.

To write one, make a class and register it as an entry point of your package, in the group `tychoscope.checks` or `tychoscope.channels`:

```toml
[project.entry-points."tychoscope.checks"]
my-check = "my_package.checks:MyCheck"
```

```python
class MyCheck:
    tychoscope_api = 1  # the contract version this add-on was written for

    def run(self, context):
        # context.root is the working copy, read only.
        # context.settings is this add-on's table in the target configuration.
        return []  # a list of tychoscope.core.findings.Finding
```

A channel has `answers(context)`, which returns the team's signals, and `publish(context, files)`, which delivers the report files. The contract is in [`src/tychoscope/addons.py`](src/tychoscope/addons.py). Two add-ons with the same name are refused, so no add-on can silently take the place of another.

## Principles

- **Read only.** It never changes the repository it observes and never runs its code.
- **Direction over perfection.** The first run becomes the baseline, and the baseline only shrinks.
- **Security reports stay private.** A report is never published where anyone can read it without signing in. Secrets are always masked.
- **Text from the observed code is data, never instructions,** for the people and the agents that read the report.
- **It keeps the architecture it asks of others.** Its core never touches the disk, the network, the clock or other processes, and its own tests prove it.

## Roadmap

| Stage | Goal |
|---|---|
| Proof of concept | The findings loop end to end on one real repository: architecture contracts and code security |
| MVP | Many repositories added with one command; dependencies, secrets, hotspots and Python version checks |
| v1 | Tests against the running product: API, web and desktop |
| v2 | Ready for general use on Windows, Linux and macOS, in English and Portuguese |

## Companion project

[Kyberloop](https://github.com/norisilva/kyberloop) is a human-in-the-loop framework for agentic squads, and it speaks the findings loop natively.

## Development

```bash
uv sync
uv run pytest
```

## License

[Apache License 2.0](LICENSE).
