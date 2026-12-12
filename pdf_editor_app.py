"""
================================================================================
APLICACIÓN WEB PARA EDICIÓN Y AUTOMATIZACIÓN DE DOCUMENTOS PDF
================================================================================
Stack Tecnológico:
  - Backend: FastAPI + Uvicorn
  - Motor PDF: PyMuPDF (fitz)
  - Frontend: HTML5 + Tailwind CSS + JavaScript (autocontenido en un solo archivo)

Funcionalidades Principales:
  1. Carga y análisis vectorial de PDFs extrayendo líneas de texto y coordenadas exactas.
  2. Edición no destructiva: reemplazo limpio de texto protegiendo códigos QR y bordes.
  3. Inserción libre de nuevos campos (ideal para llenar Guía, Paquetería, Flete, etc.).
  4. Automatización logística: detección automática de contadores de cajas (ej. "1 DE 4")
     y generación de PDF multipágina en serie ("1 DE N" ... "N DE N").
  5. Vista previa de alta definición, exportación de recetas JSON, descarga e impresión
     directa 1:1 desde el navegador.
  6. Endpoint REST stateless (/api/automate/edit) para integración con scripts o ERPs.

Instalación rápida:
  pip install fastapi uvicorn pymupdf python-multipart

Ejecución:
  python pdf_editor_app.py
  Luego abrir: http://localhost:8000
================================================================================
"""

from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any, Dict, List, Literal, Optional, Tuple

import fitz  # PyMuPDF
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

# ==============================================================================
# CONFIGURACIÓN GLOBAL Y ALMACÉN DE SESIONES EN MEMORIA
# ==============================================================================

MAX_FILE_SIZE_BYTES = 25 * 1024 * 1024  # Límite de 25 MB por archivo PDF
SESSION_TTL_SECONDS = 2 * 60 * 60       # Expiración de sesión tras 2 horas

# Mapeo seguro de fuentes Base-14 integradas en PyMuPDF (compatibles con acentos y ñ)
ALLOWED_FONTS = {
    "helv": "Helvetica Regular",
    "hebo": "Helvetica Negrita",
    "heit": "Helvetica Cursiva",
    "cour": "Courier Monoespaciada",
    "cobo": "Courier Negrita",
    "tiro": "Times Roman",
    "tibo": "Times Negrita",
}

# Patrón regex para detectar contadores de cajas logísticos como "1 DE 4", "01 DE 10", etc.
BOX_COUNTER_REGEX = re.compile(r"\b(\d+)\s+(DE|de|De|/)\s+(\d+)\b")

# Almacenamiento en memoria por sesión:
# { session_id: { filename, original_bytes, current_bytes, edits, batch_config, created_at } }
SESSIONS: Dict[str, Dict[str, Any]] = {}

app = FastAPI(
    title="PDF Studio Pro - Editor y Automatizador de PDFs",
    description="Aplicación web en Python para editar PDFs operativos, generar series de cajas e imprimir.",
    version="1.0.0",
)


# ==============================================================================
# MODELOS DE DATOS (PYDANTIC)
# ==============================================================================

class EditOperation(BaseModel):
    """Representa una operación de edición (reemplazo, reemplazo global o inserción de texto) sobre el PDF."""
    id: str = Field(default_factory=lambda: str(uuid.uuid4())[:8])
    type: Literal["replace", "add", "replace_all"] = "replace"
    page: int = Field(default=0, ge=0, description="Índice de página (comenzando en 0)")
    bbox: List[float] = Field(
        default_factory=lambda: [0.0, 0.0, 0.0, 0.0],
        min_length=4,
        max_length=4,
        description="[x0, y0, x1, y1] en puntos PDF",
    )
    original_text: str = ""
    new_text: str = ""
    font_size: float = Field(default=10.0, ge=4.0, le=96.0)
    font_family: str = "helv"
    color: str = "#000000"
    offset_x: float = 0.0
    offset_y: float = 0.0
    white_bg: bool = False
    apply_all_pages: bool = False
    match_case: bool = False
    flexible_spaces: bool = True
    use_original_style: bool = True


class ApplyEditsRequest(BaseModel):
    """Solicitud para aplicar una lista completa de ediciones sobre el PDF original de la sesión."""
    edits: List[EditOperation] = Field(default_factory=list)


class BatchBoxesRequest(BaseModel):
    """Solicitud para generar automáticamente etiquetas en serie (ej. 1 DE 4 hasta 4 DE 4)."""
    page: int = Field(default=0, ge=0)
    bbox: Optional[List[float]] = None
    start_box: int = Field(default=1, ge=1)
    total_boxes: int = Field(default=4, ge=1, le=200)
    template: str = Field(default="{current} DE {total}")
    font_size: float = Field(default=11.0, ge=4.0, le=96.0)
    font_family: str = "hebo"
    color: str = "#000000"
    offset_x: float = 0.0
    offset_y: float = 0.0
    white_bg: bool = False


# ==============================================================================
# FUNCIONES AUXILIARES Y MOTOR DE PROCESAMIENTO PDF (PyMuPDF)
# ==============================================================================

def cleanup_expired_sessions() -> None:
    """Elimina sesiones inactivas que superan el tiempo límite para liberar RAM."""
    now = time.time()
    expired_keys = [
        sid for sid, data in SESSIONS.items()
        if (now - data.get("created_at", now)) > SESSION_TTL_SECONDS
    ]
    for sid in expired_keys:
        SESSIONS.pop(sid, None)


def get_session_or_404(session_id: str) -> Dict[str, Any]:
    """Recupera una sesión activa o lanza un error HTTP 404 si expiró o no existe."""
    cleanup_expired_sessions()
    session = SESSIONS.get(session_id)
    if not session:
        raise HTTPException(
            status_code=404,
            detail="La sesión no existe o ha expirado. Por favor, vuelve a subir el documento PDF."
        )
    session["created_at"] = time.time()
    return session


def hex_to_rgb_float(hex_color: str) -> Tuple[float, float, float]:
    """Convierte un color hexadecimal (#RRGGBB) a tupla RGB en escala 0.0 a 1.0 para PyMuPDF."""
    cleaned = (hex_color or "#000000").strip().lstrip("#")
    if len(cleaned) != 6:
        return (0.0, 0.0, 0.0)
    try:
        r = int(cleaned[0:2], 16) / 255.0
        g = int(cleaned[2:4], 16) / 255.0
        b = int(cleaned[4:6], 16) / 255.0
        return (r, g, b)
    except ValueError:
        return (0.0, 0.0, 0.0)


def int_color_to_hex(color_int: int) -> str:
    """Convierte el color entero sRGB que reporta PyMuPDF a formato #RRGGBB."""
    try:
        return f"#{color_int & 0xFFFFFF:06x}"
    except Exception:
        return "#000000"


def apply_redactions_safely(page: fitz.Page) -> None:
    """
    Aplica las anotaciones de redacción borrando SOLO texto.
    Protege explícitamente imágenes (como códigos QR) y gráficos vectoriales (bordes/tablas).
    """
    try:
        page.apply_redactions(
            images=fitz.PDF_REDACT_IMAGE_NONE,
            graphics=fitz.PDF_REDACT_LINE_ART_NONE,
        )
    except TypeError:
        # Respaldo para versiones anteriores de PyMuPDF sin parámetro graphics
        try:
            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE)
        except Exception:
            page.apply_redactions()


def build_flexible_search_regex(
    query: str,
    match_case: bool = False,
    flexible_spaces: bool = True,
) -> re.Pattern:
    """
    Construye una expresión regular para buscar texto en todas las páginas.
    Si `flexible_spaces` es True, tolera espacios múltiples y espacios opcionales alrededor
    de '/' (ej. '3-301-500002870 / 5' coincide con '3-301-500002870/5').
    """
    cleaned = query.strip()
    if not flexible_spaces:
        pattern_str = re.escape(cleaned)
    else:
        slash_parts = re.split(r"\s*/\s*", cleaned)
        escaped_parts = []
        for part in slash_parts:
            tokens = [tok for tok in re.split(r"\s+", part.strip()) if tok]
            escaped_parts.append(r"\s+".join(re.escape(tok) for tok in tokens))
        pattern_str = r"\s*/\s*".join(escaped_parts)

    flags = 0 if match_case else re.IGNORECASE
    return re.compile(pattern_str, flags)


def extract_lines_from_page(page: fitz.Page) -> List[Dict[str, Any]]:
    """Extrae las líneas de texto y sus propiedades tipográficas desde una página PyMuPDF."""
    text_dict = page.get_text("dict")
    lines_out: List[Dict[str, Any]] = []

    for block in text_dict.get("blocks", []):
        if block.get("type") != 0:
            continue

        for line in block.get("lines", []):
            spans = line.get("spans", [])
            if not spans:
                continue

            full_text = "".join(span.get("text", "") for span in spans).strip()
            if not full_text:
                continue

            ref_span = next((s for s in spans if s.get("text", "").strip()), spans[0])
            font_size = round(float(ref_span.get("size", 10.0)), 1)
            font_name = str(ref_span.get("font", "")).lower()
            flags = int(ref_span.get("flags", 0))
            is_bold = bool((flags & 16) or ("bold" in font_name) or ("black" in font_name))
            is_mono = bool(("cour" in font_name) or ("mono" in font_name))
            color_hex = int_color_to_hex(int(ref_span.get("color", 0)))

            if is_mono:
                recommended_font = "cobo" if is_bold else "cour"
            else:
                recommended_font = "hebo" if is_bold else "helv"

            bbox = [round(float(v), 2) for v in line.get("bbox", [0, 0, 0, 0])]
            lines_out.append({
                "text": full_text,
                "bbox": bbox,
                "font_size": max(4.0, min(font_size, 72.0)),
                "is_bold": is_bold,
                "font_family": recommended_font,
                "color": color_hex,
            })

    return lines_out


