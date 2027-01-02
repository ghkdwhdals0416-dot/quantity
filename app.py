# 물량 산출 프로그램 화면. 계산은 전부 quantity.py가 하고, 여기서는 보여주기만 한다.
import hashlib
import tempfile
from html import escape
from io import BytesIO
from pathlib import Path

import pandas as pd
import streamlit as st
from ezdxf import DXFError
from ezdxf.math import is_point_in_polygon_2d
from openpyxl.styles import Font

import quantity
import schedule

COLUMN_COLOR = "#d62728"  # 빨간색
BEAM_COLOR = "#1f5fd0"  # 파란색


def draw_svg(columns, beams):
    """기둥과 보를 그림(SVG)으로 그린다. 각 항목은 (사각형 목록, 글자 목록)."""
    points = [p for shapes, _ in (columns, beams) for shape in shapes for p in shape]
    left, right = min(p.x for p in points), max(p.x for p in points)
    bottom, top = min(p.y for p in points), max(p.y for p in points)
    size = max(right - left, top - bottom)
    margin = size * 0.05

    parts = []
    for (shapes, labels), color in ((beams, BEAM_COLOR), (columns, COLUMN_COLOR)):
        for shape in shapes:
            # CAD는 위쪽이 +y, 그림은 아래쪽이 +y라서 위아래를 뒤집는다
            corners = " ".join(f"{p.x - left:.1f},{top - p.y:.1f}" for p in shape)
            parts.append(
                f'<polygon points="{corners}" fill="{color}" fill-opacity="0.25" '
                f'stroke="{color}" stroke-width="{size / 400:.1f}"/>'
            )
        for text, p in labels:
            parts.append(
                f'<text x="{p.x - left:.1f}" y="{top - p.y:.1f}" fill="{color}" '
                f'font-size="{size / 28:.1f}" font-weight="bold" font-family="sans-serif" '
                f'text-anchor="middle" dominant-baseline="central">{escape(text)}</text>'
            )
    width, height = right - left + 2 * margin, top - bottom + 2 * margin
    scale = 700 / max(width, height)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width * scale:.0f}" height="{height * scale:.0f}" '
        f'viewBox="{-margin:.1f} {-margin:.1f} {width:.1f} {height:.1f}">'
        f'<rect x="{-margin:.1f}" y="{-margin:.1f}" width="{width:.1f}" height="{height:.1f}" fill="white"/>'
        + "".join(parts) + "</svg>"
    )


def column_name(shape, labels):
    """기둥 사각형 안에 적힌 기호. 없으면 '기호 없음'."""
    names = [text for text, point in labels if is_point_in_polygon_2d(point, shape) >= 0]
    return ", ".join(names) or "기호 없음"


def make_table(columns, column_names, beams, pending):
    """기호·크기·길이가 같은 부재끼리 묶어 표로 만든다."""
    rows = [("기둥", name, c, quantity.HEIGHT) for name, c in zip(column_names, columns)]
    rows += [("보", b["name"], b, b["length"]) for b in beams]
    table = pd.DataFrame([
        {
            "부재": f"{kind} {name}",
            "개수": 1,
            "크기 (mm)": f"{item['width']:g} x {item['depth']:g}",
            "길이 (mm)": round(length, 1),
            "체적 (㎥)": item["volume"],
            "거푸집 (㎡)": item["formwork"],
            "상태": "계산함",
        }
        for kind, name, item, length in rows
    ])
    table = table.groupby(["부재", "크기 (mm)", "길이 (mm)", "상태"], sort=False, as_index=False).sum()[list(table.columns)]
    table["개수"] = table["개수"].astype("Int64")  # 빈 칸이 있어도 정수로 보이게 한다
    for row in pending:
        size = " x ".join("?" if v is None else f"{v:g}" for v in (row["width"], row["depth"]))
        table.loc[len(table)] = [f"{row['kind']} {row['name']}".strip(), pd.NA, size, None, None, None, "아직 계산 안 함"]
    return table


