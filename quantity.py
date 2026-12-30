# 도면(DXF)에서 기둥·보·슬래브를 읽어 콘크리트 체적과 거푸집 면적을 계산하는 프로그램
# 계산 규칙은 RULES.md(팀 적산 기준표)에 있고, 아래 설명의 [번호]는 그 표의 번호다
import re
from math import dist
from pathlib import Path

import ezdxf
from ezdxf.math import Vec2, is_point_in_polygon_2d
from shapely import Polygon, unary_union

import schedule

# ----- 설정값 (도면이 바뀌면 여기만 고치면 됩니다) -----
FOLDER = Path(__file__).parent
DXF_FILE = FOLDER / "drawings" / "practice.dxf"
CSV_FILE = FOLDER / "schedules" / "practice.csv"
COLUMN_LAYER = "S-COL"
BEAM_LAYER = "S-BEAM"
SLAB_LAYER = "S-SLAB"
OPENING_LAYER = "S-OPEN"  # 슬래브 개구부
WALL_LAYER = "S-WALL"  # 아직 계산하지 않고, 있으면 알려주기만 한다
HEIGHT = 3300  # 층고 (mm). 화면에서 따로 입력하지 않았을 때 쓰는 기본값
SMALL_OPENING = 1_000_000  # 1㎡ (mm²). 이보다 작은 개구부는 빼지 않는다 [18]


# ----- 1. 도면 읽기 -----
def is_rectangle(shape):
    """닫힌 직사각형이면 True. 마주보는 변과 두 대각선의 길이로 확인한다."""
    if not is_closed_shape(shape):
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


def is_closed_shape(shape):
    """직선으로만 된 닫힌 도형이면 True (ㄱ자 슬래브처럼 직사각형이 아니어도 된다)."""
    if shape.dxftype() != "LWPOLYLINE" or not shape.closed or shape.has_arc:
        return False
    points = list(shape.get_points("xy"))
    return len(points) >= 3 and Polygon(points).is_valid


def read_layer(dxf_file, layer, is_right_shape=is_rectangle, shape_name="직사각형"):
    """레이어에서 도형(꼭짓점 목록)과 글자(내용, 위치)를 읽는다."""
    shapes, labels = [], []
    for shape in ezdxf.readfile(dxf_file).modelspace().query(f'*[layer=="{layer}"]'):
        if shape.dxftype() == "TEXT":
            labels.append((shape.dxf.text.strip(), Vec2(shape.get_placement()[1])))
        elif is_right_shape(shape):
            shapes.append([Vec2(p) for p in shape.get_points("xy")])
        else:
            # 계산할 수 없는 도형을 조용히 빼면 물량이 틀리므로 멈춘다
            raise SystemExit(
                f"오류: {layer} 레이어에 {shape_name}이 아닌 도형이 있습니다. "
                f"(종류 {shape.dxftype()}, 도형 번호 {shape.dxf.handle})"
            )
    return shapes, labels


def read_drawing(dxf_file):
    """도면에서 필요한 레이어를 모두 읽는다. 각 항목은 (도형 목록, 글자 목록)."""
    walls = ezdxf.readfile(dxf_file).modelspace().query(f'*[layer=="{WALL_LAYER}"]')
    return {
        "columns": read_layer(dxf_file, COLUMN_LAYER),
        "beams": read_layer(dxf_file, BEAM_LAYER),
        "slabs": read_layer(dxf_file, SLAB_LAYER, is_closed_shape, "닫힌 직선 도형"),
        "openings": read_layer(dxf_file, OPENING_LAYER, is_closed_shape, "닫힌 직선 도형"),
        "has_walls": len(walls) > 0,
    }


# ----- 2. 계산에 쓰는 작은 도구 -----
def find_pending(members):
    """폭이나 춤(두께)을 몰라서 아직 계산하지 않는 부재 목록."""
    return [m for m in members if m["width"] is None or m["depth"] is None]


def names_inside(shape, labels):
    return [text for text, point in labels if is_point_in_polygon_2d(point, shape) >= 0]


def to_polygon(shape):
    return Polygon([(p.x, p.y) for p in shape])


def side_lengths(rectangle):
    a, b, c, _ = rectangle
    return round(a.distance(b), 1), round(b.distance(c), 1)


def volume_m3(width, depth, length):
    """체적 계산. mm를 m로 바꾸려고 각각 1000으로 나눈다."""
    return (width / 1000) * (depth / 1000) * (length / 1000)


def slab_over(polygon, slabs, default):
    """부재 위에 얹힌 슬래브 두께 (mm).

    도면에 슬래브가 없으면 화면에서 입력한 두께를 쓴다. 두께가 다른 슬래브가 함께 걸치거나
    일부만 덮으면 면적 비율로 평균한다. 그래야 슬래브 몫과 합쳐서 빠지거나 겹치는 부분이 없다.
    """
    if not slabs:
        return default
    return sum(polygon.intersection(s["polygon"]).area * s["thickness"] for s in slabs) / polygon.area


