# 도면(DXF)에서 기둥과 보를 읽어 콘크리트 체적을 계산하는 프로그램
import csv
from itertools import combinations
from math import dist
from pathlib import Path

import ezdxf
from ezdxf.math import Vec2, area, is_point_in_polygon_2d
from ezdxf.math.clipping import ConvexClippingPolygon2d

# ----- 설정값 (도면이 바뀌면 여기만 고치면 됩니다) -----
FOLDER = Path(__file__).parent
DXF_FILE = FOLDER / "drawings" / "practice.dxf"
CSV_FILE = FOLDER / "schedules" / "practice.csv"
COLUMN_LAYER = "S-COL"
BEAM_LAYER = "S-BEAM"
HEIGHT = 3300  # 기둥 높이 = 층고 (mm)


def is_rectangle(shape):
    """닫힌 직사각형이면 True. 마주보는 변과 두 대각선의 길이로 확인한다."""
    if shape.dxftype() != "LWPOLYLINE" or not shape.closed or shape.has_arc:
        return False
    points = list(shape.get_points("xy"))
    if len(points) != 4:
        return False
    a, b, c, d = points
    return (
        abs(dist(a, b) - dist(c, d)) < 0.1
        and abs(dist(b, c) - dist(d, a)) < 0.1
        and abs(dist(a, c) - dist(b, d)) < 0.1
    )


def read_layer(dxf_file, layer):
    """레이어에서 사각형(꼭짓점 4개)과 글자(내용, 위치)를 읽는다."""
    rectangles, labels = [], []
    for shape in ezdxf.readfile(dxf_file).modelspace().query(f'*[layer=="{layer}"]'):
        if shape.dxftype() == "TEXT":
            labels.append((shape.dxf.text.strip(), Vec2(shape.get_placement()[1])))
        elif is_rectangle(shape):
            rectangles.append([Vec2(p) for p in shape.get_points("xy")])
        else:
            # 계산할 수 없는 도형을 조용히 빼면 물량이 틀리므로 멈춘다
            raise SystemExit(
                f"오류: {layer} 레이어에 직사각형이 아닌 도형이 있습니다. "
                f"(종류 {shape.dxftype()}, 도형 번호 {shape.dxf.handle})"
            )
    return rectangles, labels


def read_schedule(csv_file):
    """일람표를 읽어 {기호: (폭, 춤)}으로 돌려준다. 단위 mm."""
    with open(csv_file, encoding="utf-8-sig", newline="") as file:
        return {
            row["부재기호"].strip(): (float(row["폭"]), float(row["춤"]))
            for row in csv.DictReader(file)
        }


def side_lengths(rectangle):
    a, b, c, _ = rectangle
    return round(a.distance(b), 1), round(b.distance(c), 1)


def overlap_pieces(shape1, shape2):
    """두 도형이 겹치는 부분의 도형 목록."""
    pieces = ConvexClippingPolygon2d(shape1).clip_polygon(shape2)
    return [piece for piece in pieces if len(piece) >= 3 and abs(area(piece)) > 1]


def overlap_area(shape1, shape2):
    """두 도형이 겹치는 넓이 (mm²)."""
    return sum(float(abs(area(piece))) for piece in overlap_pieces(shape1, shape2))


def volume_m3(width, depth, length):
    """체적 계산. mm를 m로 바꾸려고 각각 1000으로 나눈다."""
    return (width / 1000) * (depth / 1000) * (length / 1000)


def calculate_columns(dxf_file):
    rectangles, _ = read_layer(dxf_file, COLUMN_LAYER)
    results = []
    for rectangle in rectangles:
        width, depth = side_lengths(rectangle)
        results.append((width, depth, volume_m3(width, depth, HEIGHT)))
    return results


def calculate_beams(dxf_file, csv_file):
    """보마다 (기호, 폭, 춤, 순길이, 체적)을 계산한다."""
    columns, _ = read_layer(dxf_file, COLUMN_LAYER)
    beams, labels = read_layer(dxf_file, BEAM_LAYER)
    schedule = read_schedule(csv_file)

    # 기둥 밖에서 보끼리 겹치면 두 번 계산되므로 멈춘다 (어느 보에서 뺄지 아직 규칙이 없음)
    # 기둥 안에서 겹친 부분은 아래에서 기둥 몫으로 빠지므로 괜찮다
    for beam1, beam2 in combinations(beams, 2):
        for piece in overlap_pieces(beam1, beam2):
            inside_columns = sum(overlap_area(column, piece) for column in columns)
            if abs(area(piece)) - inside_columns > 1:
                raise SystemExit("오류: 기둥 밖에서 서로 겹치는 보가 있습니다. 공제 규칙을 먼저 정해야 합니다.")

    results = []
    for beam in beams:
        # 보 사각형 안에 적힌 글자를 그 보의 기호로 본다
        names = [text for text, point in labels if is_point_in_polygon_2d(point, beam) >= 0]
        if len(names) != 1:
            raise SystemExit(f"오류: 보 안에 기호가 1개 있어야 하는데 {len(names)}개입니다. {names}")
        name = names[0]
        if name not in schedule:
            raise SystemExit(f"오류: 일람표에 {name}이(가) 없습니다.")
        width, depth = schedule[name]

        # 도면 사각형의 두 변 중 일람표 폭과 같은 쪽이 폭, 나머지가 길이
        side1, side2 = side_lengths(beam)
        if abs(side1 - width) < 1:
            length = side2
        elif abs(side2 - width) < 1:
            length = side1
        else:
            raise SystemExit(
                f"오류: {name}의 도면 크기({side1:g} x {side2:g})에 일람표 폭 {width:g}이 없습니다."
            )

        # 기둥과 겹친 넓이를 폭으로 나누면 빼야 할 길이가 된다
        overlap = sum(overlap_area(column, beam) for column in columns)
        net_length = length - overlap / width
        results.append((name, width, depth, net_length, volume_m3(width, depth, net_length)))
    return results


if __name__ == "__main__":
    columns = calculate_columns(DXF_FILE)
    beams = calculate_beams(DXF_FILE, CSV_FILE)
    column_total = sum(column[-1] for column in columns)
    beam_total = sum(beam[-1] for beam in beams)

    print(f"도면: {DXF_FILE.name}")
    print(f"\n[기둥] {len(columns)}개, 높이 {HEIGHT} mm")
    for number, (width, depth, volume) in enumerate(columns, start=1):
        print(f"  기둥 {number}: {width:g} x {depth:g} mm, 체적 {volume:.3f} ㎥")
    print(f"\n[보] {len(beams)}개")
    for number, (name, width, depth, length, volume) in enumerate(beams, start=1):
        print(f"  보 {number} ({name}): {width:g} x {depth:g} mm, 순길이 {length:g} mm, 체적 {volume:.3f} ㎥")
    print("\n[합계]")
    print(f"  기둥 {column_total:.3f} ㎥")
    print(f"  보   {beam_total:.3f} ㎥")
    print(f"  전체 {column_total + beam_total:.3f} ㎥")
