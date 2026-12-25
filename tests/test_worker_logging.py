import logging
import pickle
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from unittest.mock import Mock
from unittest.mock import call
from unittest.mock import patch

import pytest

from _pytask.worker_logging import capture_logs
from _pytask.worker_logging import session_logs


def test_concurrent_logging():
    barrier = Barrier(2)
    root = logging.getLogger()
    before = root.level, root.handlers.copy()

    def run(name):
        records = []
        with capture_logs(records, logging.INFO):
            barrier.wait()
            logging.getLogger("worker").info("hello %s", name, extra={"data": barrier})
        return pickle.loads(pickle.dumps(records))  # noqa: S301

    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(run, ["a", "b"])
    assert [r["msg"] for r in a + b] == ["hello a", "hello b"]
    assert isinstance(a[0]["data"], str)
    assert (root.level, root.handlers) == before


def test_overlapping_capture_configures_root_once():
    root = logging.getLogger()
    original = root.level
    handlers = root.handlers.copy()

    def fail():
        with capture_logs([], logging.DEBUG):
            with capture_logs([], logging.DEBUG):
                assert len(root.handlers) == len(handlers) + 1
            assert len(root.handlers) == len(handlers) + 1
            msg = "failed"
            raise RuntimeError(msg)

    with patch.object(root, "setLevel", wraps=root.setLevel) as set_level:
        with pytest.raises(RuntimeError, match="failed"):
            fail()
        assert set_level.call_args_list == [
            call(min(original, logging.DEBUG)),
            call(original),
        ]
    assert root.level == original
    assert root.handlers == handlers


@pytest.mark.parametrize("local", [True, False])
def test_numeric_logging_extra(local):
    records = []
    with capture_logs(records, logging.WARNING, local=local):
        logging.getLogger("worker").warning("price", extra={"price": Decimal("1.23")})
    record = records[0]
    if not local:
        payload = pickle.loads(pickle.dumps(record))  # noqa: S301
        record = logging.makeLogRecord(payload)
    assert logging.Formatter("%(price).2f %(message)s").format(record) == "1.23 price"


@pytest.mark.parametrize("exclusive", [True, False])
def test_unattributed_log_routing(exclusive):
    records = []
    session = Mock()
    with session_logs(session), ThreadPoolExecutor(1) as pool:
        # Start the thread outside the context even on free-threaded Python.
        pool.submit(int).result()
        with capture_logs(records, logging.WARNING, exclusive=exclusive):
            pool.submit(logging.warning, "child").result()
        assert len(records) == int(exclusive)
        assert session.emit.call_count == int(not exclusive)
