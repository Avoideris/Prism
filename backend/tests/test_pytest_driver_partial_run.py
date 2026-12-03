import pytest

from app.runner import pytest_driver
from app.runner.pytest_driver import ExecSession


@pytest.mark.parametrize("record_all", [False, True])
def test_pytest_exception_after_results_is_failed_without_rerun(monkeypatch, record_all):
    cases = [{"id": 1, "name": "first"}, {"id": 2, "name": "second"}]
    session = ExecSession(cases=cases, case_map={})

    def interrupted(*args, **kwargs):
        count = len(cases) if record_all else 1
        for case in cases[:count]:
            session.record({"case_id": case["id"], "name": case["name"], "status": "passed"})
        raise RuntimeError("synthetic interruption")

    monkeypatch.setattr(pytest_driver, "pytest_available", lambda: True)
    monkeypatch.setattr(pytest_driver, "_allure_pytest_available", lambda: False)
    monkeypatch.setattr(pytest_driver, "_xhtml_available", lambda: False)
    monkeypatch.setattr(pytest_driver, "_MarkBookkeepingPlugin", lambda _: object())
    monkeypatch.setattr(pytest, "main", interrupted)
    monkeypatch.setattr(pytest_driver, "_run_direct", lambda _: pytest.fail("must not rerun"))

    outcome = pytest_driver._run_engine(session)

    assert outcome["engine"] == "pytest-interrupted"
    assert outcome["exit_code"] == 1
    assert len(session.results) == len(cases)
    assert session.failed == 1
    assert session.passed + session.failed + session.skipped == len(cases)
    assert session.results[-1]["status"] == "error"



def test_parallel_worker_exception_records_failure_and_collects_other_results(monkeypatch):
    cases = [{"id": 1, "name": "boom"}, {"id": 2, "name": "completed"}]
    session = ExecSession(cases=cases, case_map={}, workers=2)

    def run_one(local, item):
        if item.case["id"] == 1:
            raise RuntimeError("synthetic worker failure")
        return {"case_id": item.case["id"], "name": item.case["name"], "status": "passed"}

    monkeypatch.setattr(pytest_driver, "exec_item", run_one)
    pytest_driver._run_parallel(session)

    assert len(session.results) == 2
    assert [result["status"] for result in session.results] == ["error", "passed"]
    assert session.failed == 1
    assert session.passed == 1
