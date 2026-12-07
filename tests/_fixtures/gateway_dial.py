"""Dial a gateway runtime's API from a test, whichever listener it advertises.

The terminal build's runtime advertises ``http+unix://<quoted socket path>`` (an owner-only Unix
socket); a listener started directly on a port advertises ``http://127.0.0.1:<port>``.
"""

from __future__ import annotations

from urllib.parse import unquote

import httpx

_UNIX = "http+unix://"


def _unix_path(api_origin: str) -> str | None:
    return unquote(api_origin[len(_UNIX):]) if api_origin.startswith(_UNIX) else None


def http_client(api_origin: str, **kwargs) -> httpx.Client:
    """An ``httpx.Client`` whose relative URLs reach the API at *api_origin*."""
    path = _unix_path(api_origin)
    if path is None:
        return httpx.Client(base_url=api_origin, **kwargs)
    return httpx.Client(base_url="http://localhost", transport=httpx.HTTPTransport(uds=path), **kwargs)


def async_http_client(api_origin: str, **kwargs) -> httpx.AsyncClient:
    """The ``httpx.AsyncClient`` twin of :func:`http_client`."""
    path = _unix_path(api_origin)
    if path is None:
        return httpx.AsyncClient(base_url=api_origin, **kwargs)
    return httpx.AsyncClient(base_url="http://localhost", transport=httpx.AsyncHTTPTransport(uds=path), **kwargs)


def ws_url(api_origin: str) -> str:
    """The WebSocket origin for *api_origin*; dial it with ``hermes_cli.gateway_client.ws_connect``."""
    if api_origin.startswith(_UNIX):
        return "ws+unix://" + api_origin[len(_UNIX):]
    return api_origin.replace("https:", "wss:").replace("http:", "ws:")
