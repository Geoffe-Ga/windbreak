"""Tests for windbreak.net.public_web (issue #651): reading any public page.

Research may read any public site, so what keeps it off this machine, its
network and the exchange is no longer a list of hosts. These tests pin what does
that instead: the address a name leads to is checked and is the very one dialed,
every redirect is judged like the first address, and one read has a size and a
time limit however many hops it takes.

Nothing here leaves the machine. The dialing tests talk to a server on the
loopback address, which the code refuses, so they say for that one address that
it is public.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import TYPE_CHECKING, ClassVar

import pytest
import requests

from windbreak.forecast.providers.fetch_live import (
    BodyTooLargeError,
    UnreachableUrlError,
)
from windbreak.forecast.providers.http_cassettes import HttpRequest
from windbreak.forecast.sandbox import ReadableSites
from windbreak.net import public_web
from windbreak.net.public_web import (
    MAX_REDIRECTS,
    NonPublicAddressError,
    PublicAddressAdapter,
    PublicWebTransport,
    public_address_of,
    public_web_session,
    resolve_host,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

#: A public address that belongs to nobody the tests would reach.
_PUBLIC = "93.184.215.14"
_PUBLIC_V6 = "2606:2800:21f:cb07:6820:80da:af6b:8b2c"

_ANY_SITE = ReadableSites(listed=None, refused_domains=frozenset({"kalshi.com"}))


def _resolving_to(*addresses: str) -> Callable[[str, int], tuple[str, ...]]:
    """Return a name lookup that always gives ``addresses``."""
    return lambda _host, _port: addresses


# --- Which addresses may be dialed ------------------------------------------


@pytest.mark.parametrize("address", [_PUBLIC, _PUBLIC_V6])
def test_a_public_address_may_be_dialed(address: str) -> None:
    """An ordinary public address is returned as the one to dial."""
    found = public_address_of("a.example", 443, resolve=_resolving_to(address))

    assert found == address


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.8",
        "172.16.4.4",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.1.2.3",
        "224.0.0.251",
        "239.255.255.250",
        "255.255.255.255",
        "::1",
        "::",
        "fe80::1",
        "fd00:ec2::254",
        "ff02::1",
        "::ffff:127.0.0.1",
        "::ffff:93.184.215.14",
        "2002:7f00:1::1",
        "2001:0:4136:e378:8000:63bf:3fff:fdd2",
        "64:ff9b::7f00:1",
    ],
)
def test_an_address_off_the_public_web_is_refused(address: str) -> None:
    """Loopback, private, link-local, multicast and wrapped addresses are not
    sites, whatever name leads to them.
    """
    with pytest.raises(NonPublicAddressError, match=r"a\.example"):
        public_address_of("a.example", 443, resolve=_resolving_to(address))


def test_one_private_address_among_public_ones_refuses_the_host() -> None:
    """A name with a private address is refused even if a public one is first."""
    resolve = _resolving_to(_PUBLIC, "10.0.0.8")

    with pytest.raises(NonPublicAddressError):
        public_address_of("a.example", 443, resolve=resolve)


def test_a_name_with_no_address_is_refused() -> None:
    """No address at all is a refusal, not an index error."""
    with pytest.raises(NonPublicAddressError):
        public_address_of("a.example", 443, resolve=_resolving_to())


def test_the_system_lookup_returns_plain_addresses() -> None:
    """The real lookup gives numeric addresses the check can read."""
    assert "127.0.0.1" in resolve_host("127.0.0.1", 80)


# --- The address that was checked is the address that is dialed --------------


def test_https_dials_the_checked_address_and_still_proves_the_name() -> None:
    """The connection goes to the checked address, while the certificate is
    checked against the site's own name.
    """
    adapter = PublicAddressAdapter(resolve=_resolving_to(_PUBLIC))
    request = requests.Request("GET", "https://news.example/story").prepare()

    pool = adapter.get_connection_with_tls_context(request, verify=True)

    assert pool.host == _PUBLIC
    assert pool.port == 443
    assert pool.conn_kw["server_hostname"] == "news.example"
    assert vars(pool)["assert_hostname"] == "news.example"


def test_two_sites_at_one_address_never_share_a_connection() -> None:
    """Sites behind one address keep separate connections, so one site's proven
    name is never reused for another's.
    """
    adapter = PublicAddressAdapter(resolve=_resolving_to(_PUBLIC))
    first = requests.Request("GET", "https://one.example/").prepare()
    second = requests.Request("GET", "https://two.example/").prepare()

    assert adapter.get_connection_with_tls_context(
        first, verify=True
    ) is not adapter.get_connection_with_tls_context(second, verify=True)


def test_the_session_takes_nothing_from_the_environment() -> None:
    """No proxy, ``.netrc`` credential or key rides along with a page read."""
    session = public_web_session(resolve=_resolving_to(_PUBLIC))

    assert session.trust_env is False
    assert session.auth is None
    assert isinstance(session.get_adapter("http://a.example"), PublicAddressAdapter)
    assert isinstance(session.get_adapter("https://a.example"), PublicAddressAdapter)


# --- Reading pages, against a real server on this machine ---------------------


class _Pages(BaseHTTPRequestHandler):
    """Serves the pages the tests read, and remembers what it was asked."""

    hosts_asked: ClassVar[list[str]] = []
    cookies_sent: ClassVar[list[str | None]] = []

    def do_GET(self) -> None:
        """Answer one of the known paths."""
        type(self).hosts_asked.append(self.headers["Host"])
        type(self).cookies_sent.append(self.headers["Cookie"])
        answer = {
            "/story": (200, "text/html; charset=utf-8", "<p>Café opens</p>".encode()),
            "/latin": (200, "text/html; charset=iso-8859-1", "Café".encode("latin-1")),
            "/meta": (
                200,
                "text/html",
                b'<meta charset="iso-8859-1">' + "Café".encode("latin-1"),
            ),
            "/odd": (200, "text/html; charset=no-such-set", "Café".encode()),
            "/missing": (404, "text/html", b"gone"),
            "/big": (200, "text/html", b"x" * 5_000),
        }.get(self.path)
        if answer is None:
            self._redirect()
            return
        status, content_type, body = answer
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Set-Cookie", "seen=1")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self) -> None:
        """Send the reader on to wherever the path says."""
        target = {
            "/moved": "/story",
            "/to-exchange": "https://trading.kalshi.com/markets/x",
            "/to-metadata": "http://169.254.169.254/latest/meta-data/",
            "/to-file": "file:///etc/passwd",
        }.get(self.path, "/loop")
        self.send_response(302)
        self.send_header("Location", target)
        self.send_header("Set-Cookie", "seen=1")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        """Keep the test output quiet."""


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Run the pages on this machine under the name ``news.example``."""
    _Pages.hosts_asked = []
    _Pages.cookies_sent = []
    real_check = public_web._is_public
    monkeypatch.setattr(
        public_web,
        "_is_public",
        lambda address: address == "127.0.0.1" or real_check(address),
    )
    with HTTPServer(("127.0.0.1", 0), _Pages) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield f"http://news.example:{server.server_port}"
        server.shutdown()
        thread.join()


