import pytest
from bolkhata.seed import seed
from bolkhata.workflow import Engine, Injection
from bolkhata.tools import ToolRunner


class Clock:
    def __init__(self): self.t = 1_800_000_000.0
    def __call__(self): return self.t
    def advance(self, s): self.t += s


@pytest.fixture
def env(tmp_path):
    db = str(tmp_path / "t.db")
    seed(db)
    clock, inj = Clock(), Injection()
    eng = Engine(db, clock=clock, inject=inj)
    return type("Env", (), {"db": db, "clock": clock, "inject": inj, "eng": eng, "tools": ToolRunner(eng)})
