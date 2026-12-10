"""Idempotent first load of the TerraCore product catalog.

The copy is the landing's (terracore-page `src/utils/constants.ts`, PLANS and FAQ)
so both say the same until the landing reads `/api/v1/public/*`; after the first
run Lúmina OS edits the records. Paid plan prices come from the amounts the app
charges (`billing.wompi_service.PLAN_AMOUNTS_CENTS`) and the limits from
`core.plan_limits`, so the catalog cannot advertise a price or a limit the app
does not apply. `--sync` rewrites the seeded records with these values.
"""

from decimal import Decimal
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from billing.wompi_service import PLAN_AMOUNTS_CENTS
from catalog.models import (
    BillingInterval,
    CatalogChangeLog,
    CatalogFaq,
    CatalogFeature,
    CatalogPlan,
    CatalogPlanFeature,
    CatalogPlanPrice,
    CurrencyCode,
    FaqCategory,
    FaqSurface,
    FeatureStatus,
    LimitValueType,
    PlanStatus,
    PricingMode,
    ProductAvailability,
    ProductProfile,
)
from core.plan_limits import FACILITY_LIMITS, USER_LIMITS

CONTACT_WHATSAPP = "573108283088"


def _text(es: str, en: str) -> dict[str, str]:
    return {"es": es, "en": en}


def _monthly_cop(plan: str) -> list[dict[str, Any]]:
    return [
        {
            "currency": CurrencyCode.COP,
            "interval": BillingInterval.MONTH,
            "amount": Decimal(PLAN_AMOUNTS_CENTS[plan]) / 100,
            "launch_amount": None,
        }
    ]


def _limits(plan: str) -> list[dict[str, Any]]:
    facilities = FACILITY_LIMITS.get(plan)
    users = USER_LIMITS.get(plan)
    return [
        {
            "key": "max_facilities",
            "value": facilities,
            "value_type": LimitValueType.INTEGER,
            "label": _text(
                (
                    f"{facilities} sede{'s' if facilities != 1 else ''}"
                    if facilities
                    else "Sedes sin tope"
                ),
                (
                    f"{facilities} farm site{'s' if facilities != 1 else ''}"
                    if facilities
                    else "Unlimited farm sites"
                ),
            ),
        },
        {
            "key": "max_users",
            "value": users,
            "value_type": LimitValueType.INTEGER,
            "label": _text(
                f"{users} usuarios" if users else "Usuarios sin tope",
                f"{users} users" if users else "Unlimited users",
            ),
        },
    ]


