# -*- coding: utf-8 -*-
"""Import a recipe from a URL by reading schema.org Recipe metadata.

Stdlib only, deliberately - no requests/bs4 - so the container stays minimal.

Order of attack:
  1. JSON-LD  <script type="application/ld+json">   (by far the most common)
  2. Microdata itemtype="...schema.org/Recipe"      (fallback, older sites)
Both produce the SAME field names, so nothing downstream knows which ran.
Anything we cannot read is reported as unreadable. A partial parse is returned as
a partial with the fields it did find, never silently completed with guesses.
"""
import json, re, html, urllib.request, urllib.error
from html.parser import HTMLParser

UA = "Mozilla/5.0 (compatible; OurLists/1.0; personal recipe importer)"
TIMEOUT = 20
MAX_BYTES = 4 * 1024 * 1024


class _LdExtractor(HTMLParser):
    """Collect the text of every <script type="application/ld+json"> block."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks, self._grab = [], False

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "script":
            a = {k.lower(): (v or "").lower() for k, v in attrs}
            self._grab = "ld+json" in a.get("type", "")

    def handle_endtag(self, tag):
        if tag.lower() == "script":
            self._grab = False

    def handle_data(self, data):
        if self._grab and data.strip():
            self.blocks.append(data)


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,*/*"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        raw = r.read(MAX_BYTES)
        enc = r.headers.get_content_charset() or "utf-8"
    return raw.decode(enc, errors="replace")


def _walk(node):
    """Yield every dict in a nested JSON-LD structure (graphs, arrays, @graph)."""
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def _is_recipe(d):
    t = d.get("@type")
    if isinstance(t, list):
        return any(str(x).lower() == "recipe" for x in t)
    return str(t).lower() == "recipe"


def _text(v):
    if v is None:
        return ""
    if isinstance(v, str):
        # tags become a space so words don't fuse, then collapse the runs that creates
        return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", v))).strip()
    if isinstance(v, dict):
        return _text(v.get("text") or v.get("name") or "")
    if isinstance(v, list):
        return " ".join(_text(x) for x in v).strip()
    return str(v).strip()


def _steps(v):
    """instructions come as a string, a list of strings, or HowToStep/HowToSection."""
    out = []
    def add(s):
        s = _text(s)
        if s:
            out.append(s)
    if isinstance(v, str):
        # A single blob. Split BEFORE collapsing whitespace - _text() flattens newlines,
        # so splitting after it would always yield one giant step. Block-level tags are
        # separators too: real pages write steps as <p>..</p> or <br>-joined lines.
        blob = re.sub(r"(?i)<\s*(br|/p|/li|/div)\s*/?>", "\n", html.unescape(v))
        parts = [_text(p) for p in re.split(r"\r?\n+", blob)]
        parts = [p for p in parts if p]
        out.extend(parts if parts else ([_text(v)] if _text(v) else []))
    elif isinstance(v, list):
        for item in v:
            if isinstance(item, dict) and str(item.get("@type", "")).lower() == "howtosection":
                for sub in item.get("itemListElement", []) or []:
                    add(sub)
            else:
                add(item)
    elif isinstance(v, dict):
        add(v)
    return [s for s in out if s]


ISO_DUR = re.compile(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", re.I)


def _seconds(v):
    """ISO-8601 duration -> seconds. 'PT1H30M' -> 5400. Returns None if unreadable."""
    if not v:
        return None
    s = _text(v)
    m = ISO_DUR.fullmatch(s.strip())
    if not m or not any(m.groups()):
        return None
    d, h, mi, sec = (int(x) if x else 0 for x in m.groups())
    total = d * 86400 + h * 3600 + mi * 60 + sec
    return total or None


def parse(page_html, url=""):
    """Return (recipe_dict | None, note). recipe_dict uses OUR field names."""
    ex = _LdExtractor()
    try:
        ex.feed(page_html)
    except Exception:
        pass
    node = None
    for block in ex.blocks:
        # strict=False tolerates raw newlines/tabs inside JSON strings, which real
        # recipe sites emit in descriptions often enough to matter (a strict parse
        # rejects the whole block and the import then reports "no metadata found",
        # which is a lie about the page).
        try:
            data = json.loads(block, strict=False)
        except Exception:
            # some sites emit trailing commas as well
            try:
                data = json.loads(re.sub(r",\s*([}\]])", r"\1", block), strict=False)
            except Exception:
                continue
        for d in _walk(data):
            if _is_recipe(d):
                node = d
                break
        if node:
            break
    if node is None:
        if re.search(r'itemtype=["\']https?://schema\.org/Recipe', page_html, re.I):
            # Signals "try microdata", which from_url() then does. parse() itself
            # stays JSON-LD-only so a caller can tell the two paths apart.
            return None, "MICRODATA"
        return None, "No schema.org Recipe metadata found on this page."

    ings = []
    for raw in (node.get("recipeIngredient") or node.get("ingredients") or []):
        t = _text(raw)
        if t:
            ings.append(t)
    steps = _steps(node.get("recipeInstructions"))

    yield_v = node.get("recipeYield")
    if isinstance(yield_v, list):
        yield_v = yield_v[0] if yield_v else None

    img = node.get("image")
    if isinstance(img, list):
        img = img[0] if img else None
    if isinstance(img, dict):
        img = img.get("url")

    author = node.get("author")
    if isinstance(author, list):
        author = author[0] if author else None
    source_name = _text(author.get("name") if isinstance(author, dict) else author)
    if not source_name:
        source_name = _text(node.get("publisher", {}).get("name") if isinstance(node.get("publisher"), dict) else "")
    if not source_name and url:
        source_name = re.sub(r"^www\.", "", (re.split(r"/+", url)[1] if "//" in url else url))

    rec = {
        "name": _text(node.get("name")) or "(untitled)",
        "note": _text(node.get("description")),
        "source_name": source_name,
        "source_url": _text(node.get("url")) or url,
        "prep_seconds": _seconds(node.get("prepTime")),
        "cook_seconds": _seconds(node.get("cookTime")) or _seconds(node.get("totalTime")),
        "servings": _text(yield_v),
        "image_url": _text(img),
        "ingredients": ings,
        "steps": steps,
    }
    missing = [k for k in ("ingredients", "steps") if not rec[k]]
    note = ""
    if missing:
        note = ("Read the page, but found no %s. Imported what was there - check it before cooking."
                % " or ".join(missing))
    return rec, note


def from_url(url):
    """Fetch + parse. Returns (recipe|None, note)."""
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    try:
        page = fetch(url)
    except urllib.error.HTTPError as e:
        return None, "The site returned HTTP %s. Some sites block automated fetches; open the page and use the manual form." % e.code
    except urllib.error.URLError as e:
        return None, "Could not reach that address (%s)." % e.reason
    except Exception as e:
        return None, "Could not fetch that page (%s)." % e.__class__.__name__
    rec, note = parse(page, url)
    if rec is None:
        # JSON-LD found nothing. Try the older markup before reporting failure -
        # parse() cannot do this itself, because it is also called directly by tests
        # that need to know which of the two paths answered.
        rec2, note2 = parse_microdata(page, url)
        if rec2 is not None:
            return rec2, note2
        if note == "MICRODATA":
            # The page declares microdata but the parse found nothing usable. Say that,
            # rather than leaking the internal signal word into a flash message.
            return None, ("This page declares schema.org microdata, but no readable recipe "
                          "could be pulled out of it. Use the manual form.")
    return rec, note


# --------------------------------------------------------- microdata -------
# The older half of schema.org: properties live in HTML attributes rather than in
# a JSON block. Tried only when JSON-LD found nothing, because JSON-LD is both more
# common and less ambiguous.
#
# THREE THINGS MAKE THIS HARDER THAN IT LOOKS, and each is handled below:
#
#   1. NESTING. `author` is nearly always its own itemscope holding a Person, so a
#      flat scan attributes that Person's `name` to the recipe and the recipe ends
#      up called "Jane Smith". A stack is not optional.
#   2. THE VALUE IS OFTEN AN ATTRIBUTE, NOT THE TEXT. <time datetime="PT30M">30
#      minutes</time> and <meta itemprop="recipeYield" content="4">. Reading the
#      text there gives "30 minutes", which _seconds() cannot parse, so the time
#      silently disappears. Per-tag attribute preference fixes it.
#   3. ONE PROPERTY, MANY VALUES. recipeIngredient repeats once per ingredient, so
#      every property collects into a list and the caller decides.

# Which attribute carries the value, by tag. Falls back to the element's text.
_VALUE_ATTR = {
    "meta": "content",
    "time": "datetime",
    "link": "href",
    "a": "href",
    "img": "src",
    "audio": "src",
    "video": "src",
    "source": "src",
    "object": "data",
    "data": "value",
}
# ...except when the property is text-bearing. <a itemprop="name">Chicken Pie</a>
# must give the words, not the link target.
_PREFER_TEXT = {"name", "recipeinstructions", "recipeingredient", "ingredients",
                "description", "recipeyield", "text", "headline"}
_VOID = {"meta", "link", "img", "br", "hr", "input", "source", "area", "base", "col"}


class _Item(object):
    """One itemscope: its type, its properties, and the property name it fills in
    its parent (None for the outermost)."""
    __slots__ = ("itemtype", "props", "prop_name")

    def __init__(self, itemtype, prop_name):
        self.itemtype = itemtype
        self.props = {}
        self.prop_name = prop_name

    def add(self, name, value):
        self.props.setdefault(name, []).append(value)


class _MicrodataExtractor(HTMLParser):
    """Collect every itemscope on the page, keeping nesting intact."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items = []          # every item seen, outermost and nested alike
        self._stack = []         # open itemscopes
        self._open = []          # (tag, item_or_None) for depth tracking
        self._text = []          # (item, prop_name, tag, [chunks]) being accumulated

    # -- helpers ----------------------------------------------------------
    def _current(self):
        return self._stack[-1] if self._stack else None

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        a = {k.lower(): (v if v is not None else "") for k, v in attrs}
        prop = a.get("itemprop")
        scope = "itemscope" in a

        if scope:
            item = _Item(a.get("itemtype", ""), prop)
            parent = self._current()
            if parent is not None and prop:
                parent.add(prop.lower(), item)      # nested object, not a string
            self.items.append(item)
            self._stack.append(item)
            self._open.append((tag, item))
            if tag in _VOID:                        # <meta itemscope> - closes at once
                self._close_scope(tag)
            return

        self._open.append((tag, None))

        if prop and self._current() is not None:
            name = prop.lower()
            attr = _VALUE_ATTR.get(tag)
            if attr and not (name in _PREFER_TEXT and tag not in ("meta", "time", "link")):
                val = a.get(attr, "")
                if val:
                    self._current().add(name, val)
                    if tag not in _VOID:
                        # value already taken from the attribute; do not also collect text
                        self._text.append((None, None, tag, []))
                    return
            if tag in _VOID:
                return
            self._text.append((self._current(), name, tag, []))

    def handle_data(self, data):
        if self._text:
            item, name, tag, chunks = self._text[-1]
            chunks.append(data)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self._text and self._text[-1][2] == tag:
            item, name, _t, chunks = self._text.pop()
            if item is not None:
                text = _text("".join(chunks))
                if text:
                    item.add(name, text)
        self._close_scope(tag)

    def _close_scope(self, tag):
        for i in range(len(self._open) - 1, -1, -1):
            if self._open[i][0] == tag:
                closed = self._open[i][1]
                del self._open[i:]
                if closed is not None and self._stack and self._stack[-1] is closed:
                    self._stack.pop()
                return


