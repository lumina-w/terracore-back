from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from core.models import Company, Tenant

TENANT_NAME = "Demo Local"
DEFAULT_PASSWORD = "Contraseña123!"  # noqa: S105 - local development fixture

# One user per role, so every permission path can be exercised locally.
DEMO_USERS = [
    ("admin@demo.com", "Admin Demo", User.Role.ADMIN),
    ("ops@demo.com", "Ops Demo", User.Role.OPERATOR),
    ("colab@demo.com", "Colab Demo", User.Role.READONLY),
]


class Command(BaseCommand):
    help = (
        "Create demo users sharing one tenant, for local development only. "
        "Mirrors the register flow (14-day trial, semilla plan) but skips "
        "email confirmation so the accounts can log in right away."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--password",
            default=DEFAULT_PASSWORD,
            help=f"Password for every demo user (default: {DEFAULT_PASSWORD}).",
        )
        parser.add_argument(
            "--reset",
            action="store_true",
            help="Delete the demo tenant and its users before recreating them.",
        )

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("Refusing to run with DEBUG=False. This is a local-only fixture.")

        password = options["password"]
        now = timezone.now()

        with transaction.atomic():
            if options["reset"]:
                deleted, _ = Tenant.objects.filter(name=TENANT_NAME).delete()
                if deleted:
                    self.stdout.write(
                        f"Deleted tenant '{TENANT_NAME}' and {deleted - 1} related rows."
                    )

            tenant, created = Tenant.objects.get_or_create(
                name=TENANT_NAME,
                defaults={"plan": Tenant.Plan.SEMILLA, "billing_status": "trial"},
            )
            self.stdout.write(
                f"Tenant '{tenant.name}': {'created' if created else 'already existed'}."
            )

            owner = None
            for email, full_name, role in DEMO_USERS:
                if User.objects.filter(email=email).exists():
                    self.stdout.write(f"  {email}: already exists, left untouched.")
                    continue
                user = User.objects.create_user(
                    email=email,
                    password=password,
                    full_name=full_name,
                    tenant=tenant,
                    role=role,
                    is_active=True,
                    trial_start_date=now,
                    trial_end_date=now + timedelta(days=14),
                    plan=User.Plan.TRIAL,
                    trial_status=User.TrialStatus.ACTIVE,
                    subscription_status=User.SubscriptionStatus.ACTIVE,
                )
                owner = owner or user
                self.stdout.write(f"  {email}: created as {role}.")

            # The register flow always pairs a tenant with a Company; keep local
            # data shaped the same way so company-scoped endpoints have something
            # to return.
            if owner and not Company.objects.filter(tenant=tenant).exists():
                Company.objects.create(tenant=tenant, owner=owner, nombre_legal=TENANT_NAME)
                self.stdout.write("  Company created for the demo tenant.")

        self.stdout.write(self.style.SUCCESS(f"Demo users ready. Password: {password}"))
