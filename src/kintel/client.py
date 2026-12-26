"""A paced wrapper over Kaggle's own `kaggle` package. Every call to Kaggle goes through here."""

import io
import json
import logging
import time
from contextlib import redirect_stdout
from pathlib import Path

log = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_INTERVAL = 8.0
SPEEDUP_STEP = 0.05
PAGE_SIZE = 100


def _status_of(exc: Exception) -> int | None:
    response = getattr(exc, "response", None)
    for source in (response, exc):
        status = getattr(source, "status_code", None) or getattr(source, "status", None)
        if isinstance(status, int):
            return status
    return None


def _is_transient(exc: Exception, status: int | None) -> bool:
    """Whether the same call can work later. A network failure is an OSError without a status."""
    return isinstance(exc, OSError) if status is None else status in RETRY_STATUS


def sign_in() -> "KaggleClient":
    """A client signed in with the user's own Kaggle credentials.

    The SDK signs in as soon as it is imported and prints a page of help when it cannot, so it is imported
    here, where a call to Kaggle is about to be made, and its output is dropped.
    """
    try:
        with redirect_stdout(io.StringIO()):
            from kaggle.api.kaggle_api_extended import KaggleApi

            api = KaggleApi()
            api.authenticate()
    except SystemExit:
        raise PermissionError(
            "Kaggle sign-in failed; set up your own API token as described at https://www.kaggle.com/docs/api"
        ) from None
    return KaggleClient(api)


class KaggleClient:
    """Thin wrapper over the Kaggle SDK that paces calls and retries transient failures.

    Kaggle limits requests per account, so all calls share one pace of one request per min_interval seconds. A call
    that makes several requests is followed by a gap for each of them. A 429 doubles the gap, up to MAX_INTERVAL,
    and each success trims it by SPEEDUP_STEP. Run one client at a time.
    """

    def __init__(self, api, min_interval: float = 2.0, max_tries: int = 6):
        self.api = api
        self.min_interval = min_interval
        self.max_tries = max_tries
        self.interval = min_interval
        self._last_call, self._last_requests = 0.0, 1

    def _call(self, fn, *args, requests: int = 1, **kwargs):
        """Call `fn` once the pace allows. `requests` is how many requests the call makes."""
        for attempt in range(1, self.max_tries + 1):
            wait = self._last_requests * self.interval - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call, self._last_requests = time.monotonic(), requests
            try:
                result = fn(*args, **kwargs)
            except Exception as exc:
                status = _status_of(exc)
                if attempt == self.max_tries or not _is_transient(exc, status):
                    raise
                if status == 429:
                    self.interval = min(self.interval * 2, MAX_INTERVAL)
                    log.info("rate limited; slowing to one request per %.2fs", self.interval)
                delay = 2**attempt
                log.warning("%s failed (%s, status %s); retry %d in %ds", fn.__name__, type(exc).__name__, status, attempt, delay)
                time.sleep(delay)
            else:
                self.interval = max(self.min_interval, self.interval - SPEEDUP_STEP)
                return result

    def topics(self, comp: str) -> list:
        """Title, dates and pinned flag of each of the competition's topics, without their messages."""
        out, page = [], 1
        while True:
            batch = self._call(self.api.competition_list_topics, comp, sort_by="new", page=page).topics or []
            if not batch:
                return out
            out.extend(batch)
            page += 1

    def topic_messages(self, comp: str, topic_id: int) -> list:
        """Message tree for a topic, including the opening post. Authors come back blank."""
        return self._call(self.api.competition_list_topic_messages, comp, topic_id, page_size=-1).messages or []

    def topic_show(self, topic_id: int):
        """Topic plus its comment tree, with the authors that `topic_messages` lacks.

        Each page is a call of its own, because the SDK would read them all with no gap between. Each such call makes
        two requests, one for the topic and one for the page.
        """
        out, token = [], None
        while True:
            topic, comments, token = self._call(
                self.api.forums_topic_show, topic_id, page_size=PAGE_SIZE, page_token=token, requests=2)
            out.extend(comments or [])
            if not token:
                return topic, out

    def _notebooks(self, comp: str, sort_by: str, limit: int) -> list:
        out, page = [], 1
        while len(out) < limit:
            batch = self._call(self.api.kernels_list, competition=comp, page=page, page_size=PAGE_SIZE, sort_by=sort_by)
            if not batch:
                break
            out.extend(batch)
            page += 1
        return out[:limit]

    def recent_notebooks(self, comp: str, limit: int) -> list:
        """The competition's most recently run notebooks."""
        return self._notebooks(comp, "dateRun", limit)

    def notebooks_by_score(self, comp: str, limit: int, low_wins: bool) -> list:
        """The competition's notebooks in the API's best-public-score order, without the scores.

        The API sorts scores up or down and does not know which end is best, so the caller says. A score can
        arrive a day or more after the notebook ran.
        """
        return self._notebooks(comp, "scoreAscending" if low_wins else "scoreDescending", limit)

    def search_notebooks(self, query: str, pages: int = 1, sort_by: str | None = None) -> list[tuple[str, float | None]]:
        """Ref and best public score of the public notebooks that match a free-text query.

        The API gives 0 both for a score of 0 and for no score. A linked submission marks a real 0.
        """
        out, token = [], None
        for _ in range(pages):
            response = self._call(self.api.search, query, document_types=["notebook"], sort_by=sort_by,
                                  page_size=100, page_token=token)
            for d in response.documents or []:
                if d.owner_user and d.kernel_document:
                    best, linked = d.kernel_document.best_public_score, d.kernel_document.has_linked_submission
                    out.append((f"{d.owner_user.user_name}/{d.slug}", best if best or linked else None))
            token = response.next_page_token
            if not token:
                break
        return out

    def pull_notebook(self, ref: str, dest: Path) -> tuple[Path, dict]:
        """Pull a notebook's latest source and metadata into an empty directory.

        The metadata carries the numeric kernel id and the input notebooks, which `kernels list` leaves blank.
        """
        self._call(self.api.kernels_pull, ref, path=str(dest), metadata=True)
        meta_path = dest / self.api.KERNEL_METADATA_FILE
        metadata = json.loads(meta_path.read_text(encoding="utf-8"))
        meta_path.unlink()
        pulled = [p for p in dest.iterdir() if p.is_file()]
        if len(pulled) != 1:
            raise RuntimeError(f"expected one source file from pulling {ref}, got {[p.name for p in pulled]}")
        return pulled[0], metadata

    def leaderboard(self, comp: str, dest: Path) -> Path:
        """Download the leaderboard as a zipped CSV, which carries the submission counts and team members that
        the API's other leaderboard call omits."""
        self._call(self.api.competition_leaderboard_download, comp, str(dest))
        return dest / f"{comp}.zip"
