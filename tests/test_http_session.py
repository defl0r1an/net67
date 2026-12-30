from __future__ import annotations

import http.server
import ssl
import threading

import pytest
import requests

from utils import http_session


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(http_session, "_contexts", {})


@pytest.fixture
def server(tmp_path):
    """HTTPS with a certificate nobody knows, made for this run."""
    from tls_test_certificate import make_certificate

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_args) -> None:
            pass

    running = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*make_certificate(tmp_path, "localhost"))
    running.socket = context.wrap_socket(running.socket, server_side=True)
    threading.Thread(target=running.serve_forever, daemon=True).start()
    yield f"https://127.0.0.1:{running.server_address[1]}/"
    running.shutdown()
    running.server_close()


def _count(monkeypatch) -> dict[str, int]:
    """How often the certificates are read: the bundle of requests and the store of the system."""
    seen = {"bundle": 0, "store": 0}
    bundle, store = ssl.SSLContext.load_verify_locations, ssl.SSLContext.load_default_certs

    def load_bundle(self, *args, **kwargs):
        seen["bundle"] += 1
        return bundle(self, *args, **kwargs)

    def load_store(self, *args, **kwargs):
        seen["store"] += 1
        return store(self, *args, **kwargs)

    monkeypatch.setattr(ssl.SSLContext, "load_verify_locations", load_bundle)
    monkeypatch.setattr(ssl.SSLContext, "load_default_certs", load_store)
    return seen


@pytest.mark.filterwarnings("ignore")
def test_a_crowd_of_requests_reads_the_certificates_once(server, monkeypatch) -> None:
    seen, answers = _count(monkeypatch), []

    def ask() -> None:
        session = http_session.new_session()
        session.trust_env = False
        answers.append(session.get(server, verify=False, timeout=10).text)
        try:
            session.get(server, verify=True, timeout=10)
        except requests.exceptions.SSLError:
            answers.append("refused")

    threads = [threading.Thread(target=ask) for _ in range(12)]
    [thread.start() for thread in threads]
    [thread.join(30) for thread in threads]
    assert sorted(answers) == ["ok"] * 12 + ["refused"] * 12
    assert seen == {"bundle": 1, "store": 0}


@pytest.mark.filterwarnings("ignore")
def test_plain_requests_does_read_them_every_time(server, monkeypatch) -> None:
    """The reason for all this. When requests learns to do it itself, this test fails and the module can go."""
    seen = _count(monkeypatch)
    for _ in range(3):
        with requests.Session() as session:
            session.trust_env = False
            session.get(server, verify=False, timeout=10)
    assert seen["store"] == 3


def test_the_check_of_the_name_stays_on() -> None:
    from utils.https_dns_fallback import ResolvedHttpsAdapter

    checked, unchecked = http_session.shared_context(True), http_session.shared_context(False)
    assert checked is http_session.shared_context(True) and checked is not unchecked
    assert checked.verify_mode == ssl.CERT_REQUIRED and checked.check_hostname
    assert unchecked.verify_mode == ssl.CERT_NONE

    # a request to an address found by DoH: the name is checked by TLS itself, the shared context is not touched
    adapter = ResolvedHttpsAdapter(hostname="service.example", resolved_ip="8.8.8.8")
    request = requests.Request("GET", "https://service.example/").prepare()
    pool = adapter.get_connection_with_tls_context(request, True)
    assert pool.conn_kw["ssl_context"] is checked and pool.conn_kw["server_hostname"] == "service.example" and "assert_hostname" not in pool.conn_kw
    assert pool.assert_hostname is None and checked.check_hostname


def test_valid_chain_still_requires_the_right_host_on_a_resolved_address(monkeypatch, tmp_path, server):
    from urllib.parse import urlsplit
    from utils.https_dns_fallback import ResolvedHttpsAdapter

    port = urlsplit(server).port
    monkeypatch.setattr(http_session, "DEFAULT_CA_BUNDLE_PATH", str(tmp_path / "cert.pem"))
    with http_session.new_session() as session:
        session.trust_env = False
        session.mount("https://wrong.example:", ResolvedHttpsAdapter(hostname="wrong.example", resolved_ip="127.0.0.1", port=port))
        with pytest.raises(requests.exceptions.SSLError):
            session.get(f"https://wrong.example:{port}/", timeout=5)
        assert session.get(server, timeout=5).text == "ok"
        assert http_session.shared_context().check_hostname
