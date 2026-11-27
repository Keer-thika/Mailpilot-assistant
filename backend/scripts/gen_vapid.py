"""Generate the VAPID key pair used for Web Push. Run once, paste the two values into .env, restart the backend.

    python -m scripts.gen_vapid

Keep the private key secret (like the other keys in .env). The public key is safe to share: browsers need it.
"""
import base64

from cryptography.hazmat.primitives import serialization
from py_vapid import Vapid


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def main() -> None:
    v = Vapid()
    v.generate_keys()
    public = v.public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    private = v.private_key.private_numbers().private_value.to_bytes(32, "big")
    print("Add these to your .env file, then restart the backend:\n")
    print(f"VAPID_PUBLIC_KEY={b64url(public)}")
    print(f"VAPID_PRIVATE_KEY={b64url(private)}")
    print("VAPID_SUBJECT=mailto:you@example.com   # your own contact address")


if __name__ == "__main__":
    main()
