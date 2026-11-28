from accounts.models import User
from core.models import Tenant
from finance.models import Worker


def test_user_has_one_worker_profile_and_keeps_it_synced(db):
    tenant = Tenant.objects.create(name="Finca")
    user = User.objects.create_user(
        email="trabajador@finca.test",
        password="pass1234",
        tenant=tenant,
        full_name="Ana Pérez",
        phone="+573001112233",
        documento="123456",
    )

    worker = Worker.objects.get(user=user)
    assert worker.tenant == tenant
    assert worker.name == "Ana Pérez"
    assert worker.phone == "+573001112233"
    assert worker.document == "123456"

    user.full_name = "Ana María Pérez"
    user.phone = "+573009998877"
    user.is_active = False
    user.save()

    worker.refresh_from_db()
    assert Worker.objects.filter(user=user).count() == 1
    assert worker.name == "Ana María Pérez"
    assert worker.phone == "+573009998877"
    assert not worker.is_active