def is_big_beam_name(name):
    """부호에 G가 있으면 큰 보(G1, 2G1, WG1), 없으면 작은 보(B1) [16]."""
    letters = re.search(r"[A-Z]+", name.upper())
    return bool(letters) and "G" in letters.group()


# ----- 3. 부재별 계산 -----
def prepare_slabs(drawing, members, default_thickness):
    """슬래브마다 두께와 모양을 정한다. 1㎡ 이상 개구부는 여기서 뺀다."""
    shapes, labels = drawing["slabs"]
    thicknesses = {m["name"]: m["depth"] for m in members if m["depth"] is not None}
    openings = [p for p in map(to_polygon, drawing["openings"][0]) if p.area >= SMALL_OPENING]
    slabs = []
    for shape in shapes:
        names = names_inside(shape, labels)
        # 일람표에 두께가 있는 기호면 그 두께, 아니면 화면에서 입력한 기본 두께 [2]
        found = [name for name in names if name in thicknesses]
        if len(set(found)) > 1:
            raise SystemExit(f"오류: 슬래브 하나에 일람표 기호가 여러 개 있습니다. {found}")
        thickness = thicknesses[found[0]] if found else default_thickness
        if thickness <= 0:
            raise SystemExit("오류: 도면에 슬래브가 있는데 두께가 0입니다. 슬래브 두께를 입력해 주세요.")
        outline = to_polygon(shape)
        for other in slabs:
            if outline.intersection(other["outline"]).area > 1:
                raise SystemExit("오류: 서로 겹치는 슬래브가 있습니다. 두 번 계산되므로 도면을 확인해 주세요.")
        slabs.append({
            "name": found[0] if found else ", ".join(names) or "기호 없음",
            "thickness": thickness, "outline": outline,
            "polygon": outline.difference(unary_union(openings)) if openings else outline,
        })
    return slabs


def calculate_columns(drawing, slabs, height=HEIGHT, slab_thickness=0):
    """기둥: 높이 = 층고 - 슬래브 두께 [7, 8]. 보가 붙은 면은 거푸집에서 빼지 않는다 [9]."""
    shapes, labels = drawing["columns"]
    results = []
    for shape in shapes:
        width, depth = side_lengths(shape)
        net_height = height - slab_over(to_polygon(shape), slabs, slab_thickness)
        results.append({
            "name": ", ".join(names_inside(shape, labels)) or "기호 없음",
            "shape": shape, "width": width, "depth": depth, "length": net_height,
            "volume": volume_m3(width, depth, net_height),
            "formwork": 2 * (width + depth) * net_height / 1_000_000,  # mm² -> ㎡
        })
    return results


def calculate_beams(drawing, members, slabs, slab_thickness=0):
    """보: 순길이와 슬래브 아래 춤으로 계산한다 [10~16]. members는 일람표에서 읽은 부재 목록."""
    columns = unary_union([to_polygon(shape) for shape in drawing["columns"][0]])
    shapes, labels = drawing["beams"]
    sizes = {m["name"]: (m["width"], m["depth"]) for m in members}

    beams = []
    for shape in shapes:
        # 보 사각형 안에 적힌 글자를 그 보의 기호로 본다
        names = names_inside(shape, labels)
        if len(names) != 1:
            raise SystemExit(f"오류: 보 안에 기호가 1개 있어야 하는데 {len(names)}개입니다. {names}")
        name = names[0]
        if name not in sizes:
            raise SystemExit(f"오류: 일람표에 {name}이(가) 없습니다.")
        width, depth = sizes[name]
        if width is None or depth is None:
            continue  # 치수가 비어 있는 보는 아직 계산하지 않는다 (find_pending으로 알려준다)
        side1, side2 = side_lengths(shape)
        if min(abs(side1 - width), abs(side2 - width)) >= 1:
            raise SystemExit(
                f"오류: {name}의 도면 크기({side1:g} x {side2:g})에 일람표 폭 {width:g}이 없습니다."
            )
        beams.append({"name": name, "shape": shape, "width": width, "depth": depth})

    # 큰 보부터 계산하고, 작은 보는 앞에서 계산한 보와 겹친 만큼 짧게 한다 [15].
    # 큰 보: 부호가 G인 보 -> 춤이 큰 보 -> 폭이 큰 보. 모두 같으면 어느 쪽에서 빼도 물량이 같다 [16]
    done = []
    for beam in sorted(beams, key=lambda b: (not is_big_beam_name(b["name"]), -b["depth"], -b["width"])):
        outside_columns = to_polygon(beam["shape"]).difference(columns)
        polygon = outside_columns.difference(unary_union(done)) if done else outside_columns
        if polygon.area < to_polygon(beam["shape"]).area * 0.01:
            raise SystemExit(f"오류: {beam['name']}이(가) 다른 보나 기둥에 완전히 겹쳐 있습니다. 두 번 그렸는지 확인해 주세요.")
        done.append(to_polygon(beam["shape"]))

        thickness = slab_over(polygon, slabs, slab_thickness)
        below_slab = beam["depth"] - thickness  # 슬래브 아래로 내려온 춤 [12]
        if below_slab <= 0:
            raise SystemExit(f"오류: {beam['name']}의 춤({beam['depth']:g})이 슬래브 두께({thickness:g})보다 크지 않습니다.")
        length = polygon.area / beam["width"]  # 넓이를 폭으로 나누면 순길이가 된다
        beam["length"] = length
        beam["volume"] = volume_m3(beam["width"], below_slab, length)
        # 양쪽 옆면(슬래브 아래만) + 밑면 [13, 14]. 맞닿는 면은 빼지 않는다 [9]
        beam["formwork"] = (2 * below_slab + beam["width"]) * length / 1_000_000
    return beams


