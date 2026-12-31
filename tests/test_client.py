import contextlib
import re
import subprocess
import sys
import traceback
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from kintel import client as module
from kintel.client import KaggleClient, sign_in, status_of


class Failure(OSError):
    def __init__(self, status, **headers):
        self.response = SimpleNamespace(status_code=status, headers=headers)


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=100.0, monotonic=lambda: clock.now)
    clock.sleep = lambda seconds: setattr(clock, "now", clock.now + seconds)
    monkeypatch.setattr(module, "time", clock)
    return clock


@pytest.fixture
def client(clock):
    return KaggleClient(SimpleNamespace())


def failing(*errors):
    def fetch():
        fetch.calls += 1
        if fetch.calls <= len(errors):
            raise errors[fetch.calls - 1]
        return "done"

    fetch.calls = 0
    return fetch


def test_the_kaggle_package_loads_and_has_every_call_that_kintel_makes(tmp_path):
    calls = set(re.findall(r"self\.api\.(\w+)", Path(module.__file__).read_text()))
    script = f"from kaggle import api; print([call for call in {calls} if not hasattr(api, call)])"
    done = subprocess.run([sys.executable, "-c", script], env={"HOME": str(tmp_path)}, capture_output=True, text=True)
    assert done.stdout.endswith("[]\n"), done.stderr


def test_a_call_that_makes_two_requests_is_followed_by_two_intervals(client, clock):
    starts = []
    client.api.competition_list_topic_messages = lambda *_, **__: (
        starts.append(clock.now) or SimpleNamespace(messages=[])
    )
    client.api.forums_topic_show = lambda *_, **__: starts.append(clock.now) or ("topic", [], "")
    for topic_id in (1, 2):
        client.thread("comp", topic_id)
    assert starts == [100, 102, 106, 108]


def test_a_rate_limit_doubles_the_interval_up_to_a_ceiling_and_a_success_trims_it_down_to_a_floor(client):
    assert client.call(failing(Failure(429))) == "done"
    assert client.interval == pytest.approx(3.95)
    client.call(failing(*[Failure(429)] * 5))
    assert client.interval == pytest.approx(7.95)
    for _ in range(200):
        client.call(failing())
    assert client.interval == 2


@pytest.mark.parametrize(
    "error, tries, waited",
    [
        (Failure(503), 6, 62),
        (ConnectionError("reset"), 6, 62),
        (TimeoutError("slow"), 6, 62),
        (Failure(404), 1, 0),
        (ValueError("the slug is too short"), 1, 0),
        (PermissionError(13, "denied", "nb.ipynb"), 1, 0),
    ],
)
def test_only_a_failure_that_may_pass_is_tried_again(client, clock, error, tries, waited):
    fetch = failing(*[error] * 10)
    with pytest.raises(type(error)):
        client.call(fetch)
    assert (fetch.calls, clock.now - 100) == (tries, waited)


def test_after_a_call_fails_for_good_the_next_ones_are_tried_less_until_one_succeeds(client):
    tries = []
    for errors in (10, 10, 0, 10):
        fetch = failing(*[Failure(503)] * errors)
        with contextlib.suppress(Failure):
            client.call(fetch)
        tries.append(fetch.calls)
    assert tries == [6, 2, 1, 6]


def test_two_calls_in_a_row_without_an_answer_end_the_run_only_if_kaggle_is_silent(client):
    client.api.kernels_list = Mock()
    fetch = failing(*[TimeoutError("slow")] * 20)
    for calls in (6, 8, 10):
        with pytest.raises(TimeoutError):
            client.call(fetch)
        assert fetch.calls == calls
    assert client.api.kernels_list.call_count == 2
    client.api.kernels_list.side_effect = ConnectionError("secret")
    with pytest.raises(
        SystemExit, match=r"^kintel: Kaggle cannot be reached \(ConnectionError\), so run this again later$"
    ):
        client.call(fetch)


def test_a_pause_that_kaggle_asks_for_is_kept(client, clock):
    date = format_datetime(datetime.now(UTC) + timedelta(seconds=60), usegmt=True)
    errors = (Failure(503, **{"Retry-After": asked}) for asked in ("90", date))
    assert client.call(failing(*errors)) == "done"
    assert clock.now - 100 == pytest.approx(150, abs=2)


@pytest.mark.parametrize(
    "error, tries, pause",
    [
        (Failure(429, **{"Retry-After": "86400"}), 1, "1,440 minutes"),
        (Failure(503, **{"Retry-After": "121"}), 1, "3 minutes"),
        (Failure(429, **{"Retry-After": "Fri, 01 Jan 2027"}), 6, "2 minutes"),
        (Failure(429), 6, "2 minutes"),
    ],
)
def test_a_long_pause_or_a_lasting_refusal_ends_the_run(client, error, tries, pause):
    fetch = failing(*[error] * 10)
    with pytest.raises(SystemExit, match=f"^kintel: Kaggle asks for a pause, so run this again in {pause}$"):
        client.call(fetch)
    assert fetch.calls == tries


def test_a_status_comes_from_the_response_or_from_the_error():
    error = OSError()
    assert (status_of(Failure(503)), status_of(error)) == (503, None)
    error.status = 429
    assert status_of(error) == 429


