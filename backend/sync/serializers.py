from rest_framework import serializers


OPERATIONS = ("INSERT", "UPDATE", "DELETE")


class ChangeSerializer(serializers.Serializer):
    """Cliente → servidor: una operación local pendiente de sync."""

    table = serializers.CharField()
    operation = serializers.ChoiceField(choices=OPERATIONS)
    id = serializers.UUIDField()
    payload = serializers.DictField(required=False, default=dict)
    client_updated_at = serializers.DateTimeField()


class SyncRequestSerializer(serializers.Serializer):
    """Body de POST /api/v1/sync/."""

    last_sync_at = serializers.DateTimeField(required=False, allow_null=True)
    changes = serializers.ListField(
        child=ChangeSerializer(), required=False, allow_empty=True, max_length=500,
    )


class ServerChangeSerializer(serializers.Serializer):
    table = serializers.CharField()
    operation = serializers.ChoiceField(choices=OPERATIONS)
    id = serializers.UUIDField()
    payload = serializers.DictField()
    server_updated_at = serializers.DateTimeField()
    version = serializers.IntegerField()


class ConflictSerializer(serializers.Serializer):
    table = serializers.CharField()
    id = serializers.UUIDField()
    reason = serializers.CharField()
    server_version = serializers.IntegerField(required=False, allow_null=True)


class SyncResponseSerializer(serializers.Serializer):
    server_changes = ServerChangeSerializer(many=True)
    conflicts = ConflictSerializer(many=True)
    applied = serializers.ListField(child=serializers.DictField())
    synced_at = serializers.DateTimeField()
    has_more = serializers.BooleanField()
    next_cursor = serializers.DateTimeField(required=False, allow_null=True)
