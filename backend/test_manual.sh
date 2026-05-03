#!/usr/bin/env bash
# test_manual.sh — TerraCore dev setup script
#
# Creates two test tenants, three users (admin/operator/readonly) in Tenant A,
# five animals in Tenant A, one in Tenant B, then prints JWT tokens for each user.
#
# Requires:
#   - PostgreSQL reachable (same connection used by manage.py)
#   - Dev server running: python manage.py runserver
#     (or docker-compose dev stack at BASE_URL=http://localhost:8080)
#
# Usage:
#   cd backend && bash test_manual.sh
#   BASE_URL=http://localhost:8080 bash test_manual.sh   # docker-compose
#
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8000}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# ── Connectivity check ────────────────────────────────────────────────────────
PROBE=$(curl -s --connect-timeout 4 -o /dev/null -w "%{http_code}" \
    -X POST -H "Content-Type: application/json" -d '{}' \
    "$BASE_URL/api/v1/auth/login/" || echo "000")
if [ "$PROBE" = "000" ]; then
    echo "ERROR: server unreachable at $BASE_URL" >&2
    echo "Start it: python manage.py runserver" >&2
    exit 1
fi

# ── Create tenants, users, animals via Django shell ───────────────────────────
# Uses get_or_create — safe to run multiple times (idempotent).
# Passwords are always reset to pass1234 on each run.
python3 manage.py shell -c "
from core.models import Tenant
from accounts.models import User
from animals.models import Animal

# Create two tenants
ta, _ = Tenant.objects.get_or_create(name='Test Tenant A')
tb, _ = Tenant.objects.get_or_create(name='Test Tenant B')

# Three users in Tenant A, one per role
for email, role in [
    ('admin@testA.com',    'admin'),
    ('operator@testA.com', 'operator'),
    ('readonly@testA.com', 'readonly'),
]:
    user, _ = User.objects.get_or_create(
        email=email,
        defaults={'tenant': ta, 'role': role},
    )
    # Always sync password so repeated runs stay consistent
    user.set_password('pass1234')
    user.save()

# Five animals in Tenant A
for i in range(1, 6):
    Animal.objects.get_or_create(
        tenant=ta,
        code=f'A{i:03d}',
        defaults={'name': f'Animal A{i:03d}', 'type': 'bovino'},
    )

# One animal in Tenant B — needed for cross-tenant isolation test
Animal.objects.get_or_create(
    tenant=tb,
    code='B001',
    defaults={'name': 'Animal B001', 'type': 'bovino'},
)

print('✓ Tenants A and B created')
print('✓ Users created')
"

# ── Login and extract tokens ──────────────────────────────────────────────────
_login() {
    # Prints the raw JSON response body for a login attempt
    curl -s -X POST "$BASE_URL/api/v1/auth/login/" \
        -H "Content-Type: application/json" \
        -d "{\"email\":\"$1\",\"password\":\"$2\"}"
}

_access_token() {
    # Extracts .access from a JSON login response on stdin
    python3 -c "import sys,json; print(json.load(sys.stdin)['access'])"
}

TOKEN_ADMIN=$(   _login admin@testA.com    pass1234 | _access_token)
TOKEN_OPERATOR=$(  _login operator@testA.com pass1234 | _access_token)
TOKEN_READONLY=$(  _login readonly@testA.com  pass1234 | _access_token)

echo "TOKEN_ADMIN=$TOKEN_ADMIN"
echo "TOKEN_OPERATOR=$TOKEN_OPERATOR"
echo "TOKEN_READONLY=$TOKEN_READONLY"
