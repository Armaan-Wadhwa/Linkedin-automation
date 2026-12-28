import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import test from "node:test";

import worker from "./approval.mjs";

const env = {
  TELEGRAM_WEBHOOK_SECRET: "test-webhook-secret",
  GITHUB_DISPATCH_TOKEN: "test-repo-token",
  GITHUB_REPOSITORY: "owner/repo",
  GITHUB_REF: "main",
};
const mac = (value) => createHmac("sha256", env.TELEGRAM_WEBHOOK_SECRET)
  .update(value).digest("hex");
const callback = (data = "approve", id = 47) => ({
  update_id: 908,
  callback_query: {
    id: "test-callback",
    from: { id },
    message: { message_id: 62, chat: { id: 47, type: "private" } },
    data,
  },
});
const request = (update, secret = env.TELEGRAM_WEBHOOK_SECRET) =>
  new Request("https://worker.example/", {
    method: "POST",
    headers: { "X-Telegram-Bot-Api-Secret-Token": secret },
    body: JSON.stringify(update),
  });

test("rejects unauthenticated updates without calling GitHub", async (t) => {
  const dispatch = t.mock.method(globalThis, "fetch");
  assert.equal((await worker.fetch(request(callback(), "wrong"), env)).status, 401);
  assert.equal(dispatch.mock.callCount(), 0);
});

test("signs the callback without exposing the Telegram chat ID", async (t) => {
  const dispatch = t.mock.method(globalThis, "fetch", async () => new Response(null, { status: 204 }));
  const response = await worker.fetch(request(callback()), env);
  assert.equal(response.status, 200);
  assert.equal((await response.json()).method, "answerCallbackQuery");
  const [url, options] = dispatch.mock.calls[0].arguments;
  assert.match(url, /owner\/repo\/actions\/workflows\/telegram_webhook\.yml\/dispatches$/);
  const { inputs, ref } = JSON.parse(options.body);
  assert.equal(ref, "main");
  const body = JSON.parse(inputs.receipt);
  assert.equal(body.action, "approve");
  assert.equal(body.message_id, 62);
  assert.equal(body.peer, mac("digest-chat-v1\n47"));
  assert.equal(Object.hasOwn(body, "chat_id"), false);
  assert.equal(inputs.signature, mac("digest-webhook-v1\n" + inputs.receipt));
});

test("ignores other Telegram senders and unrecognized buttons", async (t) => {
  const dispatch = t.mock.method(globalThis, "fetch");
  assert.equal((await worker.fetch(request(callback("approve", 48)), env)).status, 200);
  assert.equal((await worker.fetch(request(callback("unknown")), env)).status, 200);
  assert.equal(dispatch.mock.callCount(), 0);
});

test("requests a Telegram retry when dispatch fails", async (t) => {
  t.mock.method(globalThis, "fetch", async () => new Response(null, { status: 503 }));
  assert.equal((await worker.fetch(request(callback("reject")), env)).status, 503);
});

test("forwards an image separately from a decision", async (t) => {
  const dispatch = t.mock.method(globalThis, "fetch", async () => new Response(null, { status: 204 }));
  const response = await worker.fetch(request({
    update_id: 999,
    message: {
      message_id: 63, chat: { id: 47, type: "private" }, from: { id: 47 },
      date: 1798400000,
      photo: [{ width: 64, height: 64, file_id: "thumbnail" },
        { width: 512, height: 512, file_id: "high-res" }],
    },
  }), env);
  assert.equal(response.status, 200);
  const payload = JSON.parse(JSON.parse(dispatch.mock.calls[0].arguments[1].body).inputs.receipt);
  assert.equal(payload.action, "photo");
  assert.equal(payload.file_id, "high-res");
});