def _first(item, *names):
    """First value for the first property name that has one, as text."""
    for n in names:
        for v in item.props.get(n, []):
            if isinstance(v, _Item):
                t = _first(v, "name")
                if t:
                    return t
            else:
                t = _text(v)
                if t:
                    return t
    return ""


def _all(item, *names):
    out = []
    for n in names:
        for v in item.props.get(n, []):
            if isinstance(v, _Item):
                t = _first(v, "name", "text")
            else:
                t = _text(v)
            if t:
                out.append(t)
    return out


def parse_microdata(page_html, url=""):
    """Return (recipe_dict | None, note). Same field names as the JSON-LD path."""
    ex = _MicrodataExtractor()
    try:
        ex.feed(page_html)
    except Exception:
        pass
    node = None
    for item in ex.items:
        if re.search(r"schema\.org/Recipe/?$", item.itemtype or "", re.I):
            node = item
            break
    if node is None:
        return None, ""

    ings = _all(node, "recipeingredient", "ingredients")

    # Instructions may be repeated itemprops, one nested HowToStep each, or a single
    # blob. Hand a blob to _steps() so both parsers split it the same way.
    raw_steps = node.props.get("recipeinstructions", [])
    steps = []
    for v in raw_steps:
        if isinstance(v, _Item):
            t = _first(v, "text", "name")
            if t:
                steps.append(t)
        else:
            steps.extend(_steps(v))
    if len(raw_steps) == 1 and len(steps) == 1:
        steps = _steps(_text(raw_steps[0])) or steps

    author = _first(node, "author") or _first(node, "publisher")
    if not author and url:
        author = re.sub(r"^www\.", "", (re.split(r"/+", url)[1] if "//" in url else url))

    rec = {
        "name": _first(node, "name", "headline") or "(untitled)",
        "note": _first(node, "description"),
        "source_name": author,
        "source_url": _first(node, "url") or url,
        "prep_seconds": _seconds(_first(node, "preptime")),
        "cook_seconds": _seconds(_first(node, "cooktime")) or _seconds(_first(node, "totaltime")),
        "servings": _first(node, "recipeyield", "yield"),
        "image_url": _first(node, "image", "photo"),
        "ingredients": ings,
        "steps": steps,
    }
    missing = [k for k in ("ingredients", "steps") if not rec[k]]
    note = "Read this page as schema.org MICRODATA rather than JSON-LD."
    if missing:
        note += (" Found no %s - check it before cooking." % " or ".join(missing))
    return rec, note