def _profile_defaults() -> dict[str, Any]:
    return {
        "slug": settings.CATALOG_PRODUCT_SLUG,
        "availability": ProductAvailability.OPEN,
        "waitlist_url": None,
        "docs_url": settings.CATALOG_DOCS_URL,
        "support_email": settings.SUPPORT_EMAIL,
        "contact_whatsapp": CONTACT_WHATSAPP,
        "supported_locales": ["es", "en"],
        "tagline": _text(
            "Software de gestión agroindustrial en Colombia",
            "Farm management software for Colombia",
        ),
        "summary": _text(
            "Centraliza la gestión de tu finca, funciona sin internet y convierte las pérdidas "
            "evitadas en retorno real. Diseñada para fincas medianas en Colombia.",
            "Brings your farm's management into one place, works without internet and turns "
            "avoided losses into real return. Built for mid-sized farms in Colombia.",
        ),
        "value_proposition": {
            "headline": _text(
                "Reemplaza Excel y WhatsApp en tu operación agropecuaria",
                "Replace Excel and WhatsApp in your farming operation",
            ),
            "subheadline": _text(
                "Animales, cultivos, salud, producción, insumos y finanzas en un solo lugar, "
                "con tu equipo registrando desde el campo.",
                "Animals, crops, health, production, supplies and finances in one place, with "
                "your team recording from the field.",
            ),
            "differentiators": [
                {
                    "code": "works_offline",
                    "title": _text(
                        "Funciona sin internet en la finca", "Works without internet on the farm"
                    ),
                    "description": _text(
                        "Todos los módulos funcionan sin señal: lo que guardes se sincroniza "
                        "cuando vuelve la red, con la app abierta.",
                        "Every module works without signal: what you save syncs when the "
                        "network is back, with the app open.",
                    ),
                },
                {
                    "code": "first_week",
                    "title": _text(
                        "En marcha en tu primera semana", "Up and running in your first week"
                    ),
                    "description": _text(
                        "Sin consultores ni meses de implementación: en tu primera semana ya "
                        "tienes datos reales.",
                        "No consultants and no months of rollout: in your first week you "
                        "already have real data.",
                    ),
                },
                {
                    "code": "early_alerts",
                    "title": _text("Nada se te pasa", "Nothing slips through"),
                    "description": _text(
                        "Próximas dosis, stock bajo y animales enfermos te avisan antes de que "
                        "sea un problema.",
                        "Upcoming doses, low stock and sick animals warn you before they become "
                        "a problem.",
                    ),
                },
                {
                    "code": "farm_language",
                    "title": _text("En español, para el campo", "In Spanish, for the field"),
                    "description": _text(
                        "Sin jerga técnica: lotes, dosis, kilos y unidades, como en tu finca.",
                        "No technical jargon: batches, doses, kilos and units, as on your farm.",
                    ),
                },
            ],
            "audiences": [
                {
                    "code": "livestock_farms",
                    "title": _text("Fincas ganaderas", "Livestock farms"),
                    "description": _text(
                        "Bovino de carne y leche, porcino, equino, ovino, caprino y aves.",
                        "Beef and dairy cattle, pigs, horses, sheep, goats and poultry.",
                    ),
                },
                {
                    "code": "crop_farms",
                    "title": _text("Fincas agrícolas", "Crop farms"),
                    "description": _text(
                        "Cultivos en 13 categorías, del café y el cacao a hortalizas y frutales.",
                        "Crops in 13 categories, from coffee and cocoa to vegetables and fruit.",
                    ),
                },
                {
                    "code": "mixed_farms",
                    "title": _text("Operaciones mixtas", "Mixed operations"),
                    "description": _text(
                        "Animales, cultivos, lotes e insumos compartidos en la misma cuenta.",
                        "Animals, crops, batches and shared supplies in the same account.",
                    ),
                },
            ],
        },
        "announcement": None,
    }


def _feature(
    code: str,
    category: str,
    sort_order: int,
    name: tuple[str, str],
    summary: tuple[str, str],
    description: tuple[str, str],
    *,
    status: str = FeatureStatus.AVAILABLE,
    highlighted: bool = False,
) -> dict[str, Any]:
    return {
        "code": code,
        "category": category,
        "status": status,
        "is_highlighted": highlighted,
        "sort_order": sort_order,
        "name": _text(*name),
        "summary": _text(*summary),
        "description": _text(*description),
        "docs_path": None,
    }


