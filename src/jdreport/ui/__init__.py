"""Local UI (M3) — not started. No code lives here yet, on purpose.

Constraints already fixed by the design (HANDOFF §8, §12.3):

* Binds ``127.0.0.1`` only, never ``0.0.0.0``; no outbound network from the app.
* Five screens: slot-based file selection → field mapping + dimensions → health check
  (actions pre-selected from the engine's suggestions) → run → results in a same-origin
  iframe of the generated report.
* The UI never re-implements a metric: it calls the same CLI pipeline in-process, and
  the result screen shows the bundle that was actually written.
* A password prompt lives in memory only and is never persisted in the profile.
"""

from __future__ import annotations

__all__: list[str] = []
