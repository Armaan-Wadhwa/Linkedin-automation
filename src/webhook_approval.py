"""STEP [39] Authenticate webhook receipts and claim a draft before publishing."""

import argparse
import hashlib
import hmac
import json
import logging
import os
import re
import time
from datetime import datetime, timezone

import approve

log = logging.getLogger(__name__)
MAX_RECEIPT_AGE_S = 24 * 60 * 60


def _digest(secret, message):
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def _verified_receipt(receipt, signature, secret, chat_id):
    if not secret or not chat_id or not receipt or len(receipt) > 2048:
        raise ValueError("Missing or oversized webhook receipt")
    if not re.fullmatch(r"[0-9a-f]{64}", signature or "") or not hmac.compare_digest(
        signature, _digest(secret, "digest-webhook-v1\n" + receipt)
    ):
        raise ValueError("Webhook signature did not match")
    payload = json.loads(receipt)
    if not isinstance(payload, dict):
        raise ValueError("Invalid webhook receipt")
    peer = payload.get("peer")
    if not isinstance(peer, str) or not hmac.compare_digest(
        peer, _digest(secret, "digest-chat-v1\n" + chat_id.strip())
    ):
        raise ValueError("Webhook sender did not match the configured Telegram chat")
    if any(type(payload.get(k)) is not int or payload[k] <= 0
           for k in ("message_id", "update_id", "issued_at")):
        raise ValueError("Invalid webhook message metadata")
    age = int(time.time()) - payload["issued_at"]
    if not -60 <= age <= MAX_RECEIPT_AGE_S:
        raise ValueError("Webhook receipt is outside its validity window")
    action = payload.get("action")
    if action not in ("approve", "reject", "photo"):
        raise ValueError("Unsupported webhook action")
    return payload


def record(receipt, signature, secret, chat_id, claim):
    """Persist a verified action locally. The workflow pushes it before finish."""
    payload = _verified_receipt(receipt, signature, secret, chat_id)
    if not re.fullmatch(r"\d+:\d+", claim):
        raise ValueError("Missing workflow claim ID")
    state = approve._load_state()
    if state is None:
        raise OSError("Cannot read the current draft")
    if state is approve._MISSING or state.get("status") != "awaiting_approval":
        log.info("No draft awaiting approval")
        return None
    if approve._is_expired(state.get("created_utc")):
        log.info("Ignoring a webhook update for an expired draft")
        return None
    action = payload["action"]
    if action == "photo":
        sent_at = payload.get("sent_at")
        file_id = payload.get("file_id")
        if type(sent_at) is not int or not isinstance(file_id, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,512}", file_id
        ):
            raise ValueError("Invalid Telegram photo")
        created = datetime.fromisoformat(state["created_utc"]).timestamp()
        previous = state.get("webhook_photo") or {}
        if sent_at < created or previous.get("update_id", 0) >= payload["update_id"]:
            return None
        state["webhook_photo"] = {"file_id": file_id, "update_id": payload["update_id"]}
    else:
        if payload["message_id"] != state.get("telegram_message_id"):
            log.info("Ignoring a webhook tap for a different Telegram draft")
            return None
        state["status"] = "posting" if action == "approve" else "rejected"
        state["webhook_claim"] = claim
        state["decided_utc"] = datetime.now(timezone.utc).isoformat()
        state["callback_update_id"] = payload["update_id"]
    if not approve._save_state(state):
        raise OSError("Cannot save the verified webhook update")
    log.info("Verified Telegram webhook action: %s", action)
    return action


def finish(claim):
    """Apply the already committed decision only in the workflow attempt that claimed it."""
    state = approve._load_state()
    if state is None:
        return 1
    if (not claim or state is approve._MISSING or state.get("webhook_claim") != claim
            or state.get("status") not in ("posting", "rejected")):
        return 0
    token, chat_id = approve.telegram_api.credentials()
    if not token:
        return 1
    message_id = state["telegram_message_id"]
    if state["status"] == "rejected":
        approve._confirm(token, chat_id, message_id, {}, "rejected")
        return 0

    photo = state.get("webhook_photo")
    override = approve._download_override_photo(token, photo["file_id"]) if photo else None
    approve._confirm(token, chat_id, message_id, {}, "approved", skip_message=True)
    result = approve._post_approved_draft(expected_status="posting", override_path=override)
    approve._announce_outcome(token, chat_id, *result)
    return 0 if result[0] else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("record", "finish"))
    args = parser.parse_args()
    run_id, attempt = os.getenv("GITHUB_RUN_ID"), os.getenv("GITHUB_RUN_ATTEMPT")
    claim = f"{run_id}:{attempt}" if run_id and attempt else ""
    if args.step == "finish":
        return finish(claim)
    try:
        action = record(
            os.getenv("TELEGRAM_APPROVAL_RECEIPT"), os.getenv("TELEGRAM_APPROVAL_SIGNATURE"),
            os.getenv("TELEGRAM_WEBHOOK_SECRET"), os.getenv(approve.config.TELEGRAM_CHAT_ID_ENV),
            claim,
        )
        if action:
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                output.write(f"action={action}\n")
    except (ValueError, OSError, KeyError) as exc:
        # JSONDecodeError text can include fragments of an untrusted receipt.
        log.error("Webhook receipt or state could not be verified (%s)", type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    raise SystemExit(main())
