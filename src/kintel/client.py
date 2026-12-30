import io
import itertools
import json
import logging
import time
from collections.abc import Callable, Iterator
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}
MIN_INTERVAL, MAX_INTERVAL, SPEEDUP = 2.0, 8.0, 0.05
MAX_TRIES = 6
PAGE_SIZE = 100
SIGN_IN_HELP = "Kaggle sign-in failed; set up your own API token as described at https://www.kaggle.com/docs/api"


def status_of(error: Exception) -> int | None:
    for source in (getattr(error, "response", None), error):
        for name in ("status_code", "status"):
            if isinstance(status := getattr(source, name, None), int):
                return status
    return None


def pages(fetch: Callable[[int], list | None]) -> Iterator:
    for page in itertools.count(1):
        batch = fetch(page)
        if not batch:
            return
        yield from batch


class KaggleClient:
    def __init__(self, api: Any) -> None:
        self.api = api
        self.interval = MIN_INTERVAL
        self.last_call, self.last_requests = 0.0, 1

    def call(self, fetch: Callable, *args: Any, requests: int = 1, **options: Any) -> Any:
        for attempt in itertools.count(1):
            time.sleep(max(0, self.last_requests * self.interval - (time.monotonic() - self.last_call)))
            self.last_call, self.last_requests = time.monotonic(), requests
            try:
                answer = fetch(*args, **options)
            except Exception as err:
                status = status_of(err)
                transient = status in RETRY_STATUS if status else isinstance(err, OSError)
                if attempt == MAX_TRIES or not transient:
                    raise
                if status == 429:
                    self.interval = min(self.interval * 2, MAX_INTERVAL)
                log.warning("%s failed (%s, status %s); retrying", fetch.__name__, type(err).__name__, status)
                time.sleep(2**attempt)
            else:
                self.interval = max(MIN_INTERVAL, self.interval - SPEEDUP)
                return answer

    def topics(self, comp: str) -> list:
        fetch = self.api.competition_list_topics
        return list(pages(lambda page: self.call(fetch, comp, sort_by="new", page=page).topics))

    def thread(self, comp: str, topic_id: int) -> tuple[Any, list, list]:
        messages = self.call(self.api.competition_list_topic_messages, comp, topic_id, page_size=-1).messages or []
        show, comments, token = self.api.forums_topic_show, [], None
        while True:
            topic, page, token = self.call(show, topic_id, page_size=PAGE_SIZE, page_token=token, requests=2)
            comments += page or []
            if not token:
                return topic, messages, comments

    def notebooks(self, comp: str, sort_by: str, limit: int) -> list:
        options = {"competition": comp, "page_size": PAGE_SIZE, "sort_by": sort_by}
        listing = pages(lambda page: self.call(self.api.kernels_list, page=page, **options))
        return list(itertools.islice(listing, limit))

    def search(self, query: str, n_pages: int = 1, sort_by: str | None = None) -> dict[str, float | None]:
        options = {"document_types": ["notebook"], "sort_by": sort_by, "page_size": PAGE_SIZE}
        scores, token = {}, None
        for _ in range(n_pages):
            answer = self.call(self.api.search, query, page_token=token, **options)
            for found in answer.documents or []:
                if found.owner_user and found.kernel_document:
                    best, linked = found.kernel_document.best_public_score, found.kernel_document.has_linked_submission
                    scores[f"{found.owner_user.user_name}/{found.slug}"] = best if best or linked else None
            token = answer.next_page_token
            if not token:
                break
        return scores

    def pull(self, ref: str, folder: Path) -> tuple[Path, dict]:
        self.call(self.api.kernels_pull, ref, path=str(folder), metadata=True)
        details = folder / self.api.KERNEL_METADATA_FILE
        metadata = json.loads(details.read_text(encoding="utf-8"))
        details.unlink()
        (source,) = folder.iterdir()
        return source, metadata

    def leaderboard(self, comp: str, folder: Path) -> Path:
        self.call(self.api.competition_leaderboard_download, comp, str(folder))
        return folder / f"{comp}.zip"


def sign_in() -> KaggleClient:
    try:
        with redirect_stdout(io.StringIO()):
            from kaggle.api.kaggle_api_extended import KaggleApi

            api = KaggleApi()
            api.authenticate()
    except SystemExit:
        raise PermissionError(SIGN_IN_HELP) from None
    return KaggleClient(api)
