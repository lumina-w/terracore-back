from datetime import date
from decimal import Decimal, InvalidOperation

from django.db.models import Q
from rest_framework.exceptions import ValidationError

from animals.models import Animal
from facilities.services import resolve_facility, scope_to_permitted_facilities

ALLOWED_ORDERING = {
    "name",
    "-name",
    "code",
    "-code",
    "breed",
    "-breed",
    "sex",
    "-sex",
    "location",
    "-location",
    "weight_kg",
    "-weight_kg",
    "birth_date",
    "-birth_date",
    "purchase_price",
    "-purchase_price",
    "acquired_at",
    "-acquired_at",
    "exited_at",
    "-exited_at",
    "created_at",
    "-created_at",
    "health_status",
    "-health_status",
    "health_before_exit",
    "-health_before_exit",
    "type",
    "-type",
    "species",
    "-species",
    "mother__code",
    "-mother__code",
    "mother__name",
    "-mother__name",
    "sale_value",
    "-sale_value",
    "exit_reason",
    "-exit_reason",
}


def get_filtered_animals(tenant, params, user=None) -> object:
    qs = Animal.objects.for_tenant(tenant).filter(deleted_at__isnull=True)
    qs = scope_to_permitted_facilities(qs, user)

    # ── search ────────────────────────────────────────────────────────────────
    search = params.get("search", "").strip()
    if search:
        qs = qs.filter(
            Q(name__icontains=search)
            | Q(code__icontains=search)
            | Q(breed__icontains=search)
            | Q(location__icontains=search)
        )

    # ── facility ──────────────────────────────────────────────────────────────
    # Sin el parámetro se devuelve el consolidado de todas las sedes. Con él,
    # los animales sin sede asignada quedan fuera: pertenecen al consolidado,
    # no a una sede concreta.
    facility = resolve_facility(tenant, params)
    if facility is not None:
        qs = qs.filter(facility=facility)

    facility_ids = [fid for fid in params.getlist("facility_in") if fid]
    if facility_ids:
        qs = qs.filter(facility_id__in=facility_ids)

    # ── type (multi-valor) ────────────────────────────────────────────────────
    types = params.getlist("type")
    if types:
        valid_types = Animal.Type.values
        invalid = [t for t in types if t not in valid_types]
        if invalid:
            raise ValidationError({"detail": f"Tipo inválido: {invalid}. Opciones: {valid_types}."})
        qs = qs.filter(type__in=types)

    # ── health_status (multi-valor) ───────────────────────────────────────────
    statuses = params.getlist("health_status")
    if statuses:
        valid_statuses = Animal.HealthStatus.values
        invalid = [s for s in statuses if s not in valid_statuses]
        if invalid:
            raise ValidationError(
                {"detail": f"Estado de salud inválido: {invalid}. Opciones: {valid_statuses}."}
            )
        qs = qs.filter(health_status__in=statuses)

    # ── health_before_exit (multi-valor) ──────────────────────────────────────
    health_before = params.getlist("health_before_exit")
    if health_before:
        valid_statuses = Animal.HealthStatus.values
        invalid = [s for s in health_before if s not in valid_statuses]
        if invalid:
            raise ValidationError(
                {"detail": f"Salud previa inválida: {invalid}. Opciones: {valid_statuses}."}
            )
        qs = qs.filter(health_before_exit__in=health_before)

    # ── sex (multi-valor) ─────────────────────────────────────────────────────
    sexes = params.getlist("sex")
    if sexes:
        valid_sexes = Animal.Sex.values
        invalid = [s for s in sexes if s not in valid_sexes]
        if invalid:
            raise ValidationError({"detail": f"Sexo inválido: {invalid}. Opciones: {valid_sexes}."})
        qs = qs.filter(sex__in=sexes)

    # ── location (multi-valor, icontains OR) ──────────────────────────────────
    locations = params.getlist("location")
    if locations:
        q = Q()
        for loc in locations:
            q |= Q(location__icontains=loc)
        qs = qs.filter(q)

    # ── species (multi-valor, exacto sin mayúsculas) ──────────────────────────
    species = params.getlist("species")
    if species:
        q = Q()
        for sp in species:
            q |= Q(species__iexact=sp)
        qs = qs.filter(q)

    # ── purpose (multi-valor: tiene alguna de ellas) ──────────────────────────
    purposes = params.getlist("purpose")
    if purposes:
        q = Q()
        for p in purposes:
            # `purposes` is a JSON list: match the quoted value, portable to SQLite.
            q |= Q(purposes__icontains=f'"{p}"')
        qs = qs.filter(q)

    # ── mother (código o nombre de la madre, multi-valor OR) ──────────────────
    mothers = [m.strip() for m in params.getlist("mother") if m.strip()]
    if mothers:
        q = Q()
        for m in mothers:
            q |= Q(mother__code__icontains=m) | Q(mother__name__icontains=m)
        qs = qs.filter(q)

    # ── breed (multi-valor, icontains OR) ─────────────────────────────────────
    breeds = params.getlist("breed")
    if breeds:
        q = Q()
        for b in breeds:
            q |= Q(breed__icontains=b)
        qs = qs.filter(q)

    # ── weight ────────────────────────────────────────────────────────────────
    weight_min = params.get("weight_min")
    if weight_min:
        try:
            qs = qs.filter(weight_kg__gte=float(weight_min))
        except ValueError, TypeError:
            raise ValidationError({"detail": "weight_min debe ser un número válido."}) from None

    weight_max = params.get("weight_max")
    if weight_max:
        try:
            qs = qs.filter(weight_kg__lte=float(weight_max))
        except ValueError, TypeError:
            raise ValidationError({"detail": "weight_max debe ser un número válido."}) from None

    # ── purchase_price ────────────────────────────────────────────────────────
    price_min = params.get("purchase_price_min") or params.get("price_min")
    if price_min:
        try:
            qs = qs.filter(purchase_price__gte=float(price_min))
        except ValueError, TypeError:
            raise ValidationError({"detail": "price_min debe ser un número válido."}) from None

    price_max = params.get("purchase_price_max") or params.get("price_max")
    if price_max:
        try:
            qs = qs.filter(purchase_price__lte=float(price_max))
        except ValueError, TypeError:
            raise ValidationError({"detail": "price_max debe ser un número válido."}) from None

    # ── birth_date ────────────────────────────────────────────────────────────
    birth_min = params.get("birth_date_min")
    if birth_min:
        try:
            qs = qs.filter(birth_date__gte=birth_min)
        except ValueError, TypeError:
            raise ValidationError(
                {"detail": "birth_date_min debe tener formato YYYY-MM-DD."}
            ) from None

    birth_max = params.get("birth_date_max")
    if birth_max:
        try:
            qs = qs.filter(birth_date__lte=birth_max)
        except ValueError, TypeError:
            raise ValidationError(
                {"detail": "birth_date_max debe tener formato YYYY-MM-DD."}
            ) from None

    # ── acquired_at, exited_at, sale_value, exit_reason (columnas de la tabla) ──
    for param, lookup in (
        ("acquired_at_min", "acquired_at__gte"),
        ("acquired_at_max", "acquired_at__lte"),
        ("exited_at_min", "exited_at__gte"),
        ("exited_at_max", "exited_at__lte"),
    ):
        value = params.get(param)
        if value:
            try:
                date.fromisoformat(value)
            except ValueError:
                raise ValidationError(
                    {"detail": f"{param} debe tener formato YYYY-MM-DD."}
                ) from None
            qs = qs.filter(**{lookup: value})

    for param, lookup in (
        ("sale_value_min", "sale_value__gte"),
        ("sale_value_max", "sale_value__lte"),
    ):
        value = params.get(param)
        if value:
            try:
                qs = qs.filter(**{lookup: Decimal(value)})
            except InvalidOperation:
                raise ValidationError({"detail": f"{param} debe ser un número válido."}) from None

    reasons = params.getlist("exit_reason")
    if reasons:
        qs = qs.filter(exit_reason__in=reasons)

    # ── created_month (YYYY-MM) ───────────────────────────────────────────────
    created_month = params.get("created_month")
    if created_month:
        try:
            year, month = created_month.split("-")
            qs = qs.filter(created_at__year=int(year), created_at__month=int(month))
        except ValueError, AttributeError:
            raise ValidationError({"detail": "created_month debe tener formato YYYY-MM."}) from None

    created_at = params.get("created_at", "").strip()
    if created_at:
        qs = qs.filter(created_at__icontains=created_at)

    # ── exited (salida del hato) ──────────────────────────────────────────────
    # `?exited=false` deja solo los animales que siguen en el hato; `true`, solo los
    # que ya salieron (venta, muerte u otro). Sin el parámetro vienen todos.
    exited = params.get("exited")
    if exited == "true":
        qs = qs.filter(exit_reason__isnull=False)
    elif exited == "false":
        qs = qs.filter(exit_reason__isnull=True)

    # ── exclude_dead (alias de health_status!=fallecido) ─────────────────────
    if params.get("exclude_dead") == "true":
        qs = qs.exclude(health_status="fallecido")

    # ── new_month alias → created_month del mes actual ────────────────────────
    if params.get("new_month") == "true" and not created_month:
        from django.utils import timezone

        now = timezone.now()
        qs = qs.filter(created_at__year=now.year, created_at__month=now.month)

    # ── ordering ──────────────────────────────────────────────────────────────
    ordering = params.get("ordering")
    if ordering:
        if ordering not in ALLOWED_ORDERING:
            raise ValidationError(
                {"detail": f"Ordenamiento inválido. Opciones: {sorted(ALLOWED_ORDERING)}."}
            )
        qs = qs.order_by(ordering)

    return qs
