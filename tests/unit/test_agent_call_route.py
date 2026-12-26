"""0.45.1: a route called directly by an agent tool gets the real defaults for the parameters the tool leaves out (was: 'Query' object has no attribute 'strip')."""
from fastapi import Query

from app.services.agent.tools.base import call_route


def _route(q: str | None = None, host: str | None = Query(None), page: int = Query(1, ge=1), view: str = Query("all")):
    return q, host, page, view


def test_omitted_query_params_get_their_defaults():
    assert call_route(_route, q="x") == ("x", None, 1, "all")
    assert call_route(_route, host="a.com", page=3) == (None, "a.com", 3, "all")
