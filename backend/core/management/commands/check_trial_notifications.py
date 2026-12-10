from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone


class Command(BaseCommand):
    """Avisos de prueba (a 10 y 5 días, y vencida) para los usuarios.

    La prueba es del tenant: se leen `Tenant.billing_status` y
    `Tenant.trial_ends_at`, nunca `User.trial_status` ni `User.trial_end_date`,
    que son copias por usuario y pueden quedar desfasadas. Un tenant que ya pagó
    o canjeó una licencia no sigue en `trial`, así que no recibe "tu trial ha
    expirado, adquiere un plan".
    """

    help = (
        "Check trial expiry and create trial notifications. Runs daily from "
        "Celery Beat (billing.tasks.check_trial_notifications)."
    )

    def handle(self, *args, **options):
        self._notify_expiring(10)
        self._notify_expiring(5)
        self._expire_trials()
        self.stdout.write(self.style.SUCCESS("Trial notifications processed."))

    def _notify_expiring(self, days: int) -> None:
        from accounts.models import User
        from notifications.models import Notification
        from notifications.services import dispatch_whatsapp

        ntype = Notification.Type.TRIAL_10_DAYS if days == 10 else Notification.Type.TRIAL_5_DAYS
        now = timezone.now()
        window_center = now + timedelta(days=days)
        # Estar en prueba lo dice `billing_status`, no el plan: `Tenant.plan` no
        # tiene valor `trial` (un trial de Profesional ya está en `profesional`).
        users = User.objects.filter(
            is_active=True,
            tenant__billing_status="trial",
            tenant__trial_ends_at__gte=window_center - timedelta(hours=12),
            tenant__trial_ends_at__lt=window_center + timedelta(hours=12),
        ).select_related("tenant")

        for user in users:
            if user.tenant is None:
                continue
            already_notified = Notification.objects.filter(recipient=user, type=ntype).exists()
            if already_notified:
                continue
            notification = Notification.objects.create(
                tenant=user.tenant,
                recipient=user,
                type=ntype,
                message=f"Tu trial vence en {days} días. Considera adquirir un plan.",
                metadata={"days_remaining": days, "recommend_plan": "SEMILLA"},
            )
            dispatch_whatsapp([notification])

    def _expire_trials(self) -> None:
        from accounts.models import User
        from notifications.models import Notification
        from notifications.services import dispatch_whatsapp

        expired_users = User.objects.filter(
            is_active=True,
            tenant__billing_status="trial",
            tenant__trial_ends_at__lt=timezone.now(),
        ).select_related("tenant")

        for user in expired_users:
            # Kept in step for the screens that still show them; nothing bills on them.
            if user.trial_status != "expired":
                user.trial_status = "expired"
                user.subscription_status = "inactive"
                user.save(update_fields=["trial_status", "subscription_status"])

            if user.tenant is None:
                continue

            already_notified = Notification.objects.filter(
                recipient=user, type=Notification.Type.TRIAL_EXPIRED
            ).exists()
            if already_notified:
                continue

            plan_rec = self._recommend_plan(user)
            expired = Notification.objects.create(
                tenant=user.tenant,
                recipient=user,
                type=Notification.Type.TRIAL_EXPIRED,
                message="Tu trial ha expirado. Adquiere un plan para seguir gestionando tu finca.",
                metadata={"recommend_plan": plan_rec},
            )
            dispatch_whatsapp([expired])
            Notification.objects.create(
                tenant=user.tenant,
                recipient=user,
                type=Notification.Type.PLAN_RECOMMENDED,
                message=f"Basado en tu uso, te recomendamos el plan {plan_rec}.",
                metadata={
                    "recommend_plan": plan_rec,
                    "redirect": "https://terracoreapp.co/#precios",
                },
            )

    def _recommend_plan(self, user) -> str:
        from accounts.models import User as _User

        user_count = _User.objects.filter(tenant=user.tenant).count()
        company_count = user.companies.count()
        if user_count > 5 or company_count > 1:
            return "PROFESIONAL"
        return "SEMILLA"
