"""Errors whose wording is safe to show anywhere, including to Claude.

Any other exception may quote the document (a library can put the text it
choked on in its message), so only its type is ever reported or logged.
"""

import os
import traceback


class SafeError(ValueError):
    """The message was written here and holds no file name, path or document text."""


def describe(e):
    """What to log about an exception: its type and where it happened, never its message."""
    where = traceback.extract_tb(e.__traceback__)[-3:]
    return type(e).__name__ + "".join(f" < {os.path.basename(f.filename)}:{f.lineno}" for f in reversed(where))
