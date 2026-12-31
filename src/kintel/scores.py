import logging
from itertools import dropwhile, takewhile

from kintel.client import KaggleClient

log = logging.getLogger(__name__)

SEARCH_PAGES = 2
LOOKUPS = 15


def by_order(refs: list[str], found: dict[str, float | None]) -> dict[str, float | None]:
    settled, waiting, above = {}, [], None
    for ref in refs:
        if ref not in found:
            waiting.append(ref)
            continue
        if above and found[above] == found[ref]:
            settled |= dict.fromkeys(waiting, found[ref])
        above, waiting = ref, []
    return settled


def middle_of_first_gap(refs: list[str], settled: set[str]) -> str | None:
    gap = list(takewhile(lambda ref: ref not in settled, dropwhile(settled.__contains__, refs)))
    return gap[len(gap) // 2] if gap else None


def find(client: KaggleClient, comp: str, titles: dict[str, str | None], top: int) -> dict[str, float | None]:
    refs, listed = list(titles), {ref.lower(): ref for ref in titles}
    found, tried = {}, set()

    def search(query: str, **options) -> None:
        for ref, score in client.search(query, **options).items():
            if ref.lower() in listed:
                found[listed[ref.lower()]] = score

    try:
        if refs:
            search(f'"{comp}"', n_pages=SEARCH_PAGES)
            search(f'"{comp}"', sort_by="dateUpdated")
        for _ in range(LOOKUPS):
            ref = middle_of_first_gap(refs[:top], {*found, *by_order(refs, found), *tried})
            if not ref:
                break
            tried.add(ref)
            search(titles[ref] or ref.split("/")[1])
    except Exception as err:
        log.warning("scores: a search failed, so some notebooks may have no score: %s", err)
    return {**by_order(refs, found), **found}
