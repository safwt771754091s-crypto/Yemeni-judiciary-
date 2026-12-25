interface WorkersAiOcrResult {
  answer?: string | null;
}

interface WorkersAiBinding {
  run(model: string, inputs: Record<string, unknown>): Promise<WorkersAiOcrResult>;
}

export interface Env {
  AI: WorkersAiBinding;
  INTAKE_QUEUE: Queue<IntakeQueueMessage>;
  INTAKE_FILES: R2Bucket;
  INTAKE_QUEUE_TOKEN: string;
  INTAKE_CALLBACK_URL: string;
  VERCEL_AUTOMATION_BYPASS_SECRET?: string;
}

interface IntakePdfMessage {
  kind: "pdf";
  job_id: string;
  file_index: number;
  object_key: string;
}
interface IntakePageMessage {
  kind: "page";
  job_id: string;
  file_index: number;
  page_index: number;
  object_key: string;
  page_image_key: string;
}
type IntakeQueueMessage = IntakePdfMessage | IntakePageMessage;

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

function callbackBase(env: Env): string {
  const callback = new URL(env.INTAKE_CALLBACK_URL);
  const host = callback.hostname.toLowerCase();
  const allowedHost = host === "yemeni-judiciary.vercel.app" ||
    host === "yemeni-judiciary-staging.vercel.app" ||
    /^yemeni-judiciary-(?:staging-)?git-[a-z0-9-]+-safwt771754091s-crypto\.vercel\.app$/.test(host);
  const productionHost = host === "yemeni-judiciary.vercel.app";
  const stagingAlias = host === "yemeni-judiciary-staging.vercel.app";
  const previewHost = !productionHost && !stagingAlias;
  if (callback.protocol !== "https:" || !allowedHost ||
      callback.username || callback.password || callback.search || callback.hash ||
      (callback.pathname !== "/" && callback.pathname !== "") ||
      (previewHost && !env.VERCEL_AUTOMATION_BYPASS_SECRET)) {
    throw new Error("INTAKE_CALLBACK_URL must be an approved HTTPS Vercel origin; Preview requires its bypass secret");
  }
  return callback.origin;
}

function callbackHeaders(env: Env): Record<string, string> {
  const headers: Record<string, string> = {
    "authorization": `Bearer ${env.INTAKE_QUEUE_TOKEN}`,
    "X-Intake-Worker-Token": env.INTAKE_QUEUE_TOKEN,
    "content-type": "application/json",
  };
  if (env.VERCEL_AUTOMATION_BYPASS_SECRET) {
    headers["x-vercel-protection-bypass"] = env.VERCEL_AUTOMATION_BYPASS_SECRET;
    headers["x-vercel-set-bypass-cookie"] = "true";
  }
  return headers;
}

async function callback(env: Env, path: string, payload: unknown): Promise<void> {
  const base = callbackBase(env);
  const response = await fetch(`${base}/api/v1/internal/intake-jobs${path}`, {
    method: "POST",
    headers: callbackHeaders(env),
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw new Error(`intake callback failed: HTTP ${response.status}`);
}


function corsHeaders(request: Request): Record<string, string> {
  const origin = request.headers.get("origin") || "";
  // Permit only this repository's Vercel preview hostnames. Do not use a
  // broad *.vercel.app rule: unrelated tenants must never gain upload access.
  const isJudiciaryPreview =
    /^https:\/\/yemeni-judiciary-(?:staging-)?git-[a-z0-9-]+-safwt771754091s-crypto\.vercel\.app$/.test(origin);
  const allowed = origin === "https://yemeni-judiciary.vercel.app" ||
    origin === "https://yemeni-judiciary-staging.vercel.app" ||
    isJudiciaryPreview;
  return allowed ? {
    "access-control-allow-origin": origin,
    "access-control-allow-methods": "PUT, POST, OPTIONS",
    "access-control-allow-headers": "Content-Type",
    "access-control-max-age": "86400",
    "vary": "Origin",
  } : {};
}

function decodeBase64Url(value: string): Uint8Array {
  const padded = value.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - value.length % 4) % 4);
  const binary = atob(padded);
  return Uint8Array.from(binary, (char) => char.charCodeAt(0));
}

