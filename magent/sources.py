"""공개 웹페이지의 본문만 안전하게 읽는다. 내부망과 이 컴퓨터의 주소는 열지 않는다."""
import http.client
import ipaddress
import re
import socket
import ssl
import time
from dataclasses import dataclass
from urllib.parse import quote, urljoin, urlsplit

from bs4 import BeautifulSoup

MAX_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 5
TOTAL_SECONDS = 30
HTML_TYPES = ("text/html", "application/xhtml+xml", "")


@dataclass(frozen=True)
class SourcePage:
    ok: bool
    text: str
    error: str


class _Blocked(Exception):
    pass


def is_public_address(ip: str) -> bool:
    address = ipaddress.ip_address(ip.split("%")[0])
    if address.version == 6:
        if address.is_site_local or address in ipaddress.ip_network("::/96"):
            return False
        nat64 = ipaddress.ip_network("64:ff9b::/96")
        inner = address.ipv4_mapped or address.sixtofour
        if address in nat64:
            inner = ipaddress.ip_address(int(address) & 0xFFFFFFFF)
        if inner:
            address = inner
    return address.is_global and not address.is_multicast


def _open(scheme: str, host: str, ip: str, port: int, timeout: float):
    """검사한 IP로 직접 연결한다. 이름을 다시 조회하면 다른 주소로 바뀔 수 있다."""
    sock = socket.create_connection((ip, port), timeout)
    try:
        if scheme == "https":
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
    except BaseException:
        sock.close()
        raise
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    conn.sock = sock
    return conn


def _target(url: str) -> tuple[str, str, int, str]:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise _Blocked("http 또는 https 주소가 아닙니다")
    if parts.username is not None or parts.password is not None:
        raise _Blocked("로그인 정보가 들어 있는 주소는 열지 않습니다")
    host = parts.hostname.encode("idna").decode() if not parts.hostname.isascii() else parts.hostname
    port = parts.port or (443 if parts.scheme == "https" else 80)
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=~-._")
    query = quote(parts.query, safe="/%:@!$&'()*+,;=~-._?")
    return parts.scheme, host, port, path + (f"?{query}" if query else "")


def _get(url, resolve, open_connection, timeout, deadline):
    scheme, host, port, path = _target(url)
    addresses = [info[4][0] for info in resolve(host, port, type=socket.SOCK_STREAM)]
    if not addresses or not all(map(is_public_address, addresses)):
        raise _Blocked("공개 주소가 아닙니다")
    conn = open_connection(scheme, host, addresses[0], port, timeout)
    try:
        default = 443 if scheme == "https" else 80
        name = f"[{host}]" if ":" in host else host
        conn.request("GET", path, headers={
            "Host": name if port == default else f"{name}:{port}",
            "User-Agent": "magent/1", "Accept-Encoding": "identity", "Connection": "close"})
        response = conn.getresponse()
        location = response.getheader("Location")
        if response.status in (301, 302, 303, 307, 308) and location:
            return urljoin(url, location), None, None
        if response.status != 200:
            raise _Blocked(f"HTTP {response.status}")
        data = b""
        while len(data) < MAX_BYTES:
            if time.monotonic() > deadline:
                raise _Blocked("응답이 너무 느립니다")
            part = response.read1(min(65536, MAX_BYTES - len(data)))
            if not part:
                break
            data += part
        return None, response.getheader("Content-Type", "") or "", data
    finally:
        conn.close()


def _to_text(content_type: str, data: bytes) -> str:
    kind = content_type.split(";")[0].strip().lower()
    found = re.search(r"charset=[\"']?([\w-]+)", content_type, re.I)
    charset = found.group(1) if found else None
    if kind == "text/plain":
        try:
            return data.decode(charset or "utf-8", "replace").strip()
        except LookupError:
            return data.decode("utf-8", "replace").strip()
    if kind not in HTML_TYPES:
        raise _Blocked(f"읽을 수 없는 형식입니다({kind})")
    try:
        soup = BeautifulSoup(data, "html.parser", from_encoding=charset)
        for tag in soup(["script", "style", "noscript", "template"]):
            tag.decompose()
        return soup.get_text(" ", strip=True)
    except Exception as e:  # 깨진 마크업에 파서가 내는 예외는 종류가 정해져 있지 않다
        raise _Blocked(f"본문을 해석할 수 없습니다({type(e).__name__})") from None


def fetch_text(url: str, *, resolve=socket.getaddrinfo, open_connection=None, timeout: float = 15) -> SourcePage:
    deadline = time.monotonic() + TOTAL_SECONDS
    try:
        for _ in range(MAX_REDIRECTS + 1):
            url_next, content_type, data = _get(url, resolve, open_connection or _open, timeout, deadline)
            if url_next is None:
                text = _to_text(content_type, data)
                return SourcePage(bool(text), text, "" if text else "본문이 비어 있습니다")
            url = url_next
        return SourcePage(False, "", "이동이 너무 많습니다")
    except _Blocked as e:
        return SourcePage(False, "", str(e))
    except (OSError, ValueError, http.client.HTTPException) as e:
        return SourcePage(False, "", f"페이지를 열 수 없습니다({type(e).__name__})")


def excerpt(text: str, quote: str, size: int = 6000) -> str:
    text = " ".join(text.split())
    found = re.search(re.escape(" ".join(quote.split())), text, re.I)
    if not found:
        return text[:size]
    start = max(0, (found.start() + found.end()) // 2 - size // 2)
    return text[start:start + size]
