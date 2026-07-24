from datetime import date, datetime

from django.utils import timezone
from rest_framework import serializers


def validate_not_future(value, field_name='Fecha'):
    if value:
        if isinstance(value, datetime):
            ceiling = timezone.now() if timezone.is_aware(value) else datetime.now()
            if value > ceiling:
                raise serializers.ValidationError(
                    f'{field_name} no puede ser una fecha futura.'
                )
        elif value > date.today():
            raise serializers.ValidationError(
                f'{field_name} no puede ser una fecha futura.'
            )
    return value