async function verifyUploadToken(token: string, secret: string): Promise<Record<string, unknown> | null> {
  const parts = token.split(".");
  if (parts.length !== 2 || !secret) return null;
  try {
    const key = await crypto.subtle.importKey(
      "raw", new TextEncoder().encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["verify"],
    );
    const valid = await crypto.subtle.verify(
      "HMAC", key, decodeBase64Url(parts[1]), new TextEncoder().encode(parts[0]),
    );
    if (!valid) return null;
    const claims = JSON.parse(new TextDecoder().decode(decodeBase64Url(parts[0])));
    return claims && typeof claims === "object" ? claims : null;
  } catch {
    return null;
  }
}

function safeOwner(value: unknown): string {
  return typeof value === "string" ? value.replace(/[^a-zA-Z0-9_-]/g, "_").slice(0, 100) : "";
}

function imageDataUri(bytes: ArrayBuffer, mime: string): string {
  const data = new Uint8Array(bytes);
  let binary = "";
  const chunkSize = 0x8000;
  for (let offset = 0; offset < data.length; offset += chunkSize) {
    binary += String.fromCharCode(...data.subarray(offset, Math.min(offset + chunkSize, data.length)));
  }
  return `data:${mime};base64,${btoa(binary)}`;
}

async function transcribeArabicImage(env: Env, bytes: ArrayBuffer, mime: string): Promise<string> {
  if (!env.AI) throw new Error("Cloudflare Workers AI binding is not configured");
  if (mime !== "image/png" && mime !== "image/jpeg") {
    throw new Error("OCR accepts PNG or JPEG page images only");
  }
  const result = await env.AI.run("@cf/moondream/moondream3.1-9B-A2B", {
    task: "query",
    image: imageDataUri(bytes, mime),
    question: "أنت محرك تعرّف ضوئي لمستند قضائي يمني. انسخ جميع الكلمات الظاهرة حرفياً وباللغة الأصلية، مع الحفاظ على ترتيب الأسطر والأرقام والتواريخ وأسماء الأشخاص وأرقام القضايا والمواد القانونية. لا تلخص ولا تشرح ولا تستنتج ولا تضف نصاً غير ظاهر. ضع [غير مقروء] فقط مكان الجزء الذي يتعذر تمييزه. أعد النص المستخرج فقط دون مقدمة أو خاتمة.",
    reasoning: false,
    temperature: 0,
    max_tokens: 8192,
  });
  const extracted = typeof result?.answer === "string" ? result.answer.trim() : "";
  if (!extracted) throw new Error("Cloudflare Workers AI returned empty OCR text");
  return extracted;
}

async function uploadIntakeObject(request: Request, env: Env, url: URL): Promise<Response> {
  const originHeaders = corsHeaders(request);
  const claims = await verifyUploadToken(url.searchParams.get("token") || "", env.INTAKE_QUEUE_TOKEN);
  if (!claims) return new Response(JSON.stringify({ error: "invalid or expired upload authorization" }), {
    status: 401, headers: { "content-type": "application/json; charset=utf-8", ...originHeaders },
  });
  const owner = safeOwner(claims.owner);
  const key = claims.key;
  const size = Number(claims.size);
  const expires = Number(claims.exp);
  const mime = claims.content_type;
  if (!owner || typeof key !== "string" || !key.startsWith(`intake/${owner}/`) ||
      key.includes("..") || !Number.isInteger(size) || size < 1 || size > 25 * 1024 * 1024 ||
      !Number.isInteger(expires) || expires < Math.floor(Date.now() / 1000) ||
      typeof mime !== "string" || request.headers.get("content-type") !== mime) {
    return new Response(JSON.stringify({ error: "invalid upload claims" }), {
      status: 422, headers: { "content-type": "application/json; charset=utf-8", ...originHeaders },
    });
  }
  const bytes = await request.arrayBuffer();
  if (bytes.byteLength !== size) return new Response(JSON.stringify({ error: "upload size mismatch" }), {
    status: 413, headers: { "content-type": "application/json; charset=utf-8", ...originHeaders },
  });
  await env.INTAKE_FILES.put(key, bytes, {
    httpMetadata: { contentType: mime },
    customMetadata: { owner, intakeUpload: "true" },
  });
  return new Response(JSON.stringify({ key, uploaded: true }), {
    status: 200,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store", ...originHeaders },
  });
}

