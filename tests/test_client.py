import sys
from types import ModuleType, SimpleNamespace

import pytest

from kintel import client as client_module
from kintel.client import KaggleClient, sign_in


class Failure(OSError):
    def __init__(self, status):
        self.status = status


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(client_module.time, "sleep", lambda seconds: None)
    return KaggleClient(SimpleNamespace())


def _failing(statuses):
    calls = []

    def fetch():
        calls.append(1)
        if len(calls) <= len(statuses):
            raise Failure(statuses[len(calls) - 1])
        return "done"

    return fetch, calls


def test_calls_start_two_seconds_apart(client, monkeypatch):
    waits = []
    monkeypatch.setattr(client_module.time, "sleep", waits.append)
    monkeypatch.setattr(client_module.time, "monotonic", lambda: 100.0)
    client._call(lambda: None)
    client._call(lambda: None)
    assert waits == [2.0]


def test_a_call_that_makes_several_requests_is_followed_by_a_gap_for_each(client, monkeypatch):
    clock, starts = [100.0], []
    monkeypatch.setattr(client_module, "time", SimpleNamespace(
        monotonic=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)))
    client.api.competition_list_topic_messages = lambda comp, topic_id, page_size: starts.append(clock[0]) or SimpleNamespace(messages=[])
    client.api.forums_topic_show = lambda topic_id, page_size, page_token: starts.append(clock[0]) or ("topic", [], "")
    for topic_id in (1, 2):
        client.topic_messages("comp", topic_id)
        client.topic_show(topic_id)
    assert starts == [100.0, 102.0, 106.0, 108.0]


def test_a_rate_limit_doubles_the_gap_and_a_success_trims_it(client):
    fetch, calls = _failing([429])
    assert client._call(fetch) == "done"
    assert len(calls) == 2 and client.interval == pytest.approx(3.95)
    client._call(lambda: None)
    assert client.interval == pytest.approx(3.90)


def test_the_gap_never_exceeds_the_ceiling_or_falls_below_the_floor(client):
    fetch, _ = _failing([429] * 5)
    client._call(fetch)
    assert client.interval == pytest.approx(client_module.MAX_INTERVAL - client_module.SPEEDUP_STEP)
    client.interval = client.min_interval
    client._call(lambda: None)
    assert client.interval == client.min_interval


def test_a_permanent_error_is_raised_at_once_and_a_transient_one_after_the_last_try(client):
    fetch, calls = _failing([404])
    with pytest.raises(Failure):
        client._call(fetch)
    assert len(calls) == 1
    fetch, calls = _failing([503] * 10)
    with pytest.raises(Failure):
        client._call(fetch)
    assert len(calls) == client.max_tries


@pytest.mark.parametrize("error, tries", [(ValueError("Kernel slug must be at least five characters"), 1),
                                          (ConnectionError("reset"), 6), (TimeoutError("slow"), 6)])
def test_without_a_status_only_a_network_failure_is_tried_again(client, error, tries):
    calls = []

    def fetch():
        calls.append(1)
        raise error

    with pytest.raises(type(error)):
        client._call(fetch)
    assert len(calls) == tries


def test_a_thread_is_read_whole(client):
    def messages(comp, topic_id, page_size):
        assert page_size == -1
        return SimpleNamespace(messages=["all"])

    pages = {None: (["a", "b"], "next"), "next": (["c"], "")}
    client.api.competition_list_topic_messages = messages
    client.api.forums_topic_show = lambda topic_id, page_size, page_token: ("topic", *pages[page_token])
    assert client.topic_messages("comp", 1) == ["all"]
    assert client.topic_show(1) == ("topic", ["a", "b", "c"])


def test_topics_are_read_page_by_page_until_an_empty_page(client):
    pages = {1: ["a", "b"], 2: ["c"]}
    client.api.competition_list_topics = lambda comp, sort_by, page: SimpleNamespace(topics=pages.get(page))
    assert client.topics("comp") == ["a", "b", "c"]


def test_notebooks_by_score_stops_at_the_number_asked_for(client):
    client.api.kernels_list = lambda competition, page, page_size, sort_by: [f"{sort_by}-{page}-{i}" for i in range(3)]
    assert client.notebooks_by_score("comp", 4, low_wins=False) == [*(f"scoreDescending-1-{i}" for i in range(3)), "scoreDescending-2-0"]
    assert client.notebooks_by_score("comp", 1, low_wins=True) == ["scoreAscending-1-0"]


def test_recent_notebooks_go_by_run_date_and_end_at_the_limit_or_an_empty_page(client):
    pages = {1: ["a", "b"], 2: ["c"]}
    asked = []
    client.api.kernels_list = lambda competition, page, page_size, sort_by: asked.append((page, sort_by)) or pages.get(page)
    assert client.recent_notebooks("comp", 2) == ["a", "b"] and asked == [(1, "dateRun")]
    assert client.recent_notebooks("comp", 9) == ["a", "b", "c"]


def test_a_refused_sign_in_is_one_error_and_prints_nothing(monkeypatch, capsys):
    class Api:
        def authenticate(self):
            print("a page of help")
            sys.exit(1)

    module = ModuleType("kaggle.api.kaggle_api_extended")
    module.KaggleApi = Api
    for name in ("kaggle", "kaggle.api"):
        monkeypatch.setitem(sys.modules, name, ModuleType(name))
    monkeypatch.setitem(sys.modules, "kaggle.api.kaggle_api_extended", module)
    with pytest.raises(PermissionError, match="Kaggle sign-in failed"):
        sign_in()
    assert capsys.readouterr().out == ""


def test_pull_notebook_returns_the_source_file_and_its_metadata(client, tmp_path):
    client.api.KERNEL_METADATA_FILE = "kernel-metadata.json"

    def pull(ref, path, metadata):
        (tmp_path / "nb.ipynb").write_text("{}")
        (tmp_path / "kernel-metadata.json").write_text('{"id_no": 7}')

    client.api.kernels_pull = pull
    assert client.pull_notebook("a/nb", tmp_path) == (tmp_path / "nb.ipynb", {"id_no": 7})
    (tmp_path / "extra.txt").write_text("x")
    with pytest.raises(RuntimeError, match="expected one source file"):
        client.pull_notebook("a/nb", tmp_path)


def test_search_reads_the_pages_asked_for_and_tells_a_real_zero_from_no_score(client):
    def document(owner, slug, best, linked):
        return SimpleNamespace(owner_user=owner and SimpleNamespace(user_name=owner), slug=slug,
                               kernel_document=SimpleNamespace(best_public_score=best, has_linked_submission=linked))

    pages = {None: ([document("a", "x", 0.3, False), document("a", "y", 0.0, True)], "t"),
             "t": ([document("a", "z", 0.0, False), document(None, "w", 0.1, True)], "u"), "u": ([document("a", "late", 0.9, True)], "")}
    asked = []

    def search(query, document_types, sort_by, page_size, page_token):
        asked.append((query, document_types, sort_by, page_size))
        return SimpleNamespace(documents=pages[page_token][0], next_page_token=pages[page_token][1])

    client.api.search = search
    assert client.search_notebooks("q", 2, "votes") == [("a/x", 0.3), ("a/y", 0.0), ("a/z", None)]
    assert asked == [("q", ["notebook"], "votes", 100)] * 2
    assert client.search_notebooks("q", 9)[-1] == ("a/late", 0.9)
