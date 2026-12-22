/**
 * Automation health endpoint built from the same buildStatus() payload as
 * /api/status. Returns 200 for operational/degraded/idle, 503 for
 * outage/unknown, and 404 when ?domain= names an unmonitored domain. Never
 * exposes error details.
 */

import { healthHttpStatus, summarizeHealth } from "@/lib/health";
import { buildStatus } from "@/lib/status-data";

export const runtime = "edge";
export const dynamic = "force-dynamic";

const NO_STORE_HEADERS = { "Cache-Control": "no-store" };

export async function GET(request: Request) {
    const domain = new URL(request.url).searchParams.get("domain");

    try {
        const data = await buildStatus();
        const summary = summarizeHealth(data, domain);

        if (!summary) {
            return Response.json(
                { error: "Domain is not monitored." },
                { status: 404, headers: NO_STORE_HEADERS },
            );
        }

        return Response.json(summary, {
            status: healthHttpStatus(summary.status),
            headers: NO_STORE_HEADERS,
        });
    } catch {
        return Response.json(
            {
                status: "unknown",
                monitoringAvailable: false,
                checkedAt: Date.now(),
                services: [],
            },
            { status: 503, headers: NO_STORE_HEADERS },
        );
    }
}