INITIAL_FEATURES: list[dict[str, Any]] = [
    _feature(
        "dashboard",
        "operations",
        10,
        ("Panel Central", "Main dashboard"),
        (
            "Resultado del mes, alertas, producción y gráficas.",
            "Month's result, alerts, production and charts.",
        ),
        (
            "Una vista con el resultado del mes, las alertas abiertas, la producción y sus "
            "gráficas para decidir con números reales.",
            "One view with the month's result, open alerts, production and its charts, to "
            "decide with real numbers.",
        ),
        highlighted=True,
    ),
    _feature(
        "animals",
        "livestock",
        20,
        ("Animales", "Animals"),
        (
            "Ficha con sexo, propósito, ubicación, historial y salidas.",
            "Record with sex, purpose, location, history and exits.",
        ),
        (
            "Bovinos, porcinos, equinos, ovinos, caprinos y aves con especie, raza, peso, "
            "ubicación y estado de salud; nacimientos ligados a la madre y bajas por venta o "
            "muerte sin perder la historia.",
            "Cattle, pigs, horses, sheep, goats and poultry with species, breed, weight, "
            "location and health status; births linked to the mother and exits by sale or "
            "death without losing their history.",
        ),
        highlighted=True,
    ),
    _feature(
        "animal_health",
        "livestock",
        30,
        ("Salud Animal", "Animal health"),
        (
            "Vacunación, tratamiento, revisión y cambio de estado, con la próxima dosis.",
            "Vaccination, treatment, check-up and status change, with the next dose.",
        ),
        (
            "Cada evento con el veterinario, la dosis, el insumo descontado y el costo; la "
            "próxima dosis queda agendada y lo que vence aparece en Alertas.",
            "Each event with the vet, the dose, the supply used and its cost; the next dose "
            "is scheduled and what is due shows up in Alerts.",
        ),
        highlighted=True,
    ),
    _feature(
        "crops",
        "agriculture",
        40,
        ("Cultivos", "Crops"),
        (
            "13 categorías, ubicación y cierre de ciclo con sus pérdidas.",
            "13 categories, location and cycle closing with its losses.",
        ),
        (
            "Cada cultivo con tipo, variedad, área, ubicación y costos de siembra y "
            "mantenimiento; pérdidas parciales y cierre por cosecha final, pérdida total o "
            "renovación.",
            "Each crop with type, variety, area, location and planting and upkeep costs; "
            "partial losses and closing by final harvest, total loss or renewal.",
        ),
        highlighted=True,
    ),
    _feature(
        "production",
        "operations",
        50,
        ("Producción", "Production"),
        (
            "Lotes con su origen, insumos, horas, salidas y existencias.",
            "Batches with their origin, supplies, hours, outputs and stock.",
        ),
        (
            "Cada lote, pecuario o agrícola, con su origen, cantidad, insumos y costo; "
            "salidas y ajustes para saber cuánto queda disponible para vender.",
            "Each livestock or crop batch with its origin, quantity, supplies and cost; "
            "outputs and adjustments to know how much is left to sell.",
        ),
    ),
    _feature(
        "supplies",
        "operations",
        60,
        ("Insumos", "Supplies"),
        ("Inventario y alertas de stock.", "Inventory and stock alerts."),
        (
            "Inventario de insumos con aviso cuando uno llega a su stock mínimo, para evitar "
            "compras de urgencia.",
            "Supply inventory with a warning when one reaches its minimum stock, to avoid "
            "emergency purchases.",
        ),
    ),
    _feature(
        "finance",
        "finance",
        70,
        ("Finanzas", "Finances"),
        (
            "Ventas, gastos, personal, cobros y pagos, resultado del mes e histórico.",
            "Sales, expenses, staff, receivables and payables, month's result and history.",
        ),
        (
            "El resultado del mes y su histórico a partir de ventas, gastos, personal, "
            "cobros y pagos.",
            "The month's result and its history from sales, expenses, staff, receivables "
            "and payables.",
        ),
    ),
    _feature(
        "data_import",
        "platform",
        80,
        ("Importación desde CSV o Excel", "Import from CSV or Excel"),
        ("Plantillas por módulo.", "One template per module."),
        (
            "El administrador importa animales, cultivos, insumos, producción y salud animal "
            "desde CSV o Excel con una plantilla por módulo.",
            "The admin imports animals, crops, supplies, production and animal health from "
            "CSV or Excel with one template per module.",
        ),
    ),
    _feature(
        "offline_sync",
        "platform",
        90,
        ("Funciona sin internet", "Works offline"),
        (
            "Registra sin señal y sincroniza al volver la red.",
            "Record without signal and sync when the network is back.",
        ),
        (
            "App web instalable: lo que registres sin señal queda en el dispositivo y se "
            "sincroniza cuando vuelve la red, con la app abierta.",
            "Installable web app: what you record without signal stays on the device and "
            "syncs when the network is back, with the app open.",
        ),
        highlighted=True,
    ),
    _feature(
        "tools",
        "operations",
        100,
        ("Herramientas", "Tools"),
        (
            "Estado, último mantenimiento y su costo.",
            "Status, last maintenance and its cost.",
        ),
        (
            "Cada herramienta con su estado, el último mantenimiento y lo que costó.",
            "Each tool with its status, last maintenance and what it cost.",
        ),
    ),
    _feature(
        "data_export",
        "platform",
        110,
        ("Exportación CSV por módulo", "CSV export per module"),
        (
            "Directa para el administrador; con aprobación para otros roles.",
            "Direct for the admin; with approval for other roles.",
        ),
        (
            "Exporta cada módulo a CSV; el administrador lo hace directo y los demás roles "
            "con su aprobación.",
            "Export each module to CSV; the admin does it directly and other roles with "
            "their approval.",
        ),
    ),
    _feature(
        "profitability",
        "finance",
        120,
        ("Rentabilidad por lote, animal y cultivo", "Profitability per batch, animal and crop"),
        (
            "Margen de cada uno y aviso cuando el costo supera el ingreso.",
            "Margin of each and a warning when cost exceeds income.",
        ),
        (
            "Costo y margen por lote de producción, por animal vendido y por cultivo, con "
            "aviso cuando el costo supera el ingreso.",
            "Cost and margin per production batch, sold animal and crop, with a warning when "
            "cost exceeds income.",
        ),
    ),
    _feature(
        "losses",
        "finance",
        130,
        ("Registro de pérdidas", "Loss records"),
        ("Cada pérdida, total o parcial.", "Every loss, total or partial."),
        (
            "Registra cada pérdida, total o parcial, para saber qué se perdió y por qué.",
            "Record every loss, total or partial, to know what was lost and why.",
        ),
    ),
    _feature(
        "suppliers_purchases",
        "finance",
        140,
        ("Proveedores y compras", "Suppliers and purchases"),
        ("Compras con su proveedor y detalle.", "Purchases with their supplier and items."),
        (
            "Proveedores y compras con su detalle, ligados a los insumos y a las finanzas.",
            "Suppliers and purchases with their items, linked to supplies and finances.",
        ),
    ),
    _feature(
        "api_access",
        "platform",
        150,
        ("Acceso a la API", "API access"),
        ("Para Enterprise.", "For Enterprise."),
        (
            "Acceso a la API de TerraCore para integrar tus sistemas (plan Enterprise).",
            "Access to the TerraCore API to connect your systems (Enterprise plan).",
        ),
        status=FeatureStatus.COMING_SOON,
    ),
]

