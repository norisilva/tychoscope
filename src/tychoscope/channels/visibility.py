"""Whether a repository opens without signing in.

The question is asked the way git itself would ask anonymously: one HTTP
request for the list of branches, with no credentials. A repository on
this machine, by folder or ``file://``, is private by nature; a network
share is not on this machine and tells nothing.

Only a clear "sign in first" (401 or 403) counts as private. A git answer
counts as public. Anything else, such as 404 from a web server that is not
the git server, a server error, a sign-in page or no network, tells
nothing, and a security report is not published on nothing (RNF6).

A drive letter mapped to a network share looks like a folder of this
machine and counts as private: point the destination at the share itself.

The question goes to the configured address. The user's own git settings,
such as ``url.<base>.insteadOf``, could make git push somewhere else: they
are the user's choice, and outside what Tychoscope can see.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from enum import Enum
from urllib.parse import urlsplit, urlunsplit

from ..config import GitUrl, LocalFolder, SCP_LIKE_URL, Source

PROBE_TIMEOUT_SECONDS = 30
PROBE_PATH = "/info/refs?service=git-upload-pack"
GIT_ADVERTISEMENT = "application/x-git-upload-pack-advertisement"
SIGN_IN_STATUSES = frozenset({401, 403})
LOCAL_HOSTS = frozenset({"", "localhost"})


class Visibility(Enum):
    PUBLIC = "public"
    PRIVATE = "private"
    UNKNOWN = "unknown"


def visibility(source: Source) -> Visibility:
    if isinstance(source, LocalFolder):
        return Visibility.UNKNOWN if _is_network_path(str(source.path)) else Visibility.PRIVATE
    parts = urlsplit(source.url)
    if parts.scheme.lower() == "file":
        on_this_machine = parts.netloc.lower() in LOCAL_HOSTS and not _is_network_path(parts.path)
        return Visibility.PRIVATE if on_this_machine else Visibility.UNKNOWN
    request = urllib.request.Request(probe_url(source), headers={"User-Agent": "tychoscope"})
    try:
        with urllib.request.urlopen(request, timeout=PROBE_TIMEOUT_SECONDS) as response:
            kind = response.headers.get_content_type()
    except urllib.error.HTTPError as error:
        return Visibility.PRIVATE if error.code in SIGN_IN_STATUSES else Visibility.UNKNOWN
    except (urllib.error.URLError, OSError, ValueError):
        return Visibility.UNKNOWN
    return Visibility.PUBLIC if kind == GIT_ADVERTISEMENT else Visibility.UNKNOWN


def _is_network_path(path: str) -> bool:
    return path.startswith(("\\\\", "//"))


def probe_url(source: GitUrl) -> str:
    """The address anyone would ask for the branches, over HTTPS for ssh."""
    scp_like = SCP_LIKE_URL.fullmatch(source.url)
    if scp_like:
        host = scp_like["host"]
        path = "/" + source.url.split(":", 1)[1].lstrip("/")
        base = f"https://{host}{path}"
    else:
        parts = urlsplit(source.url)
        scheme = parts.scheme.lower()
        if scheme == "ssh":
            base = urlunsplit(("https", parts.hostname or "", parts.path, "", ""))
        else:
            base = urlunsplit((scheme, parts.netloc, parts.path, "", ""))
    return base.rstrip("/") + PROBE_PATH
