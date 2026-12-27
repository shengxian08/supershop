"""Generate one ephemeral RS256 JWT and matching public JWKS for local tests.

The private key stays in process and is discarded before this command exits.
The JSON result is suitable for a test `httpx.MockTransport`; it is not an
OIDC issuer and must not configure a production service.
"""

import argparse
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issuer", default="https://issuer.example.test")
    parser.add_argument("--audience", default="ecommerce-agent")
    parser.add_argument("--tenant-id", type=UUID, default=None)
    parser.add_argument("--customer-id", type=UUID, default=None)
    parser.add_argument("--subject", default=None)
    parser.add_argument("--ttl-seconds", type=int, default=300)
    arguments = parser.parse_args()
    if not 1 <= arguments.ttl_seconds <= 3_600:
        parser.error("--ttl-seconds must be between 1 and 3600")
    if not arguments.issuer.startswith("https://"):
        parser.error("--issuer must be an HTTPS URL for production-compatible claims")
    return arguments


def main() -> None:
    arguments = parse_arguments()
    now = datetime.now(tz=UTC)
    private_key = rsa.generate_private_key(public_exponent=65_537, key_size=2_048)
    public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    public_jwk.update({"kid": "ephemeral-dev-key", "use": "sig", "alg": "RS256"})
    token = jwt.encode(
        {
            "iss": arguments.issuer,
            "aud": arguments.audience,
            "sub": arguments.subject or f"dev-{uuid4()}",
            "tenant_id": str(arguments.tenant_id or uuid4()),
            "customer_id": str(arguments.customer_id or uuid4()),
            "iat": now,
            "nbf": now,
            "exp": now + timedelta(seconds=arguments.ttl_seconds),
        },
        private_key,
        algorithm="RS256",
        headers={"kid": public_jwk["kid"]},
    )
    print(json.dumps({
        "issuer": arguments.issuer,
        "audience": arguments.audience,
        "token": token,
        "jwks": {"keys": [public_jwk]},
    }, separators=(",", ":")))


if __name__ == "__main__":
    main()
