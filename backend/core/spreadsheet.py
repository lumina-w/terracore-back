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

import io
import logging
import re
import unicodedata
import uuid
import zipfile
from datetime import date, datetime, time
from decimal import Decimal
from xml.etree.ElementTree import ParseError, iterparse

from openpyxl import load_workbook
from openpyxl.utils.cell import column_index_from_string, coordinate_from_string
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import JSONParser

logger = logging.getLogger(__name__)

# Espejo exacto de `src/lib/importFile.ts` en `terracore-front` (`MAX_XLSX_BYTES`,
# `MAX_XLSX_UNPACKED_BYTES`, `MAX_XLSX_ROWS`, `MAX_XLSX_COLUMNS`). Si se cambia
# cualquiera de estos topes aquí, debe actualizarse también en el frontend.
MAX_XLSX_BYTES = 5 * 1024 * 1024
MAX_XLSX_UNPACKED_BYTES = 50 * 1024 * 1024
MAX_IMPORT_ROWS = 5000
MAX_IMPORT_COLUMNS = 50
MAX_IMPORT_JSON_BYTES = MAX_XLSX_BYTES


class BoundedImportJSONParser(JSONParser):
    def parse(self, stream, media_type=None, parser_context=None):
        data = stream.read(MAX_IMPORT_JSON_BYTES + 1)
        if len(data) > MAX_IMPORT_JSON_BYTES:
            _refuse(f"La importación supera {MAX_IMPORT_JSON_BYTES // (1024 * 1024)} MB.")
        return super().parse(io.BytesIO(data), media_type, parser_context)


# Cabeceras en español de las plantillas exportadas por el frontend (comparadas sin
# mayúsculas, tildes, espacios, puntos, guiones ni guiones bajos). Cada clave
# lista los campos candidatos de la API en orden de prioridad; se elige el
# primero que exista en `allowed_columns` del módulo que recibe el archivo.
_SPANISH_HEADER_ALIASES = {
    "id": ("code", "batch_code"),
    "codigo": ("code", "batch_code"),
    "codigolote": ("batch_code", "code"),
    "nombre": ("name",),
    "tipo": ("type", "category", "production_type", "event_type"),
    "tipodeevento": ("event_type",),
    "tipoevento": ("event_type",),
    "categoria": ("category", "type"),
    "especie": ("avian_species",),
    "especieaviar": ("avian_species",),
    "raza": ("breed",),
    "sexo": ("sex",),
    "finalidad": ("purposes",),
    "peso": ("weight_kg",),
    "pesokg": ("weight_kg",),
    "ubicacion": ("location",),
    "sede": ("facility_name", "facility"),
    "salud": ("health_status",),
    "estadosalud": ("health_status",),
    "estadodesalud": ("health_status",),
    "estado": ("health_status", "status", "condition"),
    "estadonuevo": ("health_status_after",),
    "condicion": ("condition",),
    "nacimiento": ("birth_date",),
    "fechanac": ("birth_date",),
    "fechanacimiento": ("birth_date",),
    "fechadenacimiento": ("birth_date",),
    "madre": ("mother_code", "mother"),
    "codigomadre": ("mother_code", "mother"),
    "precioadq": ("purchase_price",),
    "preciocompra": ("purchase_price",),
    "precioadquisicion": ("purchase_price",),
    "precio": ("purchase_price",),
    "fechaadq": ("acquired_at",),
    "fechaadquisicion": ("acquired_at",),
    "fechadeadquisicion": ("acquired_at",),
    "nota": ("notes", "note", "nota"),
    "notas": ("notes", "note", "nota"),
    "variedad": ("variety",),
    "siembra": ("planting_date",),
    "fechasiembra": ("planting_date",),
    "fechadesiembra": ("planting_date",),
    "hectareas": ("area_hectares",),
    "area": ("area_hectares",),
    "areahectareas": ("area_hectares",),
    "superficieha": ("area_hectares",),
    "costosiembra": ("planting_cost",),
    "costodesiembra": ("planting_cost",),
    "costomantenimiento": ("maintenance_cost",),
    "costodemantenimiento": ("maintenance_cost",),
    "motivocierre": ("close_reason",),
    "motivodecierre": ("close_reason",),
    "fechacierre": ("closed_at",),
    "fechadecierre": ("closed_at",),
    "causaperdida": ("loss_cause",),
    "causadelaperdida": ("loss_cause",),
    "notascierre": ("close_note",),
    "notasdelcierre": ("close_note",),
    "perdidasparciales": ("partial_losses",),
    "proveedor": ("supplier",),
    "cantidad": ("quantity",),
    "unidad": ("unit",),
    "contenidoporunidad": ("content_per_unit",),
    "unidaddelcontenido": ("content_unit",),
    "unidadcontenido": ("content_unit",),
    "minimo": ("min_quantity",),
    "cantidadminima": ("min_quantity",),
    "stockminimo": ("min_quantity",),
    "ultimacompra": ("last_purchase",),
    "costounit": ("unit_cost",),
    "costounitario": ("unit_cost",),
    "ultimomantenimiento": ("last_maintenance",),
    "costocompra": ("purchase_cost",),
    "costoadquisicion": ("purchase_cost",),
    "rama": ("branch",),
    "producto": ("product_type", "vaccine_name"),
    "tipoproducto": ("product_type",),
    "vacuna": ("vaccine_name",),
    "fechaprod": ("date",),
    "fechaproduccion": ("date",),
    "fecha": ("date", "applied_at"),
    "animales": ("animal_codes", "animals"),
    "animal": ("animal_code", "animal"),
    "codigoanimal": ("animal_code", "animal"),
    "cultivo": ("crop_code", "crop"),
    "ciclo": ("crop_code", "crop"),
    "codigocultivo": ("crop_code", "crop"),
    "areacosechada": ("harvested_area",),
    "insumos": ("supplies_used",),
    "costoextra": ("extra_cost",),
    "costo": ("cost", "treatment_cost"),
    "costototal": ("cost", "treatment_cost"),
    "precioventa": ("sale_price",),
    "responsable": ("responsible",),
    "veterinario": ("responsible",),
    "horas": ("hours_worked",),
    "horastrabajadas": ("hours_worked",),
    "dosis": ("dose",),
    "aplicada": ("applied_at",),
    "fechaaplicacion": ("applied_at",),
    "fechadeaplicacion": ("applied_at",),
    "proximadosisaplicada": ("next_dose_applied",),
    "proximadosis": ("expires_at",),
    "vencimiento": ("expires_at",),
    "fechavencimiento": ("expires_at",),
    "fechadevencimiento": ("expires_at",),
    "resultado": ("result",),
    "costotratamiento": ("treatment_cost",),
    "lote": ("batch_lot",),
    "hallazgos": ("findings",),
}


