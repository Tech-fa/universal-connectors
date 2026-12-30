"""Sign a delivery as the Standard Webhooks specification says, so that its libraries can check it.

https://github.com/standard-webhooks/standard-webhooks
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

SECRET_PREFIX = "whsec_"
SECRET_BYTES = 32

VERIFY_TEXT = """\
Every delivery has the headers `webhook-id` (the event id), `webhook-timestamp` (when this try was sent, in
seconds since 1970) and `webhook-signature`. To check one:

1. Take the part of the signing secret after `whsec_` and decode it from base64. That is the key.
2. Join `webhook-id`, `webhook-timestamp` and the raw request body with dots: `{id}.{timestamp}.{body}`. Use the
   bytes as they arrived, not JSON that was parsed and written again.
3. Compute the HMAC-SHA256 of that text with the key, and encode it as base64.
4. Compare it, in constant time, with the part of `webhook-signature` after `v1,`. The header can hold several
   signatures with a space between them. One match is enough.
5. Refuse the delivery when `webhook-timestamp` is more than 5 minutes from now. That stops replays.
6. Skip an event whose `webhook-id` you have handled before. A delivery can arrive more than once.

```python
import base64, hashlib, hmac, time

def is_genuine(secret: str, headers: dict[str, str], body: bytes) -> bool:
    if abs(time.time() - int(headers["webhook-timestamp"])) > 300:
        return False
    key = base64.b64decode(secret.removeprefix("whsec_"))
    signed = f"{headers['webhook-id']}.{headers['webhook-timestamp']}.".encode() + body
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    return any(
        hmac.compare_digest(part, f"v1,{expected}") for part in headers["webhook-signature"].split()
    )
```

This is the [Standard Webhooks](https://www.standardwebhooks.com) scheme, so its libraries work too."""


def new_secret() -> str:
    return SECRET_PREFIX + base64.b64encode(secrets.token_bytes(SECRET_BYTES)).decode("ascii")


def signed_headers(secret: str, event_id: str, timestamp: int, body: bytes) -> dict[str, str]:
    key = base64.b64decode(secret.removeprefix(SECRET_PREFIX))
    digest = hmac.new(key, f"{event_id}.{timestamp}.".encode() + body, hashlib.sha256).digest()
    return {
        "webhook-id": event_id,
        "webhook-timestamp": str(timestamp),
        "webhook-signature": f"v1,{base64.b64encode(digest).decode('ascii')}",
    }