def extract_page_metadata(pdf_bytes: bytes, page_num: int) -> Dict[str, Any]:
    """
    Extrae las dimensiones de la página, cada línea de texto editable con sus coordenadas exactas
    y detecta patrones logísticos automáticos (como '1 DE 4').
    """
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        if page_num < 0 or page_num >= len(doc):
            raise HTTPException(status_code=400, detail=f"Página {page_num} fuera de rango.")

        page = doc[page_num]
        rect = page.rect
        extracted_lines = extract_lines_from_page(page)

        items: List[Dict[str, Any]] = []
        detected_box_field: Optional[Dict[str, Any]] = None

        for item_index, line in enumerate(extracted_lines):
            item = {
                "id": f"p{page_num}_l{item_index}",
                "text": line["text"],
                "bbox": line["bbox"],
                "font_size": line["font_size"],
                "is_bold": line["is_bold"],
                "font_family": line["font_family"],
                "color": line["color"],
            }
            items.append(item)

            if detected_box_field is None:
                match = BOX_COUNTER_REGEX.search(line["text"])
                if match:
                    detected_box_field = {
                        "id": item["id"],
                        "text": item["text"],
                        "bbox": item["bbox"],
                        "font_size": item["font_size"],
                        "font_family": item["font_family"],
                        "color": item["color"],
                        "current_box": int(match.group(1)),
                        "separator": match.group(2),
                        "total_boxes": int(match.group(3)),
                    }

        return {
            "page_count": len(doc),
            "page_num": page_num,
            "width": round(float(rect.width), 2),
            "height": round(float(rect.height), 2),
            "items": items,
            "detected_box_field": detected_box_field,
        }
    finally:
        doc.close()


def insert_multiline_text(
    page: fitz.Page,
    x: float,
    baseline_y: float,
    text: str,
    font_family: str,
    font_size: float,
    color_rgb: Tuple[float, float, float],
) -> None:
    """Inserta texto (de una o varias líneas) en las coordenadas exactas usando fuentes Base-14."""
    safe_font = font_family if font_family in ALLOWED_FONTS else "helv"
    lines = text.splitlines() or [""]
    line_height = font_size * 1.2

    for idx, line_text in enumerate(lines):
        if not line_text:
            continue
        point = fitz.Point(x, baseline_y + (idx * line_height))
        page.insert_text(
            point,
            line_text,
            fontsize=font_size,
            fontname=safe_font,
            color=color_rgb,
        )


def apply_edits_to_pdf_bytes_with_stats(
    original_bytes: bytes,
    edits: List[EditOperation],
) -> Tuple[bytes, Dict[str, Any]]:
    """
    Aplica de forma no destructiva todas las ediciones sobre una copia del PDF original,
    incluyendo reemplazos globales ('replace_all') y ediciones marcadas con `apply_all_pages`.
    Devuelve los bytes del PDF actualizado junto con estadísticas de coincidencias por regla.
    """
    doc = fitz.open(stream=original_bytes, filetype="pdf")
    per_edit_matches: Dict[str, int] = {edit.id: 0 for edit in edits}
    pages_affected: set[int] = set()

    try:
        total_pages = len(doc)

        for page_num in range(total_pages):
            page = doc[page_num]
            cached_lines: Optional[List[Dict[str, Any]]] = None
            page_ops: List[Dict[str, Any]] = []

            for edit in edits:
                if edit.type == "replace":
                    if edit.page == page_num:
                        page_ops.append({
                            "kind": "replace",
                            "bbox": edit.bbox,
                            "text": edit.new_text,
                            "font_family": edit.font_family,
                            "font_size": edit.font_size,
                            "color_rgb": hex_to_rgb_float(edit.color),
                            "offset_x": edit.offset_x,
                            "offset_y": edit.offset_y,
                            "white_bg": edit.white_bg,
                        })
                        per_edit_matches[edit.id] = per_edit_matches.get(edit.id, 0) + 1
                    elif edit.apply_all_pages and edit.original_text.strip():
                        if cached_lines is None:
                            cached_lines = extract_lines_from_page(page)
                        pattern = build_flexible_search_regex(
                            edit.original_text,
                            match_case=edit.match_case,
                            flexible_spaces=edit.flexible_spaces,
                        )
                        for line in cached_lines:
                            if pattern.search(line["text"]):
                                replaced_text = pattern.sub(lambda _: edit.new_text, line["text"])
                                if not edit.new_text:
                                    replaced_text = re.sub(r"\s{2,}", " ", replaced_text).strip()
                                page_ops.append({
                                    "kind": "replace",
                                    "bbox": line["bbox"],
                                    "text": replaced_text,
                                    "font_family": edit.font_family,
                                    "font_size": edit.font_size,
                                    "color_rgb": hex_to_rgb_float(edit.color),
                                    "offset_x": edit.offset_x,
                                    "offset_y": edit.offset_y,
                                    "white_bg": edit.white_bg,
                                })
                                per_edit_matches[edit.id] = per_edit_matches.get(edit.id, 0) + 1

                elif edit.type == "replace_all" and edit.original_text.strip():
                    if cached_lines is None:
                        cached_lines = extract_lines_from_page(page)
                    pattern = build_flexible_search_regex(
                        edit.original_text,
                        match_case=edit.match_case,
                        flexible_spaces=edit.flexible_spaces,
                    )
                    for line in cached_lines:
                        if pattern.search(line["text"]):
                            replaced_text = pattern.sub(lambda _: edit.new_text, line["text"])
                            if not edit.new_text:
                                replaced_text = re.sub(r"\s{2,}", " ", replaced_text).strip()

                            if edit.use_original_style:
                                font_family = line["font_family"]
                                font_size = line["font_size"]
                                color_rgb = hex_to_rgb_float(line["color"])
                            else:
                                font_family = edit.font_family
                                font_size = edit.font_size
                                color_rgb = hex_to_rgb_float(edit.color)

                            page_ops.append({
                                "kind": "replace",
                                "bbox": line["bbox"],
                                "text": replaced_text,
                                "font_family": font_family,
                                "font_size": font_size,
                                "color_rgb": color_rgb,
                                "offset_x": edit.offset_x,
                                "offset_y": edit.offset_y,
                                "white_bg": edit.white_bg,
                            })
                            per_edit_matches[edit.id] = per_edit_matches.get(edit.id, 0) + 1

                elif edit.type == "add":
                    if edit.page == page_num or edit.apply_all_pages:
                        page_ops.append({
                            "kind": "add",
                            "bbox": edit.bbox,
                            "text": edit.new_text,
                            "font_family": edit.font_family,
                            "font_size": edit.font_size,
                            "color_rgb": hex_to_rgb_float(edit.color),
                            "offset_x": edit.offset_x,
                            "offset_y": edit.offset_y,
                            "white_bg": edit.white_bg,
                        })
                        per_edit_matches[edit.id] = per_edit_matches.get(edit.id, 0) + 1

            if not page_ops:
                continue

            pages_affected.add(page_num)

            # Fase 1: Registrar todas las redacciones (borrado limpio de texto original)
            has_redactions = False
            for op in page_ops:
                if op["kind"] == "replace":
                    x0, y0, x1, y1 = op["bbox"]
                    redact_rect = fitz.Rect(x0 - 0.5, y0 - 0.5, x1 + 0.5, y1 + 0.5)
                    fill_value: Any = (1, 1, 1) if op["white_bg"] else False
                    page.add_redact_annot(redact_rect, fill=fill_value)
                    has_redactions = True

            if has_redactions:
                apply_redactions_safely(page)

            # Fase 2: Insertar texto de reemplazo y texto libre agregado
            for op in page_ops:
                x0, y0, x1, y1 = op["bbox"]
                text = op["text"]
                font_size = op["font_size"]
                offset_x = op["offset_x"]
                offset_y = op["offset_y"]

                if op["kind"] == "add" and op["white_bg"] and text.strip():
                    text_lines = text.splitlines()
                    est_width = max(len(ln) for ln in text_lines) * (font_size * 0.58) + 6
                    est_height = len(text_lines) * (font_size * 1.2) + 4
                    bg_rect = fitz.Rect(
                        x0 + offset_x - 2,
                        y0 + offset_y - 2,
                        x0 + offset_x + est_width,
                        y0 + offset_y + est_height,
                    )
                    page.draw_rect(bg_rect, color=None, fill=(1, 1, 1))

                if not text:
                    continue

                if op["kind"] == "replace":
                    x_pos = x0 + offset_x
                    baseline_y = y1 - (font_size * 0.18) + offset_y
                else:
                    x_pos = x0 + offset_x
                    baseline_y = y0 + (font_size * 0.85) + offset_y

                insert_multiline_text(
                    page=page,
                    x=x_pos,
                    baseline_y=baseline_y,
                    text=text,
                    font_family=op["font_family"],
                    font_size=font_size,
                    color_rgb=op["color_rgb"],
                )

        stats = {
            "total_matches": sum(per_edit_matches.values()),
            "pages_affected": len(pages_affected),
            "per_edit_matches": per_edit_matches,
        }
        return doc.tobytes(garbage=3, deflate=True), stats
    finally:
        doc.close()


def apply_edits_to_pdf_bytes(original_bytes: bytes, edits: List[EditOperation]) -> bytes:
    """Aplica todas las ediciones sobre el PDF original y devuelve únicamente los bytes resultantes."""
    updated_bytes, _ = apply_edits_to_pdf_bytes_with_stats(original_bytes, edits)
    return updated_bytes


def generate_batch_boxes_pdf(base_pdf_bytes: bytes, req: BatchBoxesRequest) -> bytes:
    """
    Clona la página especificada en un PDF multipágina generando automáticamente
    las etiquetas desde `start_box` hasta `total_boxes` (ej. '1 DE 4', '2 DE 4', ...).
    """
    src_doc = fitz.open(stream=base_pdf_bytes, filetype="pdf")
    out_doc = fitz.open()

    try:
        if req.page < 0 or req.page >= len(src_doc):
            raise HTTPException(status_code=400, detail="Página base inválida para generar la serie.")

        # Determinar bounding box del contador de cajas si no se envió explícitamente
        target_bbox = req.bbox
        font_size = req.font_size
        font_family = req.font_family
        color_hex = req.color

        if not target_bbox:
            meta = extract_page_metadata(base_pdf_bytes, req.page)
            detected = meta.get("detected_box_field")
            if not detected:
                raise HTTPException(
                    status_code=400,
                    detail="No se detectó automáticamente un campo tipo '1 DE 4'. Selecciona un texto en el documento primero."
                )
            target_bbox = detected["bbox"]
            font_size = req.font_size or detected["font_size"]
            font_family = req.font_family or detected["font_family"]
            color_hex = req.color or detected["color"]

        color_rgb = hex_to_rgb_float(color_hex)
        x0, y0, x1, y1 = target_bbox

        if req.start_box > req.total_boxes:
            raise HTTPException(status_code=400, detail="La caja inicial no puede ser mayor al total de cajas.")

        for box_num in range(req.start_box, req.total_boxes + 1):
            # Copiar la página base editada hacia el documento multipágina de salida
            out_doc.insert_pdf(src_doc, from_page=req.page, to_page=req.page)
            new_page = out_doc[-1]

            # Borrar el número de caja anterior sin afectar líneas ni QR
            redact_rect = fitz.Rect(x0 - 0.5, y0 - 0.5, x1 + 0.5, y1 + 0.5)
            fill_value: Any = (1, 1, 1) if req.white_bg else False
            new_page.add_redact_annot(redact_rect, fill=fill_value)
            apply_redactions_safely(new_page)

            # Formatear etiqueta (ej. "2 DE 4")
            try:
                label_text = req.template.format(current=box_num, total=req.total_boxes)
            except Exception:
                label_text = f"{box_num} DE {req.total_boxes}"

            x_pos = x0 + req.offset_x
            baseline_y = y1 - (font_size * 0.18) + req.offset_y

            insert_multiline_text(
                page=new_page,
                x=x_pos,
                baseline_y=baseline_y,
                text=label_text,
                font_family=font_family,
                font_size=font_size,
                color_rgb=color_rgb,
            )

        return out_doc.tobytes(garbage=3, deflate=True)
    finally:
        src_doc.close()
        out_doc.close()


