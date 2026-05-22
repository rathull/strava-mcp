from cryptography.fernet import Fernet

from strava_mcp.crypto import TokenCrypto, hash_token, hmac_token, issue_opaque_token


def test_token_crypto_roundtrip():
    key = Fernet.generate_key().decode()
    c = TokenCrypto(key)
    plaintext = "strava-refresh-abc123"
    cipher = c.encrypt(plaintext)
    assert cipher != plaintext
    assert c.decrypt(cipher) == plaintext


def test_issue_opaque_token_prefix_and_uniqueness():
    a = issue_opaque_token("mcp_at")
    b = issue_opaque_token("mcp_at")
    assert a.startswith("mcp_at_")
    assert a != b


def test_hash_token_is_stable():
    assert hash_token("hello") == hash_token("hello")
    assert hash_token("hello") != hash_token("world")


def test_hmac_token_is_stable():
    assert hmac_token("k", "p") == hmac_token("k", "p")
    assert hmac_token("k", "p") != hmac_token("k2", "p")