def make_excel(table, totals, drawing_name, edits):
    """표와 합계를 Excel 파일로 만든다."""
    total_rows = pd.DataFrame([
        {"부재": label, "개수": count, "체적 (㎥)": volume, "거푸집 (㎡)": formwork}
        for label, count, volume, formwork in totals
    ])
    file = BytesIO()
    with pd.ExcelWriter(file, engine="openpyxl") as writer:
        table.to_excel(writer, sheet_name="물량표", index=False, startrow=2)
        first_total = 3 + len(table) + 1
        total_rows.reindex(columns=table.columns).to_excel(
            writer, sheet_name="물량표", index=False, header=False, startrow=first_total - 1)
        sheet = writer.sheets["물량표"]
        sheet["A1"] = f"도면: {drawing_name} / 기둥 높이: {quantity.HEIGHT} mm"
        if edits:
            sheet["A2"] = "화면에서 고친 일람표 값: " + ", ".join(edits)
        for row in sheet.iter_rows(min_row=first_total):
            for cell in row:
                cell.font = Font(bold=True)
        for row in sheet.iter_rows(min_row=4, min_col=5, max_col=6):
            for cell in row:
                cell.number_format = "#,##0.000"
        for letter, width in zip("ABCDEFG", (16, 8, 14, 12, 12, 13, 17)):
            sheet.column_dimensions[letter].width = width
    return file.getvalue()


def calculate(dxf_file, members):
    """quantity.py의 함수로 도면을 읽고 계산한다."""
    column_drawing = quantity.read_layer(dxf_file, quantity.COLUMN_LAYER)
    beam_drawing = quantity.read_layer(dxf_file, quantity.BEAM_LAYER)
    beams = quantity.calculate_beams(dxf_file, members)
    columns = quantity.calculate_columns(dxf_file, beams)
    return column_drawing, beam_drawing, columns, beams, quantity.find_pending(members)


def edit_members(members, key):
    """일람표를 표로 보여주고, 화면에서 고친 폭과 춤을 넣은 부재 목록을 돌려준다. 원본 파일은 바뀌지 않는다."""
    labels = {"width": "폭 (mm)", "depth": "춤·두께 (mm)"}
    versions = st.session_state.setdefault("edit-versions", {})  # 번호가 바뀌면 표가 처음 값으로 돌아간다
    size = st.column_config.NumberColumn(min_value=1, max_value=20000, format="%.10g")
    edited = st.data_editor(
        pd.DataFrame([
            {
                "부재기호": m["name"], "부재종류": m["kind"], "일람표에 적힌 값": m["raw"],
                labels["width"]: m["width"], labels["depth"]: m["depth"], "확인할 점": m["problem"],
            } for m in members
        ]).astype({label: float for label in labels.values()}),
        disabled=["부재기호", "부재종류", "일람표에 적힌 값", "확인할 점"],
        column_config={label: size for label in labels.values()},
        hide_index=True, width="stretch", key=f"members-{key}-{versions.get(key, 0)}")
    st.caption(
        "폭과 춤·두께는 칸을 두 번 눌러 고칠 수 있습니다. 올린 일람표 파일은 바뀌지 않습니다.  \n"
        "기둥은 도면에 그린 크기로 계산하므로 여기서 고쳐도 물량이 바뀌지 않고, 보의 폭은 도면에 그린 폭과 같아야 합니다.")

    result = []
    for member, (_, row) in zip(members, edited.iterrows()):
        new = {field: None if pd.isna(row[label]) else float(row[label]) for field, label in labels.items()}
        edits = [
            f"{member['name']} {name} " + " → ".join("빈 칸" if v is None else f"{v:g}" for v in (member[field], new[field]))
            for field, name in (("width", "폭"), ("depth", "춤·두께")) if member[field] != new[field]
        ]
        result.append({**member, **new, "edits": edits})
    if any(m["edits"] for m in result):
        st.info("화면에서 고친 값: " + ", ".join(edit for m in result for edit in m["edits"]))
        if st.button("고친 값 되돌리기"):
            versions[key] = versions.get(key, 0) + 1
            st.rerun()
    return result


