import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lib.http import JSONHandler
from lib.nfsa import BASE, PAGE_RE, new_session, fetch, parse_level


class handler(JSONHandler):
    def run(self, query):
        page, val = query.get("page", ""), query.get("val", "")
        # Only report pages on the NFSA site may be requested.
        if not val or not PAGE_RE.fullmatch(page):
            return 400, {"ok": False, "error": "सही page और val आवश्यक हैं।"}
        kind, items = parse_level(fetch(new_session(), BASE + page, {"val": val}))
        return 200, {"ok": True, "kind": kind, "count": len(items), "items": items}
