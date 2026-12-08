from types import SimpleNamespace

import pytest
from rest_framework.exceptions import ValidationError

from core.spreadsheet import MAX_IMPORT_COLUMNS, MAX_IMPORT_ROWS, import_records


def test_json_import_rejects_too_many_rows():
    request = SimpleNamespace(FILES={}, data={"records": [{}] * (MAX_IMPORT_ROWS + 1)})
    with pytest.raises(ValidationError):
        import_records(request, None)


def test_json_import_rejects_too_many_columns():
    record = {str(i): i for i in range(MAX_IMPORT_COLUMNS + 1)}
    request = SimpleNamespace(FILES={}, data={"records": [record]})
    with pytest.raises(ValidationError):
        import_records(request, None)


def test_json_parser_limits_bytes_before_decoding(monkeypatch):
    from io import BytesIO

    from core import spreadsheet

    monkeypatch.setattr(spreadsheet, "MAX_IMPORT_JSON_BYTES", 20)
    with pytest.raises(ValidationError):
        spreadsheet.BoundedImportJSONParser().parse(BytesIO(b"{" + b" " * 20 + b"}"))
    assert spreadsheet.BoundedImportJSONParser().parse(BytesIO(b'{"records":[]}')) == {
        "records": []
    }


def test_xlsx_limits_file_rows_and_columns(monkeypatch):
    from io import BytesIO

    from django.core.files.uploadedfile import SimpleUploadedFile
    from openpyxl import Workbook

    from core import spreadsheet

    def workbook(rows):
        book = Workbook()
        for row in rows:
            book.active.append(row)
        content = BytesIO()
        book.save(content)
        return SimpleUploadedFile("input.xlsx", content.getvalue())

    monkeypatch.setattr(spreadsheet, "MAX_IMPORT_ROWS", 2)
    monkeypatch.setattr(spreadsheet, "MAX_IMPORT_COLUMNS", 2)
    assert len(spreadsheet.read_xlsx_records(workbook([["name"], ["a"], ["b"]]), ["name"])) == 2
    with pytest.raises(ValidationError):
        spreadsheet.read_xlsx_records(workbook([["name"], ["a"], ["b"], ["c"]]), ["name"])
    with pytest.raises(ValidationError):
        spreadsheet.read_xlsx_records(
            workbook([["name", "other", "extra"], ["a"]]), ["name", "other", "extra"]
        )
    upload = workbook([["name"], ["a"]])
    monkeypatch.setattr(spreadsheet, "MAX_XLSX_BYTES", upload.size - 1)
    with pytest.raises(ValidationError):
        spreadsheet.read_xlsx_records(upload, ["name"])


def test_xlsx_rejects_spoofed_dimensions(monkeypatch):
    import zipfile
    from io import BytesIO

    from django.core.files.uploadedfile import SimpleUploadedFile
    from openpyxl import Workbook

    from core import spreadsheet

    monkeypatch.setattr(spreadsheet, "MAX_IMPORT_COLUMNS", 2)
    book = Workbook()
    book.active.append(["name", "other", "extra"])
    book.active.append(["a"])
    original = BytesIO()
    book.save(original)
    result = BytesIO()
    with zipfile.ZipFile(original) as source, zipfile.ZipFile(result, "w") as target:
        for entry in source.infolist():
            data = source.read(entry.filename)
            if entry.filename == "xl/worksheets/sheet1.xml":
                data = data.replace(b"A1:C2", b"A1:B2")
            target.writestr(entry, data)
    with pytest.raises(ValidationError):
        spreadsheet.read_xlsx_records(
            SimpleUploadedFile("input.xlsx", result.getvalue()), ["name", "other", "extra"]
        )


def test_xlsx_rejects_uncompressed_size_over_limit(monkeypatch):
    import zipfile
    from io import BytesIO

    from django.core.files.uploadedfile import SimpleUploadedFile

    from core import spreadsheet

    stream = BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/workbook.xml", "x" * 100)
    monkeypatch.setattr(spreadsheet, "MAX_XLSX_UNPACKED_BYTES", 99)
    with pytest.raises(ValidationError):
        spreadsheet.read_xlsx_records(SimpleUploadedFile("input.xlsx", stream.getvalue()), ["name"])
