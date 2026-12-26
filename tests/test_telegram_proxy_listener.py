"""Падение приёма соединений Windows не требует ручного перезапуска прокси."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest


@pytest.mark.parametrize("code", [64, 10053, 10057, 1236])
def test_only_a_transport_disconnecting_is_quiet(code):
    from telegram_proxy import _is_ignorable_asyncio_loop_exception as quiet

    error = OSError(code, "транспорт закрыт")
    assert quiet({"exception": error, "message": "_ProactorBasePipeTransport._call_connection_lost"})
    assert not quiet({"exception": error, "message": "не удалось открыть порт"})
    assert not quiet({"exception": ValueError(), "message": "_ProactorBasePipeTransport._call_connection_lost"})


def test_failed_accept_restores_only_the_existing_local_port():
    from telegram_proxy import _install_loop_exception_handler
    from telegram_proxy.wss_proxy import TelegramWSProxy

    async def scenario():
        logs = []
        proxy = TelegramWSProxy(port=0, host="127.0.0.1", on_log=logs.append, pool_size=0)
        await proxy.start()
        try:
            server = proxy._servers[0]
            host, port = server.sockets[0].getsockname()
            proxy._port = port
            loop = asyncio.get_running_loop()
            restorations = []
            _install_loop_exception_handler(
                loop, on_log=logs.append,
                on_failed_accept=lambda: restorations.append(loop.create_task(proxy.reopen_listener())),
            )
            # Windows вызывает обработчик до закрытия сокета. Повторное
            # сообщение о той же ошибке не должно запускать второй сервер.
            for _ in range(2):
                loop.call_exception_handler({"message": "Accept failed on a socket", "exception": OSError(64, "обрыв")})
            server.close()
            results = await asyncio.wait_for(asyncio.gather(*restorations), timeout=5)
            assert sorted(results) == [False, True]
            assert proxy._servers[0].sockets[0].getsockname() == (host, port)
            _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=2)
            writer.close()
            await writer.wait_closed()
            assert not await proxy.reopen_listener()
        finally:
            await proxy.stop()
        assert not await proxy.reopen_listener() and not proxy._servers

    asyncio.run(scenario())


def test_stop_cancels_listener_recovery():
    from telegram_proxy.wss_proxy import TelegramWSProxy

    async def scenario():
        proxy = TelegramWSProxy(port=0, host="127.0.0.1", pool_size=0)
        await proxy.start()
        server = proxy._servers[0]
        server.close()
        waiting = asyncio.Event()

        async def unavailable(*args, **kwargs):
            waiting.set()
            raise OSError("порт занят")

        with patch("asyncio.start_server", unavailable):
            proxy.spawn_background(proxy.reopen_listener())
            await asyncio.wait_for(waiting.wait(), timeout=2)
            await asyncio.wait_for(proxy.stop(), timeout=2)
        assert not proxy._tasks and not proxy._servers and not proxy.is_running

    asyncio.run(scenario())
