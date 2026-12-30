"""Tests. The ones needing Postgres run when HENCH_TEST_DATABASE_URL is set."""
import os

DATABASE = os.environ.get("HENCH_TEST_DATABASE_URL")
if DATABASE:
    # They empty it, so it has to be one that is only for this.
    assert "test" in DATABASE.rsplit("/", 1)[1], "HENCH_TEST_DATABASE_URL must name a test database"
    os.environ["DATABASE_URL"] = DATABASE
# Never the real Plaid, OpenBao or Access, whatever the shell has set.
for name in [n for n in os.environ if n.startswith(("PLAID_", "OPENBAO_", "CF_ACCESS_", "NTFY_", "GOOGLE_", "LONGMONT_"))]:
    del os.environ[name]
os.environ["FERNET_KEY"] = "MDEyMzQ1Njc4OTAxMjM0NTY3ODkwMTIzNDU2Nzg5MDE="
