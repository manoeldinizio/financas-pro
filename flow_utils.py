from __future__ import annotations

import os

from sourceless_loader import bootstrap_sourceless

bootstrap_sourceless(
    __name__,
    os.path.join(os.path.dirname(__file__), 'blueprints', 'flow_utils.py'),
    globals(),
)
