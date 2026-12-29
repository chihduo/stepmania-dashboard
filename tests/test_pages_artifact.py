import json
import subprocess
import unittest
from unittest.mock import call, patch

from ci import wait_for_pages_artifact as pages


def response(*artifacts):
    return json.dumps({"total_count": len(artifacts), "artifacts": artifacts}).encode()


class PagesArtifactTests(unittest.TestCase):
    def setUp(self):
        self.lookup = self.enterContext(patch.object(pages.subprocess, "check_output"))
        self.sleep = self.enterContext(patch.object(pages.time, "sleep"))
        self.enterContext(patch("builtins.print"))
        self.artifact = {"id": 123, "name": "github-pages-2", "workflow_run": {"id": 456},
                         "expired": False, "size_in_bytes": 4096}

    def wait(self):
        pages.wait_for_artifact("owner/dashboard", 456, "github-pages-2", 123)

    def test_exact_upload_ready(self):
        self.lookup.return_value = response(self.artifact)
        self.wait()
        self.lookup.assert_called_once_with([
            "gh", "api", "repos/owner/dashboard/actions/runs/456/artifacts?name=github-pages-2"
        ], timeout=10)
        self.sleep.assert_called_once_with(2)

    def test_delayed_listing_and_size(self):
        self.lookup.side_effect = [
            response(), response(dict(self.artifact, size_in_bytes=0)), response(self.artifact)
        ]
        self.wait()
        self.assertEqual(self.sleep.call_args_list, [call(2), call(2), call(4)])

    def test_transient_lookup_failure(self):
        self.lookup.side_effect = [
            subprocess.TimeoutExpired("gh", 10), subprocess.CalledProcessError(1, "gh"),
            response(self.artifact)
        ]
        self.wait()
        self.assertEqual(self.lookup.call_count, 3)

    def test_no_match_stops_after_bounded_wait(self):
        self.lookup.return_value = response()
        with self.assertRaisesRegex(RuntimeError, "Deployment skipped"):
            self.wait()
        self.assertEqual(self.lookup.call_count, 5)
        self.assertEqual(self.sleep.call_args_list, [call(n) for n in (2, 2, 4, 8, 16)])

    def test_wrong_expired_or_ambiguous_upload_fails_closed(self):
        for result, message in [
            (response(dict(self.artifact, id=789)), "Wrong"),
            (response(dict(self.artifact, workflow_run={"id": 457})), "Wrong"),
            (response(dict(self.artifact, expired=True)), "expired"),
            (response(self.artifact, dict(self.artifact, id=789)), "Ambiguous"),
        ]:
            with self.subTest(message=message):
                self.lookup.reset_mock()
                self.lookup.return_value = result
                with self.assertRaisesRegex(RuntimeError, message):
                    self.wait()
                self.lookup.assert_called_once()
