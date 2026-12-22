"""runner.wait 的判丢逻辑：ComfyUI 中途重启后要尽快报错，而不是空等到超时。

    /usr/bin/python3 -m unittest tests.test_runner_wait

不连 ComfyUI，用假客户端 + 假时钟，秒级跑完。"""
from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import runner  # noqa: E402


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FakeClient:
    """history / in_queue 按脚本逐次返回，用完后一直重复最后一个。"""

    def __init__(self, hist, queue):
        self.hist, self.queue, self.interrupted = list(hist), list(queue), False

    def _next(self, seq):
        return seq.pop(0) if len(seq) > 1 else seq[0]

    def history(self, prompt_id):
        return self._next(self.hist)

    def in_queue(self, prompt_id):
        return self._next(self.queue)

    def interrupt(self):
        self.interrupted = True


class Host(runner.ProgressMixin):
    def __init__(self):
        self.lock = threading.Lock()
        self.stage, self.step, self.max_step, self.node = "", 0, 0, ""
        self._stop = False
        self.logs = []

    def log(self, s):
        self.logs.append(s)


class WaitTest(unittest.TestCase):
    def run_wait(self, client, timeout=7200):
        clock = FakeClock()
        with mock.patch.object(runner, "time", clock):
            try:
                return Host().wait(client, None, "pid", timeout=timeout), clock.t
            except RuntimeError as e:
                return e, clock.t

    def test_lost_after_restart(self):
        # 新进程：history 空、队列里也没有 → 几秒内判丢，不等两小时
        res, t = self.run_wait(FakeClient([{}], [False]))
        self.assertIsInstance(res, RuntimeError)
        self.assertIn("找不到这个任务", str(res))
        self.assertLess(t, 30)

    def test_finish_race_not_lost(self):
        # 第一次 history 还空、查队列时刚好跑完出队；下一轮 history 就有结果
        out = {"28": {"gifs": [{"filename": "a.mp4"}]}}
        res, _ = self.run_wait(FakeClient([{}, {"outputs": out}], [False]))
        self.assertEqual(res, out)

    def test_still_running_waits(self):
        # 一直在队列里：不判丢，最后走超时
        res, _ = self.run_wait(FakeClient([{}], [True]), timeout=60)
        self.assertIn("生成超时", str(res))

    def test_queue_unknown_waits(self):
        # /queue 查不到（None）：不下结论，照常等
        res, _ = self.run_wait(FakeClient([{}], [None]), timeout=60)
        self.assertIn("生成超时", str(res))


if __name__ == "__main__":
    unittest.main()