async function readIntakeObject(request: Request, env: Env): Promise<Response> {
  if (!authorized(request, env.INTAKE_QUEUE_TOKEN)) return json({ error: "unauthorized" }, 401);
  const input = await request.json() as { object_key?: unknown; user_id?: unknown };
  const owner = safeOwner(input.user_id);
  const key = input.object_key;
  if (!owner || typeof key !== "string" || !key.startsWith(`intake/${owner}/`) || key.includes("..")) {
    return json({ error: "invalid or unauthorized object key" }, 422);
  }
  const object = await env.INTAKE_FILES.get(key);
  if (!object) return json({ error: "uploaded object not found" }, 404);
  return new Response(object.body, {
    headers: {
      "content-type": object.httpMetadata?.contentType || "application/pdf",
      "content-length": String(object.size),
      "x-intake-filename": encodeURIComponent(key.split("/").pop() || "document.pdf"),
      "cache-control": "no-store",
    },
  });
}

async function deleteIntakeObject(request: Request, env: Env): Promise<Response> {
  if (!authorized(request, env.INTAKE_QUEUE_TOKEN)) return json({ error: "unauthorized" }, 401);
  const input = await request.json() as { object_key?: unknown; user_id?: unknown };
  const owner = safeOwner(input.user_id);
  const key = input.object_key;
  if (!owner || typeof key !== "string" || !key.startsWith(`intake/${owner}/`) || key.includes("..")) {
    return json({ error: "invalid or unauthorized object key" }, 422);
  }
  await env.INTAKE_FILES.delete(key);
  return json({ deleted: true });
}

async function storePageImage(request: Request, env: Env): Promise<Response> {
  if (!authorized(request, env.INTAKE_QUEUE_TOKEN)) return json({ error: "unauthorized" }, 401);
  const owner = safeOwner(request.headers.get("X-Intake-User"));
  const jobId = request.headers.get("X-Intake-Job") || "";
  const fileIndex = Number(request.headers.get("X-Intake-File"));
  const pageIndex = Number(request.headers.get("X-Intake-Page"));
  if (!owner || !validUuid(jobId) || !Number.isInteger(fileIndex) || fileIndex < 0 || fileIndex > 9 ||
      !Number.isInteger(pageIndex) || pageIndex < 0 || pageIndex >= MAX_PAGES ||
      request.headers.get("content-type") !== "image/png") return json({ error: "invalid page image metadata" }, 422);
  const bytes = await request.arrayBuffer();
  if (bytes.byteLength < 1 || bytes.byteLength > 12 * 1024 * 1024) return json({ error: "page image too large" }, 413);
  const key = `intake/${owner}/${jobId.replace(/-/g, "")}/pages/${fileIndex}/${pageIndex}.png`;
  await env.INTAKE_FILES.put(key, bytes, {
    httpMetadata: { contentType: "image/png" },
    customMetadata: { jobId, owner, fileIndex: String(fileIndex), pageIndex: String(pageIndex) },
  });
  return json({ key, stored: true });
}


async function storeCaseDocument(request: Request, env: Env): Promise<Response> {
  if (!authorized(request, env.INTAKE_QUEUE_TOKEN)) return json({ error: "unauthorized" }, 401);
  const caseId = request.headers.get("X-Case-Id") || "";
  const owner = safeOwner(request.headers.get("X-Intake-User"));
  const filename = (request.headers.get("X-Case-Filename") || "document")
    .replace(/[^\w. -]/gu, "_").trim().slice(0, 180) || "document";
  const digest = request.headers.get("X-File-Sha256") || "";
  if (!validUuid(caseId) || !owner || !/^[a-f0-9]{64}$/i.test(digest)) {
    return json({ error: "invalid case document metadata" }, 422);
  }
  const bytes = await request.arrayBuffer();
  if (bytes.byteLength < 1 || bytes.byteLength > 25 * 1024 * 1024) {
    return json({ error: "case document size is invalid" }, 413);
  }
  const key = `cases/${caseId}/evidence/${crypto.randomUUID()}/${filename}`;
  await env.INTAKE_FILES.put(key, bytes, {
    httpMetadata: { contentType: request.headers.get("content-type") || "application/octet-stream" },
    customMetadata: { caseId, uploadedBy: owner, sha256: digest },
  });
  return json({ key, stored: true, size: bytes.byteLength });
}