SEMILLA_FEATURES = [
    "dashboard",
    "animals",
    "animal_health",
    "crops",
    "production",
    "supplies",
    "finance",
    "data_import",
    "offline_sync",
]
PROFESIONAL_FEATURES = [
    *SEMILLA_FEATURES,
    "tools",
    "data_export",
    "profitability",
    "losses",
    "suppliers_purchases",
]

INITIAL_PLANS: list[dict[str, Any]] = [
    {
        "code": "semilla",
        "status": PlanStatus.ACTIVE,
        "is_featured": False,
        "sort_order": 10,
        "name": _text("Semilla", "Semilla"),
        "description": _text(
            "Para validar TerraCore en tu finca y dejar de operar a ciegas.",
            "To try TerraCore on your farm and stop operating blind.",
        ),
        "badge": _text("Disponible hoy", "Available today"),
        "pricing_mode": PricingMode.PAID,
        "prices": _monthly_cop("semilla"),
        "limits": _limits("semilla"),
        "feature_codes": SEMILLA_FEATURES,
        "cta_label": _text("Quiero el plan Semilla", "I want the Semilla plan"),
    },
    {
        "code": "profesional",
        "status": PlanStatus.ACTIVE,
        "is_featured": True,
        "sort_order": 20,
        "name": _text("Profesional", "Profesional"),
        "description": _text(
            "Para operaciones mixtas complejas que necesitan saber qué genera y qué cuesta "
            "cada lote.",
            "For complex mixed operations that need to know what each batch earns and costs.",
        ),
        "badge": _text("Preventa", "Presale"),
        "pricing_mode": PricingMode.WAITLIST,
        "prices": _monthly_cop("profesional"),
        "limits": _limits("profesional"),
        "feature_codes": PROFESIONAL_FEATURES,
        "cta_label": _text("Unirme a la lista de espera", "Join the waiting list"),
    },
    {
        "code": "enterprise",
        "status": PlanStatus.ACTIVE,
        "is_featured": False,
        "sort_order": 30,
        "name": _text("Enterprise", "Enterprise"),
        "description": _text(
            "Para empresas agropecuarias grandes, con muchas fincas o equipos numerosos.",
            "For large farming companies with many farms or large teams.",
        ),
        "badge": None,
        "pricing_mode": PricingMode.CUSTOM,
        "prices": [],
        "limits": _limits("enterprise"),
        "feature_codes": [*PROFESIONAL_FEATURES, "api_access"],
        "cta_label": _text("Escríbenos por WhatsApp", "Message us on WhatsApp"),
    },
]


