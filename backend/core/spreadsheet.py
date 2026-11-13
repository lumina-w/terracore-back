"""Lectura de importaciones masivas desde Excel (.xlsx).

Los endpoints `/import/` de cada módulo reciben una lista de filas
(`{"records": [...]}`). Este módulo deja que reciban lo mismo desde un libro de
Excel subido como `multipart/form-data` en el campo `file`: lo convierte en esa
misma lista y el endpoint la valida con sus reglas de siempre, por fila y con el
mismo contrato de respuesta. No valida nada del negocio.

Seguridad (el archivo lo sube el usuario):
- El tipo se decide por el contenido, no por el nombre ni el Content-Type: solo
  se acepta un ZIP OOXML con un libro de Excel. Se rechazan `.xls` (OLE2) y
  `.xlsm` (macros), con `vbaProject.bin` o con contenido de macros.
- Tope de tamaño del archivo, del tamaño ya descomprimido (bomba zip), de filas
  y de columnas.
- openpyxl se abre en `read_only=True` y `data_only=True`: lee el valor que Excel
  guardó, nunca evalúa fórmulas, y `keep_vba=False`, `keep_links=False`.
"""

import logging
import zipfile
from datetime import date, datetime, time
from decimal import Decimal

from openpyxl import load_workbook
from rest_framework.exceptions import ValidationError

logger = logging.getLogger(__name__)

MAX_XLSX_BYTES = 5 * 1024 * 1024
MAX_XLSX_UNPACKED_BYTES = 50 * 1024 * 1024
MAX_IMPORT_ROWS = 5000
MAX_IMPORT_COLUMNS = 50


def import_limits() -> dict:
    """Los topes de un importe desde Excel, tal como se publican al cliente.

    Estas cuatro constantes son la única fuente. El cliente las lee de
    `GET /billing/status/` (`import_limits`) y aplica las mismas antes de subir
    nada; sus propias cifras quedan solo como respaldo para un estado guardado
    que todavía no las trae. Un tope nuevo se añade aquí y viaja solo.
    """
    return {
        "max_file_bytes": MAX_XLSX_BYTES,
        "max_unpacked_bytes": MAX_XLSX_UNPACKED_BYTES,
        "max_rows": MAX_IMPORT_ROWS,
        "max_columns": MAX_IMPORT_COLUMNS,
    }


XLSX_MIME_HINT = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_ZIP_MAGIC = b"PK\x03\x04"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_WORKBOOK_PART = "xl/workbook.xml"
_MACRO_PARTS = ("xl/vbaproject.bin", "xl/vbadata.xml")


def _refuse(message):
    raise ValidationError({"detail": message})


def _check_container(upload):
    """Valida por contenido que sea un .xlsx sin macros y de tamaño razonable."""
    if upload.size > MAX_XLSX_BYTES:
        _refuse(f"El archivo de Excel supera {MAX_XLSX_BYTES // (1024 * 1024)} MB.")

    upload.seek(0)
    head = upload.read(8)
    upload.seek(0)
    if head.startswith(_OLE_MAGIC):
        _refuse("El formato .xls (Excel 97-2003) no se admite. Guárdalo como .xlsx.")
    if not head.startswith(_ZIP_MAGIC):
        _refuse("El archivo no es un libro de Excel (.xlsx) válido.")

    try:
        with zipfile.ZipFile(upload) as archive:
            infos = archive.infolist()
            names = {info.filename.lower() for info in infos}
            if any(name in names for name in _MACRO_PARTS) or any(
                n.endswith(".bin") and "vba" in n for n in names
            ):
                _refuse("Los libros con macros (.xlsm) no se admiten. Guárdalo como .xlsx.")
            if _WORKBOOK_PART not in names:
                _refuse("El archivo no es un libro de Excel (.xlsx) válido.")
            if sum(info.file_size for info in infos) > MAX_XLSX_UNPACKED_BYTES:
                _refuse("El archivo de Excel es demasiado grande.")
    except zipfile.BadZipFile:
        _refuse("El archivo de Excel está dañado.")
    finally:
        upload.seek(0)


def _cell_text(value):
    """Valor de celda como el texto que habría traído el CSV; '' si está vacía."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == time(0) else value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value).strip()


def read_xlsx_records(upload, allowed_columns):
    """Convierte la primera hoja de un .xlsx en una lista de dicts.

    La primera fila es el encabezado y sus nombres son los campos de la API
    (`code`, `type`, ...), sin distinguir mayúsculas. Las celdas vacías no entran
    al dict: quedan ausentes, igual que cuando un cliente omite un opcional. Las
    filas totalmente vacías se saltan.
    """
    _check_container(upload)

    try:
        workbook = load_workbook(
            upload, read_only=True, data_only=True, keep_vba=False, keep_links=False
        )
    except Exception:
        logger.exception("No se pudo abrir el libro de Excel de la importación")
        _refuse("No pudimos leer el archivo de Excel. Revisa que no esté dañado o protegido.")

    try:
        sheet = workbook.worksheets[0] if workbook.worksheets else None
        if sheet is None:
            _refuse("El archivo de Excel no tiene hojas.")

        rows = sheet.iter_rows(values_only=True)
        header_row = next(rows, None)
        if header_row is None:
            _refuse("El archivo está vacío o sin datos.")

        headers = [_cell_text(h).lower() for h in header_row[:MAX_IMPORT_COLUMNS]]
        while headers and not headers[-1]:
            headers.pop()
        allowed = {c.lower(): c for c in allowed_columns}
        unknown = [h for h in headers if h and h not in allowed]
        if unknown:
            _refuse(
                "Columnas desconocidas en el encabezado: "
                + ", ".join(f"'{h}'" for h in unknown)
                + ". Columnas válidas: "
                + ", ".join(sorted(allowed.values()))
                + "."
            )
        if not any(headers):
            _refuse("El archivo está vacío o sin datos.")

        records = []
        for raw in rows:
            record = {}
            for header, value in zip(headers, raw, strict=False):
                text = _cell_text(value)
                if header and text:
                    record[allowed[header]] = text
            if not record:
                continue
            if len(records) >= MAX_IMPORT_ROWS:
                _refuse(
                    f"El archivo tiene más de {MAX_IMPORT_ROWS} filas. "
                    "Divídelo en varios archivos e impórtalos por separado."
                )
            records.append(record)
        return records
    finally:
        workbook.close()


def import_records(request, serializer, extra_columns=()):
    """Filas de un `/import/`: de `file` (.xlsx) o de `records` (JSON), en ese orden.

    Devuelve la lista, o la respuesta de error de siempre si no hay filas
    (`Se requiere una lista de registros.`). `serializer` define las columnas
    admitidas: sus campos escribibles más `extra_columns`.
    """
    upload = request.FILES.get("file") if hasattr(request, "FILES") else None
    if upload is not None:
        columns = [name for name, field in serializer.fields.items() if not field.read_only]
        records = read_xlsx_records(upload, [*columns, *extra_columns])
    else:
        records = request.data.get("records", [])
    if not isinstance(records, list) or not records:
        _refuse("Se requiere una lista de registros.")
    return records
