import threading
from typing import Any, Dict, Optional, Tuple, Union

import requests
from requests.adapters import HTTPAdapter

Timeout = Union[None, float, Tuple[float, float]]

# (connect, read) seconds. Up to 1.0.26 there was no limit, so a connection that died
# silently left the caller (a job, a report) waiting forever. App Engine ends any API
# request at 10 minutes, so a 600 s read limit never cuts a call the API could still
# answer; it only turns a dead connection into an error. Pass timeout=None to get the
# old unlimited wait, or a smaller value per call or per client.
DEFAULT_TIMEOUT: Tuple[float, float] = (10, 600)

# Connections kept open per host, per thread (see HttpTransport).
DEFAULT_POOL_MAXSIZE = 10

_UNSET: Any = object()


class HttpTransport:
    """The HTTP connections of one client: reused across its calls, closed by close().

    Each thread gets its own ``requests.Session`` (a Session is not documented as
    thread-safe), so concurrent calls from several threads never share one; calls
    on the same thread reuse its keep-alive connections instead of opening a TCP +
    TLS connection per request. At most ``pool_maxsize`` connections are kept per
    host and thread. Every Session created is closed by close(); the transport
    refuses requests after that.
    """

    def __init__(self, timeout: Timeout = DEFAULT_TIMEOUT, pool_maxsize: int = DEFAULT_POOL_MAXSIZE):
        self.timeout = timeout
        self.pool_maxsize = pool_maxsize
        self._local = threading.local()
        self._lock = threading.Lock()
        self._sessions = []
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def session(self) -> requests.Session:
        """This thread's Session, created on first use."""
        session = getattr(self._local, "session", None)
        if session is None:
            session = requests.Session()
            adapter = HTTPAdapter(pool_connections=4, pool_maxsize=self.pool_maxsize)
            session.mount("https://", adapter)
            session.mount("http://", adapter)
            with self._lock:
                if self._closed:
                    session.close()
                    raise RuntimeError("This client is closed: create a new one")
                self._sessions.append(session)
            self._local.session = session
        return session

    def request(self, method: str, url: str, timeout: Timeout = _UNSET, **kwargs) -> requests.Response:
        if self._closed:
            raise RuntimeError("This client is closed: create a new one")
        return self.session().request(method, url, timeout=self.timeout if timeout is _UNSET else timeout, **kwargs)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            sessions, self._sessions = self._sessions, []
        for session in sessions:
            session.close()


def make_request(method: str, url: str, headers: Dict[str, str], json=None, files=None, data=None, logger=None,
                 timeout: Timeout = _UNSET, transport: Optional[HttpTransport] = None) -> Dict[str, Any]:
    """One API call. With a ``transport`` (the client's), it reuses that client's
    connections and its timeout; without one it opens a connection for this call, as
    before. ``timeout``: DEFAULT_TIMEOUT when not given, None for no limit."""
    kwargs = {"headers": headers, "json": json, "files": files, "data": data}
    if transport is not None:
        response = transport.request(method, url, timeout=timeout, **kwargs)
    else:
        response = requests.request(method, url, timeout=DEFAULT_TIMEOUT if timeout is _UNSET else timeout, **kwargs)
    response.raise_for_status()

    if logger:
        logger.debug("Status code: %s", response.status_code)
        logger.debug("Response: %s", response.text)

    if response.text:
        return response.json()
    return {}
