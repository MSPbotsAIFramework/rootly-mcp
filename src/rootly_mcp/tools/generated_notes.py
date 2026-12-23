"""Rootly settings for the common generated.py registrar."""
from . import generated_ops as _ops

UNTESTED = True  # no live Rootly account has run any generated tool

# Keys whose value is a password, secret or token (also inside a {name, value} pair), plus the URLs and addresses
# that carry a secret. Only the tools in SECRET_TOOLS return them.
DROP_FIELDS = ("secret", "token", "ping_url", "webhook_endpoint", "webhook_endpoint_base", "email_address", "custom_headers", "headers")
DROP_PATTERN = r"^(.*_)?(password|passcode|secret|token|ping_url|api_key|secret_key|private_key|signing_key|access_key|credentials?|bearer|dsn)$"

# Each of these answers with a plaintext secret: a new key or token, or the stored secret of one record.
SECRET_TOOLS = frozenset((
    "rootly_create_api_key",
    "rootly_rotate_api_key",
    "rootly_rotate_ai_automation_webhook_secret",
    "rootly_create_private_agent_enrollment_token",
    "rootly_get_webhooks_endpoint",
    "rootly_get_alerts_source",
    "rootly_get_heartbeat",
))

_EFFECT = {
    "POST": "Creates a record or starts an action in Rootly; people may be notified. Not repeated automatically.",
    "PUT": "Overwrites fields of the record; earlier values are not kept and cannot be restored through this API.",
    "PATCH": "Overwrites the fields sent; earlier values are not kept and cannot be restored through this API.",
    "DELETE": "Deletes the record. This cannot be undone through the API.",
}
EFFECTS = {o["name"]: _EFFECT[o["method"]] for o in _ops.OPS if o["cls"] in ("write", "high_risk")}
EFFECTS.update({
    "rootly_delete_api_key": "Revokes the key at once and deletes it (and the service account of a team or organization key). This cannot be undone.",
    "rootly_rotate_api_key": "Issues a new token; the old one keeps working only for the grace period. The new token cannot be shown again.",
    "rootly_rotate_ai_automation_webhook_secret": "The previous secret stops working at once. The new secret cannot be shown again.",
    "rootly_create_api_key": "Creates a new credential. The token cannot be shown again.",
    "rootly_create_private_agent_enrollment_token": "Issues a new one-time token valid for 24 hours; each call issues another. The token cannot be shown again.",
})

# pairs of (page size, page) parameters used by Rootly lists, for the "how to get the rest" hint
PAGING_PARAMS = (("page_size", "page_number"), ("page_size", "page_after"), ("page_size", "page_cursor"), ("per_page", "page"), ("limit", "page"))
