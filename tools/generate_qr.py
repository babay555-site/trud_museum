#!/usr/bin/env python3
"""Генерация QR-кодов для страниц экспонатов музея.

По умолчанию коды ведут на опубликованный сайт GitHub Pages.
Если адрес сайта изменится, перегенерируйте коды:

    python tools/generate_qr.py --base-url https://example.com/museum/

Требуется библиотека qrcode:

    pip install qrcode
"""
from __future__ import annotations

import argparse
from pathlib import Path

import qrcode
import qrcode.image.svg

TOOLS = ("sherkhebel", "polufuganok", "rubanok-dvoynoy")
DEFAULT_BASE_URL = "https://babay555-site.github.io/trud_museum/"


def main() -> None:
    parser = argparse.ArgumentParser(description="Генерация QR-кодов экспонатов")
    parser.add_argument(
        "--base-url",
        default=DEFAULT_BASE_URL,
        help="Адрес сайта музея (по умолчанию опубликованная версия)",
    )
    parser.add_argument(
        "--output",
        default="qr",
        help="Папка для SVG-файлов (по умолчанию qr)",
    )
    args = parser.parse_args()

    base_url = args.base_url.rstrip("/") + "/"
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)

    for slug in TOOLS:
        url = f"{base_url}#/tools/{slug}"
        image = qrcode.make(
            url,
            image_factory=qrcode.image.svg.SvgPathImage,
            box_size=1,
            border=4,
        )
        path = output / f"{slug}.svg"
        image.save(path)
        print(f"{path} -> {url}")


if __name__ == "__main__":
    main()
