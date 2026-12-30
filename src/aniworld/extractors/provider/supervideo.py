"""Supervideo (superplayer.ws) extractor.

Supervideo runs the same JWPlayer platform as Dropload (dr0pstream.com),
so the implementation lives in ``dropload.py`` and is re-exported here to
keep the provider-name module convention (health check, dispatch).
"""

from .dropload import get_direct_link_from_supervideo

__all__ = ["get_direct_link_from_supervideo"]
