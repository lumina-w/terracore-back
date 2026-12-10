"""Product catalog managed from Lúmina OS and the console (pattern of mikairo-back ADR 0016)."""

from __future__ import annotations

import uuid

from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from django.db.models import Q

CODE_REGEX = r"^[a-z0-9]+(?:_[a-z0-9]+)*$"
CODE_VALIDATOR = RegexValidator(
    regex=CODE_REGEX,
    message="Must be snake_case lowercase alphanumeric (e.g. animal_health).",
)
WHATSAPP_VALIDATOR = RegexValidator(
    regex=r"^[0-9]{8,15}$",
    message="Must be 8 to 15 digits without spaces or symbols.",
)


class BaseModel(models.Model):
    """UUID primary key and timestamps; `updated_at` backs `If-Unmodified-Since`."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


def default_supported_locales() -> list[str]:
    return ["es", "en"]


def default_value_proposition() -> dict[str, object]:
    return {
        "headline": {"es": "", "en": ""},
        "subheadline": {"es": "", "en": ""},
        "differentiators": [],
        "audiences": [],
    }


class ProductAvailability(models.TextChoices):
    WAITLIST = "waitlist", "Waitlist"
    BETA = "beta", "Beta"
    OPEN = "open", "Open"
    MAINTENANCE = "maintenance", "Maintenance"


class FeatureStatus(models.TextChoices):
    AVAILABLE = "available", "Available"
    BETA = "beta", "Beta"
    COMING_SOON = "coming_soon", "Coming soon"
    DEPRECATED = "deprecated", "Deprecated"


class PlanStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    ACTIVE = "active", "Active"
    ARCHIVED = "archived", "Archived"


class PricingMode(models.TextChoices):
    FREE = "free", "Free"
    PAID = "paid", "Paid"
    WAITLIST = "waitlist", "Waitlist"
    CUSTOM = "custom", "Custom"


class CurrencyCode(models.TextChoices):
    COP = "COP", "COP"
    USD = "USD", "USD"


class BillingInterval(models.TextChoices):
    MONTH = "month", "Month"
    YEAR = "year", "Year"
    ONE_TIME = "one_time", "One time"


class FaqCategory(models.TextChoices):
    """The shared catalog contract's enum, so Lúmina OS reads every product the same way."""

    PRICING = "pricing", "Pricing"
    PRODUCT = "product", "Product"
    PRIVACY = "privacy", "Privacy"
    OFFLINE = "offline", "Offline"
    CALENDAR = "calendar", "Calendar"
    ACCOUNT = "account", "Account"


class FaqSurface(models.TextChoices):
    LANDING = "landing", "Landing"
    DOCS = "docs", "Docs"


class LimitValueType(models.TextChoices):
    INTEGER = "integer", "Integer"
    BOOLEAN = "boolean", "Boolean"
    STRING = "string", "String"


class CommercialStatus(models.TextChoices):
    INTERNAL = "internal", "Internal"
    BETA = "beta", "Beta"
    PRESALE = "presale", "Presale"
    LIVE = "live", "Live"
    PAUSED = "paused", "Paused"
    DISCONTINUED = "discontinued", "Discontinued"


class DeployEnvironment(models.TextChoices):
    PROD = "prod", "Production"
    STG = "stg", "Staging"
    DEV = "dev", "Development"
    LOCAL = "local", "Local"


class SurfaceKind(models.TextChoices):
    LANDING = "landing", "Landing"
    APP = "app", "App"
    API = "api", "API"
    API_DOCS = "api_docs", "API reference"
    DOCS = "docs", "Product guide"
    STORYBOOK = "storybook", "Storybook"
    ADMIN = "admin", "Admin"
    OTHER = "other", "Other"


class HostingProvider(models.TextChoices):
    VERCEL = "vercel", "Vercel"
    VPS = "vps", "VPS"
    CLOUDFLARE = "cloudflare", "Cloudflare"
    GITHUB = "github", "GitHub"
    OTHER = "other", "Other"


class RepositoryRole(models.TextChoices):
    BACKEND = "backend", "Backend"
    FRONTEND = "frontend", "Frontend"
    LANDING = "landing", "Landing"
    DOCS = "docs", "Docs"
    DESIGN_SYSTEM = "design_system", "Design system"
    INFRASTRUCTURE = "infrastructure", "Infrastructure"
    OTHER = "other", "Other"


class StackLayer(models.TextChoices):
    BACKEND = "backend", "Backend"
    FRONTEND = "frontend", "Frontend"
    LANDING = "landing", "Landing"
    DOCS = "docs", "Docs"
    DESIGN_SYSTEM = "design_system", "Design system"
    INFRASTRUCTURE = "infrastructure", "Infrastructure"
    TOOLING = "tooling", "Tooling"


