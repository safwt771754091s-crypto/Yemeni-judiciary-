import { DurableObject } from "cloudflare:workers";

interface Env {
  JUDICIARY_API: DurableObjectNamespace<JudiciaryApiContainer>;
  NEON_DATABASE_URL: string;
  JWT_SECRET: string;
  OWNER_PASSWORD: string;
  INTAKE_QUEUE_WORKER_URL: string;
  INTAKE_QUEUE_TOKEN: string;
  INTAKE_CALLBACK_TOKEN?: string;
  OWNER_EMAIL?: string;
  OWNER_USERNAME?: string;
  APP_ENV?: string;
  CANONICAL_HOST?: string;
  CORS_ALLOWED_ORIGINS?: string;
  JUDICIARY_R2_ACCESS_KEY_ID: string;
  JUDICIARY_R2_SECRET_ACCESS_KEY: string;
  JUDICIARY_R2_ENDPOINT: string;
  JUDICIARY_R2_BUCKET?: string;
  JUDICIARY_R2_REGION?: string;
  OCR_ENABLED?: string;
  OCR_LANGUAGES?: string;
  OCR_DPI?: string;
  OCR_PSM?: string;
  MAX_UPLOAD_MB?: string;
  MAX_UPLOAD_FILES?: string;
  LLM_PROVIDER?: string;
  LLM_MODEL?: string;
  LLM_API_KEY?: string;
  LLM_BASE_URL?: string;
  EMBEDDING_PROVIDER?: string;
}

const PORT = 8000;
const INACTIVITY_TIMEOUT_MS = 10 * 60 * 1000;

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const url = new URL(request.url);
    if (url.pathname === "/_cloudflare/health") {
      return Response.json({ service: "yemeni-judiciary-api", edge: "cloudflare" });
    }
    const id = env.JUDICIARY_API.idFromName("yemeni-judiciary-api-singleton");
    return env.JUDICIARY_API.get(id).fetch(request);
  },
};

export class JudiciaryApiContainer extends DurableObject<Env> {
  private starting: Promise<void> | undefined;

  async fetch(request: Request): Promise<Response> {
    this.starting ??= this.startAndWaitForPort().finally(() => {
      this.starting = undefined;
    });
    await this.starting;

    const url = new URL(request.url);
    url.protocol = "http:";
    url.host = "container";
    const forwarded = new Request(url, request);
    forwarded.headers.delete("host");
    return this.ctx.container!.getTcpPort(PORT).fetch(forwarded);
  }

  private async startAndWaitForPort(): Promise<void> {
    const container = this.ctx.container!;
    if (!container.running) {
      const env = this.env;
      container.start({
        image: container.images.base,
        instance: "standard-1",
        enableInternet: true,
        env: {
          PORT: String(PORT),
          APP_ENV: env.APP_ENV || "production",
          NEON_DATABASE_URL: env.NEON_DATABASE_URL,
          DATABASE_URL: env.NEON_DATABASE_URL,
          JWT_SECRET: env.JWT_SECRET,
          OWNER_PASSWORD: env.OWNER_PASSWORD,
          INTAKE_QUEUE_WORKER_URL: env.INTAKE_QUEUE_WORKER_URL,
          INTAKE_QUEUE_TOKEN: env.INTAKE_QUEUE_TOKEN,
          INTAKE_CALLBACK_TOKEN: env.INTAKE_CALLBACK_TOKEN || env.INTAKE_QUEUE_TOKEN,
          OWNER_EMAIL: env.OWNER_EMAIL || "",
          OWNER_USERNAME: env.OWNER_USERNAME || "owner",
          CANONICAL_HOST: env.CANONICAL_HOST || "",
          CORS_ALLOWED_ORIGINS: env.CORS_ALLOWED_ORIGINS || "",
          JUDICIARY_R2_ACCESS_KEY_ID: env.JUDICIARY_R2_ACCESS_KEY_ID,
          JUDICIARY_R2_SECRET_ACCESS_KEY: env.JUDICIARY_R2_SECRET_ACCESS_KEY,
          JUDICIARY_R2_ENDPOINT: env.JUDICIARY_R2_ENDPOINT,
          JUDICIARY_R2_BUCKET: env.JUDICIARY_R2_BUCKET || "yemeni-judiciary-files",
          JUDICIARY_R2_REGION: env.JUDICIARY_R2_REGION || "auto",
          OCR_ENABLED: env.OCR_ENABLED || "true",
          OCR_LANGUAGES: env.OCR_LANGUAGES || "ara+eng",
          OCR_DPI: env.OCR_DPI || "300",
          OCR_PSM: env.OCR_PSM || "6",
          MAX_UPLOAD_MB: env.MAX_UPLOAD_MB || "25",
          MAX_UPLOAD_FILES: env.MAX_UPLOAD_FILES || "10",
          LLM_PROVIDER: env.LLM_PROVIDER || "mock",
          LLM_MODEL: env.LLM_MODEL || "gpt-4o",
          LLM_API_KEY: env.LLM_API_KEY || "",
          LLM_BASE_URL: env.LLM_BASE_URL || "",
          EMBEDDING_PROVIDER: env.EMBEDDING_PROVIDER || "hash",
        },
      });
    }

    await container.setInactivityTimeout(INACTIVITY_TIMEOUT_MS);
    const port = container.getTcpPort(PORT);
    for (let attempt = 0; attempt < 120; attempt++) {
      try {
        // Process liveness must not depend on downstream services. The full readiness\n        // endpoint checks the intake callback, which intentionally still targets the\n        // old Vercel preview until this API Worker is deployed. Waiting for readiness\n        // here creates a bootstrap deadlock and prevents the API from ever starting.\n        const response = await port.fetch("http://container/api/v1/health", {
          signal: AbortSignal.timeout(1500),
        });
        if (response.ok) {
          await response.body?.cancel();
          return;
        }
        await response.body?.cancel();
      } catch {
        // The container is still booting; only the readiness probe is retried.
      }
      await scheduler.wait(500);
    }
    throw new Error("Yemeni Judiciary API container did not become ready on port 8000");
  }
}
