from collections import OrderedDict, deque
import heapq
import time
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
import requests


DEFAULT_USER_AGENT = "AI-Website-Auditor-DSA/4.2"
DEFAULT_HEADERS = {
    "User-Agent": DEFAULT_USER_AGENT,
    "Accept": (
        "text/html,application/xhtml+xml,"
        "application/xml;q=0.9,*/*;q=0.8"
    ),
}


def normalize_url(raw_url: str) -> str:
    """
    Normalizes scheme, lowercase host, path (stripping trailing slash
    except root '/'), and query string while removing '#fragment'.
    Time Complexity: O(n) where n is URL length.
    """
    cleaned = (raw_url or "").strip().split("#", 1)[0]
    if not cleaned:
        return ""

    if not cleaned.startswith(("http://", "https://")):
        cleaned = "https://" + cleaned

    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""

    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    query = f"?{parsed.query}" if parsed.query else ""

    return f"{scheme}://{netloc}{path}{query}"


# ============================================================
# 1. TRIE (PREFIX TREE) FOR URL ROUTE GROUPING
# ============================================================

class _TrieNode:
    __slots__ = ("children", "count", "urls")

    def __init__(self):
        self.children: dict[str, "_TrieNode"] = {}
        self.count: int = 0
        self.urls: list[str] = []


class RoutePrefixTrie:
    """
    Prefix tree over URL path segments (e.g., ['blog', 'python-bfs']).
    Time Complexity: O(k) to insert/query a path with k segments.
    Space Complexity: O(total unique path segments).
    """

    def __init__(self):
        self.root = _TrieNode()

    @staticmethod
    def _segments(url: str) -> list[str]:
        path = (urlparse(url).path or "/").strip("/")
        if not path:
            return ["(root)"]
        return [seg.lower() for seg in path.split("/") if seg]

    def insert(self, url: str) -> None:
        node = self.root
        node.count += 1
        for seg in self._segments(url):
            if seg not in node.children:
                node.children[seg] = _TrieNode()
            node = node.children[seg]
            node.count += 1
            if len(node.urls) < 10:
                node.urls.append(url)

    def top_prefixes(self, limit: int = 8) -> list[dict]:
        results = []
        for seg, child in self.root.children.items():
            results.append({
                "prefix": f"/{seg}" if seg != "(root)" else "/",
                "page_count": child.count,
                "sample_urls": child.urls[:5],
            })
        results.sort(key=lambda item: (-item["page_count"], item["prefix"]))
        return results[:limit]


# ============================================================
# 2. GRAPH + BFS CRAWLER (DEQUE + VISITED SET + TRIE + SESSION)
# ============================================================

class BoundedBFSCrawler:
    """
    Breadth-First Search (BFS) site crawler over internal links.
    Reuses a requests.Session for connection pooling and enforces
    a strict total time budget so scans never hang.
    """

    def __init__(
        self,
        max_pages: int = 3,
        max_depth: int = 1,
        timeout: float = 2.5,
        max_total_seconds: float = 5.0,
        headers: dict | None = None,
        session: requests.Session | None = None,
    ):
        self.max_pages = max(1, min(max_pages, 15))
        self.max_depth = max(0, min(max_depth, 3))
        self.timeout = timeout
        self.max_total_seconds = max_total_seconds
        self.headers = headers or DEFAULT_HEADERS
        self.session = session

    def crawl(self, start_url: str, initial_html: str | None = None) -> dict:
        normalized_start = normalize_url(start_url)
        start_parsed = urlparse(normalized_start)
        base_domain = start_parsed.netloc

        if not normalized_start or not base_domain:
            return {
                "start_url": start_url,
                "pages_crawled": 0,
                "max_depth_reached": 0,
                "pages": [],
                "route_prefixes": [],
            }

        visited: set[str] = set()
        queue: deque[tuple[str, int]] = deque([(normalized_start, 0)])
        trie = RoutePrefixTrie()
        pages: list[dict] = []
        max_depth_reached = 0
        deadline = time.monotonic() + self.max_total_seconds
        requester = self.session or requests

        while queue and len(pages) < self.max_pages:
            if time.monotonic() > deadline and pages:
                break

            current_url, depth = queue.popleft()

            if current_url in visited or depth > self.max_depth:
                continue

            visited.add(current_url)

            if depth == 0 and initial_html is not None:
                html_text = initial_html
                status_code = 200
                final_page_url = normalized_start
            else:
                try:
                    response = requester.get(
                        current_url,
                        timeout=self.timeout,
                        headers=self.headers,
                        allow_redirects=True,
                    )
                    content_type = response.headers.get(
                        "Content-Type", "").lower()
                    if response.status_code >= 400 or "text/html" not in content_type:
                        continue
                    html_text = response.text or ""
                    status_code = response.status_code
                    final_page_url = normalize_url(response.url) or current_url
                except requests.exceptions.RequestException:
                    continue

            visited.add(final_page_url)
            trie.insert(final_page_url)

            if depth > max_depth_reached:
                max_depth_reached = depth

            soup = BeautifulSoup(html_text, "html.parser")
            title = (
                " ".join(soup.title.string.split())
                if soup.title and soup.title.string
                else ""
            )
            h1_count = len(soup.find_all("h1"))
            outgoing_internal = 0

            for anchor in soup.find_all("a", href=True):
                raw_href = (anchor.get("href") or "").strip()
                if not raw_href or raw_href.startswith(
                    ("#", "mailto:", "tel:", "javascript:")
                ):
                    continue

                candidate = normalize_url(urljoin(final_page_url, raw_href))
                if not candidate:
                    continue

                cand_parsed = urlparse(candidate)
                if cand_parsed.netloc == base_domain:
                    outgoing_internal += 1
                    if depth < self.max_depth and candidate not in visited:
                        queue.append((candidate, depth + 1))

            pages.append({
                "url": final_page_url,
                "depth": depth,
                "status_code": status_code,
                "title": title,
                "h1_count": h1_count,
                "outgoing_internal_links": outgoing_internal,
            })

        return {
            "start_url": normalized_start,
            "pages_crawled": len(pages),
            "max_depth_reached": max_depth_reached,
            "pages": pages,
            "route_prefixes": trie.top_prefixes(),
        }


