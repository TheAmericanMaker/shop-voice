"""Register an explicit trusted review for domain-only transformation tests.

These tests intentionally bypass SDK restoration, not the real transactional
canonical hash, target, freshness, terminal decision and audit boundary.
"""

import uuid

from shop_voice.workflow import WORKFLOW_MODEL_ID, WORKFLOW_PROVIDER


def review_context(store, plan):
    config = {
        "provider": WORKFLOW_PROVIDER,
        "model_id": WORKFLOW_MODEL_ID,
        "aws_profile": None,
        "aws_region": None,
    }
    checkpoint = {
        "session_id": uuid.uuid4().hex,
        "shop_id": store.shop_id,
        "target_order_id": plan.target_order_id,
        "proposal_hash": plan.content_hash,
        "digest_at_interrupt": store.domain_digest(),
        **config,
    }
    store.bind_session(checkpoint)
    return {"checkpoint": checkpoint, "reviewed_hash": plan.content_hash, "config": config}
