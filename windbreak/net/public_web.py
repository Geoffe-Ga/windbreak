"""Reading any public web page, and nothing that isn't one (issue #651).

Research reads whatever sites a question leads it to, so its page fetches can't
be held to a list of hosts the way an exchange or an AI provider is. What takes
the list's place is a rule about *where* an address may lead:

* **Public addresses only.** :class:`PublicAddressAdapter` looks a host name up
  once, refuses it unless every address it has is a public one, and then dials
  the address it checked. A page can't lead the reader to this machine, its
  network or a cloud host's credential service, and a name that answers
  differently the second time gains nothing, because nobody asks a second time.
* **The sandbox's own site rule, on every hop.** Pages redirect, so redirects
  are followed here, but each one is put to the same
  :class:`~windbreak.forecast.sandbox.ReadableSites` the research tools use
  before it is dialed. The exchange stays unreadable however a page links to it.
* **Nothing to give away.** The session carries no key and no cookies, and reads
  no proxy or credential settings from the environment.
* **Bounded.** One read has a byte limit and a time limit that cover all its
  redirects and its whole body.

Every way a page can fail to be read is an :class:`OSError`, which the research
stage already treats as a source it couldn't reach.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import time
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import urljoin, urlsplit

import requests
from requests.adapters import HTTPAdapter

from windbreak.forecast.providers.fetch_live import (
    BodyTooLargeError,
    UnreachableUrlError,
)
from windbreak.forecast.providers.http_cassettes import HttpResponse
from windbreak.forecast.sandbox import EgressDeniedError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from urllib3.connectionpool import HTTPConnectionPool

    from windbreak.forecast.providers.http_cassettes import HttpRequest
    from windbreak.forecast.sandbox import ReadableSites

    #: Looks a host and port up, returning every address the host has.
    Resolver = Callable[[str, int], tuple[str, ...]]

#: How many redirects one read may follow before it gives up.
MAX_REDIRECTS: Final = 5

#: The statuses that send a reader on to another address.
_REDIRECT_STATUSES: Final = frozenset({301, 302, 303, 307, 308})

#: What the reader says it is. Names the program and nobody who runs it.
_USER_AGENT: Final = "Mozilla/5.0 (compatible; windbreak-research)"

#: How many bytes of a page's body are read at a time.
_CHUNK_BYTES: Final = 65_536

#: How much of a page is searched for the character set it declares.
_CHARSET_WINDOW_BYTES: Final = 2_048

#: Finds a character set in a ``Content-Type`` header or an HTML ``<meta>``.
_CHARSET_PATTERN: Final = re.compile(
    r"charset\s*=\s*[\"']?\s*([\w.:-]+)", re.IGNORECASE
)

#: Read when a page declares no character set, or one Python doesn't know.
_DEFAULT_CHARSET: Final = "utf-8"

#: The ports a web address means when it names none.
_HTTP_PORT: Final = 80
_HTTPS_PORT: Final = 443

#: Nanoseconds per second, for the whole-second time limit.
_NS_PER_SECOND: Final = 1_000_000_000

#: The IPv6 range that carries an IPv4 address through a NAT64 gateway. Python
#: calls it public, but what it reaches is whatever IPv4 address it wraps.
_NAT64_NETWORK: Final = ipaddress.IPv6Network("64:ff9b::/96")


class NonPublicAddressError(UnreachableUrlError):
    """Raised when a host's name leads somewhere that isn't the public web."""


def _is_public(address: str) -> bool:
    """Return whether ``address`` belongs to the public internet.

    An IPv6 address that wraps an IPv4 one is refused outright: it is a way of
    writing an address, not a site anyone publishes, and what matters is the
    address inside.

    Args:
        address: The numeric address a host name resolved to.

    Returns:
        ``True`` only for a globally reachable, single-host address.
    """
    parsed = ipaddress.ip_address(address)
    if parsed.is_multicast or not parsed.is_global:
        return False
    if isinstance(parsed, ipaddress.IPv4Address):
        return True
    wraps_ipv4 = (
        parsed.ipv4_mapped is not None
        or parsed.sixtofour is not None
        or parsed.teredo is not None
        or parsed in _NAT64_NETWORK
    )
    return not wraps_ipv4


def resolve_host(host: str, port: int) -> tuple[str, ...]:
    """Look ``host`` up through the operating system.

    Args:
        host: The host name.
        port: The port that will be dialed.

    Returns:
        Every address the host has, in the order the system prefers them.

    Raises:
        OSError: If the name can't be resolved.
    """
    found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return tuple(str(entry[4][0]) for entry in found)


def public_address_of(host: str, port: int, *, resolve: Resolver) -> str:
    """Return the public address to dial for ``host``, or refuse it.

    One private address among several is enough to refuse the host. A real site
    has none, and picking the public one would leave the choice to whoever
    controls the name.

    Args:
        host: The host name.
        port: The port that will be dialed.
        resolve: How the name is looked up (keyword-only).

    Returns:
        The first of the host's addresses.

    Raises:
        NonPublicAddressError: If the host has no address, or any that isn't
            public.
    """
    addresses = resolve(host, port)
    if not addresses or not all(_is_public(address) for address in addresses):
        msg = f"host {host!r} does not lead to a public web address"
        raise NonPublicAddressError(msg)
    return addresses[0]


class PublicAddressAdapter(HTTPAdapter):
    """Dials only public addresses, and exactly the one that was checked.

    The certificate is still checked against the site's name: only the address
    dialed is replaced, never the name the site has to prove.
    """

    def __init__(self, *, resolve: Resolver = resolve_host) -> None:
        """Store how names are looked up.

        Args:
            resolve: How a host name is looked up (keyword-only).
        """
        self._resolve = resolve
        super().__init__()

    def get_connection_with_tls_context(
        self,
        request: requests.PreparedRequest,
        verify: bool | str | None,
        proxies: Mapping[str, str] | None = None,
        cert: str | tuple[str, str] | None = None,
    ) -> HTTPConnectionPool:
        """Return a connection to the host's checked address.

        Args:
            request: The request about to be sent.
            verify: How ``requests`` was told to check certificates.
            proxies: Ignored. A proxy would look the name up again for itself,
                and its answer is one nobody checked.
            cert: The client certificate, always ``None`` here.

        Returns:
            The connection pool for that address, with the site's own name kept
            for the certificate check.

        Raises:
            NonPublicAddressError: If the host doesn't lead to a public address.
        """
        del proxies
        _, tls_params = self.build_connection_pool_key_attributes(
            request, True if verify is None else verify, cert
        )
        parts = urlsplit(str(request.url))
        host = parts.hostname or ""
        secure = parts.scheme == "https"
        port = parts.port or (_HTTPS_PORT if secure else _HTTP_PORT)
        pool_kwargs: dict[str, Any] = dict(tls_params)
        if secure:
            pool_kwargs["server_hostname"] = host
            pool_kwargs["assert_hostname"] = host
        pool: HTTPConnectionPool = self.poolmanager.connection_from_host(
            public_address_of(host, port, resolve=self._resolve),
            port=port,
            scheme=parts.scheme,
            pool_kwargs=pool_kwargs,
        )
        return pool

    def add_headers(self, request: requests.PreparedRequest, **kwargs: Any) -> None:
        """Name the site in the ``Host`` header, since the address can't.

        Args:
            request: The request about to be sent.
            **kwargs: The send options ``requests`` passes, unused.
        """
        del kwargs
        request.headers["Host"] = urlsplit(str(request.url)).netloc.rpartition("@")[2]


def public_web_session(*, resolve: Resolver = resolve_host) -> requests.Session:
    """Build a session that can reach the public web and nothing else.

    Args:
        resolve: How a host name is looked up (keyword-only).

    Returns:
        A session with no credential, no cookies kept between reads and no
        settings taken from the environment.
    """
    session = requests.Session()
    session.trust_env = False
    adapter = PublicAddressAdapter(resolve=resolve)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def _declared_charset(text: str) -> str | None:
    """Return the character set ``text`` declares, if Python knows it.

    Args:
        text: A ``Content-Type`` header, or the start of a page.

    Returns:
        The character set's name, or ``None``.
    """
    match = _CHARSET_PATTERN.search(text)
    if match is None:
        return None
    try:
        b"a".decode(match.group(1), errors="replace")
    except (LookupError, ValueError):
        return None
    return match.group(1)


def _decode(body: bytes, content_type: str) -> str:
    """Decode a page's body the way a browser would settle on.

    Args:
        body: The page's bytes.
        content_type: The response's ``Content-Type`` header.

    Returns:
        The page's text. Bytes that don't decode become the replacement
        character rather than failing the read.
    """
    opening = body[:_CHARSET_WINDOW_BYTES].decode("ascii", errors="replace")
    charset = _declared_charset(content_type) or _declared_charset(opening)
    return body.decode(charset or _DEFAULT_CHARSET, errors="replace")


class PublicWebTransport:
    """Reads one public page at a time, following its redirects safely."""

    def __init__(
        self,
        *,
        session: requests.Session,
        sites: ReadableSites,
        timeout_seconds: int,
        max_body_bytes: int,
        monotonic_ns: Callable[[], int] = time.monotonic_ns,
    ) -> None:
        """Store the session and the limits every read is held to.

        Args:
            session: The session to dial through, normally from
                :func:`public_web_session` (keyword-only).
            sites: Which sites may be read (keyword-only).
            timeout_seconds: The longest one read may take, redirects and body
                included, in whole seconds (keyword-only).
            max_body_bytes: The largest page accepted, in bytes after any
                compression is undone (keyword-only).
            monotonic_ns: The clock the time limit is measured on
                (keyword-only).
        """
        self._session = session
        self._sites = sites
        self._timeout_seconds = timeout_seconds
        self._max_body_bytes = max_body_bytes
        self._monotonic_ns = monotonic_ns

    def send(self, request: HttpRequest) -> HttpResponse:
        """Read the page at ``request.url``.

        Args:
            request: The request naming the page.

        Returns:
            The response the last hop gave, with its body decoded.

        Raises:
            UnreachableUrlError: If the page, or anywhere it redirects to, is
                one research may not read or not on the public web, refused
                before it is dialed; or if it can't be reached, takes too long
                or redirects too often.
            BodyTooLargeError: If the page is larger than the limit.
        """
        deadline_ns = self._monotonic_ns() + self._timeout_seconds * _NS_PER_SECOND
        url = request.url
        for _ in range(MAX_REDIRECTS + 1):
            answer = self._read_hop(url, deadline_ns)
            if isinstance(answer, HttpResponse):
                return answer
            url = answer
        msg = f"more than {MAX_REDIRECTS} redirects from {request.url!r}"
        raise UnreachableUrlError(msg)

    def _read_hop(self, url: str, deadline_ns: int) -> HttpResponse | str:
        """Dial one address and read its answer.

        Args:
            url: The address to read.
            deadline_ns: When the whole read must be over.

        Returns:
            The response, or the address it redirects to.

        Raises:
            UnreachableUrlError: If the site rule refuses the address, or no
                answer came in time.
            BodyTooLargeError: If the body is larger than the limit.
        """
        self._require_time_left(url, deadline_ns)
        try:
            self._sites.require(url)
            with self._session.get(
                url,
                headers={"User-Agent": _USER_AGENT, "Accept": "text/html, text/plain"},
                timeout=self._timeout_seconds,
                allow_redirects=False,
                stream=True,
            ) as response:
                self._session.cookies.clear()
                location = response.headers.get("location")
                if response.status_code in _REDIRECT_STATUSES and location:
                    return urljoin(url, location)
                content_type = response.headers.get("content-type", "")
                body = self._read_body(response, url, deadline_ns)
        except (EgressDeniedError, requests.RequestException) as error:
            msg = f"could not read {url!r}: {type(error).__name__}"
            raise UnreachableUrlError(msg) from error
        return HttpResponse(
            status_code=response.status_code,
            body=_decode(body, content_type),
            content_type=content_type,
        )

    def _read_body(
        self, response: requests.Response, url: str, deadline_ns: int
    ) -> bytes:
        """Read a response's body up to the size and time limits.

        Args:
            response: The open response.
            url: The address being read, for the error message.
            deadline_ns: When the whole read must be over.

        Returns:
            The whole body.

        Raises:
            UnreachableUrlError: If the time limit passes mid-body.
            BodyTooLargeError: If the body is larger than the limit.
        """
        body = bytearray()
        for chunk in response.iter_content(_CHUNK_BYTES):
            body.extend(chunk)
            if len(body) > self._max_body_bytes:
                msg = f"page is larger than {self._max_body_bytes} bytes: {url!r}"
                raise BodyTooLargeError(msg)
            self._require_time_left(url, deadline_ns)
        return bytes(body)

    def _require_time_left(self, url: str, deadline_ns: int) -> None:
        """Refuse to go on once the time limit has passed.

        Args:
            url: The address being read, for the error message.
            deadline_ns: When the whole read must be over.

        Raises:
            UnreachableUrlError: If the limit has passed.
        """
        if self._monotonic_ns() > deadline_ns:
            msg = f"reading {url!r} took longer than {self._timeout_seconds} seconds"
            raise UnreachableUrlError(msg)


__all__ = [
    "MAX_REDIRECTS",
    "NonPublicAddressError",
    "PublicAddressAdapter",
    "PublicWebTransport",
    "public_address_of",
    "public_web_session",
    "resolve_host",
]
