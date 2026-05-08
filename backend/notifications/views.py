from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from .models import Notification


class NotificationSerializer:
    @staticmethod
    def to_dict(n):
        return {
            'id':         str(n.id),
            'type':       n.type,
            'message':    n.message,
            'read':       n.read,
            'created_at': n.created_at.isoformat(),
            'actor':      n.actor.full_name if n.actor else None,
            'metadata':   n.metadata,
        }


class NotificationListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        all_flag = request.query_params.get('all', 'false').lower() == 'true'

        qs = Notification.objects.filter(
            recipient=request.user,
            tenant=request.tenant,
        ).select_related('actor').order_by('-created_at')

        unread_count = qs.filter(read=False).count()

        if all_flag:
            notifications = qs
        else:
            notifications = qs[:15]

        return Response({
            'count':         unread_count,
            'notifications': [NotificationSerializer.to_dict(n) for n in notifications],
        })


class MarkReadView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        ids = request.data.get('ids', [])
        if ids:
            Notification.objects.filter(
                recipient=request.user,
                tenant=request.tenant,
                id__in=ids,
            ).update(read=True)
        else:
            Notification.objects.filter(
                recipient=request.user,
                tenant=request.tenant,
                read=False,
            ).update(read=True)
        return Response({'detail': 'ok'})
