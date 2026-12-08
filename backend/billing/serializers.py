from rest_framework import serializers

from billing.models import Payment, PaymentMethod


class PaymentMethodSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentMethod
        fields = ["last_four", "card_brand", "created_at"]
        read_only_fields = ["last_four", "card_brand", "created_at"]


class PaymentSerializer(serializers.ModelSerializer):
    amount_cop = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = Payment
        fields = [
            "id",
            "amount_in_cents",
            "amount_cop",
            "status",
            "wompi_reference",
            "period_start",
            "period_end",
            "created_at",
        ]
        read_only_fields = fields

    def get_amount_cop(self, obj) -> int:
        return obj.amount_in_cents // 100
