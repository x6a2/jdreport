"""PNG charts for the report (HANDOFF §6.3, 15 figures).

Contract
--------
* Input is ``facts.json`` — a chart function never touches a DataFrame. If a chart
  needs a number that is not in facts, the fix belongs in ``metrics``, not here (D-02).
* Period colours are fixed: **P1 grey ``#A7B0BE``**, **P2 blue ``#3D6BFF``**; the
  palette is identical across all 15 figures so a reader can compare panels by colour
  alone.
* Every figure is written at a fixed size and DPI with a fixed font (bundled under
  ``assets/fonts``) — no system font fallback, or the committed example bundle would
  change shape on another machine.
* Chinese labels need a CJK font; if the bundled font is missing, the chart raises
  rather than rendering boxes.
* No titles that assert a cause ("promo drove growth"); axis labels state the measure
  and the unit.

Implemented in M2.
"""

from __future__ import annotations

__all__: list[str] = []
