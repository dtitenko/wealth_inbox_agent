import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from wia.extract import baseline


def test_parallel_extracts_share_one_client(monkeypatch):
    created = []

    def slow_client():
        created.append(1)
        time.sleep(0.05)
        usage = SimpleNamespace(input_tokens=1, output_tokens=1)
        resp = SimpleNamespace(usage=usage, stop_reason="end_turn", parsed_output=None)
        return SimpleNamespace(messages=SimpleNamespace(parse=lambda **_: resp))

    monkeypatch.setattr(baseline, "_client", None)
    monkeypatch.setattr(baseline.anthropic, "Anthropic", slow_client)
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(lambda _: baseline.extract(b"", "m"), range(8)))
    assert len(created) == 1