def _faq(code: str, category: str, sort_order: int, q: tuple[str, str], a: tuple[str, str]):
    return {
        "code": code,
        "category": category,
        "surfaces": [FaqSurface.LANDING],
        "is_published": True,
        "sort_order": sort_order,
        "question": _text(*q),
        "answer": _text(*a),
    }


INITIAL_FAQS: list[dict[str, Any]] = [
    _faq(
        "implementation_time",
        FaqCategory.PRODUCT,
        10,
        ("¿Cuánto tiempo toma implementar TerraCore?", "How long does it take to set up?"),
        (
            "Depende del plan. En Semilla arrancas en 24 horas: importas tus registros desde "
            "CSV o Excel con nuestras plantillas, defines usuarios y empiezas a registrar. "
            "Profesional está en preventa: cuando abra, su puesta en marcha tomará de 3 a 5 "
            "días, con los módulos adicionales y la validación de tus flujos.",
            "It depends on the plan. On Semilla you start in 24 hours: you import your records "
            "from CSV or Excel with our templates, set up users and start recording. "
            "Profesional is in presale: when it opens, its rollout will take 3 to 5 days, with "
            "the extra modules and a review of your workflows.",
        ),
    ),
    _faq(
        "pricing",
        FaqCategory.PRICING,
        20,
        ("¿Cuánto cuesta?", "How much does it cost?"),
        (
            "Semilla cuesta COP $2.500.000 al mes y empieza con 14 días de prueba sin tarjeta. "
            "Profesional, en preventa con lista de espera, costará COP $5.000.000 al mes. El "
            "cobro es cada 30 días con tarjeta, sin permanencia forzada.",
            "Semilla costs COP $2,500,000 a month and starts with a 14-day trial with no card. "
            "Profesional, in presale with a waiting list, will cost COP $5,000,000 a month. "
            "Billing is every 30 days by card, with no lock-in.",
        ),
    ),
    _faq(
        "plan_differences",
        FaqCategory.PRICING,
        30,
        ("¿Qué diferencia hay entre los planes?", "What is the difference between the plans?"),
        (
            "Semilla (1 sede, 5 usuarios, roles Administrador y Operario) cubre Panel Central, "
            "animales, cultivos, salud animal, producción, insumos y finanzas. Profesional, en "
            "preventa con lista de espera, suma hasta 5 sedes y 10 usuarios, el rol "
            "Colaborador de solo consulta, herramientas, exportación CSV, rentabilidad por "
            "lote, animal y cultivo, registro de pérdidas, proveedores y compras. Ves solo los "
            "módulos de tu operación (ganadera, agrícola o mixta).",
            "Semilla (1 site, 5 users, Admin and Operator roles) covers the main dashboard, "
            "animals, crops, animal health, production, supplies and finances. Profesional, in "
            "presale with a waiting list, adds up to 5 sites and 10 users, the read-only "
            "Collaborator role, tools, CSV export, profitability per batch, animal and crop, "
            "loss records, suppliers and purchases. You only see the modules of your "
            "operation (livestock, crops or mixed).",
        ),
    ),
    _faq(
        "cancel_anytime",
        FaqCategory.ACCOUNT,
        40,
        ("¿Puedo cancelar en cualquier momento?", "Can I cancel at any time?"),
        (
            "Sí. Sin penalidades ni letras pequeñas: el administrador la solicita desde la "
            "plataforma (o nos escribes), la cancelación toma efecto 30 días después del aviso "
            "y no se cobra ninguna renovación mientras tanto. Hasta esa fecha sigues con "
            "acceso completo y puedes revertirla.",
            "Yes. No penalties and no fine print: the admin requests it from the platform (or "
            "writes to us), the cancellation takes effect 30 days after the notice and no "
            "renewal is charged in the meantime. Until that date you keep full access and can "
            "undo it.",
        ),
    ),
    _faq(
        "works_offline",
        FaqCategory.OFFLINE,
        50,
        (
            "¿Funciona si en mi finca no hay buena señal?",
            "Does it work if my farm has poor signal?",
        ),
        (
            "Sí. Todos los módulos de registro guardan lo que anotes sin internet y lo "
            "sincronizan cuando vuelve la señal, con la app abierta. Necesitas conexión para "
            "crear la cuenta, ingresar, cambiar la contraseña, usar la app por primera vez en "
            "un dispositivo, pagar con tarjeta, anular un lote de producción y subir fotos o "
            "documentos.",
            "Yes. Every recording module keeps what you enter without internet and syncs it "
            "when the signal is back, with the app open. You need a connection to create the "
            "account, sign in, change the password, use the app for the first time on a "
            "device, pay by card, void a production batch and upload photos or documents.",
        ),
    ),
    _faq(
        "migrate_from_excel",
        FaqCategory.PRODUCT,
        60,
        ("¿Puedo migrar desde Excel?", "Can I migrate from Excel?"),
        (
            "Sí. El administrador importa animales, cultivos, insumos, producción, salud "
            "animal y herramientas (plan Profesional) desde un archivo CSV o Excel (.xlsx), "
            "con una plantilla por módulo. En Semilla descargas las plantillas y lo haces tú "
            "mismo.",
            "Yes. The admin imports animals, crops, supplies, production, animal health and "
            "tools (Profesional plan) from a CSV or Excel (.xlsx) file, with one template per "
            "module. On Semilla you download the templates and do it yourself.",
        ),
    ),
    _faq(
        "farm_types",
        FaqCategory.PRODUCT,
        70,
        ("¿Qué tipos de finca soporta?", "Which kinds of farm does it support?"),
        (
            "Bovino (carne y leche), porcino, equino, ovino, caprino y aves, y cultivos en 13 "
            "categorías, entre ellas cereales, hortalizas, frutales, raíces y tubérculos y "
            "cultivos para bebidas como café y cacao. Si tu operación es ganadera, agrícola o "
            "mixta, ves solo los módulos que te corresponden.",
            "Cattle (beef and dairy), pigs, horses, sheep, goats and poultry, and crops in 13 "
            "categories, among them cereals, vegetables, fruit, roots and tubers and beverage "
            "crops such as coffee and cocoa. Whether your operation is livestock, crops or "
            "mixed, you only see the modules that apply to you.",
        ),
    ),
    _faq(
        "mobile_app",
        FaqCategory.PRODUCT,
        80,
        ("¿Tiene aplicación móvil?", "Is there a mobile app?"),
        (
            "TerraCore es una aplicación web instalable (PWA) optimizada para el celular. La "
            "instalas desde el navegador en Android o iOS, sin pasar por las tiendas de "
            "aplicaciones, y funciona sin internet.",
            "TerraCore is an installable web app (PWA) built for phones. You install it from "
            "the browser on Android or iOS, without the app stores, and it works offline.",
        ),
    ),
    _faq(
        "field_adoption",
        FaqCategory.PRODUCT,
        90,
        (
            "¿Cómo adoptan TerraCore los operarios de campo?",
            "How do field workers get used to TerraCore?",
        ),
        (
            "La app está pensada para usarse en condiciones de campo: botones grandes, flujo "
            "rápido, sin jerga técnica. Los operarios aprenden a registrar en minutos y te "
            "acompañamos si tu equipo tiene poca experiencia tecnológica.",
            "The app is built for field conditions: large buttons, a quick flow and no "
            "technical jargon. Workers learn to record in minutes, and we help if your team "
            "has little experience with technology.",
        ),
    ),
    _faq(
        "no_ai_training",
        FaqCategory.PRIVACY,
        100,
        (
            "¿TerraCore usa mis datos para entrenar modelos de IA?",
            "Does TerraCore use my data to train AI models?",
        ),
        (
            "No. Tu información no se usa para publicidad, no se comparte con terceros y no "
            "entrena ningún modelo de inteligencia artificial. Trabajamos bajo la Ley 1581 de "
            "2012.",
            "No. Your information is not used for advertising, is not shared with third "
            "parties and does not train any artificial intelligence model. We work under "
            "Colombian Law 1581 of 2012.",
        ),
    ),
    _faq(
        "data_after_leaving",
        FaqCategory.PRIVACY,
        110,
        (
            "¿Qué pasa con mis datos si dejo de usar TerraCore?",
            "What happens to my data if I stop using TerraCore?",
        ),
        (
            "Cancelar no borra tus datos: cuando la cancelación toma efecto, tu cuenta queda "
            "en solo lectura y sigues consultando lo que registraste. Desde Profesional puedes "
            "exportar en CSV tus módulos. Si quieres que eliminemos tu información, lo pides "
            "como titular siguiendo nuestra Política de Habeas Data.",
            "Cancelling does not delete your data: once it takes effect, your account becomes "
            "read-only and you can still see what you recorded. From Profesional you can "
            "export your modules to CSV. To have your information deleted, request it as the "
            "data subject under our Habeas Data Policy.",
        ),
    ),
    _faq(
        "support_language",
        FaqCategory.ACCOUNT,
        120,
        ("¿El soporte es en español?", "Is support in Spanish?"),
        (
            "Sí. Nuestro equipo está en Colombia, entiende el contexto agroindustrial local y "
            "te atiende por WhatsApp y por correo.",
            "Yes. Our team is in Colombia, knows the local farming context and helps you by "
            "WhatsApp and by email.",
        ),
    ),
]


