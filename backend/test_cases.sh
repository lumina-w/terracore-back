#!/usr/bin/env bash
# test_cases.sh — TerraCore API test suite
#
# Runs curl-based tests covering auth, tenant isolation, role permissions,
# and nginx-level protections. Prints [PASS] or [FAIL] for each case.
#
# Requires:
#   - PostgreSQL reachable (for manage.py shell data setup)
#   - Dev server running at BASE_URL
#
# Usage:
#   cd backend && bash test_cases.sh
#   BASE_URL=http://localhost:8080 bash test_cases.sh   # via docker-compose nginx
#
# Notes:
#   - Rate-limit test (429) only fires via nginx (port 8080). Against port 8000
#     all bad-credential responses are 400 — the test accepts either outcome.
#   - /tc-internal-ops/ returns 403 via nginx, 404 via direct Django. Both pass.
#
set -uo pipefail

BASE_URL="${BASE_URL:-http://localhost:8000}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

PASS=0
FAIL=0

# ── Helpers ───────────────────────────────────────────────────────────────────

# check NAME EXPECTED_REGEX ACTUAL
# EXPECTED_REGEX supports alternatives: "403|404"
check() {
    local name="$1" expected="$2" actual="$3"
    if echo "$actual" | grep -qE "^($expected)$"; then
        printf '  %-62s [PASS]\n' "$name ..."
        PASS=$((PASS + 1))
    else
        printf '  %-62s [FAIL]  expected=%s  got=%s\n' "$name ..." "$expected" "$actual"
        FAIL=$((FAIL + 1))
    fi
}

# status-only GET request with optional Bearer token
_get_status() {
    local token="$1" path="$2"
    if [ -n "$token" ]; then
        curl -s -o /dev/null -w "%{http_code}" \
            -H "Authorization: Bearer $token" "$BASE_URL$path"
    else
        curl -s -o /dev/null -w "%{http_code}" "$BASE_URL$path"
    fi
}

# status-only POST with optional Bearer token and JSON body
_post_status() {
    local token="$1" path="$2" body="$3"
    if [ -n "$token" ]; then
        curl -s -o /dev/null -w "%{http_code}" \
            -X POST -H "Content-Type: application/json" \
            -H "Authorization: Bearer $token" \
            -d "$body" "$BASE_URL$path"
    else
        curl -s -o /dev/null -w "%{http_code}" \
            -X POST -H "Content-Type: application/json" \
            -d "$body" "$BASE_URL$path"
    fi
}

# ── Test data setup ───────────────────────────────────────────────────────────
echo ""
echo "Setting up test data..."

python3 manage.py shell -c "
from core.models import Tenant
from accounts.models import User
from animals.models import Animal

ta, _ = Tenant.objects.get_or_create(name='Test Tenant A')
tb, _ = Tenant.objects.get_or_create(name='Test Tenant B')

for email, role in [
    ('admin@testA.com',    'admin'),
    ('operator@testA.com', 'operator'),
    ('readonly@testA.com', 'readonly'),
]:
    user, _ = User.objects.get_or_create(email=email, defaults={'tenant': ta, 'role': role})
    user.set_password('pass1234')
    user.save()

for i in range(1, 6):
    Animal.objects.get_or_create(
        tenant=ta, code=f'A{i:03d}',
        defaults={'name': f'Animal A{i:03d}', 'type': 'bovino'},
    )

Animal.objects.get_or_create(
    tenant=tb, code='B001',
    defaults={'name': 'Animal B001', 'type': 'bovino'},
)
"

