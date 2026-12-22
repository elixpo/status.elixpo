import assert from "node:assert/strict";
import fs from "node:fs";
import module from "node:module";
import test from "node:test";
import { healthHttpStatus, summarizeHealth } from "../src/lib/health.ts";

const makeProduct = (overrides = {}) => ({
    label: "Elixpo",
    domain: "elixpo.com",
    health: "operational",
    days: [],
    hours: [],
    uptimePct: 100,
    uptime24hPct: 100,
    total30d: 100,
    total24h: 100,
    recent: { total: 50, errors: 0 },
    healthAvailable: true,
    seriesAvailable: true,
    ...overrides,
});

const makePayload = (products, monitoringAvailable = true) => ({
    products,
    changelogs: [],
    fetchedAt: 1700000000000,
    monitoringAvailable,
});

const healthUrl = new URL("../src/lib/health.ts", import.meta.url).href;
const routeUrl = new URL("../app/api/health/route.ts", import.meta.url).href;
const routePath = new URL("../app/api/health/route.ts", import.meta.url);
const mockStatusDataUrl = `data:text/javascript,${encodeURIComponent(
    "export async function buildStatus() { const r = globalThis.__mockHealthStatus; if (r.type === 'throw') throw r.error; return r.value; }",
)}`;

module.registerHooks({
    resolve(specifier, context, nextResolve) {
        if (specifier === "@/lib/health") {
            return { url: healthUrl, shortCircuit: true };
        }
        if (specifier === "@/lib/status-data") {
            return { url: mockStatusDataUrl, shortCircuit: true };
        }
        return nextResolve(specifier, context);
    },
});

const route = await import(routeUrl);

test("returns operational/200 when at least one service is operational and others are idle", () => {
    const summary = summarizeHealth(
        makePayload([
            makeProduct(),
            makeProduct({
                label: "Blogs",
                domain: "blogs.elixpo.com",
                health: "idle",
                recent: { total: 0, errors: 0 },
            }),
        ]),
    );
    assert.equal(summary.status, "operational");
    assert.equal(healthHttpStatus(summary.status), 200);
    assert.equal(summary.monitoringAvailable, true);
    assert.equal(summary.checkedAt, 1700000000000);
    assert.deepEqual(summary.services, [
        {
            label: "Elixpo",
            domain: "elixpo.com",
            health: "operational",
            healthAvailable: true,
        },
        {
            label: "Blogs",
            domain: "blogs.elixpo.com",
            health: "idle",
            healthAvailable: true,
        },
    ]);
});

test("returns idle/200 when monitoring succeeds and every service is idle", () => {
    const summary = summarizeHealth(
        makePayload([
            makeProduct({ health: "idle", recent: { total: 0, errors: 0 } }),
            makeProduct({
                label: "Blogs",
                domain: "blogs.elixpo.com",
                health: "idle",
                recent: { total: 0, errors: 0 },
            }),
        ]),
    );
    assert.equal(summary.status, "idle");
    assert.equal(healthHttpStatus(summary.status), 200);
    assert.ok(summary.services.every((svc) => svc.health === "idle"));
});

test("returns degraded/200 when degraded with no outage or unknown services", () => {
    const summary = summarizeHealth(
        makePayload([
            makeProduct(),
            makeProduct({
                label: "Sketch",
                domain: "sketch.elixpo.com",
                health: "degraded",
            }),
        ]),
    );
    assert.equal(summary.status, "degraded");
    assert.equal(healthHttpStatus(summary.status), 200);
});

test("returns outage/503 over unknown and degraded, mapping unavailable services to unknown", () => {
    const summary = summarizeHealth(
        makePayload([
            makeProduct({ health: "degraded" }),
            makeProduct({
                label: "Mail",
                domain: "mails.elixpo.com",
                health: "idle",
                healthAvailable: false,
            }),
            makeProduct({
                label: "Accounts",
                domain: "accounts.elixpo.com",
                health: "outage",
            }),
        ]),
    );
    assert.equal(summary.status, "outage");
    assert.equal(healthHttpStatus(summary.status), 503);
    assert.equal(summary.services[1].health, "unknown");
    assert.equal(summary.services[1].healthAvailable, false);
});

test("returns unknown/503 on partial monitoring failure or unmatched zone", () => {
    const withOperational = summarizeHealth(
        makePayload([
            makeProduct({ health: "operational" }),
            makeProduct({
                label: "Unmatched",
                domain: "orphan.elixpo.com",
                health: "operational",
                healthAvailable: false,
            }),
        ]),
    );
    assert.equal(withOperational.status, "unknown");
    assert.equal(healthHttpStatus(withOperational.status), 503);
    assert.equal(withOperational.services[1].health, "unknown");

    const withDegraded = summarizeHealth(
        makePayload([
            makeProduct({ health: "degraded" }),
            makeProduct({
                label: "Unmatched",
                domain: "orphan.elixpo.com",
                health: "idle",
                healthAvailable: false,
            }),
        ]),
    );
    assert.equal(withDegraded.status, "unknown");
    assert.equal(healthHttpStatus(withDegraded.status), 503);

    const withIdle = summarizeHealth(
        makePayload([
            makeProduct({ health: "idle" }),
            makeProduct({
                label: "Unmatched",
                domain: "orphan.elixpo.com",
                health: "idle",
                healthAvailable: false,
            }),
        ]),
    );
    assert.equal(withIdle.status, "unknown");
    assert.equal(healthHttpStatus(withIdle.status), 503);
});

