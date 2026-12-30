"""Клиенты с одинаковой проверкой сертификатов могут разделять хранилище корней."""

from __future__ import annotations

import ssl
import threading

_lock = threading.Lock()
_contexts: dict[tuple[tuple[str, ...], bool, bool], ssl.SSLContext] = {}


def client_context(alpn: tuple[str, ...] = (), *, include_certifi: bool = False, verify: bool = True) -> ssl.SSLContext:
    """Настройки задаются до первого соединения. Полученный контекст менять нельзя."""
    key = (alpn, include_certifi, verify)
    with _lock:
        context = _contexts.get(key)
        if context is None:
            if verify:
                context = ssl.create_default_context()
            else:
                # Только существующие пробы со снятой проверкой имени. Их контекст всегда отдельный.
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
            if include_certifi:
                try:
                    import certifi

                    context.load_verify_locations(certifi.where())
                except (ImportError, OSError):
                    # В переносной сборке могут быть доступны только системные корни.
                    pass
            if alpn:
                context.set_alpn_protocols(list(alpn))
            _contexts[key] = context
        return context


__all__ = ["client_context"]
