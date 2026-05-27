from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Notification
from .serializers import NotificationSerializer


class NotificationListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        all_flag = request.query_params.get('all', 'false').lower() == 'true'

        qs = Notification.objects.filter(
            recipient=request.user,
            tenant=request.tenant,
        ).select_related('actor').order_by('read', '-created_at')

        unread_count = qs.filter(read=False).count()

        notifications = qs if all_flag else qs[:15]

        return Response({
            'count':         unread_count,
            'notifications': NotificationSerializer(notifications, many=True).data,
        })


class NotificationRecentView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        qs = Notification.objects.filter(
            recipient=request.user,
            tenant=request.tenant,
        ).select_related('actor').order_by('read', '-created_at')[:10]
        data = NotificationSerializer(qs, many=True).data
        return Response({'results': data, 'count': len(data)})


class MarkReadView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        ids = request.data.get('ids', [])
        now = timezone.now()
        if ids:
            Notification.objects.filter(
                recipient=request.user,
                tenant=request.tenant,
                id__in=ids,
                read=False,
            ).update(read=True, leida_at=now)
        else:
            Notification.objects.filter(
                recipient=request.user,
                tenant=request.tenant,
                read=False,
            ).update(read=True, leida_at=now)
        return Response({'detail': 'ok'})


class NotificationDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def _get_notification(self, request, pk):
        try:
            return Notification.objects.get(
                pk=pk,
                recipient=request.user,
                tenant=request.tenant,
            )
        except Notification.DoesNotExist:
            return None

    def patch(self, request, pk):
        n = self._get_notification(request, pk)
        if n is None:
            return Response({'detail': 'No encontrado.'}, status=404)
        if not n.read:
            n.read = True
            n.leida_at = timezone.now()
            n.save(update_fields=['read', 'leida_at'])
        return Response(NotificationSerializer(n).data)

    def delete(self, request, pk):
        n = self._get_notification(request, pk)
        if n is None:
            return Response({'detail': 'No encontrado.'}, status=404)
        n.delete()
        return Response(status=204)
