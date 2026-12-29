"""Shared NFSA scraper helpers for Vercel Python functions."""
from __future__ import annotations

import base64
import re
import time
from urllib.parse import urljoin, urlparse, unquote
from requests import Session
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from bs4 import BeautifulSoup

BASE = "https://nfsa.up.gov.in/Food/citizen/"
FCS_HOME = "https://fcs.up.gov.in/"
DEFAULT_PAGE = urljoin(BASE, "Default.aspx")
TIMEOUT = (8, 25)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "hi-IN,hi;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": FCS_HOME,
    "Connection": "keep-alive",
}

class NFSAError(Exception):
    def __init__(self, message, stage="fetch", status=None):
        super().__init__(message)
        self.stage = stage
        self.status = status

def new_session():
    s = Session()
    retry = Retry(
        total=1, connect=1, read=0, backoff_factor=0.7,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET"])
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=4)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    s.headers.update(HEADERS)

    try:
        # Establish the ASP.NET session in the same order proven by local testing.
        r1 = s.get(FCS_HOME, timeout=TIMEOUT, allow_redirects=True)
        r1.raise_for_status()
        s.headers["Referer"] = FCS_HOME
        r2 = s.get(DEFAULT_PAGE, timeout=TIMEOUT, allow_redirects=True)
        r2.raise_for_status()
        if "ASP.NET_SessionId" not in s.cookies:
            # Some deployments may set the cookie on the citizen host only.
            s.get(BASE, timeout=TIMEOUT, allow_redirects=True)
        if not s.cookies:
            raise NFSAError("Session cookie नहीं मिली; NFSA ने session स्वीकार नहीं किया।", "session")
        s.headers["Referer"] = DEFAULT_PAGE
        return s
    except NFSAError:
        raise
    except Exception as exc:
        raise NFSAError(f"NFSA session शुरू नहीं हुआ: {exc}", "session") from exc

def fetch(session, url, params=None):
    try:
        response = session.get(url, params=params, timeout=TIMEOUT, allow_redirects=True)
        response.raise_for_status()
        body = response.text or ""
        if "window.location.href" in body and "fcs.up.gov.in" in body and len(body) < 5000:
            raise NFSAError("NFSA ने request को वापस FCS पर redirect किया; session/IP जाँचें।", "redirect", response.status_code)
        if not body.strip():
            raise NFSAError("NFSA से खाली response मिला।", "fetch", response.status_code)
        return body
    except NFSAError:
        raise
    except Exception as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        raise NFSAError(f"NFSA page fetch असफल: {exc}", "fetch", status) from exc

def _clean(text):
    return re.sub(r"\s+", " ", text or "").strip()

def _href_val(anchor):
    if not anchor:
        return None
    href = anchor.get("href", "") or ""
    if not href:
        return None
    # Handles query-string links and ASP.NET javascript postback-like URL parameters.
    # unquote() keeps "+" as "+"; parse_qs() would turn it into a space and break base64 values.
    query = urlparse(urljoin(BASE, href)).query
    for part in query.split("&"):
        key, sep, value = part.partition("=")
        if sep and key.lower() == "val" and value:
            return unquote(value)
    match = re.search(r"""val\s*=\s*['"]?([^&'"#)]+)""", href, re.I)
    return unquote(match.group(1)) if match else None

def _table_rows(soup, table_id):
    table = soup.find("table", id=table_id)
    if not table:
        raise NFSAError(f"HTML में #{table_id} table नहीं मिला। साइट का HTML बदल सकता है।", "parse")
    return table.find_all("tr")

def parse_towns(html):
    soup = BeautifulSoup(html, "lxml")
    output = []
    for table_id, area in (("tblUdata", "Urban"), ("tblRdata", "Rural")):
        table = soup.find("table", id=table_id)
        if not table:
            continue
        for tr in table.find_all("tr"):
            cells = tr.find_all(["td", "th"], recursive=False)
            if len(cells) < 2 or tr.find("th"):
                continue
            anchor = tr.find("a", href=True)
            val = _href_val(anchor)
            if not anchor or not val:
                continue
            values = [_clean(c.get_text(" ", strip=True)) for c in cells]
            output.append({
                "name": _clean(anchor.get_text(" ", strip=True)) or values[0],
                "val": val,
                "area_type": area,
                "cards": values[1] if len(values) > 1 else "",
                "beneficiaries": values[2] if len(values) > 2 else "",
            })
    if not output:
        raise NFSAError("District page से कोई town नहीं मिला; table IDs/HTML जाँचें।", "parse")
    return output

def _shop_id(code, val):
    """Long numeric code from the table if present, else the one inside the link value."""
    if re.fullmatch(r"\d{6,}", code):
        return code
    try:
        text = base64.b64decode(val + "=" * (-len(val) % 4)).decode("utf-8", "ignore")
    except ValueError:
        return ""
    match = re.search(r"#X#(\d+)", text)
    return match.group(1) if match else ""


