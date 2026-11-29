"""The repository's red lines are checked by a test, not by good intentions.

No CI runs on push yet, so ``tools/check_repo.py`` is wired into the suite.  When CI
arrives it can call the same script.
"""

from __future__ import annotations

import check_repo


def test_no_data_files_no_large_blobs_no_pii() -> None:
    problems = check_repo.run()
    assert problems == [], "\n".join(problems)


def test_the_checker_actually_reads_files() -> None:
    assert len(check_repo.tracked_files()) > 20
