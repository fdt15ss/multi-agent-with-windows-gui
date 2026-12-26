import unittest

from magent.sources import excerpt, fetch_text, is_public_address

IP = "93.184.216.34"


class Reply:
    def __init__(self, body=b"", status=200, **headers):
        self.status, self.body = status, body
        self.headers = {k.replace("_", "-").lower(): v for k, v in headers.items()}
        self.read_bytes = 0

    def getheader(self, name, default=None):
        return self.headers.get(name.lower(), default)

    def read1(self, n):
        part, self.body = self.body[:n], self.body[n:]
        self.read_bytes += len(part)
        return part


def page(html, charset="text/html; charset=utf-8", encoding="utf-8"):
    return Reply(html.encode(encoding), content_type=charset)


class SourcesTest(unittest.TestCase):
    def fetch(self, *replies, url="https://example.com/a?b=1", ips=(IP,)):
        self.opened, self.lookups, self.sent = [], [], []
        replies = list(replies)
        test = self

        class Conn:
            def request(self, method, path, headers):
                test.sent.append((method, path, headers))

            def getresponse(self):
                return replies.pop(0)

            def close(self):
                pass

        def resolve(host, port, *args, **kw):
            self.lookups.append(host)
            address = [host] if host.replace(".", "").isdigit() else ips
            return [(2, 1, 6, "", (ip, port)) for ip in address]

        def opener(scheme, host, ip, port, timeout):
            self.opened.append((scheme, host, ip, port))
            return Conn()

        return fetch_text(url, resolve=resolve, open_connection=opener)

    def test_blocks_non_public_addresses(self):
        for ip in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "172.16.0.1", "192.168.0.1", "::1",
                   "fd00::1", "::ffff:127.0.0.1", "0.0.0.0", "224.0.0.1", "100.64.0.1", "64:ff9b::7f00:1"):
            with self.subTest(ip):
                self.assertFalse(is_public_address(ip))
        self.assertTrue(is_public_address("8.8.8.8"))

    def test_reads_page(self):
        result = self.fetch(page("<h1>제목</h1><p>본문</p>"))
        self.assertTrue(result.ok)
        self.assertIn("본문", result.text)
        self.assertEqual(self.sent[0][:2], ("GET", "/a?b=1"))

    def test_rejects_if_any_resolved_address_is_private(self):
        self.assertFalse(self.fetch(ips=(IP, "10.0.0.1")).ok)
        self.assertEqual(self.opened, [])

    def test_connects_to_the_checked_ip(self):
        self.fetch(page("x"))
        self.assertEqual(self.lookups, ["example.com"])
        self.assertEqual(self.opened, [("https", "example.com", IP, 443)])

    def test_redirect_target_is_checked_again(self):
        self.assertFalse(self.fetch(Reply(status=302, location="http://127.0.0.1/")).ok)
        self.assertEqual(len(self.opened), 1)

    def test_follows_relative_redirect(self):
        self.assertTrue(self.fetch(Reply(status=301, location="/new"), page("본문")).ok)
        self.assertEqual(self.sent[1][1], "/new")

    def test_rejects_other_schemes_and_credentials(self):
        for url in ("file:///c:/x", "ftp://example.com/", "http://user:pw@example.com/", "http://", "https://a.com:x/"):
            with self.subTest(url):
                self.assertFalse(self.fetch(url=url).ok)
                self.assertEqual(self.opened, [])

    def test_stops_after_five_redirects(self):
        self.assertFalse(self.fetch(*[Reply(status=302, location="/x") for _ in range(9)]).ok)
        self.assertEqual(len(self.opened), 6)

    def test_reads_at_most_2_mib(self):
        reply = page("<p>시작</p>" + "a" * 5_000_000)
        self.assertTrue(self.fetch(reply).ok)
        self.assertLessEqual(reply.read_bytes, 2 * 1024 * 1024)

    def test_decodes_euc_kr_from_header_or_meta(self):
        self.assertIn("한국어", self.fetch(page("<p>한국어</p>", "text/html; charset=euc-kr", "euc-kr")).text)
        meta = page('<meta charset="euc-kr"><p>한국어 문장입니다</p>', "text/html", "euc-kr")
        self.assertIn("한국어", self.fetch(meta).text)

    def test_unusable_pages_are_not_ok(self):
        for reply in (page("<script>var a = 1</script><style>b</style>"), Reply(b"%PDF", content_type="application/pdf"),
                      Reply(b"x", status=404), Reply(b"x", status=500)):
            with self.subTest(reply.body):
                self.assertFalse(self.fetch(reply).ok)

    def test_network_errors_do_not_escape(self):
        def broken(*a, **k):
            raise OSError("dns")
        self.assertFalse(fetch_text("https://example.com/", resolve=broken).ok)

    def test_excerpt_centers_on_quote_ignoring_whitespace(self):
        text = "가" * 20000 + " 근거  문장\n입니다 " + "나" * 20000
        part = excerpt(text, "근거 문장 입니다")
        self.assertIn("근거 문장 입니다", part)
        self.assertLessEqual(len(part), 6000)

    def test_excerpt_without_match_uses_start(self):
        self.assertTrue(excerpt("시작" + "가" * 9000, "없음").startswith("시작"))

    def test_malformed_markup_is_not_a_crash(self):
        self.assertFalse(self.fetch(page("<![foo[x]]>")).ok)

    def test_blocks_old_ipv6_forms(self):
        for ip in ("::127.0.0.1", "::7f00:1", "fec0::1"):
            self.assertFalse(is_public_address(ip))