# ==============================================================================
# ENDPOINTS DE LA API REST
# ==============================================================================

@app.post("/api/upload")
async def upload_pdf(file: UploadFile = File(...)) -> JSONResponse:
    """Recibe un archivo PDF, valida su integridad y crea una sesión interactiva."""
    cleanup_expired_sessions()

    filename = file.filename or "documento.pdf"
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Solo se permiten archivos con extensión .pdf.")

    pdf_bytes = await file.read()
    if not pdf_bytes:
        raise HTTPException(status_code=400, detail="El archivo está vacío.")
    if len(pdf_bytes) > MAX_FILE_SIZE_BYTES:
        raise HTTPException(status_code=413, detail="El archivo supera el límite máximo de 25 MB.")
    if not pdf_bytes.startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail="El archivo no parece ser un documento PDF válido.")

    try:
        meta = extract_page_metadata(pdf_bytes, 0)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"No fue posible leer el PDF: {exc}")

    session_id = str(uuid.uuid4())
    SESSIONS[session_id] = {
        "filename": filename,
        "original_bytes": pdf_bytes,
        "current_bytes": pdf_bytes,
        "edits": [],
        "is_batch_generated": False,
        "batch_config": None,
        "created_at": time.time(),
    }

    return JSONResponse({
        "session_id": session_id,
        "filename": filename,
        "page_count": meta["page_count"],
        "initial_page": meta,
    })


@app.get("/api/session/{session_id}/page/{page_num}/data")
async def get_page_data(session_id: str, page_num: int) -> JSONResponse:
    """Devuelve las líneas de texto originales editables y dimensiones de la página solicitada."""
    session = get_session_or_404(session_id)
    # Extraemos coordenadas desde el documento original si no es un lote multipágina,
    # o desde el documento actual si ya se generó una serie de múltiples páginas.
    source_bytes = session["current_bytes"] if session.get("is_batch_generated") else session["original_bytes"]
    meta = extract_page_metadata(source_bytes, page_num)
    return JSONResponse(meta)


@app.get("/api/session/{session_id}/page/{page_num}/image")
async def get_page_image(
    session_id: str,
    page_num: int,
    dpi: int = Query(default=160, ge=72, le=300),
) -> Response:
    """Renderiza la página actual (con ediciones aplicadas) como imagen PNG nítida."""
    session = get_session_or_404(session_id)
    doc = fitz.open(stream=session["current_bytes"], filetype="pdf")
    try:
        if page_num < 0 or page_num >= len(doc):
            raise HTTPException(status_code=400, detail="Página fuera de rango.")
        page = doc[page_num]
        pixmap = page.get_pixmap(dpi=dpi, alpha=False)
        return Response(
            content=pixmap.tobytes("png"),
            media_type="image/png",
            headers={"Cache-Control": "no-store, max-age=0"},
        )
    finally:
        doc.close()


@app.post("/api/session/{session_id}/apply")
async def apply_session_edits(session_id: str, payload: ApplyEditsRequest) -> JSONResponse:
    """Aplica todas las ediciones desde cero sobre el PDF original (edición no destructiva)."""
    session = get_session_or_404(session_id)
    try:
        updated_bytes, stats = apply_edits_to_pdf_bytes_with_stats(session["original_bytes"], payload.edits)
        session["edits"] = [edit.model_dump() for edit in payload.edits]

        # Si el usuario ya había generado una serie multipágina de cajas, la conservamos aplicando los cambios
        if session.get("is_batch_generated") and session.get("batch_config"):
            batch_req = BatchBoxesRequest(**session["batch_config"])
            updated_bytes = generate_batch_boxes_pdf(updated_bytes, batch_req)

        session["current_bytes"] = updated_bytes

        doc = fitz.open(stream=updated_bytes, filetype="pdf")
        page_count = len(doc)
        doc.close()

        return JSONResponse({
            "status": "ok",
            "applied_count": len(payload.edits),
            "page_count": page_count,
            "total_matches": stats["total_matches"],
            "pages_affected": stats["pages_affected"],
            "per_edit_matches": stats["per_edit_matches"],
        })
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error al procesar el PDF: {exc}")


@app.post("/api/session/{session_id}/batch-boxes")
async def generate_session_batch_boxes(session_id: str, payload: BatchBoxesRequest) -> JSONResponse:
    """Genera un documento multipágina con numeración automática de cajas conservando ediciones previas."""
    session = get_session_or_404(session_id)
    try:
        # Primero reconstruimos el PDF con las ediciones individuales acumuladas
        existing_edits = [EditOperation(**e) for e in session.get("edits", [])]
        base_bytes = apply_edits_to_pdf_bytes(session["original_bytes"], existing_edits)

        # Luego generamos la serie de etiquetas de cajas
        batch_bytes = generate_batch_boxes_pdf(base_bytes, payload)
        session["current_bytes"] = batch_bytes
        session["is_batch_generated"] = True
        session["batch_config"] = payload.model_dump()

        doc = fitz.open(stream=batch_bytes, filetype="pdf")
        page_count = len(doc)
        doc.close()

        return JSONResponse({
            "status": "ok",
            "page_count": page_count,
            "message": f"Serie generada correctamente: {page_count} etiquetas listas para imprimir.",
        })
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Error al generar la serie de cajas: {exc}")


@app.post("/api/session/{session_id}/reset")
async def reset_session(session_id: str) -> JSONResponse:
    """Restaura el documento exactamente a su estado original sin ediciones."""
    session = get_session_or_404(session_id)
    session["current_bytes"] = session["original_bytes"]
    session["edits"] = []
    session["is_batch_generated"] = False
    session["batch_config"] = None
    meta = extract_page_metadata(session["original_bytes"], 0)
    return JSONResponse({"status": "ok", "page_count": meta["page_count"], "initial_page": meta})


@app.get("/api/session/{session_id}/pdf")
async def get_session_pdf(
    session_id: str,
    download: int = Query(default=0),
) -> Response:
    """Devuelve el PDF modificado para impresión en línea o descarga directa."""
    session = get_session_or_404(session_id)
    safe_name = re.sub(r"[^A-Za-z0-9._ -]", "_", session["filename"])
    out_filename = f"EDITADO_{safe_name}"
    disposition = "attachment" if download == 1 else "inline"

    return Response(
        content=session["current_bytes"],
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'{disposition}; filename="{out_filename}"',
            "Cache-Control": "no-store, max-age=0",
        },
    )


@app.post("/api/automate/edit")
async def automate_pdf_edit(
    file: UploadFile = File(...),
    edits_json: str = Form(default="[]"),
    batch_total_boxes: Optional[int] = Form(default=None),
) -> Response:
    """
    Endpoint REST sin estado (Headless) para automatización externa desde scripts,
    ERP (SAP), Watchfolders o flujos de integración (n8n/Zapier).
    """
    pdf_bytes = await file.read()
    if not pdf_bytes.startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail="Archivo PDF inválido.")

    try:
        raw_edits = json.loads(edits_json)
        edits = [EditOperation(**item) for item in raw_edits]
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"JSON de ediciones inválido: {exc}")

    result_bytes = apply_edits_to_pdf_bytes(pdf_bytes, edits)

    if batch_total_boxes and batch_total_boxes >= 1:
        batch_req = BatchBoxesRequest(page=0, start_box=1, total_boxes=batch_total_boxes)
        result_bytes = generate_batch_boxes_pdf(result_bytes, batch_req)

    return Response(
        content=result_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="automatizado.pdf"'},
    )


# ==============================================================================
# INTERFAZ WEB INTERACTIVA (HTML5 + TAILWIND CSS + JS VANILLA)
# ==============================================================================

