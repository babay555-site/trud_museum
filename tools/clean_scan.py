#!/usr/bin/env python3
"""Очистка 3D-сканов (GLB) для виртуального музея.

Скрипт убирает горизонтальную поверхность (пол, коврик, стол), на которой
стоял предмет, уменьшает текстуру, центрирует модель по X/Z и ставит её
основание на Y = 0. При необходимости низ предмета срезается ровной
плоскостью и закрывается аккуратной «заглушкой» (например, если скан
обрывается на коврике).

Пример:
    python tools/clean_scan.py --input scan.glb --output models/clean.glb
    python tools/clean_scan.py --input scan.glb --floor-mm 9 --cut-mm 10 \\
        --texture 2048

Требуются библиотеки: numpy, pillow. Для --cut-mm дополнительно нужны
trimesh и scipy.

Порог --floor-mm задаёт высоту (в миллиметрах) над основанием скана,
до которой удаляются горизонтальные (смотрящие вверх) грани. Если на
выставке остался «пол», увеличьте порог; если срезается сам предмет —
уменьшите.

Порог --cut-mm (0 = выключено) срезает низ модели ровной плоскостью и
закрывает отверстие тёмной заливкой. Это убирает «бахрому» от коврика и
пустоту внутри скана.
"""
from __future__ import annotations

import argparse
import io
import json
import struct
from pathlib import Path

import numpy as np
from PIL import Image

GLB_MAGIC = b"glTF"
CHUNK_JSON = 0x4E4F534A
CHUNK_BIN = 0x004E4942
ARRAY_BUFFER = 34962
ELEMENT_ARRAY_BUFFER = 34963
FLOAT = 5126
UNSIGNED_SHORT = 5123
UNSIGNED_INT = 5125

# Цвет заглушки под срезом: тёмный, почти как тени в скане.
CAP_COLOR = [0.11, 0.11, 0.12, 1.0]


def read_glb(path: Path) -> tuple[dict, bytes]:
    data = path.read_bytes()
    magic, version, _ = struct.unpack_from("<4sII", data, 0)
    if magic != GLB_MAGIC or version != 2:
        raise ValueError("Ожидался GLB версии 2")
    offset = 12
    doc = None
    binary = b""
    while offset < len(data):
        length, kind = struct.unpack_from("<II", data, offset)
        payload = data[offset + 8 : offset + 8 + length]
        if kind == CHUNK_JSON:
            doc = json.loads(payload.decode("utf-8"))
        elif kind == CHUNK_BIN:
            binary = payload
        offset += 8 + length
    if doc is None:
        raise ValueError("В файле нет JSON-чанка")
    return doc, binary


def accessor_bytes(doc: dict, binary: bytes, index: int) -> bytes:
    view = doc["bufferViews"][doc["accessors"][index]["bufferView"]]
    start = view.get("byteOffset", 0) + doc["accessors"][index].get("byteOffset", 0)
    return binary[start : start + view["byteLength"]]


def load_primitive(doc: dict, binary: bytes) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    primitive = doc["meshes"][0]["primitives"][0]
    attrs = primitive["attributes"]
    positions = np.frombuffer(
        accessor_bytes(doc, binary, attrs["POSITION"]), dtype="<f4"
    ).reshape(-1, 3).astype(np.float64)
    uvs = np.frombuffer(
        accessor_bytes(doc, binary, attrs["TEXCOORD_0"]), dtype="<f4"
    ).reshape(-1, 2).astype(np.float64)
    index_accessor = doc["accessors"][primitive["indices"]]
    index_dtype = "<u2" if index_accessor["componentType"] == UNSIGNED_SHORT else "<u4"
    indices = np.frombuffer(
        accessor_bytes(doc, binary, primitive["indices"]), dtype=index_dtype
    ).reshape(-1, 3).astype(np.int64)
    return positions, uvs, indices


def remove_floor(
    positions: np.ndarray, indices: np.ndarray, floor_m: float
) -> np.ndarray:
    """Удаляет горизонтальную подложку (пол, коврик) под предметом."""
    tri = positions[indices]
    normals = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    lengths = np.linalg.norm(normals, axis=1)
    lengths[lengths == 0] = 1
    normals /= lengths[:, None]
    centers = tri.mean(axis=1)

    horizontal = normals[:, 1] > 0.35
    near_ground = centers[:, 1] < floor_m
    low_anyway = tri[:, :, 1].max(axis=1) < floor_m * 0.5
    keep = ~((horizontal & near_ground) | low_anyway)
    return indices[keep]


