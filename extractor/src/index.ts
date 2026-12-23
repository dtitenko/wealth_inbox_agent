import { DurableObject } from "cloudflare:workers";

interface Env {
  EXTRACTOR: DurableObjectNamespace<Extractor>;
  ANTHROPIC_API_KEY: string;
  LANGFUSE_PUBLIC_KEY?: string;
  LANGFUSE_SECRET_KEY?: string;
  LANGFUSE_BASE_URL?: string;
  EXTRACTOR_URL?: string; // local development only: use a running server instead of the container
}

const PORT = 8080;
const IDLE_MS = 5 * 60 * 1000;

export class Extractor extends DurableObject<Env> {
  private ready?: Promise<void>;

  async fetch(request: Request): Promise<Response> {
    this.ready ??= this.ensureReady().finally(() => (this.ready = undefined));
    await this.ready;
    return this.ctx.container!.getTcpPort(PORT).fetch(new Request("http://container/", request));
  }

  private async ensureReady(): Promise<void> {
    const c = this.ctx.container!;
    if (!c.running) {
      c.start({
        env: {
          ANTHROPIC_API_KEY: this.env.ANTHROPIC_API_KEY,
          LANGFUSE_PUBLIC_KEY: this.env.LANGFUSE_PUBLIC_KEY ?? "", // tracing stays off without the keys
          LANGFUSE_SECRET_KEY: this.env.LANGFUSE_SECRET_KEY ?? "",
          LANGFUSE_BASE_URL: this.env.LANGFUSE_BASE_URL ?? "",
        },
        enableInternet: true,
      });
    }
    await c.setInactivityTimeout(IDLE_MS);
    let last: unknown;
    for (let i = 0; i < 300; i++) {
      try {
        const r = await c.getTcpPort(PORT).fetch("http://container/health", { signal: AbortSignal.timeout(1000) });
        await r.body?.cancel();
        if (r.ok) return;
      } catch (e) {
        last = e;
      }
      await scheduler.wait(200);
    }
    throw new Error("container not ready", { cause: last });
  }
}

export default {
  fetch: (req, env) =>
    env.EXTRACTOR_URL
      ? fetch(new Request(env.EXTRACTOR_URL, req))
      : env.EXTRACTOR.getByName("extractor").fetch(req),
} satisfies ExportedHandler<Env>;
