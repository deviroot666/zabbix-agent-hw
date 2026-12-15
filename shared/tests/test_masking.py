import pytest

from shared.masking import mask


@pytest.mark.parametrize("raw, secret", [
    ("login password=demo123 ok", "demo123"),
    ('db_password: "s3cr et"', "s3cr et"),
    ("token=abc.def", "abc.def"),
    ("API_KEY = qwerty", "qwerty"),
    ("Authorization: Bearer abcdef123456", "abcdef123456"),
    ("call with bearer zyxwvutsrq987", "zyxwvutsrq987"),
    ("key sk-ant-api03-AbC_dEf-123", "AbC_dEf-123"),
    ("jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N", "eyJhbGciOiJIUzI1NiJ9"),
    ("aws AKIAIOSFODNN7EXAMPLE used", "AKIAIOSFODNN7EXAMPLE"),
    ("connect postgres://zabbix:hunter2@db:5432/zabbix", "hunter2"),
    ("-----BEGIN RSA PRIVATE KEY----- MIIEow -----END RSA PRIVATE KEY-----", "MIIEow"),
])
def test_secrets_are_masked(raw, secret):
    assert secret not in mask(raw)


def test_public_ip_masked_private_ips_kept():
    out = mask("from 8.8.8.8 via 10.0.0.5, 172.18.0.3, 192.168.1.2, 127.0.0.1, 169.254.1.1")
    assert "8.8.8.8" not in out and "[public-ip]" in out
    for keep in ("10.0.0.5", "172.18.0.3", "192.168.1.2", "127.0.0.1", "169.254.1.1"):
        assert keep in out


def test_non_addresses_untouched():
    assert mask("version 999.1.1.1 and 3.12.3") == "version 999.1.1.1 and 3.12.3"
    assert mask("2026-12-15T10:00:00+09:00 INFO batch ok processed=3") == \
        "2026-12-15T10:00:00+09:00 INFO batch ok processed=3"


def test_base64_key_body_line():
    assert mask("A" * 64) == "[base64 data]"
