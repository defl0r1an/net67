"""Общие корневые сертификаты для коротких HTTP-запросов, отдельные сеансы для заголовков и cookies."""

from __future__ import annotations

import ssl
import threading

import requests
from requests.adapters import DEFAULT_CA_BUNDLE_PATH, HTTPAdapter
from urllib3.util.ssl_ import ALPN_PROTOCOLS, create_urllib3_context

_lock = threading.Lock()
_contexts: dict[bool, ssl.SSLContext] = {}


def shared_context(verify: bool = True) -> ssl.SSLContext:
    """Готовый контекст для requests: тот же, что строит urllib3, но один. Менять его нельзя."""
    verify = bool(verify)
    with _lock:
        context = _contexts.get(verify)
        if context is None:
            context = create_urllib3_context(cert_reqs=ssl.CERT_REQUIRED if verify else ssl.CERT_NONE)
            if verify:
                context.load_verify_locations(cafile=DEFAULT_CA_BUNDLE_PATH)
                context.check_hostname = True
            context.set_alpn_protocols(ALPN_PROTOCOLS)
            # urllib3 повторяет эту настройку перед каждым соединением; здесь она уже стоит, а менять контекст, пока другой
            # поток начинает соединение, нельзя
            context.set_alpn_protocols = lambda _protocols: None  # type: ignore[method-assign]
            _contexts[verify] = context
        return context


class SharedTlsAdapter(HTTPAdapter):
    """Обычный адаптер requests, который отдаёт соединению готовый контекст."""

    def build_connection_pool_key_attributes(self, request, verify, cert=None):
        host_params, pool_kwargs = super().build_connection_pool_key_attributes(request, verify, cert)
        if host_params.get("scheme") == "https" and isinstance(verify, bool) and cert is None:
            pool_kwargs = {**pool_kwargs, "ssl_context": shared_context(verify)}
        return host_params, pool_kwargs

    def cert_verify(self, conn, url, verify, cert) -> None:
        if (str(url).lower().startswith("https://") and isinstance(verify, bool) and cert is None
                and getattr(conn, "conn_kw", {}).get("ssl_context") is shared_context(verify)):
            # Корневые уже в контексте. Названный здесь файл urllib3 разобрал бы ещё раз.
            conn.cert_reqs = "CERT_REQUIRED" if verify else "CERT_NONE"
            conn.ca_certs = conn.ca_cert_dir = None
            return
        super().cert_verify(conn, url, verify, cert)


def new_session() -> requests.Session:
    session = requests.Session()
    session.mount("https://", SharedTlsAdapter())
    return session


def get(url: str, **kwargs) -> requests.Response:
    """Один запрос без своей сессии (замена ``requests.get``)."""
    with new_session() as session:
        return session.get(url, **kwargs)


__all__ = ["SharedTlsAdapter", "get", "new_session", "shared_context"]
