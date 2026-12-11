# trud_museum
# Музей кабинета трудового обучения

🔗 **[Открыть сайт музея](https://babay555-site.github.io/trud_museum/)**

## QR-коды экспонатов

QR-коды из папки `qr/` ведут на страницы экспонатов опубликованного сайта.
Если адрес сайта изменится, пересоздайте их:

```bash
pip install qrcode
python tools/generate_qr.py --base-url https://babay555-site.github.io/trud_museum/
```

## 3D-модели

На сайте есть тестовая страница 3D-просмотра (`#/3d`). Модели лежат в `models/`,
просмотр работает через [Google model-viewer](https://modelviewer.dev/), файл
библиотеки хранится локально в `assets/vendor/model-viewer.min.js`.

Скан очищается скриптом `tools/clean_scan.py`: удаляется коврик/фон, низ можно
срезать ровной плоскостью, текстура уменьшается, модель центрируется.

```bash
pip install numpy pillow trimesh scipy
python tools/clean_scan.py --input scan.glb --output models/tool.glb \
    --floor-mm 9 --cut-mm 14 --texture 2048
```

Параметры: `--floor-mm` — высота, до которой удаляется горизонтальная подложка;
`--cut-mm` — срез низа с тёмной заглушкой (0 — не срезать); `--texture` и
`--quality` — размер и качество текстуры.

## Устройство инструментов

На страницах экспонатов есть раздел «Устройство инструмента»: векторная схема
с нумерованными деталями и списком пояснений. Схемы хранятся в
`assets/diagrams.js` (объект `window.DIAGRAMS`), стили — в `index.html`
(классы `.device`, `.diagram`, `.dg-*`).

Чтобы добавить схему новому экспонату, добавьте в `window.DIAGRAMS` запись с
ключом-слагом и полями:

```js
slug: {
  svg: `<svg viewBox="0 0 440 240">…</svg>`,   // рисунок с номерами
  parts: [["Название", "пояснение"], …]        // порядок = номера на схеме
}
```

