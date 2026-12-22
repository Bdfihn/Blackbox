from blackbox import llm
from blackbox.llm import OllamaGateway


class _Client:
    def __init__(self, failures):
        self.failures = failures

    def list(self):
        if self.failures:
            self.failures -= 1
            raise ConnectionError("starting")


def test_startup_waits_for_ollama_that_is_still_booting(test_config, monkeypatch):
    monkeypatch.setattr(llm, "READY_RETRY_SECS", 0)
    gateway = OllamaGateway(test_config)
    gateway._client = _Client(failures=3)
    assert gateway.wait_until_ready()


def test_startup_gives_up_on_ollama_that_never_comes(test_config, monkeypatch):
    monkeypatch.setattr(llm, "READY_TIMEOUT_SECS", 0)
    gateway = OllamaGateway(test_config)
    gateway._client = _Client(failures=99)
    assert not gateway.wait_until_ready()
