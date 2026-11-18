/** Credential-source decision for the contact-creation modal.
 *
 * A contact authenticates one of two ways: the host CLI's own login ("host"),
 * or a per-contact custom LLM API key + base URL ("endpoint"). Which is the
 * default — and whether the user gets an explicit choice — follows the
 * adapter's capabilities. Kept pure so it can be unit-tested without rendering
 * (the component tests use renderToStaticMarkup, which does not run effects).
 */

export type CredentialMode = "host" | "endpoint";

export type AdapterCredentialFacts = {
	credential_ready: boolean;
	supports_contact_endpoint: boolean;
	allows_unverified_host_login: boolean;
	requires_contact_endpoint: boolean;
};

export type CredentialDecision = {
	/** Default mode before any explicit user override. */
	defaultMode: CredentialMode;
	/** Show the host/endpoint segmented choice (both paths viable). */
	offerChoice: boolean;
	canUseHost: boolean;
	canUseEndpoint: boolean;
};

export function resolveCredentialMode(
	facts: AdapterCredentialFacts | null | undefined,
	opts: { isEdit?: boolean; hasExistingEndpoint?: boolean } = {},
): CredentialDecision {
	const canUseHost = !!facts?.allows_unverified_host_login;
	const canUseEndpoint = !!facts?.supports_contact_endpoint;
	const offerChoice = canUseHost && canUseEndpoint;

	let defaultMode: CredentialMode;
	if (!canUseHost) {
		// Endpoint-only Harness (e.g. DeepSeek), or no adapter loaded yet.
		defaultMode = "endpoint";
	} else if (!canUseEndpoint) {
		defaultMode = "host";
	} else if (opts.isEdit && opts.hasExistingEndpoint) {
		defaultMode = "endpoint";
	} else if (facts?.requires_contact_endpoint) {
		// Not credential-ready and an endpoint is required → start on custom API.
		defaultMode = "endpoint";
	} else if (facts?.credential_ready) {
		defaultMode = "host";
	} else {
		defaultMode = "endpoint";
	}
	return { defaultMode, offerChoice, canUseHost, canUseEndpoint };
}

/** Clamp a user's explicit toggle to what the adapter actually allows. */
export function effectiveMode(
	decision: CredentialDecision,
	override: CredentialMode | null | undefined,
): CredentialMode {
	if (override === "host" && decision.canUseHost) return "host";
	if (override === "endpoint" && decision.canUseEndpoint) return "endpoint";
	return decision.defaultMode;
}