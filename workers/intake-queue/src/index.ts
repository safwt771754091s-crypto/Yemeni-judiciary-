export interface Env {
  INTAKE_QUEUE: Queue<IntakePageMessage>;
  INTAKE_FILES: R2Bucket;
  INTAKE_QUEUE_TOKEN: string;
  OCR_SERVICE_URL: string;
  OCR_SERVICE_TOKEN: string;
  INTAKE_CALLBACK_URL: string;
  INTAKE_CALLBACK_TOKEN: string;
}

interface IntakePageMessage {
  job_id: string;
  file_index: number;
  page_index: number;
  object_key: string;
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

  let input: { job_id?: unknown; file_index?: unknown; object_key?: unknown };
  try { input = await request.json(); } catch { return json({ error: "invalid JSON" }, 400); }

  const { job_id, file_index, object_key } = input;
  if (!validUuid(job_id) || !Number.isInteger(file_index) || (file_index as number) < 0 ||
      typeof object_key !== "string" || !object_key.startsWith("intake/") ||
      object_key.includes("..") || object_key.length > 512) {
    return json({ error: "invalid job or object reference" }, 422);
  }

  const object = await env.INTAKE_FILES.get(object_key);
  if (!object) return json({ error: "uploaded object not found" }, 404);
  if (object.size < 1 || object.size > MAX_PDF_BYTES) {
    return json({ error: "PDF size is outside the supported range" }, 413);
  }
  const prefix = new Uint8Array(await object.slice(0, 5).arrayBuffer());
  if (new TextDecoder().decode(prefix) !== "%PDF-") {
    return json({ error: "only PDF files are accepted by the page queue" }, 415);
  }

  const pdf = await object.arrayBuffer();
  const form = new FormData();
  form.append("file", new Blob([pdf], { type: "application/pdf" }), "intake.pdf");
  const infoResponse = await fetch(`${env.OCR_SERVICE_URL.replace(/\/$/, "")}/v1/pdf/info`, {
    method: "POST",
    headers: { authorization: `Bearer ${env.OCR_SERVICE_TOKEN}` },
    body: form,
  });
  if (!infoResponse.ok) throw new Error(`PDF inspection failed: HTTP ${infoResponse.status}`);
  const info = await infoResponse.json() as { page_count?: number };
  const pageCount = info.page_count;
  if (!Number.isInteger(pageCount) || !pageCount || pageCount < 1 || pageCount > MAX_PAGES) {
    return json({ error: "PDF page count is outside the supported range" }, 413);
  }

  await callback(env, "/register", {
    job_id, file_index, object_key, page_count: pageCount,
  });

  const messages: IntakePageMessage[] = Array.from({ length: pageCount }, (_, page_index) => ({
    job_id, file_index: file_index as number, page_index, object_key,
  }));
  await env.INTAKE_QUEUE.sendBatch(messages.map(body => ({ body })));
  return json({ accepted: true, job_id, file_index, page_count: pageCount }, 202);
}

async function processPage(message: IntakePageMessage, env: Env): Promise<void> {
  if (!validUuid(message.job_id) || !Number.isInteger(message.file_index) ||
      !Number.isInteger(message.page_index) || message.file_index < 0 ||
      message.page_index < 0 || message.page_index >= MAX_PAGES ||
      typeof message.object_key !== "string" || !message.object_key.startsWith("intake/") ||
      message.object_key.includes("..")) {
    throw new Error("invalid queue message");
  }

  const object = await env.INTAKE_FILES.get(message.object_key);
  if (!object || object.size < 1 || object.size > MAX_PDF_BYTES) {
    throw new Error("source PDF missing or outside size limit");
  }
  const form = new FormData();
  form.append("file", new Blob([await object.arrayBuffer()], { type: "application/pdf" }), "intake.pdf");
  const response = await fetch(`${env.OCR_SERVICE_URL.replace(/\/$/, "")}/v1/ocr/pdf-page?page_index=${message.page_index}`, {
    method: "POST",
    headers: { authorization: `Bearer ${env.OCR_SERVICE_TOKEN}` },
    body: form,
  });
  if (!response.ok) throw new Error(`page OCR failed: HTTP ${response.status}`);
  const result = await response.json() as { text?: unknown; page_index?: number };
  if (typeof result.text !== "string" || result.page_index !== message.page_index) {
    throw new Error("OCR returned an invalid page result");
  }

  await callback(env, "/page", {
    job_id: message.job_id,
    file_index: message.file_index,
    page_index: message.page_index,
    extracted_text: result.text,
  });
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
