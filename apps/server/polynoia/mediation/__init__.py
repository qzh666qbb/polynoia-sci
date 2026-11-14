"""U4 Jarvis Observe Shadow — the governed mediation layer (系统总体设计 §15).

MediationService owns TraceProjection / EvidenceBundle / MediatorSession /
InteractionCheckpoint (§6.2 权威对象矩阵). It is a read-only observer and limited
command submitter, never a second orchestrator: it does not create Run / Lease /
Wait / Effect tables (§6.3), does not read raw reasoning (INV-16) and does not
change Run state. In U4 everything is ``shadow`` — recorded for offline
evaluation, never shown to the user (user-visible observe waits for U5).
"""