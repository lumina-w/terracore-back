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
        ).select_related('actor').order_by('-created_at')

        unread_count = qs.filter(read=False).count()

        if all_flag:
            notifications = qs
        else:
            notifications = qs[:15]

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
        ).select_related('actor').order_by('-created_at')[:10]
        data = NotificationSerializer(qs, many=True).data
        return Response({'results': data, 'count': len(data)})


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
