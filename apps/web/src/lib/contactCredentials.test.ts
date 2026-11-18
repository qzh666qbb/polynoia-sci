import { describe, expect, it } from "vitest";
import {
	type AdapterCredentialFacts,
	effectiveMode,
	resolveCredentialMode,
} from "./contactCredentials";

const facts = (
	over: Partial<AdapterCredentialFacts> = {},
): AdapterCredentialFacts => ({
	credential_ready: false,
	supports_contact_endpoint: true,
	allows_unverified_host_login: true,
	requires_contact_endpoint: false,
	...over,
});

describe("resolveCredentialMode", () => {
	it("offers a choice and defaults to host when both paths are viable and ready", () => {
		const d = resolveCredentialMode(facts({ credential_ready: true }));
		expect(d.offerChoice).toBe(true);
		expect(d.canUseHost).toBe(true);
		expect(d.canUseEndpoint).toBe(true);
		expect(d.defaultMode).toBe("host");
	});

	it("defaults to custom API when not credential-ready (endpoint required)", () => {
		const d = resolveCredentialMode(facts({ requires_contact_endpoint: true }));
		expect(d.defaultMode).toBe("endpoint");
		expect(d.offerChoice).toBe(true);
	});

	it("forces endpoint for an endpoint-only Harness (no host login)", () => {
		const d = resolveCredentialMode(
			facts({
				allows_unverified_host_login: false,
				requires_contact_endpoint: true,
			}),
		);
		expect(d.offerChoice).toBe(false);
		expect(d.canUseHost).toBe(false);
		expect(d.defaultMode).toBe("endpoint");
	});

	it("apiBridge (bundled pure-API) is endpoint-only even when a global endpoint makes it ready", () => {
		// The bundled bridge has no host CLI login path. A global OpenAI endpoint
		// can make it credential_ready, but the mode must stay endpoint — there is
		// no "host" protocol to fall back to (no mixing with a local CLI).
		const bridgeFacts = facts({
			allows_unverified_host_login: false,
			supports_contact_endpoint: true,
		});
		const notReady = resolveCredentialMode({
			...bridgeFacts,
			credential_ready: false,
			requires_contact_endpoint: true,
		});
		expect(notReady.offerChoice).toBe(false);
		expect(notReady.canUseHost).toBe(false);
		expect(notReady.canUseEndpoint).toBe(true);
		expect(notReady.defaultMode).toBe("endpoint");

		const ready = resolveCredentialMode({
			...bridgeFacts,
			credential_ready: true,
			requires_contact_endpoint: false,
		});
		expect(ready.offerChoice).toBe(false);
		expect(ready.defaultMode).toBe("endpoint");
		// An explicit host override is clamped back to endpoint.
		expect(effectiveMode(ready, "host")).toBe("endpoint");
	});

	it("forces host when the adapter advertises no custom endpoint", () => {
		const d = resolveCredentialMode(
			facts({ supports_contact_endpoint: false, credential_ready: true }),
		);
		expect(d.offerChoice).toBe(false);
		expect(d.canUseEndpoint).toBe(false);
		expect(d.defaultMode).toBe("host");
	});

	it("edit mode opens on endpoint when the contact already has a custom API", () => {
		const d = resolveCredentialMode(facts({ credential_ready: true }), {
			isEdit: true,
			hasExistingEndpoint: true,
		});
		expect(d.defaultMode).toBe("endpoint");
	});

	it("edit mode opens on host for a host-login contact", () => {
		const d = resolveCredentialMode(facts({ credential_ready: true }), {
			isEdit: true,
			hasExistingEndpoint: false,
		});
		expect(d.defaultMode).toBe("host");
	});

	it("no facts → endpoint default, no choice", () => {
		const d = resolveCredentialMode(null);
		expect(d.offerChoice).toBe(false);
		expect(d.defaultMode).toBe("endpoint");
	});
});

describe("effectiveMode", () => {
	it("honors an allowed override in either direction", () => {
		const d = resolveCredentialMode(facts({ credential_ready: true }));
		expect(effectiveMode(d, "endpoint")).toBe("endpoint");
		expect(effectiveMode(d, "host")).toBe("host");
	});

	it("falls back to default when the override is not allowed", () => {
		const d = resolveCredentialMode(
			facts({
				allows_unverified_host_login: false,
				requires_contact_endpoint: true,
			}),
		);
		expect(effectiveMode(d, "host")).toBe("endpoint");
	});

	it("null override → default", () => {
		const d = resolveCredentialMode(facts({ credential_ready: true }));
		expect(effectiveMode(d, null)).toBe("host");
	});
});