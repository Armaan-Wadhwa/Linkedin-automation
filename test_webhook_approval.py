"""STEP [39] Offline coverage for the signed Telegram approval boundary."""

import hashlib
import hmac
import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

import approve
import webhook_approval

SECRET = "test-webhook-secret"
CHAT = "47"
CLAIM = "100:1"


def digest(text):
    return hmac.new(SECRET.encode(), text.encode(), hashlib.sha256).hexdigest()


def receipt(**changes):
    body = {
        "action": "approve",
        "message_id": 62,
        "update_id": 908,
        "issued_at": int(time.time()),
        "peer": digest("digest-chat-v1\n" + CHAT),
    }
    body.update(changes)
    raw = json.dumps(body, separators=(",", ":"))
    return raw, digest("digest-webhook-v1\n" + raw)


class WebhookApprovalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "pending_post.json"
        self.draft = {
            "status": "awaiting_approval",
            "telegram_message_id": 62,
            "created_utc": (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat(),
            "draft": "Test draft",
        }
        self.path.write_text(json.dumps(self.draft), encoding="utf-8")
        patch = mock.patch.object(approve, "PENDING_POST_PATH", str(self.path))
        patch.start()
        self.addCleanup(patch.stop)

    def record(self, **changes):
        raw, sig = receipt(**changes)
        return webhook_approval.record(raw, sig, SECRET, CHAT, CLAIM)

    def state(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_forged_tap_cannot_modify_draft(self):
        raw, sig = receipt(action="reject")
        with self.assertRaises(ValueError):
            webhook_approval.record(raw.replace("reject", "approve"), sig, SECRET, CHAT, CLAIM)
        self.assertEqual(self.state(), self.draft)

    def test_stale_or_foreign_tap_leaves_draft_pending(self):
        self.assertIsNone(self.record(message_id=61))
        with self.assertRaises(ValueError):
            self.record(peer=digest("digest-chat-v1\n48"))
        with self.assertRaises(ValueError):
            self.record(issued_at=int(time.time()) - 86401)
        self.assertEqual(self.state(), self.draft)

    def test_even_a_signed_tap_cannot_approve_an_expired_draft(self):
        self.draft["created_utc"] = (datetime.now(timezone.utc) - timedelta(hours=27)).isoformat()
        self.path.write_text(json.dumps(self.draft), encoding="utf-8")
        self.assertIsNone(self.record())
        self.assertEqual(self.state(), self.draft)

    def test_match_claims_draft_only_once_and_still_requires_publish_step(self):
        with mock.patch.object(approve.post_linkedin, "post") as post:
            self.assertEqual(self.record(), "approve")
            self.assertEqual(self.state()["status"], "posting")
            self.assertEqual(self.record(), None)
            post.assert_not_called()

    def test_only_the_claiming_attempt_can_publish(self):
        self.record()
        with mock.patch.object(approve.telegram_api, "credentials", return_value=("t", CHAT)), \
             mock.patch.object(approve.telegram_api, "api_call"), \
             mock.patch.object(approve.post_linkedin, "post", return_value=(True, "urn:li:share:1", False)) as post:
            self.assertEqual(webhook_approval.finish("100:2"), 0)
            post.assert_not_called()
            self.assertEqual(webhook_approval.finish(CLAIM), 0)
            self.assertEqual(webhook_approval.finish(CLAIM), 0)
            post.assert_called_once()
        self.assertEqual(self.state()["status"], "posted")

    def test_reject_and_photo_never_publish(self):
        with mock.patch.object(approve.telegram_api, "credentials", return_value=("t", CHAT)), \
             mock.patch.object(approve.telegram_api, "api_call"), \
             mock.patch.object(approve.post_linkedin, "post") as post:
            self.assertEqual(self.record(action="photo", file_id="photo-1", sent_at=int(time.time())), "photo")
            self.assertEqual(self.state()["status"], "awaiting_approval")
            self.assertEqual(self.state()["webhook_photo"]["file_id"], "photo-1")
            self.assertEqual(self.record(action="reject", update_id=909), "reject")
            self.assertEqual(webhook_approval.finish(CLAIM), 0)
            post.assert_not_called()
        self.assertEqual(self.state()["status"], "rejected")

    def test_linkedin_failure_is_terminal_for_replayed_tap(self):
        self.record()
        with mock.patch.object(approve.telegram_api, "credentials", return_value=("t", CHAT)), \
             mock.patch.object(approve.telegram_api, "api_call"), \
             mock.patch.object(approve.post_linkedin, "post", return_value=(False, "ambiguous", False)) as post:
            self.assertEqual(webhook_approval.finish(CLAIM), 1)
            self.assertEqual(self.finish_duplicate(), 0)
            post.assert_called_once()
        self.assertEqual(self.state()["status"], "post_failed")

    def finish_duplicate(self):
        self.assertIsNone(self.record())
        return webhook_approval.finish(CLAIM)


if __name__ == "__main__":
    unittest.main()