def choose_members(data, filename):
    """일람표를 읽어 표로 보여준다. (부재 목록, 고른 설정)을 돌려준다."""
    st.subheader("일람표 확인")
    sheets = schedule.read_sheets(data, filename)
    file_id = hashlib.sha256(data).hexdigest()  # 파일이 바뀌면 고른 값도 처음으로 돌아간다
    title = next(iter(sheets))
    if len(sheets) > 1:
        title = st.selectbox("Excel 시트", list(sheets), key=f"sheet-{file_id}")
    rows = sheets[title]

    guessed_row = schedule.find_header_row(rows)
    _, reasons = schedule.guess_columns(rows, guessed_row)
    if reasons:
        st.warning("열을 자동으로 정하지 못했습니다. 아래에서 골라 주세요.  \n" + "  \n".join(reasons))
    with st.expander("열과 단위 고르기", expanded=bool(reasons)):
        header_row = st.selectbox(
            "열 이름이 있는 줄", range(min(len(rows), 30)), index=guessed_row,
            format_func=lambda i: f"{i + 1}번째 줄: " + " | ".join(cell for cell in rows[i] if cell),
            key=f"header-{file_id}-{title}")
        guess, _ = schedule.guess_columns(rows, header_row)
        columns = {}
        options = [None, *range(len(rows[header_row]))]
        for box, (field, label) in zip(st.columns(len(schedule.FIELDS)), schedule.FIELDS.items()):
            columns[field] = box.selectbox(
                label, options, index=options.index(guess[field]),
                format_func=lambda i: "없음" if i is None else f"{i + 1}열: {rows[header_row][i] or '(이름 없음)'}",
                key=f"{field}-{file_id}-{title}-{header_row}")
        unit = st.selectbox("일람표에 단위가 적혀 있지 않을 때 쓸 단위", list(schedule.TO_MM), key=f"unit-{file_id}")

    if columns["name"] is None or all(columns[f] is None for f in ("size", "width", "depth", "thickness")):
        st.info("부재기호 열과 크기 열(크기, 폭, 춤, 두께 중 하나 이상)을 골라 주세요.")
        st.stop()
    members = schedule.read_members(rows, header_row, columns, unit)
    settings = (file_id, title, header_row, tuple(columns.items()), unit)
    members = edit_members(members, settings)
    small = schedule.small_members(members)
    if small:
        st.warning(f"치수가 {schedule.SMALL} mm보다 작습니다. 단위가 맞는지 확인해 주세요: " + ", ".join(small))
    # 고친 값도 넣어서, 값을 바꾸면 다시 확인받는다
    return members, (settings, tuple((m["width"], m["depth"]) for m in members))


st.set_page_config(page_title="2D CAD 골조 물량 자동산출", layout="wide")
st.title("2D CAD 골조 물량 자동산출")

with st.sidebar:
    st.header("파일 올리기")
    dxf_upload = st.file_uploader("DXF 도면 파일", type="dxf")
    csv_upload = st.file_uploader("부재 일람표 파일 (CSV, Excel)", type=["csv", "xlsx"])
    st.caption("이 사이트는 인터넷에 공개되어 있습니다. 회사 도면은 올리지 마세요.")

# 하나만 올렸을 때 연습용 파일과 섞어 계산하면 틀린 물량이 나오므로 기다린다
if bool(dxf_upload) != bool(csv_upload):
    st.warning("도면과 일람표를 둘 다 올려 주세요. 하나만으로는 계산할 수 없습니다.")
    st.stop()