def test_topics_are_read_until_an_empty_page(client):
    pages = {1: ["a", "b"], 2: ["c"]}
    client.api.competition_list_topics = lambda comp, sort_by, page: SimpleNamespace(topics=pages.get(page))
    assert list(client.topics("comp")) == ["a", "b", "c"]


def test_a_thread_is_read_whole(client):
    sizes, pages = [], {None: (["a", "b"], "next"), "next": (["c"], "")}

    def messages(comp, topic_id, page_size):
        sizes.append(page_size)
        return SimpleNamespace(messages=["all"])

    client.api.competition_list_topic_messages = messages
    client.api.forums_topic_show = lambda topic_id, page_size, page_token: ("topic", *pages[page_token])
    assert client.thread("comp", 1) == ("topic", ["all"], ["a", "b", "c"])
    assert sizes == [-1]


def test_a_notebook_listing_ends_at_its_limit_or_at_an_empty_page(client):
    pages, asked = {1: ["a", "b"], 2: ["c"]}, []
    client.api.kernels_list = lambda page, sort_by, **_: asked.append((page, sort_by)) or pages.get(page)
    assert client.notebooks("comp", "dateRun", 2) == ["a", "b"]
    assert asked == [(1, "dateRun")]
    assert client.notebooks("comp", "dateRun", 9) == ["a", "b", "c"]


def test_a_search_reads_the_pages_asked_for_and_tells_a_score_of_zero_from_none(client):
    def document(owner, slug, best, linked):
        kernel = SimpleNamespace(best_public_score=best, has_linked_submission=linked)
        return SimpleNamespace(owner_user=owner and SimpleNamespace(user_name=owner), slug=slug, kernel_document=kernel)

    pages = {
        None: ([document("a", "x", 0.3, False), document("a", "y", 0.0, True)], "second"),
        "second": ([document("a", "z", 0.0, False), document(None, "no-owner", 0.1, True)], "third"),
        "third": ([document("a", "late", 0.9, True)], ""),
    }
    asked = []

    def search(query, page_token, **options):
        asked.append((query, options))
        documents, token = pages[page_token]
        return SimpleNamespace(documents=documents, next_page_token=token)

    client.api.search = search
    assert client.search("q", 2, "votes") == {"a/x": 0.3, "a/y": 0.0, "a/z": None}
    assert asked == [("q", {"document_types": ["notebook"], "sort_by": "votes", "page_size": 100})] * 2
    assert client.search("q", 9)["a/late"] == 0.9


def test_a_pull_gives_the_one_source_file_and_its_metadata(client, tmp_path):
    def pull(ref, path, metadata):
        (tmp_path / "nb.ipynb").write_text("{}")
        (tmp_path / "kernel-metadata.json").write_text('{"id_no": 7}')

    client.api.KERNEL_METADATA_FILE, client.api.kernels_pull = "kernel-metadata.json", pull
    assert client.pull("a/nb", tmp_path) == (tmp_path / "nb.ipynb", {"id_no": 7})
    (tmp_path / "extra.txt").write_text("x")
    with pytest.raises(ValueError):
        client.pull("a/nb", tmp_path)


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(requests.Session, "send", lambda self, request, **options: options)
    monkeypatch.setitem(sys.modules, "kaggle", ModuleType("kaggle"))
    sys.modules["kaggle"].api = SimpleNamespace(
        args=["--verbose"], config_values={"token": "secret"}, _authenticated=False
    )
    return sys.modules["kaggle"].api


@pytest.mark.parametrize(
    "error, outcome, message",
    [
        (SystemExit(1), PermissionError, r"^Kaggle sign-in failed; .*api$"),
        (
            PermissionError(13, "denied", "access_token"),
            PermissionError,
            r"^Kaggle sign-in failed; .* \(PermissionError\)$",
        ),
        (Failure(401), PermissionError, r"^Kaggle sign-in failed; .*api \(Failure\)$"),
        (
            ValueError("invalid header: Bearer secret"),
            PermissionError,
            r"^Kaggle sign-in failed; .*api \(ValueError\)$",
        ),
        (Failure(503), SystemExit, r"^kintel: Kaggle cannot be reached \(Failure\)"),
        (ConnectionError("secret"), SystemExit, r"^kintel: Kaggle cannot be reached \(ConnectionError\)"),
    ],
)
def test_a_failed_sign_in_is_one_line_that_tells_a_refusal_from_an_outage(api, capsys, error, outcome, message):
    def authenticate():
        print("a page of help")
        raise error

    api.authenticate = authenticate
    with pytest.raises(outcome, match=message) as caught:
        sign_in()
    assert capsys.readouterr().out == "" and "secret" not in "".join(traceback.format_exception(caught.value))


def test_a_token_that_cannot_go_in_a_header_is_refused_before_it_is_used(api):
    api._authenticated, api.config_values = True, {"token": "secret\n"}
    with pytest.raises(PermissionError, match=r"\(ValueError\)$"):
        sign_in()


def test_a_sign_in_is_made_once_and_every_request_has_a_time_limit_and_prints_nothing(api):
    api._authenticated = True
    assert sign_in().api is api and (api.args, api.already_printed_version_warning) == ([], True)
    assert requests.Session().send(None, stream=True) == {"timeout": 60, "stream": True}