def _header_key(text):
    """Normaliza un encabezado sin mayúsculas, tildes, puntos, espacios ni guiones."""
    decomposed = unicodedata.normalize("NFKD", str(text or "").strip())
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()
    return re.sub(r"[.\s_-]+", "", stripped)


XLSX_MIME_HINT = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

_ZIP_MAGIC = b"PK\x03\x04"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_WORKBOOK_PART = "xl/workbook.xml"
_MACRO_PARTS = ("xl/vbaproject.bin", "xl/vbadata.xml")


def _refuse(message):
    raise ValidationError({"detail": message})


def _refuse_xlsx_rows():
    _refuse(
        f"El archivo tiene más de {MAX_IMPORT_ROWS} filas. "
        "Divídelo en varios archivos e impórtalos por separado."
    )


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


def _check_sheet_limits(sheet):
    row_number = 0
    rows_seen = 0
    cells = 0
    try:
        with sheet._get_source() as source:
            for event, element in iterparse(source, events=("start", "end")):
                tag = element.tag.rsplit("}", 1)[-1]
                if event == "start" and tag == "row":
                    rows_seen += 1
                    row_number = int(element.get("r", row_number + 1))
                    cells = 0
                    if row_number > MAX_IMPORT_ROWS + 1 or rows_seen > MAX_IMPORT_ROWS + 1:
                        _refuse_xlsx_rows()
                elif event == "start" and tag == "c":
                    cells += 1
                    coordinate = element.get("r")
                    if coordinate:
                        column, row = coordinate_from_string(coordinate)
                        cells = max(cells, column_index_from_string(column))
                        if row > MAX_IMPORT_ROWS + 1:
                            _refuse_xlsx_rows()
                    if cells > MAX_IMPORT_COLUMNS:
                        _refuse(
                            f"La importación supera el límite de {MAX_IMPORT_COLUMNS} columnas."
                        )
                if event == "end":
                    element.clear()
    except ParseError, ValueError, TypeError:
        _refuse("El archivo de Excel está dañado.")
    sheet.reset_dimensions()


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
        if sheet.max_column and sheet.max_column > MAX_IMPORT_COLUMNS:
            _refuse(f"La importación supera el límite de {MAX_IMPORT_COLUMNS} columnas.")
        if sheet.max_row and sheet.max_row > MAX_IMPORT_ROWS + 1:
            _refuse_xlsx_rows()
        _check_sheet_limits(sheet)

        rows = sheet.iter_rows(values_only=True)
        header_row = next(rows, None)
        if header_row is None:
            _refuse("El archivo está vacío o sin datos.")

        raw_headers = [_cell_text(h).lower() for h in header_row[:MAX_IMPORT_COLUMNS]]
        while raw_headers and not raw_headers[-1]:
            raw_headers.pop()
        allowed = {c.lower(): c for c in allowed_columns}
        raw_set = set(raw_headers)
        claimed = set()
        resolved_headers = []
        unknown = []
        for h in raw_headers:
            if not h:
                resolved_headers.append("")
                continue
            target = None
            if h in allowed and allowed[h] not in claimed:
                target = allowed[h]
            else:
                for cand in _SPANISH_HEADER_ALIASES.get(_header_key(h), ()):
                    if cand in allowed and allowed[cand] not in claimed and cand not in raw_set:
                        target = allowed[cand]
                        break
            if target is None:
                unknown.append(h)
                resolved_headers.append("")
            else:
                claimed.add(target)
                resolved_headers.append(target)

        if unknown:
            _refuse(
                "Columnas desconocidas en el encabezado: "
                + ", ".join(f"'{h}'" for h in unknown)
                + ". Columnas válidas: "
                + ", ".join(sorted(allowed.values()))
                + "."
            )
        if not any(resolved_headers):
            _refuse("El archivo está vacío o sin datos.")

        records = []
        for index, raw in enumerate(rows, start=1):
            if index > MAX_IMPORT_ROWS:
                _refuse_xlsx_rows()
            if len(raw) > MAX_IMPORT_COLUMNS:
                _refuse(f"La importación supera el límite de {MAX_IMPORT_COLUMNS} columnas.")
            record = {}
            for target_col, value in zip(resolved_headers, raw, strict=False):
                text = _cell_text(value)
                if target_col and text:
                    record[target_col] = text
            if not record:
                continue
            if len(records) >= MAX_IMPORT_ROWS:
                _refuse_xlsx_rows()
            records.append(record)
        return records
    finally:
        workbook.close()