class Command(BaseCommand):
    help = "Seed the product catalog (idempotent; --sync rewrites seeded records)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--sync",
            action="store_true",
            help="Rewrite existing seeded features, plans, prices and FAQs with these values.",
        )

    @transaction.atomic
    def handle(self, *args: Any, sync: bool = False, **options: Any) -> None:
        profile, created = ProductProfile.objects.get_or_create(
            singleton_key="default", defaults=_profile_defaults()
        )
        if created:
            self._log("product", profile.slug, CatalogChangeLog.Action.CREATE)

        features: dict[str, CatalogFeature] = {}
        counts = {"features": 0, "plans": 0, "faqs": 0}
        for item in INITIAL_FEATURES:
            defaults = {key: value for key, value in item.items() if key != "code"}
            feature, was_created = self._upsert(CatalogFeature, item["code"], defaults, sync)
            features[item["code"]] = feature
            counts["features"] += was_created

        for item in INITIAL_PLANS:
            defaults = {
                key: value
                for key, value in item.items()
                if key not in ("code", "prices", "feature_codes")
            }
            plan, was_created = self._upsert(CatalogPlan, item["code"], defaults, sync)
            counts["plans"] += was_created
            if was_created or sync:
                plan.prices.all().delete()
                for price in item["prices"]:
                    CatalogPlanPrice.objects.create(plan=plan, **price)
                plan.plan_features.all().delete()
                for index, code in enumerate(item["feature_codes"]):
                    CatalogPlanFeature.objects.create(
                        plan=plan, feature=features[code], sort_order=index
                    )

        for item in INITIAL_FAQS:
            defaults = {key: value for key, value in item.items() if key != "code"}
            _, was_created = self._upsert(CatalogFaq, item["code"], defaults, sync)
            counts["faqs"] += was_created

        self.stdout.write(
            self.style.SUCCESS(
                f"Catalog seeded: profile {'created' if created else 'kept'}, "
                f"{counts['features']} features, {counts['plans']} plans and "
                f"{counts['faqs']} FAQs created{' (others rewritten)' if sync else ''}."
            )
        )

    def _upsert(self, model: Any, code: str, defaults: dict[str, Any], sync: bool):
        if sync:
            record, created = model.objects.update_or_create(code=code, defaults=defaults)
        else:
            record, created = model.objects.get_or_create(code=code, defaults=defaults)
        if created or sync:
            action = CatalogChangeLog.Action.CREATE if created else CatalogChangeLog.Action.UPDATE
            self._log(model.__name__.removeprefix("Catalog").lower(), code, action)
        return record, created

    @staticmethod
    def _log(resource_type: str, code: str, action: str) -> None:
        CatalogChangeLog.objects.create(
            actor_type=CatalogChangeLog.ActorType.SEED,
            actor_ref="seed_catalog",
            resource_type=resource_type,
            resource_code=code,
            action=action,
        )