async function deleteCaseDocument(request: Request, env: Env): Promise<Response> {
  if (!authorized(request, env.INTAKE_QUEUE_TOKEN)) return json({ error: "unauthorized" }, 401);
  const input = await request.json() as { object_key?: unknown };
  const key = input.object_key;
  if (typeof key !== "string" || !key.startsWith("cases/") || key.includes("..")) {
    return json({ error: "invalid case object key" }, 422);
  }
  await env.INTAKE_FILES.delete(key);
  return json({ deleted: true });
}

async function downloadCaseDocument(request: Request, env: Env, url: URL): Promise<Response> {
  const claims = await verifyUploadToken(url.searchParams.get("token") || "", env.INTAKE_QUEUE_TOKEN);
  const key = claims?.key;
  const filename = claims?.filename;
  const expires = Number(claims?.exp);
  if (!claims || typeof key !== "string" || !key.startsWith("cases/") || key.includes("..") ||
      typeof filename !== "string" || !Number.isInteger(expires) || expires < Math.floor(Date.now() / 1000)) {
    return json({ error: "invalid or expired download authorization" }, 401);
  }
  const object = await env.INTAKE_FILES.get(key);
  if (!object) return json({ error: "document not found" }, 404);
  return new Response(object.body, {
    headers: {
      "content-type": object.httpMetadata?.contentType || "application/octet-stream",
      "content-length": String(object.size),
      "content-disposition": "attachment; filename*=UTF-8''" + encodeURIComponent(filename),
      "cache-control": "private, no-store",
    },
  });
}

async function inspectAndEnqueue(
  request: Request,
  env: Env,
): Promise<Response> {
  if (!authorized(request, env.INTAKE_QUEUE_TOKEN)) return json({ error: "unauthorized" }, 401);

  let input: { job_id?: unknown; files?: unknown };
  try { input = await request.json(); } catch { return json({ error: "invalid JSON" }, 400); }

  const { job_id, files } = input;
  if (!validUuid(job_id) || !Array.isArray(files) || files.length < 1 || files.length > 10) {
    return json({ error: "invalid job or PDF batch" }, 422);
  }
  const seen = new Set<number>();
  const messages: IntakePdfMessage[] = [];
  for (const item of files) {
    if (!item || typeof item !== "object") return json({ error: "invalid PDF batch item" }, 422);
    const file = item as { file_index?: unknown; object_key?: unknown };
    if (!Number.isInteger(file.file_index) || (file.file_index as number) < 0 ||
        (file.file_index as number) > 9 || seen.has(file.file_index as number) ||
        typeof file.object_key !== "string" || !file.object_key.startsWith("intake/") ||
        file.object_key.includes("..") || file.object_key.length > 512) {
      return json({ error: "invalid PDF batch item" }, 422);
    }
    seen.add(file.file_index as number);
    messages.push({ kind: "pdf", job_id, file_index: file.file_index as number, object_key: file.object_key });
  }
  if (seen.size !== files.length) return json({ error: "duplicate PDF file index" }, 422);
  await env.INTAKE_QUEUE.sendBatch(messages.map((body) => ({ body })));
  return json({ accepted: true, job_id, queued_files: messages.length }, 202);
}