def drop_small_parts(
    positions: np.ndarray, uvs: np.ndarray, indices: np.ndarray, min_faces: int = 30
) -> tuple[np.ndarray, np.ndarray]:
    """Убирает мелкие «пылинки» — обрывки скана из нескольких треугольников."""
    if not len(indices):
        return indices, uvs
    key = np.round(positions * 1e5).astype(np.int64)
    _, weld = np.unique(key, axis=0, return_inverse=True)
    faces = weld[indices]
    parent = np.arange(len(positions))

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for a, b, c in faces:
        ra, rb, rc = find(a), find(b), find(c)
        parent[rb] = ra
        parent[find(rc)] = ra

    roots = np.array([find(i) for i in range(len(positions))])
    face_roots = roots[faces[:, 0]]
    unique, counts = np.unique(face_roots, return_counts=True)
    keep_roots = unique[counts >= min_faces]
    keep = np.isin(face_roots, keep_roots)
    return indices[keep], uvs


def slice_bottom(
    positions: np.ndarray,
    uvs: np.ndarray,
    indices: np.ndarray,
    cut_m: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Срезает низ предмета плоскостью Y = cut_m и закрывает срез.

    Треугольники обрабатываются по одному, поэтому UV-швы исходного скана
    не склеиваются и текстура не «плывёт». Возвращает
    (позиции, UV, индексы корпуса, индексы заглушки).
    """
    keep_vert = positions[:, 1] > cut_m
    old_index = np.flatnonzero(keep_vert)
    new_positions = [positions[i] for i in old_index]
    new_uvs = [uvs[i] for i in old_index]
    remap = np.full(len(positions), -1, dtype=np.int64)
    remap[old_index] = np.arange(len(old_index))

    cut_points: dict[tuple[int, int, int], int] = {}
    body_faces: list[list[int]] = []

    for tri in indices:
        above = positions[tri, 1] > cut_m
        count = int(above.sum())
        if count == 0:
            continue
        if count == 3:
            body_faces.append([int(remap[tri[0]]), int(remap[tri[1]]), int(remap[tri[2]])])
            continue

        polygon: list[int] = []
        for k in range(3):
            nxt = (k + 1) % 3
            if above[k]:
                polygon.append(int(remap[tri[k]]))
            if above[k] != above[nxt]:
                a, b = tri[k], tri[nxt]
                ya, yb = positions[a, 1], positions[b, 1]
                t = (cut_m - ya) / (yb - ya)
                point = positions[a] + (positions[b] - positions[a]) * t
                uv = uvs[a] + (uvs[b] - uvs[a]) * t
                # Заклёпки на срезе склеиваем по позиции (UV на кромке
                # не критичен: её закрывает заглушка).
                key = tuple(np.round(point * 1e5).astype(np.int64))
                index = cut_points.get(key)
                if index is None:
                    index = len(new_positions)
                    cut_points[key] = index
                    new_positions.append(point)
                    new_uvs.append(uv)
                polygon.append(index)

        # Треугольник / четырёхугольник — веером, сохраняя обход.
        for k in range(1, len(polygon) - 1):
            body_faces.append([polygon[0], polygon[k], polygon[k + 1]])

    body_positions = np.asarray(new_positions, dtype=np.float64)
    body_uvs = np.asarray(new_uvs, dtype=np.float64)
    body_faces = np.asarray(body_faces, dtype=np.int64)
    cap_positions, cap_faces = build_cap(positions, indices, cut_m)
    offset = len(body_positions)
    positions = (
        np.vstack([body_positions, cap_positions])
        if len(cap_positions)
        else body_positions
    )
    uvs = (
        np.vstack([body_uvs, np.zeros((len(cap_positions), 2))])
        if len(cap_positions)
        else body_uvs
    )
    if len(cap_faces):
        cap_faces = cap_faces + offset
        tri = positions[cap_faces]
        normal_y = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])[:, 1]
        flip = normal_y > 0
        cap_faces[flip] = cap_faces[flip][:, [0, 2, 1]]
    return positions, uvs, body_faces, cap_faces


def build_cap(
    positions: np.ndarray, indices: np.ndarray, cut_m: float
) -> tuple[np.ndarray, np.ndarray]:
    """Строит аккуратную заглушку по контуру среза (через trimesh).

    Возвращает (позиции заглушки, треугольники). Позиции отдельных вершин
    заглушки совпадают с кромкой корпуса, поэтому щелей не видно.
    """
    import trimesh

    mesh = trimesh.Trimesh(vertices=positions, faces=indices, process=False)
    sliced = mesh.slice_plane([0.0, cut_m, 0.0], [0.0, 1.0, 0.0], cap=True)
    cap_positions = np.asarray(sliced.vertices, dtype=np.float64)
    cap_faces = np.asarray(sliced.faces, dtype=np.int64)
    on_plane = np.abs(cap_positions[:, 1] - cut_m) < 1e-6
    cap_faces = cap_faces[on_plane[cap_faces].all(axis=1)]
    used = np.unique(cap_faces)
    remap = np.full(len(cap_positions), -1, dtype=np.int64)
    remap[used] = np.arange(len(used))
    return cap_positions[used], remap[cap_faces]


def downscale_texture(doc: dict, binary: bytes, size: int, quality: int) -> bytes:
    image = doc["images"][0]
    view = doc["bufferViews"][image["bufferView"]]
    start = view.get("byteOffset", 0)
    raw = binary[start : start + view["byteLength"]]

    tex = Image.open(io.BytesIO(raw))
    tex.draft("RGB", (size, size))
    tex = tex.convert("RGB")
    if tex.width != size or tex.height != size:
        tex = tex.resize((size, size), Image.LANCZOS)
    out = io.BytesIO()
    tex.save(out, format="JPEG", quality=quality, optimize=True)
    return out.getvalue()


def build_glb(
    positions: np.ndarray,
    uvs: np.ndarray,
    indices: np.ndarray,
    texture: bytes,
    cap_indices: np.ndarray | None = None,
) -> bytes:
    index_type = UNSIGNED_SHORT if len(positions) < 65536 else UNSIGNED_INT
    index_dtype = "<u2" if index_type == UNSIGNED_SHORT else "<u4"

    binary = bytearray()
    views = []
    accessors = []

    def add_view(payload: bytes, target: int | None = None) -> int:
        while len(binary) % 4:
            binary.append(0)
        view = {"buffer": 0, "byteOffset": len(binary), "byteLength": len(payload)}
        if target is not None:
            view["target"] = target
        views.append(view)
        binary.extend(payload)
        return len(views) - 1

    def add_accessor(
        view: int, component: int, count: int, kind: str, extra: dict | None = None
    ) -> int:
        accessor = {
            "bufferView": view,
            "componentType": component,
            "count": count,
            "type": kind,
        }
        if extra:
            accessor.update(extra)
        accessors.append(accessor)
        return len(accessors) - 1

    pos_view = add_view(positions.astype("<f4").tobytes(), ARRAY_BUFFER)
    pos_accessor = add_accessor(
        pos_view,
        FLOAT,
        len(positions),
        "VEC3",
        {
            "min": positions.min(axis=0).tolist(),
            "max": positions.max(axis=0).tolist(),
        },
    )

    uv_view = add_view(uvs.astype("<f4").tobytes(), ARRAY_BUFFER)
    uv_accessor = add_accessor(uv_view, FLOAT, len(uvs), "VEC2")

    idx_view = add_view(indices.astype(index_dtype).tobytes(), ELEMENT_ARRAY_BUFFER)
    idx_accessor = add_accessor(idx_view, index_type, int(indices.size), "SCALAR")

    primitives = [
        {
            "mode": 4,
            "material": 0,
            "indices": idx_accessor,
            "attributes": {"POSITION": pos_accessor, "TEXCOORD_0": uv_accessor},
        }
    ]
    materials = [
        {
            "name": "main",
            "pbrMetallicRoughness": {
                "baseColorTexture": {"index": 0},
                "metallicFactor": 0.0,
                "roughnessFactor": 0.9,
            },
        }
    ]

    img_view = add_view(texture)

    if cap_indices is not None and len(cap_indices):
        cap_view = add_view(
            cap_indices.astype(index_dtype).tobytes(), ELEMENT_ARRAY_BUFFER
        )
        cap_accessor = add_accessor(
            cap_view, index_type, int(cap_indices.size), "SCALAR"
        )
        primitives.append(
            {
                "mode": 4,
                "material": 1,
                "indices": cap_accessor,
                "attributes": {"POSITION": pos_accessor},
            }
        )
        materials.append(
            {
                "name": "bottom",
                "pbrMetallicRoughness": {
                    "baseColorFactor": CAP_COLOR,
                    "metallicFactor": 0.0,
                    "roughnessFactor": 1.0,
                },
            }
        )

    doc = {
        "asset": {"version": "2.0", "generator": "trud_museum clean_scan.py"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"name": "root", "children": [1]}, {"name": "mesh", "mesh": 0}],
        "meshes": [{"name": "mesh", "primitives": primitives}],
        "materials": materials,
        "textures": [{"source": 0, "sampler": 0}],
        "images": [{"bufferView": img_view, "mimeType": "image/jpeg"}],
        "samplers": [{}],
        "accessors": accessors,
        "bufferViews": views,
        "buffers": [{"byteLength": len(binary)}],
    }

    json_bytes = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    json_bytes += b" " * ((4 - len(json_bytes) % 4) % 4)
    while len(binary) % 4:
        binary.append(0)

    total = 12 + 8 + len(json_bytes) + 8 + len(binary)
    out = bytearray()
    out += struct.pack("<4sII", GLB_MAGIC, 2, total)
    out += struct.pack("<II", len(json_bytes), CHUNK_JSON) + json_bytes
    out += struct.pack("<II", len(binary), CHUNK_BIN) + bytes(binary)
    return bytes(out)


def main() -> None:
    parser = argparse.ArgumentParser(description="Очистка 3D-скана для сайта")
    parser.add_argument("--input", required=True, help="Исходный GLB-файл")
    parser.add_argument("--output", required=True, help="Куда сохранить результат")
    parser.add_argument(
        "--floor-mm",
        type=float,
        default=9.0,
        help="Высота над основанием, до которой удаляется пол (мм)",
    )
    parser.add_argument(
        "--cut-mm",
        type=float,
        default=0.0,
        help="Срезать низ ровной плоскостью и закрыть заглушкой (мм, 0 = выкл.)",
    )
    parser.add_argument(
        "--texture", type=int, default=2048, help="Размер текстуры (px)"
    )
    parser.add_argument(
        "--quality", type=int, default=85, help="Качество JPEG-текстуры"
    )
    args = parser.parse_args()

    input_path = Path(args.input)
    output_path = Path(args.output)

    doc, binary = read_glb(input_path)
    positions, uvs, indices = load_primitive(doc, binary)
    print(f"Исходник: {len(positions)} вершин, {len(indices)} треугольников")

    indices = remove_floor(positions, indices, args.floor_mm / 1000)
    indices, uvs = drop_small_parts(positions, uvs, indices)

    base = positions[:, 1].min()
    cap_indices = None
    if args.cut_mm > 0:
        cut = base + args.cut_mm / 1000
        positions, uvs, indices, cap_indices = slice_bottom(
            positions, uvs, indices, cut
        )
        base = positions[:, 1].min()
        print(f"Срез снизу: {args.cut_mm:.0f} мм, заглушка {len(cap_indices)} треугольников")

    # Центрируем по X/Z и ставим основание на Y = 0.
    low = positions.min(axis=0)
    high = positions.max(axis=0)
    positions[:, 0] -= (low[0] + high[0]) / 2
    positions[:, 2] -= (low[2] + high[2]) / 2
    positions[:, 1] -= low[1]

    texture = downscale_texture(doc, binary, args.texture, args.quality)
    glb = build_glb(positions, uvs, indices, texture, cap_indices)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(glb)

    print(f"Результат: {len(positions)} вершин, {len(indices)} треугольников")
    print(f"Текстура: {len(texture) / 1024:.0f} КБ")
    print(f"Файл: {output_path} ({len(glb) / 1024 / 1024:.1f} МБ)")


if __name__ == "__main__":
    main()
