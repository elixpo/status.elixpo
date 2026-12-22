/**
 * Automation-friendly health summary built from the shared StatusPayload.
 *
 * Keeps raw Cloudflare/GraphQL errors out of the response and fails closed:
 * - A service with `healthAvailable === false` (including discovery failures,
 *   unmatched zones, or failed analytics queries) is reported as `"unknown"`,
 *   never `"operational"` or `"idle"`.
 * - Overall status prioritizes confirmed `"outage"`, then `"unknown"` (so a
 *   monitoring blind spot cannot return HTTP 200), then `"degraded"`, then
 *   `"operational"`, then `"idle"` (when monitoring succeeded and every checked
 *   service has no recent traffic).
 */

import type { Health, ProductStatus, StatusPayload } from "@/lib/status-data";

export type OverallHealth = Health | "unknown";
export type ServiceHealth = Health | "unknown";

export interface ServiceHealthSummary {
    label: string;
    domain?: string;
    health: ServiceHealth;
    healthAvailable: boolean;
}

export interface HealthSummary {
    status: OverallHealth;
    monitoringAvailable: boolean;
    checkedAt: number;
    services: ServiceHealthSummary[];
}

function normalizeDomain(domain: string): string {
    return domain.trim().toLowerCase().replace(/\.$/, "");
}

function serviceHealth(product: ProductStatus): ServiceHealth {
    if (!product.healthAvailable) return "unknown";
    return product.health;
}

function overallHealth(
    services: ServiceHealthSummary[],
    monitoringAvailable: boolean,
): OverallHealth {
    if (!monitoringAvailable || services.length === 0) return "unknown";
    if (services.some((s) => s.health === "outage")) return "outage";
    if (services.some((s) => s.health === "unknown")) return "unknown";
    if (services.some((s) => s.health === "degraded")) return "degraded";
    if (services.some((s) => s.health === "operational")) return "operational";
    return "idle";
}

/** HTTP status for automation checks: 503 for outage/unknown, 200 otherwise. */
export function healthHttpStatus(status: OverallHealth): 200 | 503 {
    return status === "outage" || status === "unknown" ? 503 : 200;
}

/**
 * Summarizes a `StatusPayload` into a health response for all monitored
 * services, or for a single domain when `domain` is provided.
 * Returns `null` if a non-empty `domain` is not monitored.
 */
export function summarizeHealth(
    payload: StatusPayload,
    domain?: string | null,
): HealthSummary | null {
    const query = domain != null ? normalizeDomain(domain) : "";
    const products = query
        ? payload.products.filter(
              (p) => p.domain && normalizeDomain(p.domain) === query,
          )
        : payload.products;

    if (query && products.length === 0) return null;

    const services: ServiceHealthSummary[] = products.map((product) => ({
        label: product.label,
        ...(product.domain ? { domain: product.domain } : {}),
        health: serviceHealth(product),
        healthAvailable: product.healthAvailable,
    }));

    const monitoringAvailable = query
        ? products.some((p) => p.healthAvailable)
        : payload.monitoringAvailable;

    return {
        status: overallHealth(services, monitoringAvailable),
        monitoringAvailable,
        checkedAt: payload.fetchedAt,
        services,
    };
}
