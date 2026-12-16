# Optional standard-stroke reference data

The calligraphy engine can use per-character standard-stroke data
(`<character>.json` with `strokes` and `medians`) to give the prompt model a
stroke-count/reference hint. This data is optional: without it the engine logs a
warning and continues with a reduced prompt.

Large character datasets are intentionally kept out of Git. If you need this
mode, copy the project's licensed `hanzi_data` directory here on the board
(for example `/opt/writeapi/engine/hanzi_data/`) and check the dataset's licence
before redistribution. Do not commit API keys or credential files from the
engine directory.
