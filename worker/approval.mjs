// STEP [39] Telegram receipt intake. GitHub owns approval and publishing.
const utf8 = new TextEncoder();
const CHAT_PREFIX = "digest-chat-v1\n";
const RECEIPT_PREFIX = "digest-webhook-v1\n";

async function sign(key, value) {
  return crypto.subtle.sign("HMAC", key, utf8.encode(value));
}

async function hexSign(key, value) {
  const bytes = new Uint8Array(await sign(key, value));
  return Array.from(bytes, (n) => n.toString(16).padStart(2, "0")).join("");
}

function photoFrom(photos) {
  return Array.isArray(photos) && photos.reduce((largest, photo) => {
    if (!photo || typeof photo.file_id !== "string") return largest;
    return !largest || photo.width * photo.height > largest.width * largest.height
      ? photo : largest;
  }, null);
}

export default {
  async fetch(request, env) {
    if (request.method !== "POST") return new Response(null, { status: 405 });
    if (!env.TELEGRAM_WEBHOOK_SECRET || !env.GITHUB_DISPATCH_TOKEN) {
      return new Response(null, { status: 503 });
    }

    const key = await crypto.subtle.importKey(
      "raw", utf8.encode(env.TELEGRAM_WEBHOOK_SECRET),
      { name: "HMAC", hash: "SHA-256" }, false, ["sign", "verify"],
    );
    const header = request.headers.get("X-Telegram-Bot-Api-Secret-Token") || "";
    const correct = await sign(key, env.TELEGRAM_WEBHOOK_SECRET);
    if (!(await crypto.subtle.verify("HMAC", key, correct, utf8.encode(header)))) {
      return new Response(null, { status: 401 });
    }

    let update;
    try {
      update = await request.json();
    } catch {
      return new Response(null, { status: 400 });
    }

    const callback = update?.callback_query;
    const message = callback ? callback.message : update?.message;
    const user = callback ? callback.from : message?.from;
    const chatId = message?.chat?.id;
    const photo = callback ? null : photoFrom(message?.photo);
    const action = callback ? callback.data : "photo";
    if (!Number.isSafeInteger(update?.update_id) ||
        !Number.isSafeInteger(message?.message_id) ||
        !Number.isSafeInteger(chatId) || chatId <= 0 ||
        message.chat.type !== "private" || user?.id !== chatId ||
        (callback ? !["approve", "reject"].includes(action) || !callback.id : !photo)) {
      return new Response(null, { status: 200 });
    }

    const body = {
      action,
      message_id: message.message_id,
      update_id: update.update_id,
      issued_at: Math.floor(Date.now() / 1000),
      peer: await hexSign(key, CHAT_PREFIX + chatId),
    };
    if (photo) {
      body.file_id = photo.file_id;
      body.sent_at = message.date;
    }
    const receipt = JSON.stringify(body);
    const signature = await hexSign(key, RECEIPT_PREFIX + receipt);
    try {
      const response = await fetch(
        `https://api.github.com/repos/${env.GITHUB_REPOSITORY}/actions/workflows/telegram_webhook.yml/dispatches`,
        {
          method: "POST",
          headers: {
            Accept: "application/vnd.github+json",
            Authorization: `Bearer ${env.GITHUB_DISPATCH_TOKEN}`,
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2026-03-10",
            "User-Agent": "linkedin-ai-digest",
          },
          body: JSON.stringify({ ref: env.GITHUB_REF, inputs: { receipt, signature } }),
          signal: AbortSignal.timeout(8000),
        },
      );
      if (!response.ok) return new Response(null, { status: 503 });
    } catch {
      return new Response(null, { status: 503 });
    }
    if (callback) {
      return Response.json({
        method: "answerCallbackQuery",
        callback_query_id: callback.id,
        text: "Tap received. Checking the current draft.",
      });
    }
    return new Response(null, { status: 200 });
  },
};
