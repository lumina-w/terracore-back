from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from .models import LicenseCode


class TenantStatusView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        tenant = request.tenant
        now = timezone.now()
        trial_ends = tenant.trial_ends_at
        is_trial   = trial_ends is not None
        expired    = is_trial and now > trial_ends
        days_left  = max(0, (trial_ends - now).days) if is_trial and not expired else None

        return Response({
            'plan':           tenant.plan,
            'is_trial':       is_trial,
            'trial_ends_at':  trial_ends,
            'trial_expired':  expired,
            'days_remaining': days_left,
            'active':         tenant.active,
        })


class ActivateLicenseView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if request.user.role != 'admin':
            return Response({'detail': 'Solo el administrador puede activar licencias.'}, status=403)

        code_str = request.data.get('license_code', '').strip().upper()
        if not code_str:
            return Response({'detail': 'Código requerido.'}, status=400)

        try:
            license = LicenseCode.objects.get(code=code_str, is_used=False)
        except LicenseCode.DoesNotExist:
            return Response({'detail': 'Código inválido o ya utilizado.'}, status=400)

        tenant = request.tenant
        tenant.plan = license.plan
        tenant.trial_ends_at = None
        tenant.active = True
        tenant.save()

        license.is_used = True
        license.used_by = tenant
        license.used_at = timezone.now()
        license.save()

        from accounts.models import User
        User.objects.filter(tenant=tenant).update(
            plan=license.plan,
            subscription_status='active',
        )

        return Response({
            'detail': f'Plan {license.plan} activado correctamente.',
            'plan':   license.plan,
        })
