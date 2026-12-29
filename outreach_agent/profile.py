from __future__ import annotations

import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}


def read_resume(path: str | Path) -> str:
    file_path = Path(path)
    if not file_path.exists():
        return ""
    if file_path.suffix.lower() == ".docx":
        with zipfile.ZipFile(file_path) as archive:
            root = ET.fromstring(archive.read("word/document.xml"))
        lines: list[str] = []
        body = root.find("w:body", NS)
        if body is None:
            return ""
        for element in body:
            tag = element.tag.rsplit("}", 1)[-1]
            if tag == "p":
                text = "".join(node.text or "" for node in element.findall(".//w:t", NS))
                if text.strip():
                    lines.append(text.strip())
            elif tag == "tbl":
                for row in element.findall(".//w:tr", NS):
                    cells = []
                    for cell in row.findall("./w:tc", NS):
                        cells.append(" ".join(node.text or "" for node in cell.findall(".//w:t", NS)))
                    lines.append(" | ".join(cells))
        return "\n".join(lines)
    return file_path.read_text(encoding="utf-8", errors="replace")


def guess_name(text: str) -> str:
    if not text.strip():
        return ""
    first_cell = text.strip().splitlines()[0].split("|", 1)[0].strip()
    match = re.match(r"([A-Z][A-Za-z.'-]*(?:\s+[A-Z][A-Za-z.'-]*){1,3})\b", first_cell)
    return " ".join(match.group(1).split()) if match else ""
