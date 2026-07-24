import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    # Esta app se llamaba `sedes`. En una base que ya aplicó aquellas
    # migraciones (produccion) `replaces` la da por aplicada sin crear nada: las
    # tablas existentes se renombran en 0002. En una base nueva ninguna de las
    # dos está aplicada, así que este CreateModel corre normal.
    # No quitar `replaces`: las filas de `sedes` siguen en django_migrations.
    replaces = [
        ('sedes', '0001_initial'),
        ('sedes', '0002_user_sede_permission'),
    ]

    dependencies = [
        ('core', '0010_add_referral_code_model'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='Facility',
            fields=[
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('deleted_at', models.DateTimeField(blank=True, null=True)),
                ('version', models.PositiveIntegerField(default=1)),
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('name', models.CharField(max_length=255)),
                ('type', models.CharField(choices=[('farm', 'Finca'), ('room', 'Sala'), ('pen', 'Corral'), ('other', 'Otro')], default='farm', max_length=20)),
                ('address', models.CharField(blank=True, default='', max_length=255)),
                ('is_active', models.BooleanField(default=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('tenant', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='facilities', to='core.tenant')),
            ],
            options={
                'db_table': 'facilities',
                'ordering': ['name'],
                'unique_together': {('tenant', 'name')},
            },
        ),
        migrations.CreateModel(
            name='UserFacilityPermission',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('role', models.CharField(choices=[('admin', 'Admin'), ('operator', 'Operator'), ('readonly', 'Solo lectura')], default='readonly', help_text='Reservado: rol por sede. Todavía NO se usa para autorización; el rol efectivo es User.role (global).', max_length=20)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('facility', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='user_permissions', to='facilities.facility')),
                ('tenant', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='facility_permissions', to='core.tenant')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='facility_permissions', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'db_table': 'user_facility_permissions',
                'ordering': ['-created_at'],
                'unique_together': {('user', 'facility')},
            },
        ),
    ]
