# 부재 일람표(CSV, Excel)를 읽어서 기호와 크기(mm)를 뽑아내는 파일
import csv
import re
import unicodedata
from io import BytesIO, StringIO
from pathlib import Path
from zipfile import BadZipFile

import openpyxl
from openpyxl.utils.exceptions import InvalidFileException

TO_MM = {"mm": 1, "cm": 10, "m": 1000}
FIELDS = {  # 우리가 찾는 열
    "name": "부재기호", "kind": "부재종류", "size": "크기 (예: 500x500)",
    "width": "폭", "depth": "춤", "thickness": "두께",
}
SMALL = 100  # 이보다 작은 치수(mm)는 단위를 잘못 읽었을 수 있어서 알려준다

UNIT = r"(?<![a-z])(mm|cm|m)(?![a-z0-9])"
NUMBER = r"(\d+(?:\.\d+)?|\.\d+)\s*\(?(mm|cm|m)?\)?"
SIZE_PATTERN = re.compile(rf"{NUMBER}\s*[x×*]\s*{NUMBER}")
NUMBER_PATTERN = re.compile(NUMBER)


def clean(value):
    """칸의 값을 글자로 바꾼다. 500.0은 '500'으로, 전각 문자와 ㎜는 보통 글자로 바꾼다."""
    if value is None:
        return ""
    if isinstance(value, float):
        value = f"{value:.10g}"
    return " ".join(unicodedata.normalize("NFKC", str(value)).split())


# ----- 1. 파일 읽기 -----
def read_sheets(data, filename):
    """파일 내용을 {시트 이름: 줄 목록}으로 돌려준다. CSV는 시트가 1개다."""
    if Path(filename).suffix.lower() == ".xlsx":
        try:
            book = openpyxl.load_workbook(BytesIO(data), data_only=True)
        except (BadZipFile, InvalidFileException, KeyError, ValueError, OSError):
            raise SystemExit("오류: Excel 일람표를 읽을 수 없습니다. 파일이 손상되었거나 암호가 걸려 있을 수 있습니다.")
        sheets = {sheet.title: list(sheet.iter_rows(values_only=True)) for sheet in book.worksheets}
    else:
        for encoding in ("utf-8-sig", "cp949"):  # cp949는 한글 Excel의 기본 CSV 형식
            try:
                text = data.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise SystemExit("오류: 일람표의 글자를 읽을 수 없습니다. 'CSV UTF-8' 형식으로 저장해 주세요.")
        sheets = {"CSV": list(csv.reader(StringIO(text, newline="")))}

    result = {}
    for title, rows in sheets.items():
        rows = [[clean(value) for value in row] for row in rows]
        rows = [row for row in rows if any(row)]
        width = max((len(row) for row in rows), default=0)
        if rows:
            result[title] = [row + [""] * (width - len(row)) for row in rows]
    if not result:
        raise SystemExit("오류: 일람표가 비어 있습니다.")
    return result


# ----- 2. 열 찾기 -----
def header_fields(header):
    """열 이름 하나를 보고 어떤 열인지 짐작한다."""
    words = re.findall(r"[A-Z0-9]+|[가-힣]+", header.upper())
    if "기호" in header or "부호" in header:
        return {"name"}
    if "종류" in header:
        return {"kind"}
    found = set()
    if "폭" in header or "B" in words:
        found.add("width")
    # '층높이', '층고'는 부재의 춤이 아니다
    if "춤" in header or "D" in words or ("높이" in header and "층" not in header):
        found.add("depth")
    if "두께" in header and "피복" not in header:
        found.add("thickness")
    if "width" in found and len(found) > 1:
        return {"size"}  # '폭x춤'처럼 한 열에 둘 다 있는 경우
    if "depth" in found:
        return {"depth"}  # '춤또는두께'는 춤으로 본다
    return found


def is_size(text):
    return SIZE_PATTERN.fullmatch(text.lower()) is not None


def find_candidates(rows, header_row):
    """{열 종류: 후보 열 번호 목록}. '500x500'이 절반 넘게 적힌 열은 이름과 상관없이 크기로 본다."""
    candidates = {field: [] for field in FIELDS}
    for index, header in enumerate(rows[header_row]):
        fields = header_fields(header)
        cells = [row[index] for row in rows[header_row + 1:] if row[index]]
        if not fields & {"name", "kind"} and cells and sum(map(is_size, cells)) * 2 >= len(cells):
            fields = {"size"}
        for field in fields:
            candidates[field].append(index)
    return candidates


def find_header_row(rows):
    """제목 줄이 위에 있을 수 있으므로, 기호 열과 치수 열이 함께 있는 첫 줄을 찾는다."""
    for index in range(min(len(rows), 30)):
        found = find_candidates(rows, index)
        if found["name"] and any(found[f] for f in ("size", "width", "depth", "thickness")):
            return index
    return 0