async function processPdf(message: IntakePdfMessage, env: Env): Promise<void> {
  if (!validUuid(message.job_id) || !Number.isInteger(message.file_index) ||
      message.file_index < 0 || message.file_index > 9 ||
      typeof message.object_key !== "string" || !message.object_key.startsWith("intake/") ||
      message.object_key.includes("..")) throw new Error("invalid PDF queue message");
  const base = callbackBase(env);
  const response = await fetch(`${base}/api/v1/internal/intake-jobs/render`, {
    method: "POST",
    headers: {
      ...callbackHeaders(env),
      "X-Intake-Job": message.job_id,
      "X-Intake-File": String(message.file_index),
    },
  });
  if (!response.ok) throw new Error(`PDF rendering failed: HTTP ${response.status}`);
  const rendered = await response.json() as {
    job_id: string; file_index: number; object_key?: string;
    terminal?: boolean; page_image_keys: string[];
  };
  if (rendered.terminal === true) {
    if (rendered.job_id !== message.job_id || rendered.file_index !== message.file_index ||
        !Array.isArray(rendered.page_image_keys) || rendered.page_image_keys.length !== 0) {
      throw new Error("invalid terminal PDF render response");
    }
    return;
  }
  if (rendered.job_id !== message.job_id || rendered.file_index !== message.file_index ||
      rendered.object_key !== message.object_key || !Array.isArray(rendered.page_image_keys) ||
      rendered.page_image_keys.length < 1 || rendered.page_image_keys.length > MAX_PAGES) {
    throw new Error("invalid PDF render response");
  }
  const expectedPrefix = `intake/${message.object_key.split("/")[1]}/${message.job_id.replace(/-/g, "")}/pages/${message.file_index}/`;
  if (rendered.page_image_keys.some((key, pageIndex) => typeof key !== "string" ||
      key !== `${expectedPrefix}${pageIndex}.png` || key.length > 512)) {
    throw new Error("rendered page references failed validation");
  }
  await callback(env, "/register", {
    job_id: message.job_id, file_index: message.file_index,
    object_key: message.object_key, page_count: rendered.page_image_keys.length,
  });
  await env.INTAKE_QUEUE.sendBatch(rendered.page_image_keys.map((page_image_key, page_index) => ({
    body: { kind: "page" as const, job_id: message.job_id, file_index: message.file_index,
      page_index, object_key: message.object_key, page_image_key },
  })));
}

