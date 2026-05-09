from datetime import date
from rest_framework import serializers


def validate_not_future(value, field_name='Fecha'):
    if value and value > date.today():
        raise serializers.ValidationError(
            f'{field_name} no puede ser una fecha futura.'
        )
    return value