def parse_shops(html):
    soup = BeautifulSoup(html, "lxml")
    rows = _table_rows(soup, "tbldata")
    output = []
    for tr in rows:
        cells = tr.find_all(["td", "th"], recursive=False)
        if len(cells) < 5 or tr.find("th"):
            continue
        # The shop name is in td[1]. Card count links are td[2] PHH and td[4] AAY.
        shop_name = _clean(cells[1].get_text(" ", strip=True))
        phh_anchor = cells[2].find("a", href=True)
        aay_anchor = cells[4].find("a", href=True)
        phh_val = _href_val(phh_anchor)
        aay_val = _href_val(aay_anchor)
        # Skip total/summary rows: a real shop row has at least one card link.
        if not (phh_val or aay_val):
            continue
        output.append({
            "shop_name": shop_name or "दुकान",
            "shop_code": _clean(cells[0].get_text(" ", strip=True)),
            "shop_id": _shop_id(_clean(cells[0].get_text(" ", strip=True)), phh_val or aay_val),
            "phh_count": _clean(cells[2].get_text(" ", strip=True)),
            "phh_val": phh_val,
            "aay_count": _clean(cells[4].get_text(" ", strip=True)),
            "aay_val": aay_val,
        })
    if not output:
        raise NFSAError("Shop table से दुकानें नहीं मिलीं; td index/HTML जाँचें।", "parse")
    return output

def parse_cards(html, card_type):
    soup = BeautifulSoup(html, "lxml")
    rows = _table_rows(soup, "tbldata")
    output = []
    for tr in rows:
        cells = tr.find_all(["td", "th"], recursive=False)
        if len(cells) < 7 or tr.find("th"):
            continue
        values = [_clean(c.get_text(" ", strip=True)) for c in cells]
        # Keep ration card numbers as strings; never cast to integer.
        output.append({
            "cr": values[0],
            "ration_card_no": values[1],
            "head_name": values[2],
            "father_husband": values[3],
            "mother_name": values[4],
            "units": values[5],
            "issue_date": values[6],
            "card_type": card_type.upper(),
        })
    if not output:
        # Empty data can be legitimate, but usually indicates changed markup.
        raise NFSAError("Card table में कोई data row नहीं मिली; NFSA HTML जाँचें।", "parse")
    return output

def json_error(exc):
    if isinstance(exc, NFSAError):
        return {"ok": False, "stage": exc.stage, "error": str(exc), "upstream_status": exc.status}
    return {"ok": False, "stage": "internal", "error": str(exc)}


PAGE_RE = re.compile(r"Report[A-Za-z_]+\.aspx", re.I)
CARD_PAGE = "reportregidwise.aspx"


def _link(anchor):
    """(page, val) for a report link, otherwise None."""
    page = urlparse(urljoin(BASE, anchor.get("href", ""))).path.rsplit("/", 1)[-1]
    val = _href_val(anchor)
    return (page, val) if val and PAGE_RE.fullmatch(page) else None


def parse_districts(html):
    out = []
    for a in BeautifulSoup(html, "lxml").find_all("a", href=True):
        link = _link(a)
        if link and link[0].lower() == "reportdistrictwise.aspx":
            out.append({"name": _clean(a.get_text(" ", strip=True)), "page": link[0], "val": link[1]})
    if not out:
        raise NFSAError("Default page से कोई जिला नहीं मिला।", "parse")
    return out


def parse_level(html):
    """Return ("shops", rows) or ("places", rows), whichever the page holds."""
    soup = BeautifulSoup(html, "lxml")
    links = [(a, _link(a)) for a in soup.find_all("a", href=True)]
    if any(l and l[0].lower() == CARD_PAGE for _, l in links):
        return "shops", parse_shops(html)
    out, seen = [], set()
    for a, link in links:
        tr = a.find_parent("tr")
        if not link or not tr or link in seen:
            continue
        row = tr.find_all("a", href=True)
        if a is not row[0]:  # one entry per table row
            continue
        seen.add(link)
        texts = [_clean(a.get_text(" ", strip=True))] + [_clean(c.get_text(" ", strip=True)) for c in tr.find_all("td")]
        name = next((t for t in texts if t and not t.replace(",", "").replace(".", "").isdigit()), texts[0])
        table = a.find_parent("table")
        area = {"tblUdata": "नगर निकाय", "tblRdata": "ब्लॉक"}.get(table.get("id") if table else None, "")
        out.append({"name": name, "page": link[0], "val": link[1], "area": area})
    if not out:
        raise NFSAError("इस page पर न दुकानें मिलीं, न अगला level।", "parse")
    return "places", out