class StackCategory(models.TextChoices):
    LANGUAGE = "language", "Language"
    FRAMEWORK = "framework", "Framework"
    LIBRARY = "library", "Library"
    COMPONENT_LIBRARY = "component_library", "Component library"
    DATABASE = "database", "Database"
    CACHE = "cache", "Cache"
    QUEUE = "queue", "Queue"
    HOSTING = "hosting", "Hosting"
    CI = "ci", "CI"
    MONITORING = "monitoring", "Monitoring"
    ANALYTICS = "analytics", "Analytics"
    EMAIL = "email", "Email"
    PAYMENTS = "payments", "Payments"
    DESIGN = "design", "Design"
    TESTING = "testing", "Testing"
    OTHER = "other", "Other"


class LinkKind(models.TextChoices):
    REPOSITORY = "repository", "Repository"
    DOCUMENTATION = "documentation", "Documentation"
    DESIGN = "design", "Design"
    DASHBOARD = "dashboard", "Dashboard"
    MONITORING = "monitoring", "Monitoring"
    STATUS = "status", "Status"
    SUPPORT = "support", "Support"
    LEGAL = "legal", "Legal"
    MARKETING = "marketing", "Marketing"
    OTHER = "other", "Other"


class ProductProfile(BaseModel):
    """Singleton record holding the product identity, value proposition and announcement."""

    singleton_key = models.CharField(max_length=16, default="default", unique=True, editable=False)
    slug = models.CharField(max_length=64, validators=[CODE_VALIDATOR])
    availability = models.CharField(
        max_length=16,
        choices=ProductAvailability.choices,
        default=ProductAvailability.WAITLIST,
    )
    # Nullable strings on purpose: the contract serves "not set" as null, never "".
    waitlist_url = models.URLField(null=True, blank=True)  # noqa: DJ001
    docs_url = models.URLField()
    support_email = models.EmailField()
    contact_whatsapp = models.CharField(  # noqa: DJ001
        max_length=15, null=True, blank=True, validators=[WHATSAPP_VALIDATOR]
    )
    supported_locales = models.JSONField(default=default_supported_locales)
    tagline = models.JSONField(default=dict)
    summary = models.JSONField(default=dict)
    value_proposition = models.JSONField(default=default_value_proposition)
    announcement = models.JSONField(null=True, blank=True)

    class Meta:
        verbose_name = "Product profile"
        verbose_name_plural = "Product profile"

    def __str__(self) -> str:
        return f"{self.slug} ({self.availability})"


class ProductTechnicalProfile(BaseModel):
    """Singleton with the product's commercial status and technical map, edited from Lúmina OS.

    Each list holds plain JSON objects validated by `InternalTechnicalPatchSerializer`; the
    shapes are in `contract/catalog/v1/openapi.yaml` (`TechnicalProfile`, mikairo-back ADR 0017).
    """

    singleton_key = models.CharField(max_length=16, default="default", unique=True, editable=False)
    commercial_status = models.CharField(  # noqa: DJ001
        max_length=16, choices=CommercialStatus.choices, null=True, blank=True
    )
    in_production = models.BooleanField(null=True, blank=True)
    launched_on = models.DateField(null=True, blank=True)
    surfaces = models.JSONField(default=list, blank=True)
    repositories = models.JSONField(default=list, blank=True)
    stack = models.JSONField(default=list, blank=True)
    clients = models.JSONField(default=list, blank=True)
    links = models.JSONField(default=list, blank=True)

    class Meta:
        verbose_name = "Technical profile"
        verbose_name_plural = "Technical profile"

    def __str__(self) -> str:
        return f"technical profile ({self.commercial_status or 'unset'})"


class CatalogFeature(BaseModel):
    """Public product capability shown in landing, docs and plan matrices."""

    code = models.CharField(max_length=64, unique=True, validators=[CODE_VALIDATOR])
    category = models.CharField(max_length=64, db_index=True, validators=[CODE_VALIDATOR])
    status = models.CharField(
        max_length=16,
        choices=FeatureStatus.choices,
        default=FeatureStatus.AVAILABLE,
        db_index=True,
    )
    is_highlighted = models.BooleanField(default=False, db_index=True)
    sort_order = models.PositiveIntegerField(default=100)
    name = models.JSONField(default=dict)
    summary = models.JSONField(default=dict)
    description = models.JSONField(default=dict)
    docs_path = models.CharField(max_length=200, null=True, blank=True)  # noqa: DJ001

    class Meta:
        ordering = ["sort_order", "code"]

    def __str__(self) -> str:
        return f"{self.code} ({self.status})"


