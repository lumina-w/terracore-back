import re
import unicodedata
from datetime import datetime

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

DOCUMENT_TYPES = ("CC", "CE")
_CC_RE = re.compile(r"^[0-9]{5,12}$")
_CE_RE = re.compile(r"^[A-Za-z0-9]{4,15}$")
_PHONE_RE = re.compile(r"^\+[1-9][0-9]{0,2} [0-9]{6,14}$")


def validate_documento_for_type(tipo, value):
    """Formato del documento según su tipo; devuelve el valor sin espacios."""
    value = (value or "").strip()
    if not value:
        return value
    if tipo == "CC" and not _CC_RE.match(value):
        raise serializers.ValidationError(
            {"documento": "La cédula de ciudadanía debe tener de 5 a 12 dígitos, sin símbolos."}
        )
    if tipo == "CE" and not _CE_RE.match(value):
        raise serializers.ValidationError(
            {"documento": "La cédula de extranjería debe tener de 4 a 15 letras o números."}
        )
    return value


def validate_phone_with_dial_code(value):
    """Teléfono como `+<indicativo> <número nacional>`, p. ej. `+57 3001234567`."""
    if value and not _PHONE_RE.match(value):
        raise serializers.ValidationError(
            "Escribe el teléfono con indicativo y espacio, por ejemplo +57 3001234567."
        )
    return value
