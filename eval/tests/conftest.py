"""Point the app at a scratch database before any test module imports it."""

import os
import tempfile

os.environ["DATABASE_URL"] = (
    f"sqlite:///{tempfile.NamedTemporaryFile(suffix='.db', delete=False).name}"
)
