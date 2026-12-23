"""The facts of one HTML page (standard library parser)."""
import re
from html.parser import HTMLParser


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.meta = {}                  # name / property -> content
        self.h1 = []
        self.images = []                # [(src, alt or None)]
        self.links = []                 # [href]
        self.assets = []                # sub-resource URLs
        self.canonical = None
        self.forms = 0
        self.structured = False
        self.viewport = False
        self.words = []
        self._in = []
        self.feed(html)
        self.close()
        self.text = " ".join(self.words)

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag in ("title", "h1", "script", "style"):
            self._in.append(tag)
        if tag == "h1":
            self.h1.append("")
        if tag == "meta":
            key = (a.get("name") or a.get("property") or "").lower()
            if key:
                self.meta[key] = a.get("content", "")
            self.viewport |= key == "viewport"
        elif tag == "img":
            self.images.append((a.get("src") or a.get("data-src") or "", a.get("alt") if "alt" in a else None))
            if self.h1 and "h1" in self._in:
                self.h1[-1] += a.get("alt", "")
            self.assets.append(a.get("src", ""))
        elif tag == "a" and a.get("href"):
            self.links.append(a["href"].strip())
        elif tag == "link":
            rel = a.get("rel", "").lower()
            if "canonical" in rel:
                self.canonical = a.get("href")
            elif "stylesheet" in rel:
                self.assets.append(a.get("href", ""))
        elif tag in ("script", "iframe", "video", "audio", "source"):
            if a.get("src"):
                self.assets.append(a["src"])
            if a.get("type") == "application/ld+json":
                self.structured = True
        elif tag == "form":
            self.forms += 1
        self.structured |= "itemtype" in a

    def handle_endtag(self, tag):
        if self._in and tag == self._in[-1]:
            self._in.pop()

    def handle_data(self, data):
        where = self._in[-1] if self._in else None
        if where in ("script", "style"):
            return
        if where == "title":
            self.title += data
        elif where == "h1" and self.h1:
            self.h1[-1] += data
        if where != "title" and data.strip():
            self.words.append(data.strip())


PHONE_RE = re.compile(r"(?<![\w.])(\+?\d[\d ().\-]{7,16}\d)(?![\w.])")