def _lookup(host: str, _port: int) -> tuple[str, ...]:
    """Send ``news.example`` here and leave numeric addresses as they are."""
    return ("127.0.0.1",) if host == "news.example" else (host,)


def _transport(
    *,
    max_body_bytes: int = 1_000_000,
    monotonic_ns: Callable[[], int] = lambda: 0,
    listed: frozenset[str] = frozenset({"news.example", "169.254.169.254"}),
) -> PublicWebTransport:
    """Build a reader whose names resolve through :func:`_lookup`."""
    return PublicWebTransport(
        session=public_web_session(resolve=_lookup),
        sites=ReadableSites(listed=listed, refused_domains=frozenset({"kalshi.com"})),
        timeout_seconds=5,
        max_body_bytes=max_body_bytes,
        monotonic_ns=monotonic_ns,
    )


def _get(url: str) -> HttpRequest:
    """Return a page request for ``url``."""
    return HttpRequest(method="GET", url=url, body="")


def test_a_page_is_read_under_its_own_name(site: str) -> None:
    """The server is asked for the site by name, not by address."""
    response = _transport().send(_get(f"{site}/story"))

    assert response.status_code == 200
    assert response.body == "<p>Café opens</p>"
    assert response.content_type == "text/html; charset=utf-8"
    assert _Pages.hosts_asked == [site.removeprefix("http://")]