try:
    if dxf_upload:
        drawing_name, dxf_data = dxf_upload.name, dxf_upload.getvalue()
        schedule_name, schedule_data = csv_upload.name, csv_upload.getvalue()
    else:
        drawing_name, dxf_data = quantity.DXF_FILE.name, quantity.DXF_FILE.read_bytes()
        schedule_name, schedule_data = quantity.CSV_FILE.name, quantity.CSV_FILE.read_bytes()
        st.info("올린 파일이 없어 연습용 도면(practice)으로 시연 중입니다.")

    members, choices = choose_members(schedule_data, schedule_name)
    # 버튼을 누른 뒤 파일이나 고른 값이 바뀌면 다시 확인받는다
    current = (hashlib.sha256(dxf_data).hexdigest(), choices)
    if st.button("물량 계산하기", type="primary"):
        st.session_state["confirmed"] = current
    if st.session_state.get("confirmed") != current:
        st.info("위 표가 맞는지 확인한 뒤 '물량 계산하기'를 눌러 주세요.")
        st.stop()

    with tempfile.TemporaryDirectory() as folder:
        dxf_file = Path(folder) / "drawing.dxf"
        dxf_file.write_bytes(dxf_data)
        result = calculate(dxf_file, members)
except SystemExit as error:  # quantity.py가 계산을 멈추면서 알려주는 이유
    st.error(str(error))
    st.stop()
except (DXFError, OSError):
    st.error("오류: DXF 도면을 읽을 수 없습니다. 파일이 손상되었거나 DXF 형식이 아닙니다.")
    st.stop()
except UnicodeDecodeError:
    st.error("오류: 도면의 글자를 읽을 수 없습니다. DXF 파일을 다시 저장해 주세요.")
    st.stop()
except (KeyError, ValueError, TypeError, AttributeError):
    st.error("오류: 파일 내용을 처리할 수 없습니다. 도면과 일람표의 형식을 확인해 주세요.")
    st.stop()

column_drawing, beam_drawing, columns, beams, pending = result
if not columns and not beams:
    st.error(f"오류: 도면의 {quantity.COLUMN_LAYER}, {quantity.BEAM_LAYER} 레이어에 부재가 없습니다.")
    st.stop()

st.subheader(f"도면: {drawing_name}")
_, middle, _ = st.columns([1, 3, 1])
with middle:
    st.image(draw_svg(column_drawing, beam_drawing))
    st.caption("빨간색: 기둥 / 파란색: 보")

st.subheader("부재별 물량")
st.caption(f"기둥 높이는 {quantity.HEIGHT:,} mm로 계산했습니다. 도면에서 읽은 값이 아니라 quantity.py의 HEIGHT 값입니다.")
names = [column_name(shape, column_drawing[1]) for shape in column_drawing[0]]
# 기둥은 도면 치수로 계산하므로, 일람표 칸이 비어 있어도 계산된 기둥은 목록에서 뺀다
pending = [row for row in pending if row["name"] not in names]
table = make_table(columns, names, beams, pending)
if pending:
    st.warning("아직 계산하지 않은 부재: " + ", ".join(row["name"] for row in pending) + " (합계에 포함되지 않음)")
if {row["name"] for row in pending} & {text for text, _ in beam_drawing[1]}:
    st.warning("치수가 비어 있는 보가 도면에 있습니다. 그 보가 붙는 기둥 면은 빼지 못해 기둥 거푸집이 실제보다 크게 나옵니다.")
number_format = {
    "길이 (mm)": st.column_config.NumberColumn(format="%.0f"),
    "체적 (㎥)": st.column_config.NumberColumn(format="%.3f"),
    "거푸집 (㎡)": st.column_config.NumberColumn(format="%.3f"),
}
st.dataframe(table, hide_index=True, width="stretch", column_config=number_format)

totals = [
    (label, len(items), quantity.total(items, "volume"), quantity.total(items, "formwork"))
    for label, items in (("기둥 합계", columns), ("보 합계", beams), ("전체 합계", columns + beams))
]
for box, (label, count, volume, formwork) in zip(st.columns(3), totals):
    with box.container(border=True):
        st.markdown(f"**{label}** ({count}개)")
        st.metric("콘크리트", f"{volume:,.3f} ㎥")
        st.metric("거푸집", f"{formwork:,.3f} ㎡")

st.download_button(
    "Excel 다운로드",
    make_excel(table, totals, drawing_name, [edit for m in members for edit in m["edits"]]),
    file_name=f"{Path(drawing_name).stem}_물량표.xlsx",
    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    type="primary",
)