# ============================================================
# 3. TREE & STACK ANALYZER (DOM DEPTH + HEADING HIERARCHY)
# ============================================================

class DOMTreeAnalyzer:
    HEADING_TAGS = ("h1", "h2", "h3", "h4", "h5", "h6")

    def analyze(self, soup: BeautifulSoup) -> dict:
        max_depth = 0
        total_elements = 0

        root = soup.body or soup
        stack: list[tuple[object, int]] = [(root, 0)]

        while stack:
            node, depth = stack.pop()
            tag_name = getattr(node, "name", None)
            if tag_name:
                total_elements += 1
                if depth > max_depth:
                    max_depth = depth

            children = getattr(node, "children", None)
            if children:
                for child in reversed(list(children)):
                    if getattr(child, "name", None):
                        stack.append((child, depth + 1))

        headings: list[dict] = []
        skipped_levels: list[dict] = []
        prev_level: int | None = None

        for tag in soup.find_all(self.HEADING_TAGS):
            level = int(tag.name[1])
            text = " ".join(tag.get_text(" ", strip=True).split())
            headings.append({"level": level, "text": text[:100]})

            if prev_level is not None and level > prev_level + 1:
                skipped_levels.append({
                    "from": f"h{prev_level}",
                    "to": f"h{level}",
                    "heading": text[:60],
                })
            prev_level = level

        h1_count = sum(1 for h in headings if h["level"] == 1)

        return {
            "total_elements": total_elements,
            "max_dom_depth": max_depth,
            "deep_dom_warning": max_depth > 25,
            "h1_count": h1_count,
            "heading_count": len(headings),
            "skipped_levels": skipped_levels,
            "headings_preview": headings[:25],
        }


# ============================================================
# 4. PRIORITY QUEUE / MIN-HEAP FOR RECOMMENDATIONS
# ============================================================

class PriorityIssueHeap:
    def __init__(self):
        self._heap: list[tuple[int, int, str]] = []
        self._seen: set[str] = set()
        self._seq: int = 0

    def push(self, message: str, priority: int = 3) -> None:
        cleaned = " ".join((message or "").split()).strip()
        if not cleaned:
            return

        dedup_key = cleaned.lower()
        if dedup_key in self._seen:
            return

        self._seen.add(dedup_key)
        self._seq += 1
        rank = priority if priority in (1, 2, 3) else 3
        heapq.heappush(self._heap, (rank, self._seq, cleaned))

    def extend(self, items: list[tuple[int, str]]) -> None:
        for priority, message in items:
            self.push(message=message, priority=priority)

    def to_sorted_list(self) -> list[dict]:
        temp_heap = list(self._heap)
        heapq.heapify(temp_heap)
        ordered = []

        while temp_heap:
            rank, _, msg = heapq.heappop(temp_heap)
            label = "high" if rank == 1 else "medium" if rank == 2 else "low"
            ordered.append({
                "priority": label,
                "rank": rank,
                "message": msg,
            })

        return ordered


# ============================================================
# 5. LRU CACHE (ORDERED DICT + TTL) FOR FAST REPEAT AUDITS
# ============================================================

class AuditLRUCache:
    def __init__(self, max_size: int = 64, ttl_seconds: int = 300):
        self.max_size = max(1, max_size)
        self.ttl_seconds = max(1, ttl_seconds)
        self._store: OrderedDict[str, tuple[float, dict]] = OrderedDict()

    def get(self, key: str) -> dict | None:
        norm_key = normalize_url(key) or key
        entry = self._store.get(norm_key)
        if entry is None:
            return None

        timestamp, payload = entry
        if (time.monotonic() - timestamp) > self.ttl_seconds:
            del self._store[norm_key]
            return None

        self._store.move_to_end(norm_key)
        return payload

    def put(self, key: str, payload: dict) -> None:
        norm_key = normalize_url(key) or key
        now = time.monotonic()

        if norm_key in self._store:
            self._store[norm_key] = (now, payload)
            self._store.move_to_end(norm_key)
            return

        if len(self._store) >= self.max_size:
            self._store.popitem(last=False)

        self._store[norm_key] = (now, payload)

    def stats(self) -> dict:
        return {
            "size": len(self._store),
            "max_size": self.max_size,
            "ttl_seconds": self.ttl_seconds,
        }
