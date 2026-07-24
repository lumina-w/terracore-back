from django.core.management.base import BaseCommand

from notifications.services import generar_notificaciones_diarias


class Command(BaseCommand):
    help = 'Genera notificaciones diarias y limpia notificaciones antiguas'

    def handle(self, *args, **options):
        generar_notificaciones_diarias()
        self.stdout.write(self.style.SUCCESS('Notificaciones generadas correctamente.'))
