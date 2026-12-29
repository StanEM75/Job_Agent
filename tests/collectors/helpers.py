"""Shared fictional job API responses and criteria."""

from datetime import date

import httpx

from src.jobs_postings_collection.base import make_client
from tools.search.criteria import Criteria

TODAY = date(2026, 12, 11)


def criteria(**kw):
    base = dict(roles=["Data Scientist"], seniority="senior", locations=["Lyon"])
    return Criteria(**{**base, **kw})


def adzuna_result(i, created="2026-12-05T08:00:00Z", title="Data Scientist", company="Acme"):
    return {"id": str(i), "title": title, "description": "d", "created": created,
            "redirect_url": f"https://adzuna.fr/{i}", "company": {"display_name": company},
            "location": {"display_name": "Lyon"}}


def router(adzuna=None, ft_token=None, ft_search=None):
    def handler(request):
        host = request.url.host
        if "adzuna" in host:
            return adzuna(request) if adzuna else httpx.Response(200, json={"results": []})
        if "entreprise.francetravail" in host:
            return ft_token(request) if ft_token else httpx.Response(200, json={"access_token": "T"})
        if "geo.api" in host:
            return httpx.Response(200, json=[{"code": "69123"}])
        if "francetravail.io" in host:
            return ft_search(request) if ft_search else httpx.Response(200, json={"resultats": []})
        return httpx.Response(404)

    return make_client(transport=httpx.MockTransport(handler))


EXTRA = {"france_travail": dict(client_id="c", client_secret="s", sleep=lambda _s: None),
         "adzuna": dict(app_id="i", app_key="k", sleep=lambda _s: None)}
