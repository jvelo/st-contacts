"""HTTP helpers of the CardDAV views."""


def etag_matches(header, etag, *, weak=False):
    """Whether an If-Match / If-None-Match *header* names *etag*.

    If-None-Match uses the weak comparison (RFC 9110 section 13.1.2), so a
    ``W/`` prefix is ignored there.
    """
    for raw in header.split(","):
        candidate = raw.strip()
        if weak:
            candidate = candidate.removeprefix("W/")
        if candidate in ("*", etag):
            return True
    return False
