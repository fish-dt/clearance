import pytest

from clearance.agents import ScriptedRuntime
from clearance.data.generate import generate
from clearance.executors import DuckExecutor
from clearance.knowledge import Knowledge
from clearance.ledger import MemoryLedger
from clearance.pipeline import Deps
from clearance.policy import Policy


@pytest.fixture(autouse=True)
def _kb_env(monkeypatch):
    """Tests run without a Bedrock Knowledge Base, so they opt in to the packaged files explicitly."""
    monkeypatch.delenv("KNOWLEDGE_BASE_ID", raising=False)
    monkeypatch.setenv("KB_ALLOW_LOCAL", "true")


@pytest.fixture(scope="session")
def data(tmp_path_factory):
    return generate(tmp_path_factory.mktemp("data"))


@pytest.fixture(scope="session")
def engine(data):
    return DuckExecutor.from_csv(data["safe"])


@pytest.fixture
def policy():
    return Policy.load()


@pytest.fixture
def make_deps(engine, policy):
    def _make(**handlers):
        defaults = {"router": lambda p: '{"intent":"query","confidence":0.9,"reason":"t"}',
                    "librarian": lambda p: "context", "explainer": lambda p: "ok"}
        runtime = ScriptedRuntime(**{**defaults, **handlers})
        return Deps(runtime, engine, MemoryLedger(policy.daily_query_budget), Knowledge.offline_files(), policy)
    return _make
