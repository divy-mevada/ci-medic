"""Cryptographic verification for incoming GitHub webhook requests."""
import hashlib
import hmac


def compute_github_signature(payload_bytes: bytes, secret: str) -> str:
    """Compute the expected X-Hub-Signature-256 header value for a raw body."""
    digest = hmac.new(
        key=secret.encode("utf-8"),
        msg=payload_bytes,
        digestmod=hashlib.sha256,
    ).hexdigest()
    return f"sha256={digest}"


def verify_github_signature(
    payload_bytes: bytes,
    signature_header: str | None,
    secret: str,
) -> bool:
    """
    Verify GitHub's X-Hub-Signature-256 header in constant time.

    Uses `hmac.compare_digest` to prevent timing attacks.
    """
    if not secret:
        return False
    if not signature_header or not signature_header.startswith("sha256="):
        return False

    expected = compute_github_signature(payload_bytes, secret)
    return hmac.compare_digest(expected, signature_header.strip())