test("returns unknown/503 on discovery failure or empty product list", () => {
    const discoveryFailed = summarizeHealth(
        makePayload(
            [
                makeProduct({ health: "idle", healthAvailable: false }),
                makeProduct({
                    label: "Blogs",
                    domain: "blogs.elixpo.com",
                    health: "idle",
                    healthAvailable: false,
                }),
            ],
            false,
        ),
    );
    assert.equal(discoveryFailed.status, "unknown");
    assert.equal(healthHttpStatus(discoveryFailed.status), 503);
    assert.equal(discoveryFailed.monitoringAvailable, false);
    assert.ok(
        discoveryFailed.services.every((svc) => svc.health === "unknown"),
    );

    const empty = summarizeHealth(makePayload([], true));
    assert.equal(empty.status, "unknown");
    assert.equal(healthHttpStatus(empty.status), 503);
});

test("supports ?domain= filtering, normalization, idle/200, unknown/503, and unmonitored/null", () => {
    const payload = makePayload([
        makeProduct({ health: "outage" }),
        makeProduct({
            label: "Blogs",
            domain: "blogs.elixpo.com",
            health: "operational",
        }),
        makeProduct({
            label: "Quiet",
            domain: "quiet.elixpo.com",
            health: "idle",
        }),
        makeProduct({
            label: "Orphan",
            domain: "orphan.elixpo.com",
            health: "idle",
            healthAvailable: false,
        }),
    ]);

    const ok = summarizeHealth(payload, " BLOGS.ELIXPO.COM. ");
    assert.equal(ok.status, "operational");
    assert.equal(ok.services.length, 1);
    assert.equal(ok.services[0].domain, "blogs.elixpo.com");

    const idle = summarizeHealth(payload, "quiet.elixpo.com");
    assert.equal(idle.status, "idle");
    assert.equal(healthHttpStatus(idle.status), 200);
    assert.equal(idle.services[0].health, "idle");

    const orphan = summarizeHealth(payload, "orphan.elixpo.com");
    assert.equal(orphan.status, "unknown");
    assert.equal(orphan.monitoringAvailable, false);
    assert.equal(healthHttpStatus(orphan.status), 503);
    assert.equal(orphan.services[0].health, "unknown");

    assert.equal(summarizeHealth(payload, "nope.elixpo.com"), null);

    const blank = summarizeHealth(payload, "   ");
    assert.equal(blank.services.length, 4);
});

test("never exposes error fields on the summary", () => {
    const summary = summarizeHealth(
        makePayload(
            [makeProduct({ healthAvailable: false, error: "secret token" })],
            false,
        ),
    );
    assert.equal(JSON.stringify(summary).includes("secret"), false);
    assert.equal("error" in summary, false);
    assert.equal("error" in summary.services[0], false);
});

test("GET /api/health exports edge runtime, force-dynamic, no-store, and proper status codes", async () => {
    const source = fs.readFileSync(routePath, "utf8");
    assert.match(source, /export const runtime = "edge";/);
    assert.match(source, /export const dynamic = "force-dynamic";/);
    assert.equal(route.runtime, "edge");
    assert.equal(route.dynamic, "force-dynamic");

    const cases = [
        {
            name: "operational",
            url: "https://status.elixpo.com/api/health",
            value: makePayload([makeProduct()]),
            status: 200,
            overall: "operational",
        },
        {
            name: "idle",
            url: "https://status.elixpo.com/api/health",
            value: makePayload([makeProduct({ health: "idle" })]),
            status: 200,
            overall: "idle",
        },
        {
            name: "degraded",
            url: "https://status.elixpo.com/api/health",
            value: makePayload([makeProduct({ health: "degraded" })]),
            status: 200,
            overall: "degraded",
        },
        {
            name: "outage",
            url: "https://status.elixpo.com/api/health",
            value: makePayload([makeProduct({ health: "outage" })]),
            status: 503,
            overall: "outage",
        },
        {
            name: "partial unknown",
            url: "https://status.elixpo.com/api/health",
            value: makePayload([
                makeProduct(),
                makeProduct({
                    label: "Orphan",
                    domain: "orphan.elixpo.com",
                    health: "idle",
                    healthAvailable: false,
                }),
            ]),
            status: 503,
            overall: "unknown",
        },
    ];

    for (const tc of cases) {
        globalThis.__mockHealthStatus = { type: "ok", value: tc.value };
        const res = await route.GET(new Request(tc.url));
        assert.equal(res.status, tc.status, tc.name);
        assert.equal(res.headers.get("Cache-Control"), "no-store", tc.name);
        const body = await res.json();
        assert.equal(body.status, tc.overall, tc.name);
    }

    globalThis.__mockHealthStatus = {
        type: "ok",
        value: makePayload([makeProduct()]),
    };
    const notFound = await route.GET(
        new Request(
            "https://status.elixpo.com/api/health?domain=missing.elixpo.com",
        ),
    );
    assert.equal(notFound.status, 404);
    assert.equal(notFound.headers.get("Cache-Control"), "no-store");
    assert.deepEqual(await notFound.json(), {
        error: "Domain is not monitored.",
    });

    globalThis.__mockHealthStatus = {
        type: "throw",
        error: new Error("CLOUDFLARE_API_TOKEN invalid at /secret/path"),
    };
    const failed = await route.GET(
        new Request("https://status.elixpo.com/api/health"),
    );
    assert.equal(failed.status, 503);
    assert.equal(failed.headers.get("Cache-Control"), "no-store");
    const raw = await failed.text();
    assert.equal(raw.includes("CLOUDFLARE_API_TOKEN"), false);
    assert.equal(raw.includes("secret"), false);
    const failedBody = JSON.parse(raw);
    assert.equal(failedBody.status, "unknown");
    assert.equal(failedBody.monitoringAvailable, false);
    assert.deepEqual(failedBody.services, []);
});
