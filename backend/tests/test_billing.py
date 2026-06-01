import pytest
from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from billing.models import PaymentMethod
from core.models import Tenant
from rest_framework.test import APIClient

PAYMENT_METHOD_URL = '/api/v1/billing/payment-method/'
PAYMENTS_URL       = '/api/v1/billing/payments/'
STATUS_URL         = '/api/v1/billing/status/'
WEBHOOK_URL        = '/api/v1/billing/webhook/'


def _make_tenant_admin():
    tenant = Tenant.objects.create(name='BillingTest')
    user = User.objects.create_user(
        email='billing_admin@test.co',
        password='pass1234',
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    return tenant, user


def _auth_client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f'Bearer {str(token.access_token)}')
    return client


@pytest.mark.django_db
class TestPaymentMethodSave:
    def test_post_creates_payment_method_returns_201(self):
        tenant, user = _make_tenant_admin()
        client = _auth_client(user)

        resp = client.post(PAYMENT_METHOD_URL, {
            'wompi_token': 'tok_test_abc123',
            'last_four':   '4242',
            'card_brand':  'VISA',
        }, format='json')

        assert resp.status_code == 201
        assert resp.data['last_four'] == '4242'
        assert resp.data['card_brand'] == 'VISA'
        assert PaymentMethod.objects.filter(tenant=tenant).exists()

    def test_wompi_token_not_in_response(self):
        tenant, user = _make_tenant_admin()
        client = _auth_client(user)

        resp = client.post(PAYMENT_METHOD_URL, {
            'wompi_token': 'tok_secret_never_expose',
            'last_four':   '1234',
            'card_brand':  'MASTERCARD',
        }, format='json')

        assert resp.status_code == 201
        assert 'wompi_token' not in resp.data

    def test_post_requires_auth(self):
        resp = APIClient().post(PAYMENT_METHOD_URL, {
            'wompi_token': 'tok',
            'last_four':   '1234',
            'card_brand':  'VISA',
        }, format='json')
        assert resp.status_code == 401


@pytest.mark.django_db
class TestPaymentMethodGet:
    def test_get_no_card_returns_404(self):
        _, user = _make_tenant_admin()
        resp = _auth_client(user).get(PAYMENT_METHOD_URL)
        assert resp.status_code == 404

    def test_get_returns_404_without_auth(self):
        resp = APIClient().get(PAYMENT_METHOD_URL)
        assert resp.status_code == 401

    def test_get_returns_method_after_save(self):
        tenant, user = _make_tenant_admin()
        PaymentMethod.objects.create(
            tenant=tenant,
            wompi_token='tok_existing',
            last_four='9999',
            card_brand='AMEX',
        )
        resp = _auth_client(user).get(PAYMENT_METHOD_URL)
        assert resp.status_code == 200
        assert resp.data['last_four'] == '9999'


@pytest.mark.django_db
class TestWompiWebhook:
    def test_invalid_signature_returns_400(self):
        resp = APIClient().post(
            WEBHOOK_URL,
            data={'event': 'transaction.updated'},
            format='json',
            HTTP_X_EVENT_CHECKSUM='checksum=bad,timestamp=1,properties=event',
        )
        assert resp.status_code == 400

    def test_no_auth_header_accepted(self):
        """Webhook must not require Authorization header."""
        resp = APIClient().post(
            WEBHOOK_URL,
            data={'event': 'transaction.updated'},
            format='json',
        )
        # 400 because signature is empty/invalid — not 401 (auth not required)
        assert resp.status_code != 401


@pytest.mark.django_db
class TestBillingStatus:
    def test_status_includes_billing_fields(self):
        _, user = _make_tenant_admin()
        resp = _auth_client(user).get(STATUS_URL)

        assert resp.status_code == 200
        assert 'billing_status' in resp.data
        assert 'has_payment_method' in resp.data
        assert 'next_billing_date' in resp.data
        assert 'recent_payments' in resp.data
        assert isinstance(resp.data['recent_payments'], list)

    def test_status_has_payment_method_false_by_default(self):
        _, user = _make_tenant_admin()
        resp = _auth_client(user).get(STATUS_URL)
        assert resp.data['has_payment_method'] is False

    def test_status_requires_auth(self):
        resp = APIClient().get(STATUS_URL)
        assert resp.status_code == 401