def calculate_slabs(drawing, slabs):
    """슬래브: 전체 면적 x 두께 [17]. 거푸집은 기둥·보 자리를 뺀 밑면 + 바깥쪽 끝면 [19]."""
    supports = unary_union([to_polygon(s) for s in drawing["columns"][0] + drawing["beams"][0]])
    whole = unary_union([slab["outline"] for slab in slabs])
    # 슬래브끼리 붙은 변은 끝면이 아니므로 전체의 바깥 둘레만 쓴다 (0.01mm는 계산 오차 허용)
    outside = unary_union([p.exterior for p in getattr(whole, "geoms", [whole])]).buffer(0.01) if slabs else None
    results = []
    for slab in slabs:
        area, thickness = slab["polygon"].area, slab["thickness"]
        edge = slab["outline"].exterior.intersection(outside).length
        bottom = slab["polygon"].difference(supports).area
        results.append({
            "name": slab["name"], "thickness": thickness, "area": area / 1_000_000,
            "volume": (area / 1_000_000) * (thickness / 1000),
            "formwork": (bottom + edge * thickness) / 1_000_000,
        })
    return results


def find_warnings(drawing, columns, beams, slabs, slab_thickness):
    """계산은 되지만 물량이 틀릴 수 있어서 사람이 확인해야 하는 것."""
    warnings = []
    if drawing["has_walls"]:
        warnings.append(f"도면에 벽({WALL_LAYER})이 있지만 아직 계산하지 못합니다. 합계에 벽이 빠져 있습니다.")
    if slab_thickness > 0 and not slabs:
        warnings.append(
            f"도면의 {SLAB_LAYER} 레이어에 슬래브가 없습니다. 기둥과 보에서는 슬래브 두께를 뺐지만, "
            "슬래브 물량은 합계에 들어 있지 않습니다.")
    if drawing["openings"][0] and not slabs:
        warnings.append("개구부는 있는데 슬래브가 없어 개구부를 쓰지 않았습니다.")
    if slabs:
        whole = unary_union([slab["outline"] for slab in slabs])
        partly = []
        for item in columns + beams:
            polygon = to_polygon(item["shape"])
            if polygon.distance(whole) < 1 and polygon.intersection(whole).area < polygon.area * 0.99:
                partly.append(item["name"])
        if partly:
            warnings.append(
                "슬래브 선이 다 덮지 않는 기둥이나 보가 있습니다: " + ", ".join(sorted(set(partly)))
                + ". 슬래브는 바깥쪽 보의 바깥 면까지 그려야 옆면과 끝면 거푸집이 맞습니다.")
    return warnings


def calculate(dxf_file, members, height=HEIGHT, slab_thickness=0):
    """도면 하나를 전부 계산한다. height는 층고, slab_thickness는 기본 슬래브 두께 (mm)."""
    drawing = read_drawing(dxf_file)
    slabs = prepare_slabs(drawing, members, slab_thickness)
    columns = calculate_columns(drawing, slabs, height, slab_thickness)
    beams = calculate_beams(drawing, members, slabs, slab_thickness)
    slab_results = calculate_slabs(drawing, slabs)
    # 기둥은 도면 치수로, 슬래브는 두께만으로 계산하므로 일람표 칸이 비어 있어도 된다
    done = {item["name"] for item in columns + slab_results}
    return {
        "drawing": drawing, "columns": columns, "beams": beams, "slabs": slab_results,
        "pending": [m for m in find_pending(members) if m["name"] not in done],
        "warnings": find_warnings(drawing, columns, beams, slabs, slab_thickness),
    }


def total(items, key):
    return sum(item[key] for item in items)


if __name__ == "__main__":
    result = calculate(DXF_FILE, schedule.read_file(CSV_FILE))
    print(f"도면: {DXF_FILE.name}, 층고 {HEIGHT} mm, 슬래브 없음")
    for label, key in (("기둥", "columns"), ("보", "beams"), ("슬래브", "slabs")):
        items = result[key]
        print(f"  {label} {len(items)}개: 콘크리트 {total(items, 'volume'):.2f} ㎥, 거푸집 {total(items, 'formwork'):.2f} ㎡")
    everything = result["columns"] + result["beams"] + result["slabs"]
    print(f"  전체: 콘크리트 {total(everything, 'volume'):.2f} ㎥, 거푸집 {total(everything, 'formwork'):.2f} ㎡")
    for text in result["warnings"]:
        print("  주의:", text)
