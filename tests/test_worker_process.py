"""Echte Filterprozesse testen. Der resource_tracker meldet Lecks erst beim Programmende."""
import os
import subprocess
import sys
import tempfile
import time
import unittest


def exercise_client():
    import common
    import engine
    from gui_base import TraceClient
    from PySide6.QtCore import QCoreApplication

    app = QCoreApplication([])
    client = TraceClient()
    errors, replies = [], []
    client.failed.connect(errors.append)
    client.finished.connect(lambda job, result, extra: replies.append((job, extra["prepared"])))

    def wait():
        end = time.monotonic() + 30
        while client.busy and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)
        assert not client.busy and not errors, errors

    with tempfile.TemporaryDirectory() as folder:
        try:
            path = os.path.join(folder, "bild.png")
            # Über der Schwelle für parallele Filter, mit Kanten quer über die Streifengrenze.
            image = common.shapes().resize((2000, 1600)).convert("RGBA")
            image.save(path)
            params = dict(engine.DEFAULTS, clustering="bw", median=2, scale=25)
            expected = engine.preprocess(image, params)
            client.request(1, path, params, True, ())
            wait()
            assert replies == [(1, (*expected.size, expected.tobytes()))]

            # Den laufenden Auftrag ersetzen, danach regulär im Leerlauf beenden.
            client.request(2, path, dict(params, median=4), False, ())
            client.request(3, path, params, False, ())
            wait()
            assert [job for job, _ in replies] == [1, 3]
        finally:
            client.shutdown()
        assert client._proc.exitcode == 0


class WorkerProcess(unittest.TestCase):
    def test_parallel_filter_cancel_and_shutdown(self):
        run = subprocess.run(
            [sys.executable, "-c", "from test_worker_process import exercise_client; exercise_client()"],
            cwd=os.path.dirname(os.path.abspath(__file__)),
            env={**os.environ, "SVGTRACER_CORES": "2"},
            capture_output=True, text=True, timeout=90)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertNotIn("leaked semaphore", run.stderr)
        self.assertNotIn("Traceback", run.stderr)
