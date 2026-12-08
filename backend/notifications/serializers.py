from rest_framework import serializers

from notifications.models import Notification


class NotificationSerializer(serializers.ModelSerializer):
    actor = serializers.SerializerMethodField()

    class Meta:
        model = Notification
        fields = [
            "id",
            "type",
            "titulo",
            "message",
            "read",
            "leida_at",
            "referencia_id",
            "created_at",
            "actor",
            "metadata",
        ]

    def get_actor(self, obj):
        return obj.actor.full_name if obj.actor else None
