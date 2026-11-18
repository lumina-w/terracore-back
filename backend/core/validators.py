import re
import unicodedata
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.utils import timezone
from rest_framework import serializers


def validate_not_future(value, field_name="Fecha"):
    if value:
        if isinstance(value, datetime):
            ceiling = timezone.now() if timezone.is_aware(value) else datetime.now()
            if value > ceiling:
                raise serializers.ValidationError(f"{field_name} no puede ser una fecha futura.")
        elif value > timezone.localdate():
            raise serializers.ValidationError(f"{field_name} no puede ser una fecha futura.")
    return value


# --- Texto de perfil (nombres, empresa, cargo, dirección) y datos de identidad ---
#
# Se acepta cualquier letra Unicode (tildes, ñ, ü, etc.) y las marcas
# combinantes (un "é" escrito como e + acento), más la puntuación normal de cada
# campo. Todo lo demás se rechaza (`<`, `>`, llaves, comillas dobles, barra
# invertida, `;`, `=`, `$`, control, etc.): es la defensa contra inyección de
# HTML o de plantillas en campos que acaban en correos y paneles.

_NAME_PUNCT = frozenset(" '’-.")
_COMPANY_PUNCT = frozenset(" &.,'’-()/#°+:@")
_JOB_PUNCT = frozenset(" .,'’-()/&")
_ADDRESS_PUNCT = frozenset(" .,'’-()/#°:&+")


def _text_ok(value, punct, allow_digits):
    for ch in value:
        if ch.isalpha() or unicodedata.category(ch).startswith("M"):
            continue
        if allow_digits and ch.isdigit():
            continue
        if ch in punct:
            continue
        return False
    return True


def _text_validator(label, punct, allow_digits, allowed_hint):
    def validator(value):
        if value and not _text_ok(value, punct, allow_digits):
            raise serializers.ValidationError(
                f"{label} solo admite {allowed_hint}. Revisa los símbolos."
            )
        return value

    return validator


validate_person_name = _text_validator(
    "El nombre",
    _NAME_PUNCT,
    False,
    "letras (con tildes y ñ), espacios, apóstrofes, guiones y puntos",
)
validate_company_text = _text_validator(
    "Este campo",
    _COMPANY_PUNCT,
    True,
    "letras (con tildes y ñ), números y los signos & . , ' - ( ) / # ° + : @",
)
validate_job_title = _text_validator(
    "El cargo",
    _JOB_PUNCT,
    True,
    "letras (con tildes y ñ), números y los signos . , ' - ( ) / &",
)
validate_address_text = _text_validator(
    "La dirección",
    _ADDRESS_PUNCT,
    True,
    "letras (con tildes y ñ), números y los signos . , ' - ( ) / # ° : & +",
)

_PHONE_RE = re.compile(r"^\+[1-9][0-9]{0,2} [0-9]{6,14}$")

# Tipo de documento: (expresión del número, mensaje). Debe coincidir con
# `lib/document.ts` del front.
_DOCUMENT_RULES = {
    "CC": (
        re.compile(r"^[0-9]{5,12}$"),
        "La cédula de ciudadanía debe tener de 5 a 12 dígitos, sin símbolos.",
    ),
    "CE": (
        re.compile(r"^[A-Za-z0-9]{4,15}$"),
        "La cédula de extranjería debe tener de 4 a 15 letras o números.",
    ),
    "PA": (
        re.compile(r"^[A-Za-z0-9]{5,20}$"),
        "El pasaporte debe tener de 5 a 20 letras o números.",
    ),
    "PPT": (
        re.compile(r"^[0-9]{4,20}$"),
        "El PPT debe tener de 4 a 20 dígitos, sin símbolos.",
    ),
    "PEP": (
        re.compile(r"^[0-9]{4,20}$"),
        "El PEP debe tener de 4 a 20 dígitos, sin símbolos.",
    ),
    "DIE": (
        re.compile(r"^[A-Za-z0-9]{4,20}$"),
        "El documento extranjero debe tener de 4 a 20 letras o números.",
    ),
}
DOCUMENT_TYPES = tuple(_DOCUMENT_RULES)


def validate_documento_for_type(tipo, value):
    """Formato del documento según su tipo; devuelve el valor sin espacios."""
    value = (value or "").strip()
    if not value:
        return value
    rule = _DOCUMENT_RULES.get(tipo)
    if rule and not rule[0].match(value):
        raise serializers.ValidationError({"documento": rule[1]})
    return value


_NIT_RE = re.compile(r"^(\d{5,15})-(\d)$")
_NIT_WEIGHTS = (3, 7, 13, 17, 19, 23, 29, 37, 41, 43, 47, 53, 59, 67, 71)


def nit_check_digit(base):
    """Dígito de verificación de la DIAN para la base de un NIT."""
    total = sum(int(d) * w for d, w in zip(reversed(base), _NIT_WEIGHTS, strict=False))
    r = total % 11
    return r if r < 2 else 11 - r


def validate_nit(value):
    """NIT con su dígito de verificación (`900123456-7`); vacío es válido.

    Quita puntos y espacios, y devuelve el NIT normalizado.
    """
    value = re.sub(r"[.\s]", "", value or "")
    if not value:
        return value
    match = _NIT_RE.match(value)
    if not match:
        raise serializers.ValidationError(
            "Escribe el NIT con su dígito de verificación, por ejemplo 900123456-7."
        )
    if nit_check_digit(match.group(1)) != int(match.group(2)):
        raise serializers.ValidationError("El dígito de verificación del NIT no corresponde.")
    return value


def validate_phone_with_dial_code(value):
    """Teléfono como `+<indicativo> <número nacional>`, p. ej. `+57 3001234567`."""
    if value and not _PHONE_RE.match(value):
        raise serializers.ValidationError(
            "Escribe el teléfono con indicativo y espacio, por ejemplo +57 3001234567."
        )
    return value


def parse_quantity(value, field="quantity", *, allow_zero=False):
    """Cantidad de un insumo o producto como `Decimal`, con hasta 3 decimales.

    Acepta `0.5` o `1.25` sin pasar por `float` (un `float` se convierte desde su
    texto, así `0.1` es `0.1` y no `0.1000000000000000055`). Sin esto, las
    sumas y las comparaciones de stock acumulaban error de coma flotante.
    Lanza `ValidationError({field: ...})` si no es un número finito, si pasa
    de 3 decimales o si no es mayor que 0 (o 0 si `allow_zero`).
    """
    if isinstance(value, bool) or value is None:
        raise serializers.ValidationError({field: "Debe ser un número válido."})
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        raise serializers.ValidationError({field: "Debe ser un número válido."}) from None
    if not number.is_finite():
        raise serializers.ValidationError({field: "Debe ser un número válido."})
    if number.as_tuple().exponent < -3:
        raise serializers.ValidationError({field: "Usa máximo 3 decimales."})
    if number < 0 or (number == 0 and not allow_zero):
        raise serializers.ValidationError({field: "Debe ser mayor a 0."})
    return number