class CatalogPlan(BaseModel):
    """Commercial plan with multi-currency prices, structured limits and linked features."""

    code = models.CharField(max_length=64, unique=True, validators=[CODE_VALIDATOR])
    status = models.CharField(
        max_length=16,
        choices=PlanStatus.choices,
        default=PlanStatus.DRAFT,
        db_index=True,
    )
    is_featured = models.BooleanField(default=False)
    sort_order = models.PositiveIntegerField(default=100)
    name = models.JSONField(default=dict)
    description = models.JSONField(default=dict)
    badge = models.JSONField(null=True, blank=True)
    pricing_mode = models.CharField(
        max_length=16,
        choices=PricingMode.choices,
        default=PricingMode.FREE,
    )
    limits = models.JSONField(default=list)
    features: models.ManyToManyField[CatalogFeature, CatalogPlanFeature] = models.ManyToManyField(
        CatalogFeature,
        through="CatalogPlanFeature",
        blank=True,
        related_name="plans",
    )
    cta_label = models.JSONField(default=dict)

    class Meta:
        ordering = ["sort_order", "code"]

    def __str__(self) -> str:
        return f"{self.code} ({self.status})"


class CatalogPlanPrice(BaseModel):
    """Decimal price row for a plan in a given currency and billing interval."""

    plan = models.ForeignKey(CatalogPlan, on_delete=models.CASCADE, related_name="prices")
    currency = models.CharField(max_length=3, choices=CurrencyCode.choices)
    interval = models.CharField(max_length=16, choices=BillingInterval.choices)
    amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    launch_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )

    class Meta:
        ordering = ["currency", "interval"]
        constraints = [
            models.UniqueConstraint(
                fields=["plan", "currency", "interval"],
                name="uniq_catalog_plan_price",
            ),
            models.CheckConstraint(
                condition=Q(amount__gte=0),
                name="chk_catalog_plan_price_amount_non_negative",
            ),
            models.CheckConstraint(
                condition=Q(launch_amount__isnull=True) | Q(launch_amount__gte=0),
                name="chk_catalog_plan_price_launch_non_negative",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.plan.code} {self.currency}/{self.interval} {self.amount}"


class CatalogPlanFeature(models.Model):
    """Ordered link between a plan and a catalog feature (prevents deleting used features)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    plan = models.ForeignKey(CatalogPlan, on_delete=models.CASCADE, related_name="plan_features")
    feature = models.ForeignKey(CatalogFeature, on_delete=models.PROTECT, related_name="plan_links")
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "feature__code"]
        constraints = [
            models.UniqueConstraint(
                fields=["plan", "feature"],
                name="uniq_catalog_plan_feature",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.plan.code} -> {self.feature.code}"


class CatalogFaq(BaseModel):
    """Published or draft FAQ targeted at landing and/or docs."""

    code = models.CharField(max_length=64, unique=True, validators=[CODE_VALIDATOR])
    category = models.CharField(max_length=32, choices=FaqCategory.choices, db_index=True)
    surfaces = models.JSONField(default=list)
    is_published = models.BooleanField(default=True, db_index=True)
    sort_order = models.PositiveIntegerField(default=100)
    question = models.JSONField(default=dict)
    answer = models.JSONField(default=dict)

    class Meta:
        ordering = ["sort_order", "code"]
        verbose_name = "Catalog FAQ"
        verbose_name_plural = "Catalog FAQs"

    def __str__(self) -> str:
        return f"{self.code} ({self.category})"


class CatalogIdempotencyRecord(models.Model):
    """Stored response for internal catalog POST calls with an Idempotency-Key."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kid = models.CharField(max_length=64)
    scope = models.CharField(max_length=64)
    key = models.CharField(max_length=64)
    request_hash = models.CharField(max_length=64)
    response_status = models.PositiveSmallIntegerField()
    response_body = models.JSONField(null=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["kid", "scope", "key"],
                name="uniq_catalog_idempotency_key",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.scope} {self.key}"


class CatalogChangeLog(models.Model):
    """Audit trail of catalog mutations (from Lúmina OS, Django Admin or seed)."""

    class ActorType(models.TextChoices):
        LUMINA_OS = "lumina_os", "Lúmina OS"
        ADMIN = "admin", "Django Admin"
        SEED = "seed", "Seed"

    class Action(models.TextChoices):
        CREATE = "create", "Create"
        UPDATE = "update", "Update"
        DELETE = "delete", "Delete"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor_type = models.CharField(max_length=16, choices=ActorType.choices)
    actor_ref = models.CharField(max_length=64, blank=True)
    resource_type = models.CharField(max_length=32, db_index=True)
    resource_code = models.CharField(max_length=64, db_index=True)
    action = models.CharField(max_length=16, choices=Action.choices)
    request_id = models.UUIDField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.action} {self.resource_type}:{self.resource_code}"
