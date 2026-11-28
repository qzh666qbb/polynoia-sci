import { useMemo } from "react";
import { useStore } from "../store";

/** The scientific ledger (runs / lineage / repro) is keyed by a single scope_id:
 * the active workspace when one is selected, otherwise the solo conversation's
 * own id (server `_scope` = workspace_id || conv_id). Views must pass BOTH so a
 * workspace-less conversation still sees its own records instead of an empty
 * ledger. Returns ready-to-spread params for the lineage/repro API calls.
 * `params` is memoized so it is safe in useCallback/useEffect deps. */
export function useScienceScope() {
	const wsId = useStore((s) => s.activeWorkspaceId);
	const activeConvId = useStore((s) => s.activeConvId);
	const convId = wsId ? null : activeConvId;
	const params = useMemo(
		() => ({ workspaceId: wsId, convId }),
		[wsId, convId],
	);
	return { wsId, convId, params };
}