FRONTEND_HTML = r"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>PDF Studio Pro | Editor y Automatizador de PDFs</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <style>
    /* Estilos de capa interactiva sobre el lienzo del PDF */
    .pdf-box-overlay {
      position: absolute;
      border: 1px dashed rgba(79, 70, 229, 0.35);
      background-color: rgba(99, 102, 241, 0.04);
      cursor: pointer;
      transition: all 0.12s ease;
      border-radius: 2px;
    }
    .pdf-box-overlay:hover {
      border-color: rgba(79, 70, 229, 0.95);
      background-color: rgba(79, 70, 229, 0.14);
      z-index: 20;
    }
    .pdf-box-overlay.is-selected {
      border: 2px solid #4f46e5;
      background-color: rgba(79, 70, 229, 0.18);
      box-shadow: 0 0 0 3px rgba(79, 70, 229, 0.22);
      z-index: 30;
    }
    .pdf-box-overlay.is-edited {
      border: 1.5px solid #059669;
      background-color: rgba(16, 185, 129, 0.12);
    }
    .pdf-box-overlay.is-added {
      border: 1.5px dashed #d97706;
      background-color: rgba(245, 158, 11, 0.16);
    }
    .canvas-add-mode {
      cursor: crosshair !important;
    }
    /* Scrollbar limpio para paneles */
    ::-webkit-scrollbar { width: 8px; height: 8px; }
    ::-webkit-scrollbar-track { background: #f1f5f9; }
    ::-webkit-scrollbar-thumb { background: #cbd5e1; border-radius: 4px; }
    ::-webkit-scrollbar-thumb:hover { background: #94a3b8; }
  </style>
</head>
<body class="bg-slate-100 text-slate-800 h-screen flex flex-col overflow-hidden select-none">

  <!-- BARRA SUPERIOR DE NAVEGACIÓN Y ACCIONES -->
  <header class="bg-slate-900 text-white px-4 py-2.5 flex items-center justify-between shadow-md z-40 shrink-0">
    <div class="flex items-center gap-3">
      <div class="w-9 h-9 rounded-lg bg-indigo-600 flex items-center justify-center shadow-inner">
        <svg class="w-5 h-5 text-white" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24">
          <path stroke-linecap="round" stroke-linejoin="round" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
        </svg>
      </div>
      <div>
        <h1 class="text-sm font-bold tracking-wide flex items-center gap-2">
          PDF Studio Pro
          <span class="text-[10px] uppercase font-semibold bg-indigo-500/30 text-indigo-200 px-2 py-0.5 rounded-full border border-indigo-400/30">Python + PyMuPDF</span>
        </h1>
        <p id="doc-filename" class="text-xs text-slate-400 truncate max-w-xs sm:max-w-md">Sin documento cargado</p>
      </div>
    </div>

    <!-- Controles principales (visibles cuando hay un documento activo) -->
    <div id="top-actions" class="hidden flex items-center gap-2 flex-wrap">
      <button id="btn-mode-select" onclick="setInteractionMode('select')"
        class="px-3 py-1.5 rounded-lg text-xs font-medium bg-indigo-600 text-white hover:bg-indigo-500 transition flex items-center gap-1.5 shadow-sm">
        <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" d="M15 15l-2 5L9 9l11 4-5 2zm0 0l5 5"/></svg>
        Editar Texto
      </button>
      <button id="btn-mode-add" onclick="setInteractionMode('add')"
        class="px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-800 text-slate-200 hover:bg-slate-700 border border-slate-700 transition flex items-center gap-1.5">
        <svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" d="M12 4v16m8-8H4"/></svg>
        Agregar Texto
      </button>

      <div class="h-5 w-px bg-slate-700 mx-1"></div>

      <button onclick="openUploadDialog()"
        class="px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-800 text-slate-200 hover:bg-slate-700 border border-slate-700 transition">
        Cambiar PDF
      </button>
      <button onclick="printCurrentPdf()"
        class="px-3.5 py-1.5 rounded-lg text-xs font-semibold bg-emerald-600 text-white hover:bg-emerald-500 transition flex items-center gap-1.5 shadow-sm">
        <svg class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" d="M17 17h2a2 2 0 002-2v-4a2 2 0 00-2-2H5a2 2 0 00-2 2v4a2 2 0 002 2h2m2 4h6a2 2 0 002-2v-4a2 2 0 00-2-2H9a2 2 0 00-2 2v4a2 2 0 002 2zm8-12V5a2 2 0 00-2-2H9a2 2 0 00-2 2v4h10z"/></svg>
        Imprimir PDF
      </button>
      <button onclick="downloadCurrentPdf()"
        class="px-3.5 py-1.5 rounded-lg text-xs font-semibold bg-sky-600 text-white hover:bg-sky-500 transition flex items-center gap-1.5 shadow-sm">
        <svg class="w-4 h-4" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4"/></svg>
        Descargar
      </button>
    </div>
  </header>

  <!-- CONTENIDO PRINCIPAL -->
  <main class="flex-1 flex overflow-hidden">

    <!-- PANEL IZQUIERDO: ZONA DE CARGA O LIENZO VISUAL DEL PDF -->
    <section class="flex-1 flex flex-col bg-slate-200/80 overflow-hidden relative">

      <!-- Barra de herramientas del visor -->
      <div id="viewer-toolbar" class="hidden bg-white border-b border-slate-200 px-4 py-2 flex items-center justify-between text-xs shrink-0">
        <div class="flex items-center gap-2">
          <button onclick="changePage(-1)" class="px-2 py-1 rounded border border-slate-300 hover:bg-slate-100 font-medium">&larr;</button>
          <span class="font-medium text-slate-700">Página <span id="lbl-current-page">1</span> de <span id="lbl-total-pages">1</span></span>
          <button onclick="changePage(1)" class="px-2 py-1 rounded border border-slate-300 hover:bg-slate-100 font-medium">&rarr;</button>
        </div>

        <div class="flex items-center gap-3">
          <label class="flex items-center gap-1.5 cursor-pointer text-slate-600">
            <input id="chk-show-overlays" type="checkbox" checked onchange="renderOverlays()" class="rounded text-indigo-600 focus:ring-indigo-500" />
            Mostrar áreas editables
          </label>
          <div class="flex items-center gap-1 border-l border-slate-200 pl-3">
            <button onclick="adjustZoom(-15)" class="w-6 h-6 rounded border border-slate-300 hover:bg-slate-100 font-bold">-</button>
            <span id="lbl-zoom" class="w-11 text-center font-mono text-slate-700">100%</span>
            <button onclick="adjustZoom(15)" class="w-6 h-6 rounded border border-slate-300 hover:bg-slate-100 font-bold">+</button>
          </div>
        </div>
      </div>

      <!-- Pantalla inicial de carga (Drag & Drop) -->
      <div id="upload-screen" class="flex-1 flex items-center justify-center p-6">
        <div id="dropzone"
          class="w-full max-w-xl bg-white border-2 border-dashed border-indigo-300 hover:border-indigo-500 rounded-2xl p-10 text-center shadow-sm transition cursor-pointer">
          <div class="w-16 h-16 mx-auto mb-4 rounded-2xl bg-indigo-50 text-indigo-600 flex items-center justify-center">
            <svg class="w-9 h-9" fill="none" stroke="currentColor" stroke-width="1.8" viewBox="0 0 24 24">
              <path stroke-linecap="round" stroke-linejoin="round" d="M7 16a4 4 0 01-.88-7.903A5 5 0 1115.9 6L16 6a5 5 0 011 9.9M15 13l-3-3m0 0l-3 3m3-3v12" />
            </svg>
          </div>
          <h2 class="text-lg font-bold text-slate-800 mb-1">Sube tu archivo PDF para editarlo</h2>
          <p class="text-sm text-slate-500 mb-5">
            Arrastra aquí tu etiqueta o documento (ej. <span class="font-mono text-xs bg-slate-100 px-1.5 py-0.5 rounded">GDLALM57 S4P0000679527_1.pdf</span>) o haz clic para seleccionarlo.
          </p>
          <button type="button" onclick="openUploadDialog()"
            class="px-5 py-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white text-sm font-semibold shadow-sm transition">
            Seleccionar archivo PDF
          </button>
          <div class="mt-6 grid grid-cols-3 gap-3 text-left text-xs text-slate-500 border-t border-slate-100 pt-5">
            <div class="bg-slate-50 p-2.5 rounded-lg">
              <strong class="text-slate-700 block mb-0.5">Protección de QR</strong>
              Edita textos sin dañar códigos QR ni bordes.
            </div>
            <div class="bg-slate-50 p-2.5 rounded-lg">
              <strong class="text-slate-700 block mb-0.5">Serie de Cajas</strong>
              Genera etiquetas 1 DE N hasta N DE N en 1 clic.
            </div>
            <div class="bg-slate-50 p-2.5 rounded-lg">
              <strong class="text-slate-700 block mb-0.5">Listo para Imprimir</strong>
              Impresión directa 1:1 o exportación PDF.
            </div>
          </div>
        </div>
      </div>

      <!-- Contenedor del Lienzo PDF -->
      <div id="canvas-wrapper" class="hidden flex-1 overflow-auto p-6 flex justify-center items-start">
        <div id="pdf-stage" class="relative bg-white shadow-xl border border-slate-300 transition-all duration-150" style="width: 680px;">
          <img id="pdf-image" src="" alt="Vista previa del PDF" class="w-full h-auto block pointer-events-none" />
          <div id="pdf-overlay-layer" class="absolute inset-0"></div>
        </div>
      </div>

      <!-- Banner contextual en modo Agregar Texto -->
      <div id="add-mode-banner" class="hidden absolute bottom-4 left-1/2 -translate-x-1/2 bg-amber-600 text-white text-xs font-medium px-4 py-2 rounded-full shadow-lg flex items-center gap-2 z-30">
        <span>Modo Agregar Texto activo: haz clic en cualquier espacio vacío del PDF (ej. Guía, Paquetería, Flete)</span>
        <button onclick="setInteractionMode('select')" class="underline font-bold ml-1">Cancelar</button>
      </div>
    </section>

    <!-- PANEL DERECHO: INSPECTOR DE EDICIÓN Y AUTOMATIZACIÓN -->
    <aside id="right-panel" class="hidden w-96 bg-white border-l border-slate-200 flex flex-col shrink-0 shadow-sm">
      <!-- Pestañas -->
      <div class="grid grid-cols-3 border-b border-slate-200 text-xs font-semibold bg-slate-50 shrink-0">
        <button id="tab-btn-editor" onclick="switchTab('editor')" class="py-3 text-indigo-600 border-b-2 border-indigo-600 bg-white">
          Editor
        </button>
        <button id="tab-btn-fields" onclick="switchTab('fields')" class="py-3 text-slate-500 hover:text-slate-800">
          Campos (<span id="badge-fields-count">0</span>)
        </button>
        <button id="tab-btn-auto" onclick="switchTab('auto')" class="py-3 text-slate-500 hover:text-slate-800">
          Automatizar
        </button>
      </div>

      <!-- TAB 1: EDITOR DEL CAMPO SELECCIONADO Y LISTA DE CAMBIOS -->
      <div id="tab-editor" class="flex-1 overflow-y-auto p-4 space-y-4">
        <!-- Estado sin selección -->
        <div id="editor-empty-state" class="bg-slate-50 border border-slate-200 rounded-xl p-4 text-center">
          <p class="text-sm font-semibold text-slate-700 mb-1">Selecciona un texto en el PDF</p>
          <p class="text-xs text-slate-500">
            Haz clic sobre cualquier recuadro punteado en el documento para editar su contenido, o usa <strong>Agregar Texto</strong> para escribir en espacios vacíos.
          </p>
        </div>

        <!-- Formulario de edición -->
        <div id="editor-form" class="hidden space-y-3 bg-indigo-50/40 border border-indigo-100 rounded-xl p-3.5">
          <div class="flex items-center justify-between">
            <span id="form-mode-badge" class="text-[11px] font-bold uppercase tracking-wider px-2 py-0.5 rounded bg-indigo-100 text-indigo-700">
              Reemplazar Texto
            </span>
            <button onclick="clearSelection()" class="text-xs text-slate-400 hover:text-slate-600">Cerrar</button>
          </div>

          <div id="original-text-box" class="text-xs bg-white border border-slate-200 rounded-lg px-2.5 py-1.5 text-slate-500">
            <span class="font-semibold text-slate-600">Original:</span>
            <span id="lbl-original-text" class="font-mono break-all"></span>
          </div>

          <div>
            <label class="block text-xs font-semibold text-slate-700 mb-1">Nuevo texto</label>
            <textarea id="input-new-text" rows="2"
              class="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm font-medium focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500 outline-none select-text"
              placeholder="Escribe el texto nuevo (déjalo vacío para borrar)"></textarea>
          </div>

          <div class="grid grid-cols-2 gap-2.5">
            <div>
              <label class="block text-xs font-semibold text-slate-700 mb-1">Tipografía</label>
              <select id="input-font-family" class="w-full rounded-lg border border-slate-300 px-2 py-1.5 text-xs bg-white">
                <option value="helv">Helvetica Regular</option>
                <option value="hebo">Helvetica Negrita</option>
                <option value="heit">Helvetica Cursiva</option>
                <option value="cour">Courier Mono</option>
                <option value="cobo">Courier Negrita</option>
                <option value="tiro">Times Roman</option>
                <option value="tibo">Times Negrita</option>
              </select>
            </div>
            <div>
              <label class="block text-xs font-semibold text-slate-700 mb-1">Tamaño (pt)</label>
              <input id="input-font-size" type="number" step="0.5" min="4" max="72" value="10"
                class="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs bg-white" />
            </div>
          </div>

          <div class="grid grid-cols-3 gap-2">
            <div>
              <label class="block text-xs font-semibold text-slate-700 mb-1">Color</label>
              <input id="input-color" type="color" value="#000000"
                class="w-full h-8 rounded-lg border border-slate-300 cursor-pointer p-0.5 bg-white" />
            </div>
            <div>
              <label class="block text-xs font-semibold text-slate-700 mb-1">Ajuste X (pt)</label>
              <input id="input-offset-x" type="number" step="0.5" value="0"
                class="w-full rounded-lg border border-slate-300 px-2 py-1.5 text-xs bg-white" />
            </div>
            <div>
              <label class="block text-xs font-semibold text-slate-700 mb-1">Ajuste Y (pt)</label>
              <input id="input-offset-y" type="number" step="0.5" value="0"
                class="w-full rounded-lg border border-slate-300 px-2 py-1.5 text-xs bg-white" />
            </div>
          </div>

          <label class="flex items-center gap-2 text-xs text-slate-600 cursor-pointer pt-1">
            <input id="input-white-bg" type="checkbox" class="rounded text-indigo-600 focus:ring-indigo-500" />
            <span>Cubrir fondo con blanco (útil en PDFs escaneados)</span>
          </label>

          <label class="flex items-center gap-2 text-xs font-medium text-indigo-900 bg-indigo-50 border border-indigo-200 rounded-lg px-2.5 py-2 cursor-pointer">
            <input id="input-apply-all-pages" type="checkbox" class="rounded text-indigo-600 focus:ring-indigo-500" />
            <span>Aplicar este cambio en <strong>todas las páginas</strong></span>
          </label>

          <button onclick="saveCurrentEdit()"
            class="w-full py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold shadow-sm transition">
            Aplicar cambio y actualizar vista previa
          </button>
        </div>

        <!-- Lista de cambios aplicados -->
        <div class="border-t border-slate-200 pt-3 space-y-2">
          <div class="flex items-center justify-between">
            <h3 class="text-xs font-bold text-slate-700 uppercase tracking-wider">
              Cambios aplicados (<span id="badge-edits-count">0</span>)
            </h3>
            <button id="btn-reset-all" onclick="requestResetConfirmation()" class="hidden text-xs font-semibold text-rose-600 hover:text-rose-700">
              Restablecer todo
            </button>
          </div>

          <!-- Confirmación en línea para restablecer (sin usar confirm()) -->
          <div id="reset-confirm-box" class="hidden bg-rose-50 border border-rose-200 rounded-lg p-2.5 text-xs space-y-2">
            <p class="text-rose-800 font-medium">¿Seguro que deseas descartar todos los cambios y volver al PDF original?</p>
            <div class="flex gap-2">
              <button onclick="confirmResetDocument()" class="flex-1 py-1.5 rounded bg-rose-600 hover:bg-rose-700 text-white font-semibold">
                Sí, restablecer
              </button>
              <button onclick="cancelResetConfirmation()" class="flex-1 py-1.5 rounded bg-white border border-slate-300 hover:bg-slate-100 text-slate-700 font-semibold">
                Cancelar
              </button>
            </div>
          </div>

          <div id="edits-list" class="space-y-2">
            <p class="text-xs text-slate-400 italic">Aún no se han realizado modificaciones.</p>
          </div>
        </div>
      </div>

      <!-- TAB 2: DIRECTORIO COMPLETO DE CAMPOS DETECTADOS -->
      <div id="tab-fields" class="hidden flex-1 flex flex-col overflow-hidden p-4 space-y-3">
        <div>
          <input id="search-fields-input" type="text" oninput="renderFieldsDirectory()"
            placeholder="Buscar texto en la página (ej. POLIZA, GUATEMALA, 1 DE 4)..."
            class="w-full rounded-lg border border-slate-300 px-3 py-2 text-xs focus:ring-2 focus:ring-indigo-500 outline-none select-text" />
        </div>
        <div id="fields-directory-list" class="flex-1 overflow-y-auto space-y-1.5 pr-1"></div>
      </div>

      <!-- TAB 3: AUTOMATIZACIÓN LOGÍSTICA (REEMPLAZO GLOBAL, SERIE DE CAJAS Y RECETA JSON) -->
      <div id="tab-auto" class="hidden flex-1 overflow-y-auto p-4 space-y-4">
        <!-- Reemplazar texto en todas las páginas -->
        <div class="bg-indigo-50/70 border border-indigo-200 rounded-xl p-3.5 space-y-3">
          <div class="flex items-start justify-between gap-2">
            <div>
              <h3 class="text-xs font-bold text-indigo-900 uppercase tracking-wider">Reemplazar en Todas las Páginas</h3>
              <p class="text-[11px] text-indigo-700 mt-0.5">
                Busca y sustituye un texto específico en todo el PDF (ideal para pólizas, leyendas o avisos).
              </p>
            </div>
            <button id="btn-cancel-global-edit" onclick="resetGlobalReplaceForm()" class="hidden text-[11px] text-slate-500 hover:text-slate-700 underline">
              Cancelar
            </button>
          </div>

          <div>
            <div class="flex items-center justify-between mb-1">
              <label class="text-xs font-semibold text-slate-700">Texto a buscar</label>
              <button type="button" onclick="fillGlobalSearchFromSelection()"
                class="text-[11px] font-medium text-indigo-600 hover:text-indigo-800 underline">
                Usar texto seleccionado
              </button>
            </div>
            <textarea id="global-find-text" rows="2"
              class="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs font-mono bg-white focus:ring-2 focus:ring-indigo-500 outline-none select-text"
              placeholder="Ej. MERCANCIA ASEGURADA POR SURA POLIZA 3-301-500002870 / 5"></textarea>
          </div>

          <div>
            <label class="block text-xs font-semibold text-slate-700 mb-1">Nuevo texto de reemplazo</label>
            <textarea id="global-replace-text" rows="2"
              class="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs bg-white focus:ring-2 focus:ring-indigo-500 outline-none select-text"
              placeholder="Escribe el texto nuevo (déjalo vacío para borrarlo en todas las páginas)"></textarea>
          </div>

          <div class="space-y-1.5 text-xs text-slate-700">
            <label class="flex items-center gap-2 cursor-pointer">
              <input id="global-keep-style" type="checkbox" checked onchange="toggleGlobalCustomStyle()" class="rounded text-indigo-600 focus:ring-indigo-500" />
              <span>Conservar fuente, tamaño y color originales</span>
            </label>
            <label class="flex items-center gap-2 cursor-pointer">
              <input id="global-flexible-spaces" type="checkbox" checked class="rounded text-indigo-600 focus:ring-indigo-500" />
              <span>Tolerar espacios (ej. <span class="font-mono">"/ 5"</span> coincide con <span class="font-mono">"/5"</span>)</span>
            </label>
            <label class="flex items-center gap-2 cursor-pointer">
              <input id="global-match-case" type="checkbox" class="rounded text-indigo-600 focus:ring-indigo-500" />
              <span>Distinguir mayúsculas y minúsculas</span>
            </label>
            <label class="flex items-center gap-2 cursor-pointer">
              <input id="global-white-bg" type="checkbox" class="rounded text-indigo-600 focus:ring-indigo-500" />
              <span>Cubrir fondo con blanco</span>
            </label>
          </div>

          <div id="global-custom-style-box" class="hidden grid grid-cols-3 gap-2 pt-1 border-t border-indigo-200/70">
            <div>
              <label class="block text-[11px] font-semibold text-slate-700 mb-1">Fuente</label>
              <select id="global-font-family" class="w-full rounded-lg border border-slate-300 px-1.5 py-1 text-xs bg-white">
                <option value="helv">Helvetica</option>
                <option value="hebo">Helv. Negrita</option>
                <option value="cour">Courier</option>
                <option value="tiro">Times</option>
              </select>
            </div>
            <div>
              <label class="block text-[11px] font-semibold text-slate-700 mb-1">Tamaño</label>
              <input id="global-font-size" type="number" step="0.5" min="4" max="72" value="9"
                class="w-full rounded-lg border border-slate-300 px-2 py-1 text-xs bg-white" />
            </div>
            <div>
              <label class="block text-[11px] font-semibold text-slate-700 mb-1">Color</label>
              <input id="global-color" type="color" value="#000000"
                class="w-full h-7 rounded-lg border border-slate-300 cursor-pointer p-0.5 bg-white" />
            </div>
          </div>

          <button id="btn-apply-global-replace" onclick="applyGlobalReplaceRule()"
            class="w-full py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold shadow-sm transition">
            Aplicar en todas las páginas
          </button>
        </div>

        <!-- Generador automático de serie de cajas -->
        <div class="bg-emerald-50/70 border border-emerald-200 rounded-xl p-3.5 space-y-3">
          <div class="flex items-start justify-between gap-2">
            <div>
              <h3 class="text-xs font-bold text-emerald-900 uppercase tracking-wider">Serie Automática de Cajas</h3>
              <p class="text-[11px] text-emerald-700 mt-0.5">
                Clona tu etiqueta ya editada y numera automáticamente cada página (ej. 1 DE 4, 2 DE 4...).
              </p>
            </div>
          </div>

          <div id="auto-box-status" class="text-xs bg-white border border-emerald-200 rounded-lg p-2 text-slate-600">
            Esperando análisis del documento...
          </div>

          <div class="grid grid-cols-2 gap-2.5">
            <div>
              <label class="block text-xs font-semibold text-slate-700 mb-1">Caja inicial</label>
              <input id="auto-start-box" type="number" min="1" max="200" value="1"
                class="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs bg-white" />
            </div>
            <div>
              <label class="block text-xs font-semibold text-slate-700 mb-1">Total de cajas</label>
              <input id="auto-total-boxes" type="number" min="1" max="200" value="4"
                class="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs bg-white" />
            </div>
          </div>

          <div>
            <label class="block text-xs font-semibold text-slate-700 mb-1">Plantilla de texto</label>
            <input id="auto-template" type="text" value="{current} DE {total}"
              class="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs font-mono bg-white select-text" />
          </div>

          <button onclick="runBatchBoxGeneration()"
            class="w-full py-2 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold shadow-sm transition">
            Generar PDF Multipágina de Cajas
          </button>
        </div>

        <!-- Exportación de Receta JSON para integración con Python / ERP -->
        <div class="bg-slate-50 border border-slate-200 rounded-xl p-3.5 space-y-2.5">
          <h3 class="text-xs font-bold text-slate-800 uppercase tracking-wider">Receta de Automatización (API)</h3>
          <p class="text-[11px] text-slate-500">
            Exporta tus cambios actuales como JSON para reutilizarlos automáticamente vía <span class="font-mono">POST /api/automate/edit</span>.
          </p>
          <div class="flex gap-2">
            <button onclick="exportEditsJson()"
              class="flex-1 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-white text-xs font-semibold transition">
              Descargar Receta JSON
            </button>
            <button onclick="copyApiExample()"
              class="flex-1 py-2 rounded-lg bg-white border border-slate-300 hover:bg-slate-100 text-slate-700 text-xs font-semibold transition">
              Copiar cURL
            </button>
          </div>
        </div>
      </div>
    </aside>
  </main>

  <!-- ELEMENTOS OCULTOS PARA CARGA E IMPRESIÓN NATIVA -->
  <input id="hidden-file-input" type="file" accept="application/pdf,.pdf" class="hidden" onchange="handleFileSelected(event)" />
  <iframe id="print-iframe" class="hidden"></iframe>

  <!-- NOTIFICACIÓN TOAST FLOTANTE -->
  <div id="toast-container" class="fixed bottom-4 right-4 z-50 flex flex-col gap-2 pointer-events-none"></div>

  <script>
    // =========================================================================
    // ESTADO GLOBAL DE LA APLICACIÓN CLIENTE
    // =========================================================================
    const state = {
      sessionId: null,
      filename: "",
      currentPage: 0,
      pageCount: 1,
      pageMeta: null,          // { width, height, items, detected_box_field }
      edits: [],               // Lista de operaciones EditOperation
      selectedEditTarget: null,// Objeto en edición activa
      editingGlobalRuleId: null,// ID de regla 'replace_all' en edición
      interactionMode: "select", // "select" | "add"
      zoomPercent: 100,
      isLoading: false,
    };

    // =========================================================================
    // SISTEMA DE NOTIFICACIONES TOAST (SIN USAR alert/confirm)
    // =========================================================================
    function showToast(message, type = "info") {
      const container = document.getElementById("toast-container");
      const toast = document.createElement("div");
      const colors = {
        info: "bg-slate-900 text-white border-slate-700",
        success: "bg-emerald-700 text-white border-emerald-600",
        error: "bg-rose-700 text-white border-rose-600",
        warning: "bg-amber-600 text-white border-amber-500",
      };
      toast.className = `px-4 py-2.5 rounded-xl text-xs font-medium shadow-lg border transition-all duration-300 ${colors[type] || colors.info}`;
      toast.textContent = message;
      container.appendChild(toast);
      setTimeout(() => {
        toast.style.opacity = "0";
        toast.style.transform = "translateY(6px)";
        setTimeout(() => toast.remove(), 300);
      }, 3200);
    }

    // =========================================================================
    // CARGA DE ARCHIVOS PDF (DRAG & DROP Y SELECTOR)
    // =========================================================================
    const dropzone = document.getElementById("dropzone");
    dropzone.addEventListener("dragover", (e) => {
      e.preventDefault();
      dropzone.classList.add("border-indigo-600", "bg-indigo-50/50");
    });
    dropzone.addEventListener("dragleave", () => {
      dropzone.classList.remove("border-indigo-600", "bg-indigo-50/50");
    });
    dropzone.addEventListener("drop", (e) => {
      e.preventDefault();
      dropzone.classList.remove("border-indigo-600", "bg-indigo-50/50");
      const files = e.dataTransfer?.files;
      if (files && files.length > 0) {
        uploadPdfFile(files[0]);
      }
    });

    function openUploadDialog() {
      const input = document.getElementById("hidden-file-input");
      input.value = "";
      input.click();
    }

    function handleFileSelected(event) {
      const file = event.target.files?.[0];
      if (file) uploadPdfFile(file);
    }

    async function uploadPdfFile(file) {
      if (!file.name.toLowerCase().endsWith(".pdf")) {
        showToast("Por favor selecciona un archivo con extensión .pdf", "error");
        return;
      }

      showToast("Analizando estructura vectorial del PDF...", "info");
      const formData = new FormData();
      formData.append("file", file);

      try {
        const res = await fetch("/api/upload", { method: "POST", body: formData });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Error al subir el PDF");

        state.sessionId = data.session_id;
        state.filename = data.filename;
        state.currentPage = 0;
        state.pageCount = data.page_count;
        state.pageMeta = data.initial_page;
        state.edits = [];
        state.selectedEditTarget = null;
        state.interactionMode = "select";

        // Activar interfaz de trabajo
        document.getElementById("doc-filename").textContent = state.filename;
        document.getElementById("upload-screen").classList.add("hidden");
        document.getElementById("canvas-wrapper").classList.remove("hidden");
        document.getElementById("viewer-toolbar").classList.remove("hidden");
        document.getElementById("top-actions").classList.remove("hidden");
        document.getElementById("right-panel").classList.remove("hidden");

        updateAutomationPanel();
        renderPageView();
        renderEditsList();
        renderFieldsDirectory();
        clearSelection();
        showToast("Documento cargado y analizado correctamente", "success");
      } catch (err) {
        showToast(err.message || "Error inesperado al cargar el PDF", "error");
      }
    }

    // =========================================================================
    // RENDERIZADO DE PÁGINA Y CAPA INTERACTIVA DE COORDENADAS
    // =========================================================================
    function renderPageView() {
      if (!state.sessionId) return;

      document.getElementById("lbl-current-page").textContent = state.currentPage + 1;
      document.getElementById("lbl-total-pages").textContent = state.pageCount;

      const img = document.getElementById("pdf-image");
      img.src = `/api/session/${state.sessionId}/page/${state.currentPage}/image?dpi=160&t=${Date.now()}`;

      applyZoomStyle();
      renderOverlays();
    }

    function applyZoomStyle() {
      const stage = document.getElementById("pdf-stage");
      const baseWidth = 680;
      stage.style.width = `${Math.round(baseWidth * (state.zoomPercent / 100))}px`;
      document.getElementById("lbl-zoom").textContent = `${state.zoomPercent}%`;
    }

    function adjustZoom(delta) {
      state.zoomPercent = Math.max(50, Math.min(220, state.zoomPercent + delta));
      applyZoomStyle();
    }

    async function changePage(delta) {
      if (!state.sessionId) return;
      const next = state.currentPage + delta;
      if (next < 0 || next >= state.pageCount) return;

      try {
        const res = await fetch(`/api/session/${state.sessionId}/page/${next}/data`);
        const meta = await res.json();
        if (!res.ok) throw new Error(meta.detail || "No se pudo cargar la página");

        state.currentPage = next;
        state.pageMeta = meta;
        clearSelection();
        updateAutomationPanel();
        renderPageView();
        renderFieldsDirectory();
      } catch (err) {
        showToast(err.message, "error");
      }
    }

    function renderOverlays() {
      const layer = document.getElementById("pdf-overlay-layer");
      layer.innerHTML = "";

      if (!state.pageMeta) return;
      const showOverlays = document.getElementById("chk-show-overlays").checked;
      const { width, height, items } = state.pageMeta;

      if (state.interactionMode === "add") {
        layer.classList.add("canvas-add-mode");
      } else {
        layer.classList.remove("canvas-add-mode");
      }

      if (!showOverlays && state.interactionMode !== "add") return;

      // 1. Pintar recuadros sobre líneas de texto originales detectadas
      items.forEach((item) => {
        const [x0, y0, x1, y1] = item.bbox;
        const existingEdit = state.edits.find(
          (e) => e.type === "replace" && e.page === state.currentPage && e.id === item.id
        );

        const box = document.createElement("div");
        box.className = "pdf-box-overlay";
        if (existingEdit) box.classList.add("is-edited");
        if (state.selectedEditTarget?.id === item.id) box.classList.add("is-selected");

        box.style.left = `${(x0 / width) * 100}%`;
        box.style.top = `${(y0 / height) * 100}%`;
        box.style.width = `${Math.max(((x1 - x0) / width) * 100, 1.5)}%`;
        box.style.height = `${Math.max(((y1 - y0) / height) * 100, 1.2)}%`;
        box.title = existingEdit ? `Editado: ${existingEdit.new_text}` : item.text;

        box.addEventListener("click", (e) => {
          if (state.interactionMode === "add") return;
          e.stopPropagation();
          selectOriginalItem(item);
        });

        layer.appendChild(box);
      });

      // 2. Pintar marcadores de textos nuevos agregados libremente en esta página
      state.edits
        .filter((e) => e.type === "add" && e.page === state.currentPage)
        .forEach((edit) => {
          const [x0, y0] = edit.bbox;
          const marker = document.createElement("div");
          marker.className = "pdf-box-overlay is-added";
          if (state.selectedEditTarget?.id === edit.id) marker.classList.add("is-selected");

          marker.style.left = `${(x0 / width) * 100}%`;
          marker.style.top = `${(y0 / height) * 100}%`;
          marker.style.width = "14%";
          marker.style.height = "2.6%";
          marker.title = `Texto agregado: ${edit.new_text}`;

          marker.addEventListener("click", (e) => {
            if (state.interactionMode === "add") return;
            e.stopPropagation();
            selectExistingEdit(edit);
          });

          layer.appendChild(marker);
        });
    }

    // Manejador de clic en lienzo para modo "Agregar Texto"
    document.getElementById("pdf-overlay-layer").addEventListener("click", (e) => {
      if (state.interactionMode !== "add" || !state.pageMeta) return;

      const rect = e.currentTarget.getBoundingClientRect();
      const relX = (e.clientX - rect.left) / rect.width;
      const relY = (e.clientY - rect.top) / rect.height;

      const pdfX = Number((relX * state.pageMeta.width).toFixed(2));
      const pdfY = Number((relY * state.pageMeta.height).toFixed(2));

      const newEdit = {
        id: `add_${Date.now().toString(36)}`,
        type: "add",
        page: state.currentPage,
        bbox: [pdfX, pdfY, pdfX + 120, pdfY + 16],
        original_text: "",
        new_text: "",
        font_size: 10.0,
        font_family: "hebo",
        color: "#000000",
        offset_x: 0,
        offset_y: 0,
        white_bg: false,
      };

      setInteractionMode("select");
      openEditorWithTarget(newEdit);
      document.getElementById("input-new-text").focus();
      showToast(`Punto de inserción fijado (X:${pdfX}, Y:${pdfY})`, "info");
    });

    // =========================================================================
    // MODOS DE INTERACCIÓN Y PESTAÑAS
    // =========================================================================
    function setInteractionMode(mode) {
      state.interactionMode = mode;
      const btnSelect = document.getElementById("btn-mode-select");
      const btnAdd = document.getElementById("btn-mode-add");
      const banner = document.getElementById("add-mode-banner");

      if (mode === "add") {
        btnAdd.className = "px-3 py-1.5 rounded-lg text-xs font-medium bg-amber-600 text-white hover:bg-amber-500 transition flex items-center gap-1.5 shadow-sm";
        btnSelect.className = "px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-800 text-slate-200 hover:bg-slate-700 border border-slate-700 transition flex items-center gap-1.5";
        banner.classList.remove("hidden");
      } else {
        btnSelect.className = "px-3 py-1.5 rounded-lg text-xs font-medium bg-indigo-600 text-white hover:bg-indigo-500 transition flex items-center gap-1.5 shadow-sm";
        btnAdd.className = "px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-800 text-slate-200 hover:bg-slate-700 border border-slate-700 transition flex items-center gap-1.5";
        banner.classList.add("hidden");
      }
      renderOverlays();
    }

    function switchTab(tabName) {
      ["editor", "fields", "auto"].forEach((name) => {
        const panel = document.getElementById(`tab-${name}`);
        const btn = document.getElementById(`tab-btn-${name}`);
        if (name === tabName) {
          panel.classList.remove("hidden");
          btn.className = "py-3 text-indigo-600 border-b-2 border-indigo-600 bg-white";
        } else {
          panel.classList.add("hidden");
          btn.className = "py-3 text-slate-500 hover:text-slate-800";
        }
      });
    }

    // =========================================================================
    // SELECCIÓN Y APLICACIÓN DE EDICIONES
    // =========================================================================
    function selectOriginalItem(item) {
      const existing = state.edits.find(
        (e) => e.type === "replace" && e.page === state.currentPage && e.id === item.id
      );

      const target = existing
        ? { ...existing }
        : {
            id: item.id,
            type: "replace",
            page: state.currentPage,
            bbox: [...item.bbox],
            original_text: item.text,
            new_text: item.text,
            font_size: item.font_size,
            font_family: item.font_family,
            color: item.color,
            offset_x: 0,
            offset_y: 0,
            white_bg: false,
            apply_all_pages: false,
          };

      openEditorWithTarget(target);
    }

    function selectExistingEdit(edit) {
      if (edit.type === "replace_all") {
        openGlobalRuleForEdit(edit);
        return;
      }
      openEditorWithTarget({ ...edit });
    }

    function openEditorWithTarget(target) {
      state.selectedEditTarget = target;
      switchTab("editor");

      document.getElementById("editor-empty-state").classList.add("hidden");
      document.getElementById("editor-form").classList.remove("hidden");

      const badge = document.getElementById("form-mode-badge");
      const origBox = document.getElementById("original-text-box");

      if (target.type === "add") {
        badge.textContent = "Agregar Texto Nuevo";
        badge.className = "text-[11px] font-bold uppercase tracking-wider px-2 py-0.5 rounded bg-amber-100 text-amber-800";
        origBox.classList.add("hidden");
      } else {
        badge.textContent = "Reemplazar Texto";
        badge.className = "text-[11px] font-bold uppercase tracking-wider px-2 py-0.5 rounded bg-indigo-100 text-indigo-700";
        origBox.classList.remove("hidden");
        document.getElementById("lbl-original-text").textContent = target.original_text;
      }

      document.getElementById("input-new-text").value = target.new_text;
      document.getElementById("input-font-family").value = target.font_family || "helv";
      document.getElementById("input-font-size").value = target.font_size || 10;
      document.getElementById("input-color").value = target.color || "#000000";
      document.getElementById("input-offset-x").value = target.offset_x || 0;
      document.getElementById("input-offset-y").value = target.offset_y || 0;
      document.getElementById("input-white-bg").checked = Boolean(target.white_bg);
      document.getElementById("input-apply-all-pages").checked = Boolean(target.apply_all_pages);

      renderOverlays();
    }

    function clearSelection() {
      state.selectedEditTarget = null;
      document.getElementById("editor-form").classList.add("hidden");
      document.getElementById("editor-empty-state").classList.remove("hidden");
      renderOverlays();
    }

    async function saveCurrentEdit() {
      if (!state.selectedEditTarget || !state.sessionId) return;

      const updated = {
        ...state.selectedEditTarget,
        new_text: document.getElementById("input-new-text").value,
        font_family: document.getElementById("input-font-family").value,
        font_size: parseFloat(document.getElementById("input-font-size").value) || 10.0,
        color: document.getElementById("input-color").value || "#000000",
        offset_x: parseFloat(document.getElementById("input-offset-x").value) || 0.0,
        offset_y: parseFloat(document.getElementById("input-offset-y").value) || 0.0,
        white_bg: document.getElementById("input-white-bg").checked,
        apply_all_pages: document.getElementById("input-apply-all-pages").checked,
      };

      if (updated.type === "add" && !updated.new_text.trim()) {
        showToast("Escribe algún texto antes de agregar el campo nuevo.", "warning");
        return;
      }

      const idx = state.edits.findIndex((e) => e.id === updated.id);
      if (idx >= 0) {
        state.edits[idx] = updated;
      } else {
        state.edits.push(updated);
      }

      state.selectedEditTarget = updated;
      await syncEditsWithServer(updated.id);
    }

    async function removeEditById(editId) {
      state.edits = state.edits.filter((e) => e.id !== editId);
      if (state.selectedEditTarget?.id === editId) {
        clearSelection();
      }
      if (state.editingGlobalRuleId === editId) {
        resetGlobalReplaceForm();
      }
      await syncEditsWithServer();
    }

    async function syncEditsWithServer(highlightEditId = null) {
      if (!state.sessionId) return null;
      try {
        const res = await fetch(`/api/session/${state.sessionId}/apply`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ edits: state.edits }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "No se pudieron aplicar los cambios");

        state.pageCount = data.page_count;
        if (state.currentPage >= state.pageCount) state.currentPage = 0;

        renderPageView();
        renderEditsList();

        if (highlightEditId && data.per_edit_matches) {
          const matchCount = data.per_edit_matches[highlightEditId] ?? 0;
          const editedRule = state.edits.find((e) => e.id === highlightEditId);
          if (editedRule && (editedRule.type === "replace_all" || editedRule.apply_all_pages)) {
            if (matchCount > 0) {
              showToast(`Cambio aplicado: ${matchCount} coincidencia(s) actualizada(s) en el documento`, "success");
            } else {
              showToast("No se encontraron coincidencias para ese texto en el documento", "warning");
            }
            return data;
          }
        }

        showToast("Vista previa actualizada", "success");
        return data;
      } catch (err) {
        showToast(err.message, "error");
        return null;
      }
    }

    function renderEditsList() {
      const container = document.getElementById("edits-list");
      const countBadge = document.getElementById("badge-edits-count");
      const resetBtn = document.getElementById("btn-reset-all");

      countBadge.textContent = state.edits.length;
      if (state.edits.length > 0) {
        resetBtn.classList.remove("hidden");
      } else {
        resetBtn.classList.add("hidden");
      }

      if (state.edits.length === 0) {
        container.innerHTML = `<p class="text-xs text-slate-400 italic">Aún no se han realizado modificaciones.</p>`;
        return;
      }

      container.innerHTML = "";
      state.edits.forEach((edit) => {
        const card = document.createElement("div");
        card.className = "p-2.5 rounded-lg border border-slate-200 bg-white hover:border-indigo-300 transition flex items-start justify-between gap-2";

        const info = document.createElement("div");
        info.className = "min-w-0 flex-1 cursor-pointer";
        info.onclick = () => selectExistingEdit(edit);

        let tag = `<span class="text-[10px] font-bold text-emerald-700 bg-emerald-100 px-1.5 py-0.5 rounded">EDITADO</span>`;
        if (edit.type === "add") {
          tag = `<span class="text-[10px] font-bold text-amber-700 bg-amber-100 px-1.5 py-0.5 rounded">NUEVO</span>`;
        } else if (edit.type === "replace_all") {
          tag = `<span class="text-[10px] font-bold text-indigo-700 bg-indigo-100 px-1.5 py-0.5 rounded">TODAS LAS PÁGS.</span>`;
        }

        const scopeLabel = (edit.type === "replace_all" || edit.apply_all_pages)
          ? `<span class="text-[10px] font-semibold text-indigo-600">Todas las págs.</span>`
          : `<span class="text-[10px] text-slate-400">Pág. ${edit.page + 1}</span>`;

        const previewText = edit.new_text ? escapeHtml(edit.new_text) : "<em class='text-slate-400'>[Texto borrado]</em>";
        const origHtml = edit.original_text
          ? `<div class="text-[11px] text-slate-400 line-through truncate mt-0.5">${escapeHtml(edit.original_text)}</div>`
          : "";

        info.innerHTML = `
          <div class="flex items-center gap-1.5 mb-0.5">${tag}${scopeLabel}</div>
          ${origHtml}
          <div class="text-xs font-semibold text-slate-800 truncate">${previewText}</div>
        `;

        const delBtn = document.createElement("button");
        delBtn.className = "text-xs text-slate-400 hover:text-rose-600 px-1 font-bold";
        delBtn.title = "Deshacer este cambio";
        delBtn.textContent = "×";
        delBtn.onclick = () => removeEditById(edit.id);

        card.appendChild(info);
        card.appendChild(delBtn);
        container.appendChild(card);
      });
    }

    function renderFieldsDirectory() {
      const container = document.getElementById("fields-directory-list");
      const badge = document.getElementById("badge-fields-count");
      const query = (document.getElementById("search-fields-input").value || "").toLowerCase().trim();

      if (!state.pageMeta) {
        badge.textContent = "0";
        container.innerHTML = "";
        return;
      }

      const items = state.pageMeta.items || [];
      badge.textContent = items.length;

      const filtered = query
        ? items.filter((item) => item.text.toLowerCase().includes(query))
        : items;

      if (filtered.length === 0) {
        container.innerHTML = `<p class="text-xs text-slate-400 text-center py-4">Sin coincidencias.</p>`;
        return;
      }

      container.innerHTML = "";
      filtered.forEach((item) => {
        const isEdited = state.edits.some((e) => e.id === item.id);
        const btn = document.createElement("button");
        btn.className = `w-full text-left px-2.5 py-2 rounded-lg border text-xs transition flex items-center justify-between gap-2 ${
          isEdited
            ? "bg-emerald-50 border-emerald-200 text-emerald-900"
            : "bg-white border-slate-200 hover:border-indigo-400 text-slate-700"
        }`;
        btn.innerHTML = `
          <span class="truncate font-medium">${escapeHtml(item.text)}</span>
          <span class="text-[10px] text-slate-400 shrink-0">${item.font_size}pt</span>
        `;
        btn.onclick = () => selectOriginalItem(item);
        container.appendChild(btn);
      });
    }

    // =========================================================================
    // AUTOMATIZACIÓN: REEMPLAZO EN TODAS LAS PÁGINAS, SERIE DE CAJAS Y JSON
    // =========================================================================
    function toggleGlobalCustomStyle() {
      const keepOriginal = document.getElementById("global-keep-style").checked;
      const box = document.getElementById("global-custom-style-box");
      if (keepOriginal) {
        box.classList.add("hidden");
      } else {
        box.classList.remove("hidden");
      }
    }

    function fillGlobalSearchFromSelection() {
      const text = state.selectedEditTarget?.original_text?.trim();
      if (!text) {
        showToast("Primero haz clic sobre algún texto del PDF para copiarlo aquí.", "warning");
        return;
      }
      document.getElementById("global-find-text").value = text;
      document.getElementById("global-replace-text").focus();
      showToast("Texto copiado al buscador global", "info");
    }

    function openGlobalRuleForEdit(rule) {
      state.editingGlobalRuleId = rule.id;
      switchTab("auto");
      document.getElementById("global-find-text").value = rule.original_text || "";
      document.getElementById("global-replace-text").value = rule.new_text || "";
      document.getElementById("global-keep-style").checked = rule.use_original_style !== false;
      document.getElementById("global-flexible-spaces").checked = rule.flexible_spaces !== false;
      document.getElementById("global-match-case").checked = Boolean(rule.match_case);
      document.getElementById("global-white-bg").checked = Boolean(rule.white_bg);
      document.getElementById("global-font-family").value = rule.font_family || "helv";
      document.getElementById("global-font-size").value = rule.font_size || 9;
      document.getElementById("global-color").value = rule.color || "#000000";
      toggleGlobalCustomStyle();
      document.getElementById("btn-apply-global-replace").textContent = "Actualizar regla en todas las páginas";
      document.getElementById("btn-cancel-global-edit").classList.remove("hidden");
    }

    function resetGlobalReplaceForm() {
      state.editingGlobalRuleId = null;
      document.getElementById("global-find-text").value = "";
      document.getElementById("global-replace-text").value = "";
      document.getElementById("global-keep-style").checked = true;
      document.getElementById("global-flexible-spaces").checked = true;
      document.getElementById("global-match-case").checked = false;
      document.getElementById("global-white-bg").checked = false;
      toggleGlobalCustomStyle();
      document.getElementById("btn-apply-global-replace").textContent = "Aplicar en todas las páginas";
      document.getElementById("btn-cancel-global-edit").classList.add("hidden");
    }

    async function applyGlobalReplaceRule() {
      if (!state.sessionId) return;

      const findText = document.getElementById("global-find-text").value.trim();
      const replaceText = document.getElementById("global-replace-text").value;

      if (!findText) {
        showToast("Escribe el texto que deseas buscar en todas las páginas.", "warning");
        return;
      }

      const ruleId = state.editingGlobalRuleId || `all_${Date.now().toString(36)}`;
      const rule = {
        id: ruleId,
        type: "replace_all",
        page: 0,
        bbox: [0, 0, 0, 0],
        original_text: findText,
        new_text: replaceText,
        font_family: document.getElementById("global-font-family").value || "helv",
        font_size: parseFloat(document.getElementById("global-font-size").value) || 9.0,
        color: document.getElementById("global-color").value || "#000000",
        offset_x: 0.0,
        offset_y: 0.0,
        white_bg: document.getElementById("global-white-bg").checked,
        apply_all_pages: true,
        match_case: document.getElementById("global-match-case").checked,
        flexible_spaces: document.getElementById("global-flexible-spaces").checked,
        use_original_style: document.getElementById("global-keep-style").checked,
      };

      const idx = state.edits.findIndex((e) => e.id === ruleId);
      if (idx >= 0) {
        state.edits[idx] = rule;
      } else {
        state.edits.push(rule);
      }

      const data = await syncEditsWithServer(ruleId);
      if (data && (data.per_edit_matches?.[ruleId] ?? 0) > 0) {
        resetGlobalReplaceForm();
      }
    }

    function updateAutomationPanel() {
      const statusBox = document.getElementById("auto-box-status");
      const detected = state.pageMeta?.detected_box_field;

      if (detected) {
        statusBox.innerHTML = `
          <div class="font-semibold text-emerald-800">Campo detectado automáticamente:</div>
          <div class="font-mono text-xs mt-0.5 text-slate-800">"${escapeHtml(detected.text)}" (${detected.font_size} pt)</div>
        `;
        document.getElementById("auto-start-box").value = detected.current_box || 1;
        document.getElementById("auto-total-boxes").value = detected.total_boxes || 4;
        document.getElementById("auto-template").value = `{current} ${detected.separator} {total}`;
      } else {
        statusBox.innerHTML = `
          <span class="text-slate-600">No se detectó un patrón tipo <strong>"1 DE 4"</strong> automáticamente. Selecciona cualquier campo en el PDF antes de ejecutar la serie.</span>
        `;
      }
    }

    async function runBatchBoxGeneration() {
      if (!state.sessionId) return;

      const detected = state.pageMeta?.detected_box_field;
      const target = detected || state.selectedEditTarget;

      if (!target) {
        showToast("Selecciona primero el campo de cantidad de cajas en el documento.", "warning");
        return;
      }

      const payload = {
        page: state.currentPage,
        bbox: target.bbox,
        start_box: parseInt(document.getElementById("auto-start-box").value, 10) || 1,
        total_boxes: parseInt(document.getElementById("auto-total-boxes").value, 10) || 4,
        template: document.getElementById("auto-template").value || "{current} DE {total}",
        font_size: target.font_size || 11.0,
        font_family: target.font_family || "hebo",
        color: target.color || "#000000",
        offset_x: target.offset_x || 0.0,
        offset_y: target.offset_y || 0.0,
        white_bg: Boolean(target.white_bg),
      };

      showToast("Generando PDF multipágina en serie...", "info");
      try {
        const res = await fetch(`/api/session/${state.sessionId}/batch-boxes`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "No se pudo generar la serie");

        state.pageCount = data.page_count;
        state.currentPage = 0;
        renderPageView();
        showToast(data.message, "success");
      } catch (err) {
        showToast(err.message, "error");
      }
    }

    function exportEditsJson() {
      const blob = new Blob([JSON.stringify(state.edits, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "receta_edicion_pdf.json";
      a.click();
      URL.revokeObjectURL(url);
      showToast("Receta JSON descargada", "success");
    }

    async function copyApiExample() {
      const editsStr = JSON.stringify(state.edits).replace(/'/g, "\\'");
      const curlCmd = `curl -X POST "${window.location.origin}/api/automate/edit" -F "file=@${state.filename || "documento.pdf"}" -F 'edits_json=${editsStr}' --output editado.pdf`;
      try {
        await navigator.clipboard.writeText(curlCmd);
        showToast("Comando cURL copiado al portapapeles", "success");
      } catch {
        showToast("No se pudo copiar automáticamente al portapapeles.", "warning");
      }
    }

    // =========================================================================
    // RESTABLECER, IMPRIMIR Y DESCARGAR PDF
    // =========================================================================
    function requestResetConfirmation() {
      document.getElementById("reset-confirm-box").classList.remove("hidden");
    }

    function cancelResetConfirmation() {
      document.getElementById("reset-confirm-box").classList.add("hidden");
    }

    async function confirmResetDocument() {
      cancelResetConfirmation();
      if (!state.sessionId) return;

      try {
        const res = await fetch(`/api/session/${state.sessionId}/reset`, { method: "POST" });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Error al restablecer");

        state.edits = [];
        state.currentPage = 0;
        state.pageCount = data.page_count;
        state.pageMeta = data.initial_page;
        clearSelection();
        resetGlobalReplaceForm();
        updateAutomationPanel();
        renderPageView();
        renderEditsList();
        renderFieldsDirectory();
        showToast("Documento restaurado al original", "info");
      } catch (err) {
        showToast(err.message, "error");
      }
    }

    function downloadCurrentPdf() {
      if (!state.sessionId) return;
      window.location.href = `/api/session/${state.sessionId}/pdf?download=1&t=${Date.now()}`;
      showToast("Descargando documento PDF editado...", "success");
    }

    function printCurrentPdf() {
      if (!state.sessionId) return;
      showToast("Preparando documento para impresión...", "info");

      const iframe = document.getElementById("print-iframe");
      iframe.onload = () => {
        try {
          iframe.contentWindow.focus();
          iframe.contentWindow.print();
        } catch {
          // Si el visor del navegador bloquea impresión en iframe, abrimos en nueva pestaña
          window.open(`/api/session/${state.sessionId}/pdf?t=${Date.now()}`, "_blank");
        }
      };
      iframe.src = `/api/session/${state.sessionId}/pdf?t=${Date.now()}`;
    }

    function escapeHtml(text) {
      return String(text || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
async def serve_frontend() -> HTMLResponse:
    """Sirve la interfaz web interactiva completa."""
    return HTMLResponse(content=FRONTEND_HTML)


# ==============================================================================
# PUNTO DE ENTRADA DEL SERVIDOR
# ==============================================================================

if __name__ == "__main__":
    print("=" * 68)
    print("  PDF Studio Pro - Servidor Web de Edición y Automatización PDF")
    print("  URL Web:     http://localhost:8001")
    print("  API Swagger: http://localhost:8001/docs")
    print("=" * 68)
    uvicorn.run(app, host="0.0.0.0", port=8001)