from __future__ import annotations

import os
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT=Path(__file__).resolve().parents[1]
TEMP=Path(os.environ.get("LOCALAPPDATA",str(Path.home()/"AppData"/"Local")))/"Temp"
OUT=TEMP/"rrsp-day-trader-ai-v0.3.0.zip"
EXCLUDED_DIRS={".git","node_modules","__pycache__",".venv","venv"}

def include(path:Path)->bool:
    rel=path.relative_to(ROOT)
    if any(part in EXCLUDED_DIRS for part in rel.parts):return False
    if path.name==".env":return False
    if path.suffix in {".pyc",".sqlite",".sqlite3",".log"}:return False
    if path.name==OUT.name:return False
    return path.is_file()

files=sorted((p for p in ROOT.rglob("*") if include(p)),key=lambda p:p.as_posix().lower())
with ZipFile(OUT,"w",ZIP_DEFLATED,compresslevel=8) as z:
    for p in files:z.write(p,p.relative_to(ROOT).as_posix())
print(f"PACKAGE={OUT}")
print(f"FILES={len(files)}")
print(f"BYTES={OUT.stat().st_size}")
print(f"INCLUDES_FRONTEND_DIST={any(p.relative_to(ROOT).as_posix().startswith('frontend/dist/') for p in files)}")
print(f"SECRET_FILES={sum(p.name=='.env' for p in files)}")
print(f"DATABASE_FILES={sum(p.suffix in {'.sqlite','.sqlite3'} for p in files)}")
