"""Best public scores for Kaggle's top notebooks, from the API's search.

The notebook listing gives the order without the scores. The search gives a notebook's best score, but it matches
text across all of Kaggle, so a competition's own name brings back only some of the notebooks listed. The rest are
looked up by title, or settled by the order, because a notebook listed between two with the same score has that
score too.
"""

import logging

from kintel.client import KaggleClient

log = logging.getLogger(__name__)

SEARCH_PAGES = 2
LOOKUPS = 15


def by_order(refs: list[str], found: dict[str, float | None]) -> dict[str, float | None]:
    """Scores of the notebooks not in `found` that are listed between two with the same score, or between two with none."""
    out, waiting, above = {}, [], None
    for ref in refs:
        if ref not in found:
            waiting.append(ref)
            continue
        if above is not None and found[above] == found[ref]:
            out.update(dict.fromkeys(waiting, found[ref]))
        above, waiting = ref, []
    return out


def _middle_of_first_gap(refs: list[str], settled: set[str]) -> str | None:
    """The middle notebook of the first unbroken run of unsettled ones, so that one lookup can settle a whole tie."""
    gap = []
    for ref in refs:
        if ref not in settled:
            gap.append(ref)
        elif gap:
            break
    return gap[len(gap) // 2] if gap else None


def find(client: KaggleClient, comp: str, listing: list, top: int) -> dict[str, float | None]:
    """Best public scores of the first `top` notebooks of a listing in score order, and of any others met on the way.

    None means the notebook has no score. A notebook that is missing from the answer was not settled within LOOKUPS
    searches by title.
    """
    titles = {k.ref: k.title for k in listing}
    refs, listed = list(titles), {ref.lower(): ref for ref in titles}
    found, tried = {}, set()

    def search(query: str, pages: int = 1, sort_by: str | None = None) -> None:
        for ref, score in client.search_notebooks(query, pages, sort_by):
            if ref.lower() in listed:
                found[listed[ref.lower()]] = score

    if refs:
        search(f'"{comp}"', SEARCH_PAGES)
        search(f'"{comp}"', sort_by="dateUpdated")
    while len(tried) < LOOKUPS:
        ref = _middle_of_first_gap(refs[:top], {*found, *by_order(refs, found), *tried})
        if ref is None:
            break
        tried.add(ref)
        search(titles[ref] or ref.split("/")[1])
    out = {**by_order(refs, found), **found}
    log.info("scores: settled for %d of the top %d notebooks", sum(ref in out for ref in refs[:top]), len(refs[:top]))
    return out