def guess_columns(rows, header_row):
    """({열 종류: 열 번호 또는 None}, 사용자가 확인해야 하는 이유 목록)"""
    candidates = find_candidates(rows, header_row)
    columns = {field: found[0] if len(found) == 1 else None for field, found in candidates.items()}
    reasons = [
        f"'{FIELDS[field]}'로 보이는 열이 여러 개입니다: " + ", ".join(rows[header_row][i] for i in found)
        for field, found in candidates.items() if len(found) > 1
    ]
    if not candidates["name"]:
        reasons.append("부재기호 열을 찾지 못했습니다.")
    if not candidates["size"]:
        if not candidates["width"]:
            reasons.append("폭 열을 찾지 못했습니다.")
        if not candidates["depth"] and not candidates["thickness"]:
            reasons.append("춤 또는 두께 열을 찾지 못했습니다.")
    return columns, reasons


# ----- 3. 크기 읽기 -----
def find_unit(text):
    found = set(re.findall(UNIT, text.lower()))
    return found.pop() if len(found) == 1 else None


def unit_above(rows, header_row):
    """표 위쪽에 '단위: cm'처럼 적혀 있으면 그 단위."""
    text = " ".join(cell for row in rows[:header_row] for cell in row if cell).lower()
    found = re.search(r"단위\s*:?\s*\(?\s*" + UNIT, text)
    return found.group(1) if found else None


def parse_cell(text, unit):
    """칸 하나를 mm 숫자 목록으로 바꾼다. 빈 칸은 [], 읽을 수 없으면 None.

    칸에 단위가 적혀 있으면 그것을 쓰고, 없으면 unit을 쓴다.
    """
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text.lower()).strip()
    if text in ("", "-"):
        return []
    match = SIZE_PATTERN.fullmatch(text) or NUMBER_PATTERN.fullmatch(text)
    if not match:
        return None
    parts = match.groups()
    last_unit = parts[-1] or unit  # '50x70cm'의 cm는 두 숫자 모두에 적용한다
    values = [round(float(parts[i]) * TO_MM[parts[i + 1] or last_unit], 3) for i in range(0, len(parts), 2)]
    return values if min(values) > 0 else None


def read_members(rows, header_row, columns, default_unit="mm"):
    """일람표를 부재 목록으로 바꾼다. 크기는 모두 mm이고, 모르는 크기는 None.

    단위는 칸 → 열 이름 → 표 위쪽 → default_unit 순서로 찾는다.
    """
    table_unit = unit_above(rows, header_row) or default_unit
    members = {}
    for row in rows[header_row + 1:]:
        def values(field):
            """(적힌 글자, 읽은 숫자 목록)"""
            index = columns.get(field)
            if index is None:
                return "", []
            return row[index], parse_cell(row[index], find_unit(rows[header_row][index]) or table_unit)

        cells = {field: values(field) for field in ("size", "width", "depth", "thickness")}
        raw = " / ".join(text for text, _ in cells.values() if text)
        name = row[columns["name"]]
        if not name:
            if any(numbers for _, numbers in cells.values()):
                raise SystemExit(f"오류: 일람표에 부재기호 없이 크기만 적힌 줄이 있습니다. ({raw})")
            continue

        width = depth = None
        problem = ""
        pairs = [numbers for _, numbers in cells.values() if numbers and len(numbers) == 2]
        if any(numbers is None for _, numbers in cells.values()):
            problem = "읽을 수 없는 값"
        elif pairs:
            width, depth = pairs[0]
        elif cells["size"][1]:
            problem = "크기에 숫자가 하나뿐임"  # 폭인지 두께인지 알 수 없다
        else:
            width = next(iter(cells["width"][1]), None)
            depth = next(iter(cells["depth"][1] or cells["thickness"][1]), None)
            if width is None or depth is None:
                problem = "빈 칸 있음"

        member = {
            "name": name, "kind": row[columns["kind"]] if columns.get("kind") is not None else "",
            "width": width, "depth": depth, "raw": raw, "problem": problem,
        }
        old = members.setdefault(name, member)
        if (old["width"], old["depth"]) != (width, depth):
            raise SystemExit(f"오류: 일람표에 {name}이(가) 서로 다른 크기로 여러 번 있습니다. ({old['raw']}, {raw})")
    if not members:
        raise SystemExit("오류: 일람표에서 부재를 하나도 찾지 못했습니다. 열을 바르게 골랐는지 확인해 주세요.")
    return list(members.values())


def small_members(members):
    """치수가 너무 작아서 단위가 의심스러운 부재 기호."""
    return [m["name"] for m in members if any(v is not None and v < SMALL for v in (m["width"], m["depth"]))]


def read_file(path):
    """화면 없이 실행할 때 쓰는 자동 읽기. 열을 못 찾으면 멈춘다."""
    rows = next(iter(read_sheets(Path(path).read_bytes(), str(path)).values()))
    header_row = find_header_row(rows)
    columns, reasons = guess_columns(rows, header_row)
    if reasons:
        raise SystemExit("오류: 일람표 열을 자동으로 정하지 못했습니다. " + " ".join(reasons))
    return read_members(rows, header_row, columns)
