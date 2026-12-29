# 도면(DXF)에서 기둥과 보를 읽어 콘크리트 체적과 거푸집 면적을 계산하는 프로그램
from itertools import combinations
from math import dist
from pathlib import Path

import ezdxf
from ezdxf.math import Vec2, area, is_point_in_polygon_2d
from ezdxf.math.clipping import ConvexClippingPolygon2d

import schedule

# ----- 설정값 (도면이 바뀌면 여기만 고치면 됩니다) -----
FOLDER = Path(__file__).parent
DXF_FILE = FOLDER / "drawings" / "practice.dxf"
CSV_FILE = FOLDER / "schedules" / "practice.csv"
COLUMN_LAYER = "S-COL"
BEAM_LAYER = "S-BEAM"
HEIGHT = 3300  # 기둥 높이 = 층고 (mm). 화면에서 따로 입력하지 않았을 때 쓰는 기본값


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


def find_pending(members):
    """폭이나 춤(두께)을 몰라서 아직 계산하지 않는 부재 목록."""
    return [m for m in members if m["width"] is None or m["depth"] is None]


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


def outside_strips(rectangle):
    """사각형 네 변의 바로 바깥에 붙인 두께 1mm 띠 4개와 각각의 바깥 방향.

    띠와 다른 부재가 겹친 넓이(mm²)는 두께가 1mm라서 곧 맞닿은 길이(mm)가 된다.
    """
    center = Vec2.sum(rectangle) / 4
    strips = []
    for i in range(4):
        a, b = rectangle[i], rectangle[(i + 1) % 4]
        outward = ((a + b) / 2 - center).normalize()
        strips.append(([a, b, b + outward, a + outward], outward))
    return strips


def calculate_columns(dxf_file, beams, height=HEIGHT):
    """기둥마다 크기, 체적, 거푸집 면적을 계산한다. height는 기둥 높이(mm)."""
    rectangles, _ = read_layer(dxf_file, COLUMN_LAYER)
    results = []
    for rectangle in rectangles:
        width, depth = side_lengths(rectangle)
        gross = 2 * (width + depth) * height  # 4면 전체 (mm²)
        joints, deduction = 0, 0
        for strip, _ in outside_strips(rectangle):
            for beam in beams:
                contact = overlap_area(strip, beam["shape"])  # 보가 붙은 폭
                if contact > 0:
                    joints += 1
                    deduction += contact * beam["depth"]
        results.append({
            "width": width, "depth": depth,
            "volume": volume_m3(width, depth, height),
            "joints": joints,
            "gross": gross / 1_000_000,  # mm² -> ㎡
            "deduction": deduction / 1_000_000,
            "formwork": (gross - deduction) / 1_000_000,
        })
    return results


def check_beam_contacts(beams, columns):
    """기둥 밖에서 보끼리 맞닿으면 멈춘다 (보 옆면에서 뺄 규칙이 아직 없음)."""
    for beam1, beam2 in combinations(beams, 2):
        for strip, outward in outside_strips(beam1):
            for piece in overlap_pieces(strip, beam2):
                # 맞닿은 선의 바깥쪽이나 안쪽이 기둥 속이면 실제로 드러난 면이 아니다
                inner = [point - outward for point in piece]
                in_column = max(
                    sum(overlap_area(column, piece) for column in columns),
                    sum(overlap_area(column, inner) for column in columns),
                )
                if abs(area(piece)) - in_column > 1:
                    raise SystemExit("오류: 기둥 밖에서 서로 맞닿는 보가 있습니다. 거푸집 공제 규칙을 먼저 정해야 합니다.")


def calculate_beams(dxf_file, members):
    """보마다 크기, 순길이, 체적, 거푸집 면적을 계산한다. members는 일람표에서 읽은 부재 목록."""
    columns, _ = read_layer(dxf_file, COLUMN_LAYER)
    beams, labels = read_layer(dxf_file, BEAM_LAYER)
    sizes = {m["name"]: (m["width"], m["depth"]) for m in members}

    # 기둥 밖에서 보끼리 겹치면 두 번 계산되므로 멈춘다 (어느 보에서 뺄지 아직 규칙이 없음)
    # 기둥 안에서 겹친 부분은 아래에서 기둥 몫으로 빠지므로 괜찮다
    for beam1, beam2 in combinations(beams, 2):
        for piece in overlap_pieces(beam1, beam2):
            inside_columns = sum(overlap_area(column, piece) for column in columns)
            if abs(area(piece)) - inside_columns > 1:
                raise SystemExit("오류: 기둥 밖에서 서로 겹치는 보가 있습니다. 공제 규칙을 먼저 정해야 합니다.")

    check_beam_contacts(beams, columns)

    results = []
    for beam in beams:
        # 보 사각형 안에 적힌 글자를 그 보의 기호로 본다
        names = [text for text, point in labels if is_point_in_polygon_2d(point, beam) >= 0]
        if len(names) != 1:
            raise SystemExit(f"오류: 보 안에 기호가 1개 있어야 하는데 {len(names)}개입니다. {names}")
        name = names[0]
        if name not in sizes:
            raise SystemExit(f"오류: 일람표에 {name}이(가) 없습니다.")
        width, depth = sizes[name]
        if width is None or depth is None:
            continue  # 치수가 비어 있는 보는 아직 계산하지 않는다 (find_pending으로 알려준다)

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
        results.append({
            "name": name, "shape": beam, "width": width, "depth": depth,
            "length": net_length,
            "volume": volume_m3(width, depth, net_length),
            # 양쪽 측면(춤 2번) + 하부(폭 1번). 윗면은 제외
            "formwork": (2 * depth + width) * net_length / 1_000_000,
        })
    return results


def total(items, key):
    return sum(item[key] for item in items)


if __name__ == "__main__":
    members = schedule.read_file(CSV_FILE)
    beams = calculate_beams(DXF_FILE, members)
    columns = calculate_columns(DXF_FILE, beams)

    print(f"도면: {DXF_FILE.name}")
    print(f"\n[기둥] {len(columns)}개, 높이 {HEIGHT} mm")
    for number, c in enumerate(columns, start=1):
        print(f"  기둥 {number}: {c['width']:g} x {c['depth']:g} mm, 체적 {c['volume']:.3f} ㎥, "
              f"거푸집 {c['gross']:.3f} - {c['deduction']:.3f} (보 {c['joints']}곳) = {c['formwork']:.3f} ㎡")
    print(f"\n[보] {len(beams)}개")
    for number, b in enumerate(beams, start=1):
        print(f"  보 {number} ({b['name']}): {b['width']:g} x {b['depth']:g} mm, 순길이 {b['length']:g} mm, "
              f"체적 {b['volume']:.3f} ㎥, 거푸집 {b['formwork']:.3f} ㎡")
    pending = find_pending(members)
    if pending:
        print("\n[아직 계산 안 함] " + ", ".join(row["name"] for row in pending))
    print("\n[합계]")
    for label, key, unit in (("콘크리트", "volume", "㎥"), ("거푸집", "formwork", "㎡")):
        column_sum, beam_sum = total(columns, key), total(beams, key)
        print(f"  {label}: 기둥 {column_sum:.3f} + 보 {beam_sum:.3f} = 전체 {column_sum + beam_sum:.3f} {unit}")