async function processPage(message: IntakePageMessage, env: Env): Promise<void> {
  if (!validUuid(message.job_id) || !Number.isInteger(message.file_index) ||
      !Number.isInteger(message.page_index) || message.file_index < 0 ||
      message.page_index < 0 || message.page_index >= MAX_PAGES ||
      typeof message.object_key !== "string" || !message.object_key.startsWith("intake/") ||
      message.object_key.includes("..")) {
    throw new Error("invalid queue message");
  }

  const expectedPageKey =
    `intake/${message.object_key.split("/")[1]}/${message.job_id.replace(/-/g, "")}/pages/${message.file_index}/${message.page_index}.png`;
  if (typeof message.page_image_key !== "string" ||
      message.page_image_key !== expectedPageKey) {
    throw new Error("rendered page reference does not match its owner, job, file, and page");
  }
  const object = await env.INTAKE_FILES.get(message.page_image_key);
  if (!object || object.size < 1 || object.size > 12 * 1024 * 1024) throw new Error("rendered page image missing or too large");
  const bytes = await object.arrayBuffer();
  const extractedText = await transcribeArabicImage(
    env, bytes, object.httpMetadata?.contentType || "image/png",
  );
  await callback(env, "/page", {
    job_id: message.job_id,
    file_index: message.file_index,
    page_index: message.page_index,
    extracted_text: extractedText,
  });
  await env.INTAKE_FILES.delete(message.page_image_key);
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    if (request.method === "GET" && (url.pathname === "/health" || url.pathname === "/health/auth")) {
      if (url.pathname === "/health/auth" && !authorized(request, env.INTAKE_QUEUE_TOKEN)) {
        return json({ status: "unauthorized" }, 401);
      }
      let callbackTargetValid = false;
      try {
        callbackBase(env);
        callbackTargetValid = true;
      } catch {
        callbackTargetValid = false;
      }
      const aiBinding = Boolean(env.AI);
      const configured = Boolean(env.INTAKE_QUEUE && env.INTAKE_FILES &&
        env.INTAKE_QUEUE_TOKEN && env.INTAKE_CALLBACK_URL && aiBinding);
      const ready = configured && callbackTargetValid;
      return json({
        status: ready ? "ready" : "degraded",
        queue_binding: Boolean(env.INTAKE_QUEUE),
        r2_binding: Boolean(env.INTAKE_FILES),
        ai_binding: aiBinding,
        ocr_dispatch: "cloudflare-workers-ai-moondream",
        auth_configured: Boolean(env.INTAKE_QUEUE_TOKEN),
        callback_configured: Boolean(env.INTAKE_CALLBACK_URL),
        callback_target_valid: callbackTargetValid,
      }, ready ? 200 : 503);
    }
    if (request.method === "OPTIONS" && url.pathname === "/upload") {
      return new Response(null, { status: 204, headers: corsHeaders(request) });
    }
    if (request.method === "PUT" && url.pathname === "/upload") {
      try { return await uploadIntakeObject(request, env, url); }
      catch (error) { return json({ error: error instanceof Error ? error.message : "upload failed" }, 502); }
    }
    if (request.method === "POST" && url.pathname === "/r2/read-intake-upload") {
      try { return await readIntakeObject(request, env); }
      catch (error) { return json({ error: error instanceof Error ? error.message : "read failed" }, 502); }
    }
    if (request.method === "POST" && url.pathname === "/r2/delete-intake-upload") {
      try { return await deleteIntakeObject(request, env); }
      catch (error) { return json({ error: error instanceof Error ? error.message : "delete failed" }, 502); }
    }
    if (request.method === "PUT" && url.pathname === "/r2/page-image") {
      try { return await storePageImage(request, env); }
      catch (error) { return json({ error: error instanceof Error ? error.message : "page upload failed" }, 502); }
    }
    if (request.method === "PUT" && url.pathname === "/r2/case-document") {
      try { return await storeCaseDocument(request, env); }
      catch (error) { return json({ error: error instanceof Error ? error.message : "case upload failed" }, 502); }
    }
    if (request.method === "POST" && url.pathname === "/r2/delete-case-document") {
      try { return await deleteCaseDocument(request, env); }
      catch (error) { return json({ error: error instanceof Error ? error.message : "case delete failed" }, 502); }
    }
    if (request.method === "GET" && url.pathname === "/download") {
      try { return await downloadCaseDocument(request, env, url); }
      catch (error) { return json({ error: error instanceof Error ? error.message : "download failed" }, 502); }
    }
    if (request.method === "POST" && url.pathname === "/ocr-image") {
      if (!authorized(request, env.INTAKE_QUEUE_TOKEN)) return json({ error: "unauthorized" }, 401);
      const mime = request.headers.get("content-type")?.split(";", 1)[0].toLowerCase() || "";
      if (mime !== "image/png" && mime !== "image/jpeg") return json({ error: "OCR image must be PNG or JPEG" }, 415);
      const bytes = await request.arrayBuffer();
      if (!bytes.byteLength || bytes.byteLength > 12 * 1024 * 1024) return json({ error: "OCR image is empty or too large" }, 413);
      try {
        const text = await transcribeArabicImage(env, bytes, mime);
        return json({ text, engine: "cloudflare-workers-ai-moondream" });
      } catch (error) {
        return json({ error: error instanceof Error ? error.message : "OCR failed" }, 502);
      }
    }
    if (request.method === "POST" && url.pathname === "/enqueue-pdf") {
      try { return await inspectAndEnqueue(request, env); }
      catch (error) { return json({ error: error instanceof Error ? error.message : "queue request failed" }, 502); }
    }
    return json({ error: "not found" }, 404);
  },

  async queue(batch: MessageBatch<IntakeQueueMessage>, env: Env): Promise<void> {
    for (const message of batch.messages) {
      try {
        if (message.body.kind === "pdf") await processPdf(message.body, env);
        else await processPage(message.body, env);
        message.ack();
      } catch (error) {
        console.error("intake page processing failed", {
          job_id: message.body?.job_id,
          file_index: message.body?.file_index,
          page_index: message.body.kind === "page" ? message.body.page_index : undefined,
          error: error instanceof Error ? error.message : "unknown error",
        });
        if (message.attempts >= 5) {
          try {
            if (message.body.kind === "page") {
              await callback(env, "/failed", {
                job_id: message.body.job_id, file_index: message.body.file_index,
                page_index: message.body.page_index,
                error: error instanceof Error ? error.message : "page OCR failed",
              });
              await env.INTAKE_FILES.delete(message.body.page_image_key).catch(() => undefined);
            } else {
              await callback(env, "/file-failed", {
                job_id: message.body.job_id, file_index: message.body.file_index,
                error: error instanceof Error ? error.message : "PDF rendering failed",
              });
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
