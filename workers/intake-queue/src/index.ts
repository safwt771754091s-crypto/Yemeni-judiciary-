export interface Env {
  INTAKE_QUEUE: Queue<IntakePageMessage>;
  INTAKE_FILES: R2Bucket;
  INTAKE_QUEUE_TOKEN: string;
  AI: Ai;
  INTAKE_CALLBACK_URL: string;
  INTAKE_CALLBACK_TOKEN: string;
}

interface IntakePageMessage {
  job_id: string;
  file_index: number;
  page_index: number;
  object_key: string;
  page_image_key: string;
}

const MAX_PDF_BYTES = 25 * 1024 * 1024;
const MAX_PAGES = 100;

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
  });
}

function authorized(request: Request, token: string): boolean {
  const supplied = request.headers.get("authorization") || "";
  return Boolean(token) && supplied === `Bearer ${token}`;
}

function validUuid(value: unknown): value is string {
  return typeof value === "string" &&
    /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(value);
}

async function callback(env: Env, path: string, payload: unknown): Promise<void> {
  const base = env.INTAKE_CALLBACK_URL.replace(/\/$/, "");
  const response = await fetch(`${base}/api/v1/internal/intake-jobs${path}`, {
    method: "POST",
    headers: {
      "authorization": `Bearer ${env.INTAKE_CALLBACK_TOKEN}`,
      "X-Intake-Worker-Token": env.INTAKE_CALLBACK_TOKEN,
      "content-type": "application/json",
    },
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw new Error(`intake callback failed: HTTP ${response.status}`);
}

async function inspectAndEnqueue(
  request: Request,
  env: Env,
): Promise<Response> {
  if (!authorized(request, env.INTAKE_QUEUE_TOKEN)) return json({ error: "unauthorized" }, 401);

  let input: { job_id?: unknown; file_index?: unknown; object_key?: unknown; page_image_keys?: unknown };
  try { input = await request.json(); } catch { return json({ error: "invalid JSON" }, 400); }

  const { job_id, file_index, object_key } = input;
  if (!validUuid(job_id) || !Number.isInteger(file_index) || (file_index as number) < 0 ||
      typeof object_key !== "string" || !object_key.startsWith("intake/") ||
      object_key.includes("..") || object_key.length > 512) {
    return json({ error: "invalid job or object reference" }, 422);
  }

  const pageImageKeys = input.page_image_keys;
  const expectedPagePrefix = `intake/${object_key.split("/")[1]}/${job_id.replace(/-/g, "")}/pages/${file_index}/`;
  if (!Array.isArray(pageImageKeys) || pageImageKeys.length < 1 || pageImageKeys.length > MAX_PAGES ||
      pageImageKeys.some((key) => typeof key !== "string" || !key.startsWith(expectedPagePrefix) ||
        key.includes("..") || key.length > 512)) {
    return json({ error: "invalid rendered page references" }, 422);
  }
  await callback(env, "/register", { job_id, file_index, object_key, page_count: pageImageKeys.length });
  await env.INTAKE_QUEUE.sendBatch(pageImageKeys.map((page_image_key, page_index) => ({
    body: { job_id, file_index: file_index as number, page_index, object_key, page_image_key },
  })));
  return json({ accepted: true, job_id, file_index, page_count: pageImageKeys.length }, 202);
}

async function processPage(message: IntakePageMessage, env: Env): Promise<void> {
  if (!validUuid(message.job_id) || !Number.isInteger(message.file_index) ||
      !Number.isInteger(message.page_index) || message.file_index < 0 ||
      message.page_index < 0 || message.page_index >= MAX_PAGES ||
      typeof message.object_key !== "string" || !message.object_key.startsWith("intake/") ||
      message.object_key.includes("..")) {
    throw new Error("invalid queue message");
  }

  if (typeof message.page_image_key !== "string" ||
      !message.page_image_key.startsWith("intake/") || !message.page_image_key.includes("/pages/") ||
      message.page_image_key.includes("..")) throw new Error("invalid rendered page reference");
  const object = await env.INTAKE_FILES.get(message.page_image_key);
  if (!object || object.size < 1 || object.size > 12 * 1024 * 1024) throw new Error("rendered page image missing or too large");
  const bytes = new Uint8Array(await object.arrayBuffer());
  let binary = "";
  for (let offset = 0; offset < bytes.length; offset += 0x8000)
    binary += String.fromCharCode(...bytes.subarray(offset, offset + 0x8000));
  const dataUrl = "data:image/png;base64," + btoa(binary);
  const prompt = "انسخ النص الظاهر في هذه الصفحة من مستند قضائي يمني حرفياً قدر الإمكان. حافظ على ترتيب الأسطر والأسماء والأرقام والتواريخ وأرقام المواد. لا تلخص ولا تستنتج ولا تضف نصاً غير ظاهر. ضع [غير مقروء] للأجزاء التي يتعذر تمييزها. أعد النص المستخرج فقط.";
  const raw = await env.AI.run("@cf/google/gemma-4-26b-a4b-it", {
    messages: [
      { role: "system", content: "أنت محرك OCR دقيق للمستندات العربية. لا تخمّن النص المفقود." },
      { role: "user", content: [
        { type: "text", text: prompt },
        { type: "image_url", image_url: { url: dataUrl, detail: "high" } },
      ] },
    ],
    temperature: 0, max_tokens: 8192,
    chat_template_kwargs: { enable_thinking: false },
  } as any) as any;
  const extracted = raw?.choices?.[0]?.message?.content ?? raw?.response ?? "";
  if (typeof extracted !== "string" || !extracted.trim()) throw new Error("Workers AI returned an empty OCR result");
  await callback(env, "/page", {
    job_id: message.job_id, file_index: message.file_index, page_index: message.page_index,
    extracted_text: extracted,
  });
  await env.INTAKE_FILES.delete(message.page_image_key);
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    if (request.method === "POST" && url.pathname === "/enqueue-pdf") {
      try { return await inspectAndEnqueue(request, env); }
      catch (error) {
        return json({ error: error instanceof Error ? error.message : "queue request failed" }, 502);
      }
    }
    return json({ error: "not found" }, 404);
  },

  async queue(batch: MessageBatch<IntakePageMessage>, env: Env): Promise<void> {
    for (const message of batch.messages) {
      try {
        await processPage(message.body, env);
        message.ack();
      } catch (error) {
        console.error("intake page processing failed", {
          job_id: message.body?.job_id,
          file_index: message.body?.file_index,
          page_index: message.body?.page_index,
          error: error instanceof Error ? error.message : "unknown error",
        });
        if (message.attempts >= 5) {
          try {
            await callback(env, "/failed", {
              job_id: message.body?.job_id,
              file_index: message.body?.file_index,
              page_index: message.body?.page_index,
              error: error instanceof Error ? error.message : "page OCR failed",
            });
            if (typeof message.body?.page_image_key === "string") {
              await env.INTAKE_FILES.delete(message.body.page_image_key).catch(() => undefined);
            }
            message.ack();
          } catch (callbackError) {
            console.error("failed-page callback failed", callbackError);
            message.retry({ delaySeconds: 120 });
          }
        } else {
          message.retry({ delaySeconds: 60 });
        }
      }
    }
  },
};
