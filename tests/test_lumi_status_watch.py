import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import lumi_status_watch as watch  # noqa: E402


def product(label="Elixpo", domain="elixpo.com", health="operational", available=True):
    return {
        "label": label,
        "domain": domain,
        "health": health,
        "healthAvailable": available,
        "recent": {"total": 10, "errors": 0},
        "uptime24hPct": 100.0,
        "uptimePct": 100.0,
    }


class LumiStatusWatchTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.state_file = Path(self.tmpdir.name) / ".lumi-state" / "status.json"
        self.orig_state = watch.STATE
        watch.STATE = self.state_file
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "DISCORD_BOT_TOKEN": "fake-token",
                "LUMI_STATUS_CHANNEL": "111",
                "LUMI_ALERTS_CHANNEL": "222",
            },
            clear=False,
        )
        self.env_patch.start()

    def tearDown(self):
        self.env_patch.stop()
        watch.STATE = self.orig_state
        self.tmpdir.cleanup()

    def write_state(self, data):
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(data))

    def read_state(self):
        return json.loads(self.state_file.read_text())

    def test_feed_unreadable_alerts_once_after_two_runs_and_recovers(self):
        self.write_state({"posted": {"Elixpo": "operational"}, "seen": {"Elixpo": "operational"}})

        with mock.patch.object(watch, "get_json", side_effect=urllib.error.URLError("boom")), \
             mock.patch.object(watch, "post", return_value=True) as mock_post:
            # First failure: records count, does not alert yet
            self.assertEqual(watch.main(), 0)
            self.assertEqual(mock_post.call_count, 0)
            state = self.read_state()
            self.assertEqual(state["feed_failures"], 1)
            self.assertFalse(state["feed_alerted"])
            self.assertEqual(state["posted"], {"Elixpo": "operational"})

            # Second failure: alerts #infra-alerts once
            self.assertEqual(watch.main(), 0)
            self.assertEqual(mock_post.call_count, 1)
            self.assertEqual(mock_post.call_args[0][0], "222")
            self.assertIn("unavailable", mock_post.call_args[0][1]["embeds"][0]["title"].lower())
            state = self.read_state()
            self.assertEqual(state["feed_failures"], 2)
            self.assertTrue(state["feed_alerted"])

            # Third failure: already alerted, does not spam
            self.assertEqual(watch.main(), 0)
            self.assertEqual(mock_post.call_count, 1)
            state = self.read_state()
            self.assertEqual(state["feed_failures"], 3)
            self.assertTrue(state["feed_alerted"])

        # Recovery: posts once to #infra-alerts and resets flags
        with mock.patch.object(watch, "get_json", return_value={"monitoringAvailable": True, "products": [product()]}), \
             mock.patch.object(watch, "post", return_value=True) as mock_post:
            self.assertEqual(watch.main(), 0)
            self.assertEqual(mock_post.call_count, 1)
            self.assertEqual(mock_post.call_args[0][0], "222")
            self.assertIn("recovered", mock_post.call_args[0][1]["embeds"][0]["title"].lower())
            state = self.read_state()
            self.assertEqual(state["feed_failures"], 0)
            self.assertFalse(state["feed_alerted"])

    def test_monitoring_unavailable_twice_alerts_and_failed_post_exits_1_and_persists(self):
        self.write_state({"posted": {"Elixpo": "operational"}, "seen": {"Elixpo": "operational"}, "feed_failures": 1, "feed_alerted": False})

        with mock.patch.object(watch, "get_json", return_value={"monitoringAvailable": False, "products": []}), \
             mock.patch.object(watch, "post", return_value=False) as mock_post:
            self.assertEqual(watch.main(), 1)
            self.assertEqual(mock_post.call_count, 1)
            state = self.read_state()
            self.assertEqual(state["feed_failures"], 2)
            self.assertFalse(state["feed_alerted"])

        # Retry succeeds on next run
        with mock.patch.object(watch, "get_json", return_value={"monitoringAvailable": False, "products": []}), \
             mock.patch.object(watch, "post", return_value=True) as mock_post:
            self.assertEqual(watch.main(), 0)
            self.assertEqual(mock_post.call_count, 1)
            state = self.read_state()
            self.assertEqual(state["feed_failures"], 3)
            self.assertTrue(state["feed_alerted"])

    def test_recovery_post_failure_exits_1_and_retries_next_run(self):
        self.write_state({"posted": {"Elixpo": "operational"}, "seen": {"Elixpo": "operational"}, "feed_failures": 2, "feed_alerted": True})

        with mock.patch.object(watch, "get_json", return_value={"monitoringAvailable": True, "products": [product()]}), \
             mock.patch.object(watch, "post", return_value=False):
            self.assertEqual(watch.main(), 1)
            state = self.read_state()
            self.assertTrue(state["feed_alerted"])
            self.assertEqual(state["feed_failures"], 2)

        with mock.patch.object(watch, "get_json", return_value={"monitoringAvailable": True, "products": [product()]}), \
             mock.patch.object(watch, "post", return_value=True) as mock_post:
            self.assertEqual(watch.main(), 0)
            self.assertEqual(mock_post.call_count, 1)
            state = self.read_state()
            self.assertFalse(state["feed_alerted"])
            self.assertEqual(state["feed_failures"], 0)

    def test_change_not_marked_posted_when_all_channels_fail_and_retries(self):
        self.write_state({"posted": {"Elixpo": "operational"}, "seen": {"Elixpo": "outage"}})
        feed = {"monitoringAvailable": True, "products": [product(health="outage")]}

        # Both #status and #infra-alerts fail
        with mock.patch.object(watch, "get_json", return_value=feed), \
             mock.patch.object(watch, "post", return_value=False) as mock_post:
            self.assertEqual(watch.main(), 1)
            self.assertEqual(mock_post.call_count, 2)
            state = self.read_state()
            self.assertEqual(state["posted"]["Elixpo"], "operational")
            self.assertEqual(state["seen"]["Elixpo"], "outage")

        # Next run retries and succeeds
        with mock.patch.object(watch, "get_json", return_value=feed), \
             mock.patch.object(watch, "post", return_value=True) as mock_post:
            self.assertEqual(watch.main(), 0)
            self.assertEqual(mock_post.call_count, 2)
            state = self.read_state()
            self.assertEqual(state["posted"]["Elixpo"], "outage")

    def test_partial_channel_failure_marks_posted_but_exits_1(self):
        self.write_state({"posted": {"Elixpo": "operational"}, "seen": {"Elixpo": "degraded"}})
        feed = {"monitoringAvailable": True, "products": [product(health="degraded")]}

        with mock.patch.object(watch, "get_json", return_value=feed), \
             mock.patch.object(watch, "post", side_effect=[True, False]):
            self.assertEqual(watch.main(), 1)
            state = self.read_state()
            self.assertEqual(state["posted"]["Elixpo"], "degraded")

    def test_state_not_marked_posted_before_discord_accepts(self):
        self.write_state({"posted": {"Elixpo": "operational"}, "seen": {"Elixpo": "outage"}})
        feed = {"monitoringAvailable": True, "products": [product(health="outage")]}
        seen_on_disk_during_post = []

        def inspect_post(*args, **kwargs):
            seen_on_disk_during_post.append(self.read_state()["posted"]["Elixpo"])
            return True

        with mock.patch.object(watch, "get_json", return_value=feed), \
             mock.patch.object(watch, "post", side_effect=inspect_post):
            self.assertEqual(watch.main(), 0)

        self.assertEqual(seen_on_disk_during_post, ["operational", "operational"])
        self.assertEqual(self.read_state()["posted"]["Elixpo"], "outage")

    def test_missing_channels_fails_and_does_not_mark_posted(self):
        self.write_state({"posted": {"Elixpo": "operational"}, "seen": {"Elixpo": "outage"}})
        feed = {"monitoringAvailable": True, "products": [product(health="outage")]}

        with mock.patch.dict(
            os.environ,
            {
                "DISCORD_BOT_TOKEN": "",
                "LUMI_STATUS_WEBHOOK": "",
                "LUMI_ALERTS_WEBHOOK": "",
            },
            clear=False,
        ), mock.patch.object(watch, "get_json", return_value=feed):
            self.assertEqual(watch.main(), 1)
            self.assertEqual(self.read_state()["posted"]["Elixpo"], "operational")

    def test_first_run_after_feed_alert_still_posts_recovery_and_baselines(self):
        # No state file, two failed runs -> alerted, then first readable run
        with mock.patch.object(watch, "get_json", side_effect=urllib.error.URLError("down")), \
             mock.patch.object(watch, "post", return_value=True) as mock_post:
            self.assertEqual(watch.main(), 0)
            self.assertEqual(watch.main(), 0)
            self.assertEqual(mock_post.call_count, 1)

        with mock.patch.object(watch, "get_json", return_value={"monitoringAvailable": True, "products": [product(health="outage")]}), \
             mock.patch.object(watch, "post", return_value=True) as mock_post:
            self.assertEqual(watch.main(), 0)
            self.assertEqual(mock_post.call_count, 1)
            self.assertIn("recovered", mock_post.call_args[0][1]["embeds"][0]["title"].lower())
            state = self.read_state()
            self.assertEqual(state["posted"], {"Elixpo": "outage"})
            self.assertFalse(state["feed_alerted"])
            self.assertEqual(state["feed_failures"], 0)

    def test_post_handles_http_and_url_errors_without_leaking_secret(self):
        class DummyResp:
            def close(self):
                pass

        with mock.patch("urllib.request.urlopen", return_value=DummyResp()):
            self.assertTrue(watch.post("222", {"content": "ok"}, "super-secret-token"))

        http_err = urllib.error.HTTPError("https://discord.com/api/v10/webhooks/secret", 429, "Too Many", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=http_err):
            self.assertFalse(watch.post("https://discord.com/api/v10/webhooks/secret", {"content": "x"}))

        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
            self.assertFalse(watch.post("222", {"content": "x"}, "super-secret-token"))


if __name__ == "__main__":
    unittest.main()
