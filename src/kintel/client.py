import functools
import io
import itertools
import json
import logging
import math
import time
from collections.abc import Callable, Iterator
from contextlib import redirect_stdout, suppress
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from kintel.store import counted, to_number

log = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}
MIN_INTERVAL, MAX_INTERVAL, SPEEDUP = 2.0, 8.0, 0.05
MAX_TRIES, TRIES_AFTER_FAILURE = 6, 2
MAX_WAIT, TIMEOUT = 120, 60
PAGE_SIZE = 100
SIGN_IN_HELP = "Kaggle sign-in failed; set up your own API token as described at https://www.kaggle.com/docs/api"


def status_of(error: Exception) -> int | None:
    for source in (getattr(error, "response", None), error):
        for name in ("status_code", "status"):
            if isinstance(status := getattr(source, name, None), int):
                return status
    return None


def transient(error: Exception) -> bool:
    status = status_of(error)
    return status in RETRY_STATUS if status else isinstance(error, OSError) and not error.filename


def retry_after(error: Exception) -> float:
    headers = getattr(getattr(error, "response", None), "headers", None) or {}
    asked = headers.get("Retry-After")
    with suppress(TypeError, ValueError):
        return (parsedate_to_datetime(asked) - datetime.now(UTC)).total_seconds()
    return to_number(asked) or 0


def unreachable(error: Exception) -> SystemExit:
    return SystemExit(f"kintel: Kaggle cannot be reached ({type(error).__name__}), so run this again later")


def pages(fetch: Callable[[int], list | None]) -> Iterator:
    for page in itertools.count(1):
        batch = fetch(page)
        if not batch:
            return
        yield from batch


class KaggleClient:
    def __init__(self, api: Any) -> None:
        self.api = api
        self.interval, self.tries = MIN_INTERVAL, MAX_TRIES
        self.last_call, self.last_requests = 0.0, 1

    def call(self, fetch: Callable, *args: Any, requests: int = 1, **options: Any) -> Any:
        for attempt in itertools.count(1):
            time.sleep(max(0, self.last_requests * self.interval - (time.monotonic() - self.last_call)))
            self.last_call, self.last_requests = time.monotonic(), requests
            try:
                answer = fetch(*args, **options)
            except Exception as err:
                status, wait = status_of(err), max(2**attempt, retry_after(err))
                if wait > MAX_WAIT or (status == 429 and attempt == self.tries):
                    pause = counted(math.ceil(wait / 60), "minute")
                    raise SystemExit(f"kintel: Kaggle asks for a pause, so run this again in {pause}") from err
                if not transient(err):
                    raise
                if attempt == self.tries:
                    if not status and self.tries == TRIES_AFTER_FAILURE:
                        self.check_connection()
                    self.tries = TRIES_AFTER_FAILURE
                    raise
                if status == 429:
                    self.interval = min(self.interval * 2, MAX_INTERVAL)
                log.warning("%s failed (%s, status %s); retrying", fetch.__name__, type(err).__name__, status)
                time.sleep(wait)
            else:
                self.interval, self.tries = max(MIN_INTERVAL, self.interval - SPEEDUP), MAX_TRIES
                return answer

    def check_connection(self) -> None:
        try:
            self.api.kernels_list(page_size=1)
        except Exception as err:
            raise unreachable(err) from err

    def topics(self, comp: str) -> Iterator:
        fetch = self.api.competition_list_topics
        return pages(lambda page: self.call(fetch, comp, sort_by="recent", page=page).topics)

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
            import requests

            requests.Session.send = functools.partialmethod(requests.Session.send, timeout=TIMEOUT)
            from kaggle import api

            api.args, api.already_printed_version_warning = [], True
            if not getattr(api, "_authenticated", False):
                api.authenticate()
        if not str(api.config_values.get("token")).isprintable():
            raise ValueError
    except SystemExit:
        raise PermissionError(SIGN_IN_HELP) from None
    except Exception as err:
        if transient(err):
            raise unreachable(err) from None
        raise PermissionError(f"{SIGN_IN_HELP} ({type(err).__name__})") from None
    return KaggleClient(api)