def _normalize_xlsx_records(records, serializer, tenant):
    """Normaliza etiquetas en español de campos ChoiceField y nombres de sede."""
    choice_maps = {}
    for name, field in serializer.fields.items():
        if getattr(field, "read_only", False):
            continue
        choices = getattr(field, "choices", None)
        if not choices:
            continue
        mapping = {}
        for key, label in choices.items():
            mapping[_header_key(key)] = str(key)
            mapping[_header_key(label)] = str(key)
        if name == "health_status" and "sano" in choices:
            mapping["saludable"] = "sano"
        choice_maps[name] = mapping

    facilities_by_name = None
    for record in records:
        if not isinstance(record, dict):
            continue
        for field_name, mapping in choice_maps.items():
            raw_val = record.get(field_name)
            if isinstance(raw_val, str):
                folded = _header_key(raw_val)
                if folded in mapping:
                    record[field_name] = mapping[folded]
        raw_facility = record.get("facility")
        if isinstance(raw_facility, str) and raw_facility.strip() and tenant is not None:
            try:
                uuid.UUID(raw_facility.strip())
            except ValueError:
                if facilities_by_name is None:
                    from facilities.models import Facility

                    facilities_by_name = {
                        f.name.casefold(): str(f.pk)
                        for f in Facility.objects.filter(tenant=tenant, deleted_at__isnull=True)
                    }
                matched = facilities_by_name.get(raw_facility.strip().casefold())
                if matched:
                    record["facility"] = matched
    return records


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
        records = _normalize_xlsx_records(records, serializer, getattr(request, "tenant", None))
    else:
        records = request.data.get("records", [])
    if not isinstance(records, list) or not records:
        _refuse("Se requiere una lista de registros.")
    if len(records) > MAX_IMPORT_ROWS:
        _refuse(f"La importación supera el límite de {MAX_IMPORT_ROWS} filas.")
    if any(isinstance(row, dict) and len(row) > MAX_IMPORT_COLUMNS for row in records):
        _refuse(f"La importación supera el límite de {MAX_IMPORT_COLUMNS} columnas.")
    return records
