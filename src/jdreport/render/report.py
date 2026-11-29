"""Self-contained HTML report (Jinja2, one template per locale).

Contract (HANDOFF §7, §8.3)
---------------------------
* Templates: ``report.zh-CN.html.j2`` and ``report.en-US.html.j2`` — two real templates,
  not one template with a dictionary bolted on. A missing key fails the build.
* The output is a single ``.html`` file with inline CSS and base64-embedded PNGs: no
  network requests, no external assets, so it opens from a USB stick (and can be shown
  in the UI's same-origin iframe without a second server).
* Ten sections in the fixed order from §7. Fact sentences and judgement sentences are
  marked differently in the DOM (``<section data-judge>``), so a reader can see which
  claims are measured.
* Every rate renders with its denominator; every right-censored metric renders with the
  "at least" wording and the disclaimer block.
* No JavaScript beyond an optional section-TOC toggle; nothing phones home.

Implemented in M2.
"""

from __future__ import annotations

__all__: list[str] = []
