"""Offline validation of normalized external REST pages."""
def collect_pages(fetch_page, *, max_pages):
    if type(max_pages) is not int or max_pages < 1:
        raise ValueError("Invalid page limit")
    cursor = None
    seen = set()
    rows = []
    for _ in range(max_pages):
        page = fetch_page(cursor)
        if not isinstance(page, dict) or not isinstance(page.get("items"), list):
            raise ValueError("Invalid page")
        if any(not isinstance(row, dict) for row in page["items"]):
            raise ValueError("Invalid record")
        if "next_cursor" not in page:
            raise ValueError("Missing pagination state")
        rows.extend(page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            return rows
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise ValueError("Invalid pagination cursor")
        seen.add(cursor)
    raise ValueError("Page limit exceeded")
