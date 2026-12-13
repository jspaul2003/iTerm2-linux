"""Open Quickly search, following iTermMinimumSubsequenceMatcher and
OpenQuicklyMatchScore in the macOS target.
"""

import re
import shutil
import subprocess

from .profiles import plain


def score(query, document):
    query = query.casefold()
    document = document.casefold()
    if not query:
        return 1
    if query == document:
        return 1
    if document.startswith(query):
        return 0.9
    if query in document:
        return 0.5
    # Earliest shortest subsequence, penalizing discontiguous runs.
    best_span, best_score = len(document) + 1, 0
    first = document.find(query[0])
    while first >= 0:
        last, gaps = first, 0
        for ch in query[1:]:
            offset = document.find(ch, last + 1)
            if offset < 0:
                return best_score
            gaps += int(offset > last + 1)
            last = offset
        if last - first < best_span:
            best_span = last - first
            best_score = 0.5 / (gaps + (0.5 if first == 0 else 1))
        first = document.find(query[0], first + 1)
    return best_score


def tmux_sessions():
    if not shutil.which("tmux"):
        return []
    try:
        listing = subprocess.run(
            ["tmux", "list-sessions", "-F", "#{session_id}\t#{session_name}"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=1,
            text=True,
            errors="replace",
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    result = []
    for line in listing.stdout.splitlines():
        identifier, sep, name = line.partition("\t")
        if sep and re.fullmatch(r"\$[0-9]+", identifier):
            result.append((identifier, plain(name)))
    return result