# Fetch Tenant B animal UUID for cross-tenant test
ANIMAL_B_ID=$(python3 manage.py shell -c "
from animals.models import Animal
from core.models import Tenant
tb = Tenant.objects.get(name='Test Tenant B')
print(Animal.objects.filter(tenant=tb).values_list('pk', flat=True).first())
")

# Fetch readonly token (used in role-permission tests before the login test)
RO_RESP=$(curl -s -X POST "$BASE_URL/api/v1/auth/login/" \
    -H "Content-Type: application/json" \
    -d '{"email":"readonly@testA.com","password":"pass1234"}')
TOKEN_READONLY=$(echo "$RO_RESP" | python3 -c "import sys,json; print(json.load(sys.stdin)['access'])")

echo "Done. Running tests..."
echo ""

# ── Tests ─────────────────────────────────────────────────────────────────────

# ── 1. Login with valid credentials → 200, extract access + refresh tokens ───
# Validates that correct email/password returns both JWT tokens.
LOGIN_RESP=$(curl -s -X POST "$BASE_URL/api/v1/auth/login/" \
    -H "Content-Type: application/json" \
    -d '{"email":"admin@testA.com","password":"pass1234"}')
LOGIN_STATUS=$(echo "$LOGIN_RESP" | python3 -c "
import sys, json
try:
    d = json.load(sys.stdin)
    print(200 if ('access' in d and 'refresh' in d) else 400)
except Exception:
    print(500)
")
check "login valid creds admin@testA.com/pass1234 → 200" "200" "$LOGIN_STATUS"

TOKEN_ADMIN=$(echo "$LOGIN_RESP" | python3 -c "import sys,json; print(json.load(sys.stdin)['access'])")
REFRESH_TOKEN=$(echo "$LOGIN_RESP" | python3 -c "import sys,json; print(json.load(sys.stdin)['refresh'])")


# ── 2. Rate limit: 6 rapid logins with wrong credentials ─────────────────────
# Against port 8000 (no nginx): all return 400 (bad credentials).
# Against port 8080 (nginx, burst=2 nodelay): first ~3 return 400, rest 429.
# Test passes in both environments: asserts no response is 200.
echo "  (rate limit test — sending 6 rapid requests with wrong password)"
RATE_FAILED=0
for i in $(seq 1 6); do
    CODE=$(_post_status "" "/api/v1/auth/login/" \
        '{"email":"admin@testA.com","password":"WRONG_PASSWORD"}')
    if [ "$CODE" = "200" ]; then
        RATE_FAILED=1
    fi
done
if [ "$RATE_FAILED" = "0" ]; then
    printf '  %-62s [PASS]\n' "rapid login 6x wrong creds → all rejected (400|429) ..."
    PASS=$((PASS + 1))
else
    printf '  %-62s [FAIL]  expected=400|429  got=200\n' \
        "rapid login 6x wrong creds → all rejected ..."
    FAIL=$((FAIL + 1))
fi


# ── 3. GET /animals/ with admin token → 200, only Tenant A animals ───────────
# Single request: captures body for leak check and status via -w.
# Test data: Tenant A codes are A001–A005; Tenant B code is B001.
ANIMALS_RAW=$(curl -s -w "HTTPSTATUS:%{http_code}" "$BASE_URL/api/v1/animals/" \
    -H "Authorization: Bearer $TOKEN_ADMIN")
ANIMALS_HTTP="${ANIMALS_RAW##*HTTPSTATUS:}"
ANIMALS_BODY="${ANIMALS_RAW%HTTPSTATUS:*}"
check "GET /animals/ admin token → 200" "200" "$ANIMALS_HTTP"

# Verify no Tenant B records appear in the list (isolation check)
B_LEAK=$(echo "$ANIMALS_BODY" | python3 -c "
import sys, json
try:
    d = json.load(sys.stdin)
    items = d if isinstance(d, list) else d.get('results', [])
    leaks = [x['code'] for x in items if x.get('code','').startswith('B')]
    print('none' if not leaks else ','.join(leaks))
except Exception:
    print('parse-error')
")
check "GET /animals/ contains no Tenant B records" "none" "$B_LEAK"


# ── 4. POST /animals/ with readonly token → 403 ───────────────────────────────
# Validates that IsSafeMethodOnly blocks write operations for readonly role.
POST_RO_STATUS=$(_post_status "$TOKEN_READONLY" "/api/v1/animals/" \
    '{"code":"RO99","name":"Intruder","type":"bovino"}')
check "POST /animals/ readonly token → 403" "403" "$POST_RO_STATUS"


# ── 5. GET /animals/{id_tenant_b}/ with Tenant A admin → 404 ─────────────────
# Validates tenant isolation: Tenant A user cannot retrieve Tenant B record by ID.
CROSS_STATUS=$(_get_status "$TOKEN_ADMIN" "/api/v1/animals/$ANIMAL_B_ID/")
check "GET /animals/{tenant_b_id} admin_A token → 404" "404" "$CROSS_STATUS"


# ── 6. POST /auth/logout/ with valid refresh token → 205 ─────────────────────
# Validates that logout blacklists the refresh token and returns 205 Reset Content.
LOGOUT_STATUS=$(_post_status "$TOKEN_ADMIN" "/api/v1/auth/logout/" \
    "{\"refresh\":\"$REFRESH_TOKEN\"}")
check "POST /auth/logout/ valid refresh → 205" "205" "$LOGOUT_STATUS"


# ── 7. POST /auth/refresh/ with blacklisted token → 400 or 401 ───────────────
# Validates that a token blacklisted by logout cannot be reused.
REFRESH_STATUS=$(_post_status "" "/api/v1/auth/refresh/" \
    "{\"refresh\":\"$REFRESH_TOKEN\"}")
check "POST /auth/refresh/ blacklisted token → 400|401" "400|401" "$REFRESH_STATUS"


# ── 8. GET /tc-internal-ops/ from external curl → 403 (nginx) or 404 (direct) ─
# Via nginx (port 8080): nginx deny rule returns 403 before reaching Django.
# Via direct Django (port 8000): URL not registered → 404.
# Both indicate the endpoint is not publicly accessible.
TC_STATUS=$(_get_status "" "/tc-internal-ops/")
check "GET /tc-internal-ops/ external → not accessible (403|404)" "403|404" "$TC_STATUS"


# ── Summary ───────────────────────────────────────────────────────────────────
echo ""
echo "Results: $PASS passed, $FAIL failed"
echo ""

if [ "$FAIL" -gt 0 ]; then
    exit 1
fi
