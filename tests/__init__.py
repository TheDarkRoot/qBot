"""Test package. State writes are made immediate here, so tests can read state.json right away
(the batching itself is tested with an explicit flush_delay)."""

import core.state

core.state.FLUSH_DELAY_SEC = 0.0
