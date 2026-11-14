"""OpenRath transaction runtime (系统总体设计 §11–14, U2+).

U0 hosts the cross-domain event contract here (`events.py`): EventEnvelope,
the Event Registry and ID/correlation rules. Run/Branch/Envelope persistence,
leases, checkpoints and effects land in later phases (U2/U3) per the master
implementation order (系统总体设计 §29–30).
"""