# ------------------------------------------------------------- images ------
# Downloading a picture from an address a WEB PAGE gave us, rather than one the
# user typed, is a wider door than the rest of this module. The guards below are
# the price of opening it. Same posture as the HTML fetch (see README): it will
# request whatever address it is given, so do not paste addresses you would not
# open yourself.

IMAGE_MAX_BYTES = 8 * 1024 * 1024

# CONTENT SNIFFING IS THE AUTHORITY, not the URL and not the Content-Type header.
# A server can label anything image/jpeg, and a URL ending .jpg proves nothing at
# all. Match the actual first bytes or refuse the file.
_MAGIC = (
    (b"\xff\xd8\xff", ".jpg"),
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
)


def _sniff(data):
    """Return the extension the BYTES say this is, or None."""
    for magic, ext in _MAGIC:
        if data.startswith(magic):
            return ext
    # WEBP is 'RIFF' + 4 size bytes + 'WEBP', so it cannot be a simple prefix match
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def fetch_image(url):
    """Download one image. Returns (bytes, extension) or raises ValueError.

    Raises rather than returning None so the caller has to decide what to say; a
    silently skipped photo is the thing this is meant to avoid.
    """
    url = (url or "").strip()
    if not url:
        raise ValueError("No image address given.")
    if not re.match(r"^https?://", url, re.I):
        raise ValueError("Image address must start with http:// or https://.")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "image/*"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            # One byte past the cap, so a file that is exactly at the limit still
            # passes and anything larger is detected rather than silently truncated
            # into a corrupt image.
            data = r.read(IMAGE_MAX_BYTES + 1)
            ctype = (r.headers.get_content_type() or "").lower()
    except urllib.error.HTTPError as e:
        raise ValueError("The image address returned HTTP %s." % e.code)
    except urllib.error.URLError as e:
        raise ValueError("Could not reach the image address (%s)." % e.reason)
    except Exception as e:
        raise ValueError("Could not fetch the image (%s)." % e.__class__.__name__)

    if len(data) > IMAGE_MAX_BYTES:
        raise ValueError("That image is larger than %d MB." % (IMAGE_MAX_BYTES // (1024 * 1024)))
    if not data:
        raise ValueError("The image address returned nothing.")
    ext = _sniff(data)
    if not ext:
        # Name what the server CLAIMED, because "it said image/jpeg and it is not"
        # is the useful half of this message.
        raise ValueError("That address did not return an image (server called it '%s', and the "
                         "file does not start like a JPEG, PNG, WEBP or GIF)." % (ctype or "nothing"))
    return data, ext
