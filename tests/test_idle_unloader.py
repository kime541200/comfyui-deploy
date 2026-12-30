import unittest
from unittest.mock import MagicMock

from idle_unloader import IdleTracker, poll_once


class IdleTrackerTests(unittest.TestCase):
    def test_triggers_once_after_idle_timeout(self) -> None:
        tracker = IdleTracker(idle_seconds=600, last_activity=0.0)

        self.assertFalse(tracker.observe(busy=False, latest_prompt_id="p1", now=599.0))
        self.assertTrue(tracker.observe(busy=False, latest_prompt_id="p1", now=600.0))

        tracker.mark_unloaded()
        self.assertFalse(tracker.observe(busy=False, latest_prompt_id="p1", now=1200.0))

    def test_busy_queue_resets_idle_timer_and_rearms_unload(self) -> None:
        tracker = IdleTracker(idle_seconds=600, last_activity=0.0)

        self.assertTrue(tracker.observe(busy=False, latest_prompt_id="p1", now=600.0))
        tracker.mark_unloaded()

        self.assertFalse(tracker.observe(busy=True, latest_prompt_id="p1", now=700.0))
        self.assertFalse(tracker.observe(busy=False, latest_prompt_id="p1", now=1299.0))
        self.assertTrue(tracker.observe(busy=False, latest_prompt_id="p1", now=1300.0))

    def test_short_job_between_polls_detected_via_history_id(self) -> None:
        tracker = IdleTracker(idle_seconds=600, last_activity=0.0)

        self.assertFalse(tracker.observe(busy=False, latest_prompt_id="p1", now=500.0))
        # Job started and finished before the next poll; queue is idle again,
        # but latest_prompt_id changed from p1 to p2.
        self.assertFalse(tracker.observe(busy=False, latest_prompt_id="p2", now=590.0))
        self.assertFalse(tracker.observe(busy=False, latest_prompt_id="p2", now=1189.0))
        self.assertTrue(tracker.observe(busy=False, latest_prompt_id="p2", now=1190.0))

    def test_short_job_after_unload_rearms_tracker(self) -> None:
        tracker = IdleTracker(idle_seconds=600, last_activity=0.0)

        self.assertTrue(tracker.observe(busy=False, latest_prompt_id="p1", now=600.0))
        tracker.mark_unloaded()

        self.assertFalse(tracker.observe(busy=False, latest_prompt_id="p2", now=1000.0))
        self.assertTrue(tracker.observe(busy=False, latest_prompt_id="p2", now=1600.0))

    def test_poll_once_retries_if_free_memory_fails(self) -> None:
        client = MagicMock()
        client.is_busy.return_value = False
        client.latest_prompt_id.return_value = "p1"
        client.free_memory.side_effect = [OSError("connection reset"), None]

        tracker = IdleTracker(idle_seconds=600, last_activity=0.0)

        with self.assertRaises(OSError):
            poll_once(client, tracker, now=600.0)
        self.assertFalse(tracker.unloaded)

        self.assertTrue(poll_once(client, tracker, now=615.0))
        self.assertTrue(tracker.unloaded)
        self.assertEqual(client.free_memory.call_count, 2)


if __name__ == "__main__":
    unittest.main()
