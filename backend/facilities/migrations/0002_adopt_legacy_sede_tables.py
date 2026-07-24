"""Renombra las tablas de la antigua app `sedes` a su nombre en inglés.

Solo hace algo en bases que ya tenían esas tablas (produccion), donde 0001 se
da por aplicada vía `replaces` y por tanto no creó nada. En una base nueva 0001
ya creó las tablas correctas y esto es un no-op, así que CI y los tests corren
por el camino limpio.

Renombrar en sitio (en vez de copiar y borrar) mantiene vivo el FK de Animal:
PostgreSQL resuelve las constraints por OID, así que la columna de Animal sigue
apuntando a la misma tabla después del rename. La columna en sí la renombra
animals.0010, que depende de esta migracion.
"""

from django.db import migrations

TYPE_MAP = {"finca": "farm", "sala": "room", "corral": "pen", "otro": "other"}


def adopt_legacy_tables(apps, schema_editor):
    connection = schema_editor.connection
    with connection.cursor() as cursor:
        if "sedes" not in connection.introspection.table_names(cursor):
            return

        type_cases = " ".join(
            f"WHEN '{old}' THEN '{new}'" for old, new in TYPE_MAP.items()
        )
        for statement in (
            'ALTER TABLE "sedes" RENAME TO "facilities"',
            'ALTER TABLE "facilities" RENAME COLUMN "nombre" TO "name"',
            'ALTER TABLE "facilities" RENAME COLUMN "tipo" TO "type"',
            'ALTER TABLE "facilities" RENAME COLUMN "direccion" TO "address"',
            f'UPDATE "facilities" SET "type" = CASE "type" {type_cases} '
            "ELSE 'other' END",
            'ALTER TABLE "user_sede_permissions" '
            'RENAME TO "user_facility_permissions"',
            'ALTER TABLE "user_facility_permissions" '
            'RENAME COLUMN "sede_id" TO "facility_id"',
        ):
            cursor.execute(statement)


def restore_legacy_tables(apps, schema_editor):
    connection = schema_editor.connection
    with connection.cursor() as cursor:
        if "facilities" not in connection.introspection.table_names(cursor):
            return

        type_cases = " ".join(
            f"WHEN '{new}' THEN '{old}'" for old, new in TYPE_MAP.items()
        )
        for statement in (
            'ALTER TABLE "user_facility_permissions" '
            'RENAME COLUMN "facility_id" TO "sede_id"',
            'ALTER TABLE "user_facility_permissions" '
            'RENAME TO "user_sede_permissions"',
            f'UPDATE "facilities" SET "type" = CASE "type" {type_cases} '
            "ELSE 'otro' END",
            'ALTER TABLE "facilities" RENAME COLUMN "address" TO "direccion"',
            'ALTER TABLE "facilities" RENAME COLUMN "type" TO "tipo"',
            'ALTER TABLE "facilities" RENAME COLUMN "name" TO "nombre"',
            'ALTER TABLE "facilities" RENAME TO "sedes"',
        ):
            cursor.execute(statement)


class Migration(migrations.Migration):

    dependencies = [
        ("facilities", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(adopt_legacy_tables, restore_legacy_tables),
    ]