@pytest.mark.parametrize("path", ["/latin", "/meta", "/odd"])
def test_a_page_is_decoded_by_the_character_set_it_declares(
    site: str, path: str
) -> None:
    """The header wins, then the page's own ``<meta>``, then UTF-8."""
    assert _transport().send(_get(f"{site}{path}")).body.endswith("Café")


def test_an_error_page_comes_back_with_its_status(site: str) -> None:
    """A 404 is an answer, for the fetch layer to judge."""
    assert _transport().send(_get(f"{site}/missing")).status_code == 404


def test_a_redirect_is_followed_and_carries_no_cookie(site: str) -> None:
    """A moved page is read where it moved to, and nothing a site sets is sent
    back to it.
    """
    transport = _transport()

    assert transport.send(_get(f"{site}/moved")).body == "<p>Café opens</p>"
    transport.send(_get(f"{site}/story"))
    assert _Pages.cookies_sent == [None, None, None]


@pytest.mark.parametrize("path", ["/to-exchange", "/to-metadata", "/to-file"])
def test_a_redirect_somewhere_research_may_not_go_is_not_followed(
    site: str, path: str
) -> None:
    """A page can't send the reader to the exchange, a cloud host's credential
    service or a local file.
    """
    with pytest.raises(UnreachableUrlError):
        _transport().send(_get(f"{site}{path}"))

    assert len(_Pages.hosts_asked) == 1


def test_a_page_that_keeps_redirecting_is_given_up_on(site: str) -> None:
    """The reader stops after a fixed number of redirects."""
    with pytest.raises(UnreachableUrlError, match="redirects"):
        _transport().send(_get(f"{site}/loop"))

    assert len(_Pages.hosts_asked) == MAX_REDIRECTS + 1


@pytest.mark.parametrize(("limit", "accepted"), [(5_000, True), (4_999, False)])
def test_a_page_over_the_size_limit_is_refused(
    site: str, limit: int, accepted: bool
) -> None:
    """A page exactly at the limit is read; one byte more is not."""
    transport = _transport(max_body_bytes=limit)

    if accepted:
        assert len(transport.send(_get(f"{site}/big")).body) == limit
    else:
        with pytest.raises(BodyTooLargeError):
            transport.send(_get(f"{site}/big"))


def test_a_read_that_outlasts_its_time_limit_is_stopped(site: str) -> None:
    """The limit covers the whole read: here it passes while the body arrives."""
    seconds = iter([0, 1, 6])

    with pytest.raises(UnreachableUrlError, match="longer than 5 seconds"):
        _transport(monotonic_ns=lambda: next(seconds) * 1_000_000_000).send(
            _get(f"{site}/story")
        )


def test_a_site_that_does_not_answer_is_unreachable(site: str) -> None:
    """A refused connection is an unreachable page, never a crash."""
    host, _, port = site.rpartition(":")
    nobody_there = f"{host}:{1 if port != '1' else 2}"

    with pytest.raises(UnreachableUrlError, match="could not read"):
        _transport().send(_get(f"{nobody_there}/story"))


def test_a_name_that_leads_to_this_machine_is_never_dialed() -> None:
    """Without the tests' own exception, the loopback server is out of reach."""
    transport = PublicWebTransport(
        session=public_web_session(resolve=_resolving_to("127.0.0.1")),
        sites=_ANY_SITE,
        timeout_seconds=5,
        max_body_bytes=1_000,
    )

    with pytest.raises(NonPublicAddressError):
        transport.send(_get("http://news.example/story"))
