# 계산이 맞는지 확인하는 파일. 고친 뒤에 실행: python test_quantity.py
# 기대값은 프로그램 결과를 옮긴 것이 아니라, 도면 치수로 손계산한 식을 그대로 적은 것이다 (단위 m)
from pathlib import Path
from tempfile import TemporaryDirectory

import ezdxf

import quantity
import schedule

FOLDER = Path(__file__).parent


def run(name, height=3300, thickness=0):
    members = schedule.read_file(FOLDER / "schedules" / f"{name}.csv")
    return quantity.calculate(FOLDER / "drawings" / f"{name}.dxf", members, height, thickness)


def check(label, items, volume, formwork):
    for unit, key, expected in (("콘크리트", "volume", volume), ("거푸집", "formwork", formwork)):
        actual = quantity.total(items, key)
        assert abs(actual - expected) < 0.001, f"{label} {unit}: 손계산 {expected:.4f}, 프로그램 {actual:.4f}"
    print(f"통과: {label} (콘크리트 {volume:.2f} ㎥, 거푸집 {formwork:.2f} ㎡)")


def make(shapes, sizes):
    """임시 도면을 만들어 계산한다. shapes: (레이어, 기호, x1, y1, x2, y2), sizes: {기호: (폭, 춤)}"""
    drawing = ezdxf.new()
    for layer, name, x1, y1, x2, y2 in shapes:
        drawing.modelspace().add_lwpolyline(
            [(x1, y1), (x2, y1), (x2, y2), (x1, y2)], close=True, dxfattribs={"layer": layer})
        text = drawing.modelspace().add_text(name, dxfattribs={"layer": layer})
        text.set_placement((x1 + 10, y1 + 10))
    members = [{"name": n, "kind": "", "width": w, "depth": d} for n, (w, d) in sizes.items()]
    with TemporaryDirectory() as folder:
        path = Path(folder) / "test.dxf"
        drawing.saveas(path)
        return quantity.calculate(path, members, 3300, 0)


# 1. practice: 기둥 0.5x0.5 4개, 보 0.4x0.6 순길이 5.5 4개, 슬래브 없음
result = run("practice")
check("practice 기둥", result["columns"], 4 * 0.5 * 0.5 * 3.3, 4 * 2.0 * 3.3)
check("practice 보", result["beams"], 4 * 0.4 * 0.6 * 5.5, 4 * (0.6 * 2 + 0.4) * 5.5)

# 2. practice_slab: 왼쪽 슬래브 S1 두께 0.15(화면 입력), 오른쪽 S2 두께 0.2(일람표)
result = run("practice_slab", thickness=150)
check("슬래브 도면 기둥", result["columns"],
      2 * 0.25 * (3.3 - 0.15) + 2 * 0.25 * (3.3 - 0.2),
      2 * 2.0 * (3.3 - 0.15) + 2 * 2.0 * (3.3 - 0.2))
# 가로 보와 B1은 S1과 S2에 반씩 걸치므로 두께 평균 0.175를 뺀다. B1은 큰 보 옆면 사이 5.6
girders = [g for g in result["beams"] if g["name"] == "G1"]
check("슬래브 도면 큰 보 G1", girders,
      0.4 * 5.5 * (0.45 + 0.4 + 2 * 0.425),
      5.5 * ((0.45 * 2 + 0.4) + (0.4 * 2 + 0.4) + 2 * (0.425 * 2 + 0.4)))
check("슬래브 도면 작은 보 B1", [b for b in result["beams"] if b["name"] == "B1"],
      0.3 * 0.325 * 5.6, (0.325 * 2 + 0.3) * 5.6)
# 개구부: 1.5x1.0은 빼고, 0.5x0.5(1㎡ 미만)는 빼지 않는다
supports = 2 * 0.25 + 0.4 * 5.5 + 2 * 0.4 * 2.75 + 0.15 * 5.6  # 슬래브 하나 아래의 기둥과 보 자리
check("슬래브 도면 슬래브", result["slabs"],
      (3.25 * 6.5 - 1.5) * 0.15 + 3.25 * 6.5 * 0.2,
      (3.25 * 6.5 - 1.5 - supports) + 13.0 * 0.15 + (3.25 * 6.5 - supports) + 13.0 * 0.2)
assert not result["warnings"] and not result["pending"]

# 3. 보끼리 만날 때: G가 붙은 보가 더 얕아도 큰 보로 본다
cross = [("S-BEAM", "B1", 0, 2000, 4000, 2300), ("S-BEAM", "G1", 1800, 0, 2200, 4000)]
result = make(cross, {"B1": (300, 700), "G1": (400, 600)})
assert [round(b["length"]) for b in result["beams"]] == [3600, 4000]
print("통과: 큰 보는 그대로, 작은 보는 큰 보 폭만큼 짧게")

# 4. 틀린 도면은 조용히 계산하지 않고 멈추거나 알려준다
try:
    make([cross[0], cross[0]], {"B1": (300, 700)})
except SystemExit as error:
    print("통과: 같은 보를 두 번 그리면 멈춤 -", error)
else:
    raise AssertionError("겹친 보를 찾지 못했습니다.")
assert any("벽" in text for text in make(cross + [("S-WALL", "W1", 0, 0, 200, 900)], {"B1": (300, 700), "G1": (400, 600)})["warnings"])
assert any("슬래브 물량" in text for text in run("practice", thickness=150)["warnings"])
print("모두 통과")
