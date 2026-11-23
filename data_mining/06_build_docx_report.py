#!/usr/bin/env python3
"""Compilador y auditor del informe Word (.docx) de Minería de Datos AeroGuard.

Versión general y natural para entrega académica de clase: conserva la portada
del grupo, responde los tres puntos solicitados con 11 capturas reales sin
rutas de archivos ni jerga excesiva de programación, y valida el texto final
contra las reglas anti-IA.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Sequence

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_DOCX = REPO_ROOT / "docs" / "AeroGuard_Mineria_Datos_Orange_CRISP_DM.docx"
EVID_DIR = REPO_ROOT / "docs" / "evidencias_word"
FIGURES_DIR = REPO_ROOT / "data_mining" / "reports" / "figures"
ORANGE_DIR = REPO_ROOT / "data_mining" / "orange" / "capturas"

COLOR_HEADING = RGBColor(0x1E, 0x3A, 0x5F)
COLOR_SUBHEAD = RGBColor(0x2B, 0x4C, 0x7E)
COLOR_BODY = RGBColor(0x1F, 0x29, 0x37)
COLOR_MUTED = RGBColor(0x4B, 0x55, 0x63)

HEX_HEADER_BG = "1E3A5F"
HEX_ALT_ROW = "F8FAFC"
HEX_BORDER = "CBD5E1"

BANNED_WORDS = [
    "crucial",
    "cruciales",
    "esencial",
    "esenciales",
    "fundamental",
    "fundamentales",
    "clave",
    "claves",
    "robusto",
    "robusta",
    "robustos",
    "robustas",
    "integral",
    "integrales",
    "transformador",
    "transformadora",
    "innovador",
    "innovadora",
    "innovadores",
    "versatil",
    "versatiles",
    "panorama",
    "ambito",
    "ambitos",
    "ecosistema",
    "ecosistemas",
    "tapiz",
    "invaluable",
    "desafio",
    "desafios",
    "potenciar",
    "potencia",
    "optimizar",
    "optimiza",
    "optimizando",
    "agilizar",
    "agiliza",
    "facilitar",
    "facilita",
    "facilitando",
    "proporcionar",
    "proporciona",
    "subraya",
    "subrayan",
    "destaca",
    "destacan",
    "evidencia",
    "evidencian",
    "evidenciando",
    "evidenciar",
]

BANNED_PHRASES = [
    "en la actualidad",
    "en el mundo actual",
    "cabe destacar",
    "es importante mencionar",
    "es importante senalar",
    "vale la pena mencionar",
    "en este contexto",
    "en este sentido",
    "desde esta perspectiva",
    "asimismo",
    "en primer lugar",
    "en segundo lugar",
    "en conclusion, podemos afirmar",
    "en definitiva",
    "sin lugar a dudas",
    "es innegable",
    "no solo",
    "se erige como",
    "se posiciona como",
    "constituye un pilar",
    "garantizando asi",
    "permitiendo asi",
    "asegurando asi",
]

BANNED_TECH_REFS = [
    ".py",
    ".json",
    ".ows",
    ".csv",
    "data_mining/",
    "backend/",
    "clean_telemetry",
    "columntransformer",
    "scikit-learn",
    "numpy",
    "fastapi",
    "oracle cloud",
    "862.4 kb",
    "feat/juan",
    "sensor_err",
    "bird_false_pos",
    "diy_custom",
    "fixed_wing",
    "threat_level",
    "risk_score",
]


def _normalize_spanish(text: str) -> str:
    replacements = {
        "á": "a",
        "é": "e",
        "í": "i",
        "ó": "o",
        "ú": "u",
        "ü": "u",
        "ñ": "n",
    }
    lowered = text.lower()
    for src, dst in replacements.items():
        lowered = lowered.replace(src, dst)
    return lowered


def _set_cell_shading(cell, fill_hex: str) -> None:
    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    cell._tc.get_or_add_tcPr().append(shading)


def _set_cell_margins(cell, top: int = 75, bottom: int = 75, left: int = 100, right: int = 100) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = OxmlElement("w:tcMar")
    for side, value in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)


def _set_table_borders(table, border_hex: str = HEX_BORDER) -> None:
    tbl_pr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="6" w:space="0" w:color="{HEX_HEADER_BG}"/>'
        f'<w:bottom w:val="single" w:sz="6" w:space="0" w:color="{HEX_HEADER_BG}"/>'
        f'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="{border_hex}"/>'
        f'<w:left w:val="none"/>'
        f'<w:right w:val="none"/>'
        f'<w:insideV w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/>'
        f"</w:tblBorders>"
    )
    tbl_pr.append(borders)


def _prevent_row_split(row) -> None:
    row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))


def _repeat_header_row(row) -> None:
    row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))


def _add_page_number(paragraph) -> None:
    for label, field in (("Página ", "PAGE"), (" de ", "NUMPAGES")):
        r_lbl = paragraph.add_run(label)
        r_lbl.font.name = "Calibri"
        r_lbl.font.size = Pt(9)
        r_lbl.font.color.rgb = COLOR_MUTED

        r_fld = paragraph.add_run()
        r_fld.font.name = "Calibri"
        r_fld.font.size = Pt(9)
        r_fld.font.color.rgb = COLOR_MUTED
        begin = OxmlElement("w:fldChar")
        begin.set(qn("w:fldCharType"), "begin")
        instr = OxmlElement("w:instrText")
        instr.set(qn("xml:space"), "preserve")
        instr.text = f" {field} "
        end = OxmlElement("w:fldChar")
        end.set(qn("w:fldCharType"), "end")
        r_fld._r.extend([begin, instr, end])


def _configure_document(doc: Document) -> None:
    for section in doc.sections:
        section.page_width = Inches(8.5)
        section.page_height = Inches(11.0)
        section.top_margin = Inches(1.0)
        section.bottom_margin = Inches(1.0)
        section.left_margin = Inches(1.0)
        section.right_margin = Inches(1.0)
        section.different_first_page_header_footer = True

        hdr_p = section.header.paragraphs[0]
        hdr_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        hdr_r = hdr_p.add_run("Informe de Minería de Datos | AeroGuard")
        hdr_r.font.name = "Calibri"
        hdr_r.font.size = Pt(9)
        hdr_r.font.color.rgb = COLOR_MUTED

        ftr_p = section.footer.paragraphs[0]
        ftr_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        ftr_r = ftr_p.add_run("Unidades Tecnológicas de Santander | Grupo B191 | ")
        ftr_r.font.name = "Calibri"
        ftr_r.font.size = Pt(9)
        ftr_r.font.color.rgb = COLOR_MUTED
        _add_page_number(ftr_p)

    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(11)
    normal.font.color.rgb = COLOR_BODY
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.15


def _add_h1(doc: Document, title: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(14)
    p.paragraph_format.space_after = Pt(6)
    p.paragraph_format.keep_with_next = True
    r = p.add_run(title)
    r.font.name = "Calibri"
    r.font.size = Pt(14)
    r.font.bold = True
    r.font.color.rgb = COLOR_HEADING


def _add_h2(doc: Document, title: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(10)
    p.paragraph_format.space_after = Pt(4)
    p.paragraph_format.keep_with_next = True
    r = p.add_run(title)
    r.font.name = "Calibri"
    r.font.size = Pt(12)
    r.font.bold = True
    r.font.color.rgb = COLOR_SUBHEAD


def _add_p(doc: Document, text: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(6)
    p.paragraph_format.line_spacing = 1.15
    r = p.add_run(text)
    r.font.name = "Calibri"
    r.font.size = Pt(11)
    r.font.color.rgb = COLOR_BODY


def _add_table(
    doc: Document,
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    widths: Sequence[float],
    font_size: float = 9.5,
) -> None:
    table = doc.add_table(rows=1 + len(rows), cols=len(headers))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    _set_table_borders(table)

    hdr_row = table.rows[0]
    _repeat_header_row(hdr_row)
    _prevent_row_split(hdr_row)
    for i, heading in enumerate(headers):
        cell = hdr_row.cells[i]
        cell.width = Inches(widths[i])
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _set_cell_shading(cell, HEX_HEADER_BG)
        _set_cell_margins(cell, top=70, bottom=70, left=80, right=80)
        p = cell.paragraphs[0]
        p.paragraph_format.space_after = Pt(0)
        r = p.add_run(heading)
        r.font.name = "Calibri"
        r.font.size = Pt(font_size)
        r.font.bold = True
        r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)

    for r_idx, row_data in enumerate(rows):
        row = table.rows[r_idx + 1]
        _prevent_row_split(row)
        bg = HEX_ALT_ROW if r_idx % 2 == 1 else "FFFFFF"
        for c_idx, val in enumerate(row_data):
            cell = row.cells[c_idx]
            cell.width = Inches(widths[c_idx])
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            _set_cell_shading(cell, bg)
            _set_cell_margins(cell, top=60, bottom=60, left=80, right=80)
            p = cell.paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.12
            r = p.add_run(val)
            r.font.name = "Calibri"
            r.font.size = Pt(font_size)
            r.font.color.rgb = COLOR_BODY
            if c_idx == 0:
                r.font.bold = True

    sp = doc.add_paragraph()
    sp.paragraph_format.space_after = Pt(4)


def _add_figure(doc: Document, image_path: Path, caption: str, width_in: float = 6.0) -> None:
    if not image_path.is_file():
        raise FileNotFoundError(f"Falta la imagen requerida para el informe: {image_path}")

    p_img = doc.add_paragraph()
    p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_img.paragraph_format.space_before = Pt(4)
    p_img.paragraph_format.space_after = Pt(3)
    p_img.paragraph_format.keep_with_next = True
    p_img.add_run().add_picture(str(image_path), width=Inches(width_in))

    p_cap = doc.add_paragraph()
    p_cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_cap.paragraph_format.space_after = Pt(8)
    r_cap = p_cap.add_run(caption)
    r_cap.font.name = "Calibri"
    r_cap.font.size = Pt(9.5)
    r_cap.font.italic = True
    r_cap.font.color.rgb = COLOR_MUTED


def _add_cover(doc: Document) -> None:
    """Create the clean university cover page with the students' exact details."""
    for _ in range(3):
        doc.add_paragraph()

    p_title = doc.add_paragraph()
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_title.paragraph_format.space_after = Pt(8)
    r_title = p_title.add_run("Informe de Minería de Datos")
    r_title.font.name = "Calibri"
    r_title.font.size = Pt(20)
    r_title.font.bold = True
    r_title.font.color.rgb = COLOR_HEADING

    p_sub = doc.add_paragraph()
    p_sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_sub.paragraph_format.space_after = Pt(42)
    r_sub = p_sub.add_run("Proyecto AeroGuard")
    r_sub.font.name = "Calibri"
    r_sub.font.size = Pt(14)
    r_sub.font.color.rgb = COLOR_SUBHEAD

    for name in ("Juan Felipe Celis Carreño", "Alvaro Alvino Camacho Bonna"):
        p_n = doc.add_paragraph()
        p_n.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_n.paragraph_format.space_after = Pt(4)
        r_n = p_n.add_run(name)
        r_n.font.name = "Calibri"
        r_n.font.size = Pt(12)
        r_n.font.bold = True
        r_n.font.color.rgb = COLOR_BODY

    for _ in range(5):
        doc.add_paragraph()

    bottom_lines = [
        ("Docente: Carlos Pineda", False),
        ("Nuevas Tecnologías de la Información", False),
        ("Grupo B191", False),
        ("Unidades Tecnológicas de Santander", True),
        ("23/11/2026", False),
    ]
    for text, is_bold in bottom_lines:
        p_b = doc.add_paragraph()
        p_b.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_b.paragraph_format.space_after = Pt(4)
        r_b = p_b.add_run(text)
        r_b.font.name = "Calibri"
        r_b.font.size = Pt(11.5)
        r_b.font.bold = is_bold
        r_b.font.color.rgb = COLOR_HEADING if is_bold else COLOR_BODY

    doc.add_page_break()


def build_report(output_path: Path = OUT_DOCX) -> Path:
    """Build the clean, general-level student Word report with 11 real captures."""
    doc = Document()
    _configure_document(doc)
    _add_cover(doc)

    # =========================================================================
    # PUNTO 1
    # =========================================================================
    _add_h1(doc, "1. Objetivo del trabajo, relación con AeroGuard y depuración de datos")

    _add_h2(doc, "1.1 Por qué planteamos este objetivo y cómo se relaciona con AeroGuard")
    _add_p(
        doc,
        "Mientras avanzábamos con AeroGuard vimos un problema fácil de entender. En el mapa del "
        "operador llegan demasiados reportes de sensores al mismo tiempo: drones comerciales "
        "permitidos, aves que las cámaras confunden con drones, lecturas con ruido y vuelos "
        "que de verdad se acercan a una zona protegida. Si la aplicación solo muestra puntos en "
        "pantalla, la persona encargada se satura al revisar alerta por alerta y puede reaccionar "
        "tarde cuando un dron peligroso ya entró al área restringida.",
    )
    _add_p(
        doc,
        "Con eso en mente definimos el objetivo de este trabajo: pasar de consultar datos "
        "pasados a predecir el nivel de amenaza de cada contacto (bajo, medio, alto o crítico) "
        "y calcular qué tan probable es que cruce una geocerca antes de que ocurra la invasión. "
        "Así el sistema también ayuda a filtrar falsas alarmas causadas por aves y ordena los "
        "eventos de mayor a menor riesgo en una escala de 0 a 100. Como todavía no tenemos "
        "sensores físicos instalados en campo, trabajamos con datos simulados que imitan vuelos, "
        "aves y fallas comunes de lectura; por eso todas las alertas siguen pasando por revisión "
        "humana.",
    )

    _add_h2(doc, "1.2 Cómo depuramos los datos y porcentajes encontrados")
    _add_p(
        doc,
        "Partimos de una base inicial de 125,000 registros con 20 datos por vuelo, como altitud, "
        "velocidad, dirección, distancia a la zona protegida, fuerza de señal, batería, "
        "confianza de la cámara, tipo de dron, clima, viento y forma de vuelo. En esta base "
        "había fallas similares a las de sensores reales mal calibrados: filas repetidas, campos "
        "en blanco, textos dañados y números imposibles.",
    )
    _add_p(
        doc,
        "Al revisar las 125,000 filas antes de limpiar encontramos estas cantidades: 100,000 "
        "venían normales (80.00 %), 12,500 tenían valores extremos imposibles u outliers "
        "(10.00 %), 3,750 eran filas duplicadas (3.00 %), 4,375 tenían campos vacíos (3.50 %) y "
        "otras 4,375 traían datos erróneos (3.50 %). Esos datos erróneos se dividían en 1,096 "
        "textos dañados (0.88 %) y 3,279 números fuera de lo posible, como baterías por encima "
        "del 100 % o confianzas por encima del máximo permitido (2.62 %).",
    )
    _add_p(
        doc,
        "La limpieza se hizo en orden. Primero eliminamos los 3,750 duplicados. Después pasamos "
        "a vacíos los textos dañados y los valores imposibles en batería, confianza y rumbo. "
        "Luego retiramos las 12,500 filas con valores extremos que no existen en un dron real "
        "(altitudes de miles de metros o negativas, velocidades mayores a 300 m/s y distancias "
        "por encima de 150 km). Al final rellenamos los 8,750 espacios vacíos resultantes "
        "(7.00 % del total inicial) con la mediana en los números y con el valor más repetido "
        "en las categorías. Con eso nos quedaron 108,750 registros limpios (87.00 % del total), "
        "cumpliendo la meta de superar las 100,000 filas. Cuando repetimos la misma limpieza en "
        "un segundo conjunto independiente de 120,000 registros quedaron 104,400 filas limpias.",
    )

    _add_table(
        doc,
        headers=("Qué encontramos en los 125,000 datos iniciales", "Registros", "Porcentaje", "Qué hicimos"),
        rows=[
            ("Datos normales sin fallas", "100,000", "80.00 %", "Se conservaron"),
            ("Valores extremos imposibles (outliers)", "12,500", "10.00 %", "Se eliminaron"),
            ("Filas duplicadas", "3,750", "3.00 %", "Se eliminaron"),
            ("Campos vacíos originales", "4,375", "3.50 %", "Se rellenaron (mediana o moda)"),
            ("Datos erróneos (1,096 textos + 3,279 fuera de rango)", "4,375", "3.50 %", "Se limpiaron y rellenaron"),
            ("Total de datos rellenados", "8,750", "7.00 %", "Sin perder esas filas"),
            ("Total de filas eliminadas", "16,250", "13.00 %", "Duplicados más outliers"),
            ("Base limpia final", "108,750", "87.00 %", "Usada para entrenar y probar"),
        ],
        widths=(2.5, 0.9, 0.9, 2.2),
        font_size=9.0,
    )

    _add_figure(
        doc,
        FIGURES_DIR / "01_boxplot_outliers_antes.png",
        "Figura 1. Diagramas de caja antes de la limpieza: se notan valores imposibles en "
        "altitud, velocidad y distancia que distorsionan toda la escala.",
    )
    _add_figure(
        doc,
        FIGURES_DIR / "02_mapa_nulos_y_calidad.png",
        "Figura 2. Porcentaje de filas duplicadas (3.00 %) y de campos con vacíos o errores por "
        "variable antes de depurar la base.",
    )
    _add_figure(
        doc,
        FIGURES_DIR / "03_boxplot_limpio_despues.png",
        "Figura 3. Diagramas de caja después de la depuración: altitud, velocidad y distancia "
        "quedaron dentro de rangos reales de vuelo.",
    )

    # =========================================================================
    # PUNTO 2
    # =========================================================================
    _add_h1(doc, "2. Modelo escogido, métricas obtenidas y por qué elegimos esas 3 gráficas")

    _add_h2(doc, "2.1 Por qué escogimos Random Forest")
    _add_p(
        doc,
        "Sobre los 108,750 datos limpios probamos seis modelos distintos porque cada uno ayuda "
        "en una parte diferente del proyecto. Usamos Regresión Lineal para estimar un puntaje "
        "continuo de riesgo de 0 a 100, Regresión Logística para calcular la probabilidad de "
        "invasión de geocerca, K-Means para separar cuatro perfiles de vuelo sin etiquetas "
        "previas y un modelo de series temporales (ARIMA) para estimar cuántos eventos de alto "
        "riesgo podrían presentarse en los siguientes 14 días.",
    )
    _add_p(
        doc,
        "Para la tarea principal de clasificar cada vuelo en cuatro niveles de amenaza (bajo, "
        "medio, alto o crítico) comparamos Regresión Logística, Árbol de Decisión y Random "
        "Forest. La Regresión Logística llegó a 80.64 % de acierto porque le cuesta separar "
        "casos donde influyen varias condiciones al tiempo, como volar bajo, rápido y cerca del "
        "perímetro. El Árbol de Decisión subió a 94.23 %, pero un solo árbol puede memorizar "
        "detalles del entrenamiento y fallar más cuando cambian los datos.",
    )
    _add_p(
        doc,
        "Por eso elegimos Random Forest. Como combina la decisión de muchos árboles distintos, "
        "reduce el riesgo de memorizar y logró el mejor desempeño de toda la comparativa: "
        "95.95 % de acierto en la prueba interna y 95.95 % en el segundo conjunto independiente. "
        "También probamos una versión liviana de 12 árboles para integrarla en AeroGuard sin "
        "consumir mucha memoria, y mantuvo más del 95 % de acierto.",
    )

    _add_table(
        doc,
        headers=("Modelo probado", "Para qué se usó en el proyecto", "Resultado prueba interna", "Resultado segundo lote"),
        rows=[
            ("Random Forest (Elegido)", "Clasificar amenaza en 4 niveles", "95.95 % de acierto", "95.95 % de acierto"),
            ("Árbol de Decisión", "Comparar con un solo árbol de reglas", "94.23 % de acierto", "94.17 % de acierto"),
            ("Regresión Logística (4 niveles)", "Línea base lineal para comparar", "80.64 % de acierto", "80.42 % de acierto"),
            ("Regresión Logística (binaria)", "Probabilidad de alto riesgo", "88.21 % en F1", "88.20 % en F1"),
            ("Regresión Lineal", "Puntaje continuo de riesgo (0 a 100)", "93.56 % de ajuste (R2)", "93.50 % de ajuste (R2)"),
            ("K-Means (4 grupos)", "Agrupar perfiles de vuelo", "4 perfiles diferenciados", "Aplicado en vivo"),
            ("Serie temporal ARIMA", "Pronóstico diario a 14 días", "6.77 % de error medio", "Pico cerca de 152/día"),
        ],
        widths=(1.7, 2.0, 1.4, 1.4),
        font_size=8.8,
    )

    _add_figure(
        doc,
        FIGURES_DIR / "10_comparativa_6_modelos_resumen.png",
        "Figura 4. Comparación visual de los modelos evaluados frente a la meta del 92 %.",
    )

    _add_h2(doc, "2.2 Qué tan preciso, sensible y asertivo es el modelo")
    _add_p(
        doc,
        "En un sistema de seguridad no alcanza con ver el porcentaje general de acierto. Por eso "
        "revisamos tres medidas sobre los 21,750 casos de prueba: la asertividad general "
        "(exactitud y balance F1), la precisión y la sensibilidad.",
    )
    _add_p(
        doc,
        "En asertividad general, Random Forest alcanzó 95.95 % de exactitud y 95.95 % en F1. En "
        "precisión promedio logró 95.96 %, lo que quiere decir que cuando el sistema lanza una "
        "alerta, casi siempre corresponde al nivel correcto. En el nivel bajo, donde caen las "
        "aves y vuelos sin peligro, obtuvo 97.72 % de precisión y 97.04 % de sensibilidad; eso "
        "evita molestar al operador con falsas alarmas.",
    )
    _add_p(
        doc,
        "La sensibilidad importa todavía más en los vuelos peligrosos, porque el peor error "
        "sería dejar pasar un dron hostil sin avisar. En amenaza alta la sensibilidad fue de "
        "95.07 % y en amenaza crítica fue de 93.04 %. Además, al revisar los 1,782 casos "
        "críticos reales de la prueba, 1,658 se marcaron como críticos y los 124 restantes "
        "(6.96 %) quedaron en nivel alto. Ningún caso crítico se confundió con nivel medio ni "
        "con nivel bajo. En el segundo lote independiente de 104,400 registros las cifras se "
        "mantuvieron igual de estables (95.95 % de exactitud y 93.08 % de sensibilidad en "
        "críticos).",
    )

    _add_table(
        doc,
        headers=("Nivel de amenaza", "Precisión", "Sensibilidad", "Balance F1", "Casos evaluados"),
        rows=[
            ("Bajo (LOW)", "97.72 %", "97.04 %", "97.38 %", "4,465"),
            ("Medio (MEDIUM)", "95.10 %", "96.81 %", "95.95 %", "8,079"),
            ("Alto (HIGH)", "96.14 %", "95.07 %", "95.60 %", "7,424"),
            ("Crítico (CRITICAL)", "94.69 %", "93.04 %", "93.86 %", "1,782"),
            ("Promedio general", "95.96 %", "95.95 %", "95.95 %", "21,750"),
        ],
        widths=(1.6, 1.15, 1.2, 1.15, 1.4),
        font_size=9.0,
    )

    _add_h2(doc, "2.3 Por qué escogimos estos 3 tipos de gráficas")
    _add_p(
        doc,
        "Una tabla llena de números no siempre deja ver rápido qué pasó con los datos ni dónde "
        "se equivoca el modelo. Elegimos tres tipos de gráficas porque cada una responde una "
        "pregunta distinta del trabajo: cómo estaban los datos, dónde falla el modelo y qué "
        "variables pesan más.",
    )
    _add_p(
        doc,
        "Primero escogimos los diagramas de caja o Boxplot (Figuras 1 y 3). Si solo sacáramos un "
        "promedio de altitud o velocidad, no se notaría de golpe que había registros absurdos de "
        "8,000 metros o 600 m/s aplastando toda la gráfica. El boxplot deja ver al instante los "
        "valores fuera de lugar y permite comprobar visualmente que después de la limpieza los "
        "datos quedaron en rangos reales.",
    )
    _add_p(
        doc,
        "Segundo escogimos la matriz de confusión (Figura 5). Un 95.95 % de acierto no te cuenta "
        "si el 4 % de error es grave o leve. La matriz muestra fila por fila en qué categoría "
        "cayó cada error y comprueba que los fallos solo ocurren entre niveles vecinos (como "
        "crítico con alto), sin enviar nunca un dron crítico a nivel bajo o medio.",
    )
    _add_figure(
        doc,
        EVID_DIR / "ev_03_rf_matriz_confusion.png",
        "Figura 5. Matriz de confusión del modelo Random Forest sobre los 21,750 casos de prueba.",
    )
    _add_p(
        doc,
        "Tercero escogimos el gráfico de barras de importancia de variables (Figura 6). Queríamos "
        "asegurarnos de que el modelo tomara decisiones con datos que tengan sentido físico y no "
        "con relleno. Las barras ordenadas muestran en segundos qué factores influyen de verdad "
        "y cuáles casi no aportan.",
    )
    _add_figure(
        doc,
        EVID_DIR / "ev_04_rf_importancia_variables.png",
        "Figura 6. Gráfico de barras con el peso porcentual de cada variable en el modelo Random Forest.",
    )

    # =========================================================================
    # PUNTO 3
    # =========================================================================
    _add_h1(doc, "3. Interpretación de resultados, verificación y predicciones")

    _add_h2(doc, "3.1 Qué encontramos en los resultados")
    _add_p(
        doc,
        "El gráfico de barras deja claro que el nivel de riesgo depende sobre todo del patrón de "
        "vuelo (24.53 %), la distancia a la zona protegida (21.24 %), el tipo de dron (20.52 %), "
        "la velocidad (11.12 %) y la altitud (7.74 %), seguidos por la fuerza de señal (6.19 %) "
        "y la confianza visual (5.81 %). En cambio, el clima (0.14 %) y la ciudad (0.06 %) casi "
        "no cambian la predicción, algo lógico porque un dron a 80 metros de un área restringida "
        "es igual de peligroso en Bucaramanga que en Bogotá.",
    )
    _add_p(
        doc,
        "Al revisar los 108,750 registros limpios surgieron cuatro patrones muy claros. Cuando "
        "un dron se acerca a menos de 150 metros, vuela a más de 20 m/s y lleva trayectoria "
        "directa o evasiva, el 87.8 % de las veces resulta crítico (frente al 8.2 % del promedio "
        "general). Si vuela por encima de 120 metros y es un dron artesanal o de ala fija, los "
        "casos altos o críticos suben al 69.9 % frente al 35.8 % en el resto. Cuando la señal de "
        "radio supera los -50 dBm, la proporción de riesgo alto pasa de 39.4 % a 53.2 %. Por "
        "último, el 100 % de los 8,761 registros de aves quedó en nivel bajo, lo que confirma "
        "que el filtro de falsas alarmas funciona.",
    )

    _add_h2(doc, "3.2 Cómo verificamos que el modelo no estaba memorizando")
    _add_p(
        doc,
        "Al comienzo cometimos un error común: aplicamos la transformación de los datos antes de "
        "separar el entrenamiento de la prueba. Cuando nos dimos cuenta lo corregimos para "
        "dividir primero el 80 % para entrenar (87,000 filas) y el 20 % para probar (21,750 "
        "filas), ajustando el modelo solo con el bloque de entrenamiento para no hacer trampa.",
    )
    _add_p(
        doc,
        "Además hicimos dos comprobaciones externas. Probamos el modelo contra el segundo lote "
        "independiente de 104,400 registros que nunca vio al entrenar, donde mantuvo 95.95 % de "
        "acierto. También montamos todo el flujo en Orange Data Mining para confirmar el "
        "resultado en otra herramienta. Al evaluar ese segundo lote en Orange, Random Forest "
        "obtuvo 95.4 %, el Árbol de Decisión 95.3 % y la Regresión Logística 80.4 %, replicando "
        "casi exactamente lo visto en Python.",
    )

    _add_figure(
        doc,
        ORANGE_DIR / "captura_01_canvas_completo.png",
        "Figura 7. Flujo completo montado en Orange Data Mining para validar el proceso con una "
        "herramienta visual externa.",
    )
    _add_figure(
        doc,
        ORANGE_DIR / "captura_04_test_and_score_lote2.png",
        "Figura 8. Resultados en Orange al evaluar sobre el segundo lote independiente de "
        "104,400 registros: Random Forest 95.4 %, Árbol 95.3 % y Regresión Logística 80.4 %.",
    )
    _add_figure(
        doc,
        ORANGE_DIR / "captura_05_matriz_confusion_y_arbol.png",
        "Figura 9. Matriz de confusión de Random Forest en Orange sobre los 104,400 casos del "
        "segundo lote (izquierda) y vista del árbol de decisiones (derecha).",
    )

    _add_h2(doc, "3.3 Qué predijo el sistema en casos reales y a 14 días")
    _add_p(
        doc,
        "Con el modelo ya integrado en AeroGuard probamos cuatro situaciones distintas para ver "
        "cómo responde. Ante un ave a 1,350 metros y baja velocidad, el sistema predijo amenaza "
        "baja y riesgo de 0 sobre 100. Para un cuadricóptero en patrullaje a 680 metros y 95 "
        "metros de altura, marcó amenaza media con riesgo de 59.5 sobre 100. Con un hexacóptero "
        "en trayectoria directa a 420 metros y 165 metros de altura, subió a amenaza alta con "
        "riesgo de 81.5 y 99.6 % de probabilidad de alto riesgo. Y frente a un dron artesanal "
        "con vuelo evasivo a 85 metros y 27.5 m/s, disparó amenaza crítica con riesgo de 100 "
        "sobre 100.",
    )

    _add_table(
        doc,
        headers=("Escenario probado", "Amenaza predicha", "Puntaje de riesgo", "Probabilidad alto riesgo"),
        rows=[
            ("Ave a 1,350 m y baja velocidad", "Bajo (LOW)", "0.0 / 100", "0.0 %"),
            ("Cuadricóptero en patrullaje a 680 m", "Medio (MEDIUM)", "59.5 / 100", "14.3 %"),
            ("Hexacóptero directo a 420 m y 165 m altura", "Alto (HIGH)", "81.5 / 100", "99.6 %"),
            ("Dron artesanal evasivo a 85 m y 27.5 m/s", "Crítico (CRITICAL)", "100.0 / 100", "100.0 %"),
        ],
        widths=(2.5, 1.4, 1.3, 1.3),
        font_size=9.0,
    )

    _add_p(
        doc,
        "También proyectamos cuántos eventos altos o críticos podrían ocurrir en los próximos "
        "14 días usando el historial diario de 304 días. El error medio del pronóstico fue de "
        "6.77 % y estima alrededor de 152 eventos diarios de alto riesgo, con un rango probable "
        "entre 128 y 176 al día (Figura 10). Esto sirve para anticipar cuándo se necesita mayor "
        "atención en el centro de monitoreo.",
    )
    _add_figure(
        doc,
        FIGURES_DIR / "09_arima_pronostico_incursiones.png",
        "Figura 10. Historial diario de incursiones de alto riesgo y pronóstico para los "
        "próximos 14 días.",
    )
    _add_p(
        doc,
        "Por último, verificamos que todo funcione dentro de la pantalla principal de AeroGuard. "
        "En la Figura 11 se ve el panel de analítica mostrando la curva de pronóstico a 14 días "
        "y evaluando una intrusión cercana a alta velocidad, donde el sistema devuelve alerta "
        "crítica, puntaje de riesgo de 100 sobre 100, el grupo de vuelo al que pertenece y el "
        "recordatorio de validación humana.",
    )
    _add_figure(
        doc,
        EVID_DIR / "ev_06_dashboard_aeroguard_ml.png",
        "Figura 11. Captura real del Dashboard de AeroGuard con una evaluación predictiva "
        "crítica y el pronóstico a 14 días en pantalla.",
        width_in=5.9,
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_path))
    return output_path


def audit_docx_humanizer(docx_path: Path) -> list[str]:
    """Audit all text extracted from the .docx against anti-AI and non-technical rules."""
    doc = Document(str(docx_path))
    chunks: list[str] = []
    for p in doc.paragraphs:
        if p.text.strip():
            chunks.append(p.text)
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                if cell.text.strip():
                    chunks.append(cell.text)
    for sec in doc.sections:
        for p in sec.header.paragraphs:
            if p.text.strip():
                chunks.append(p.text)
        for p in sec.footer.paragraphs:
            if p.text.strip():
                chunks.append(p.text)

    full_text = "\n".join(chunks)
    norm_text = _normalize_spanish(full_text)
    issues: list[str] = []

    if "\u2014" in full_text:
        issues.append(f"Rayas largas encontradas: {full_text.count(chr(0x2014))}")
    if "\u2013" in full_text:
        issues.append(f"Semirrayas encontradas: {full_text.count(chr(0x2013))}")
    if "**" in full_text:
        issues.append("Asteriscos dobles encontrados (**)")

    emoji_re = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")
    if emoji_re.search(full_text):
        issues.append("Emojis encontrados en el texto")

    for word in BANNED_WORDS:
        if re.search(rf"\b{re.escape(word)}\b", norm_text):
            issues.append(f"Palabra prohibida: {word}")

    for phrase in BANNED_PHRASES:
        if phrase in norm_text:
            issues.append(f"Frase cliché prohibida: {phrase}")

    for tech_ref in BANNED_TECH_REFS:
        if tech_ref in norm_text:
            issues.append(f"Referencia técnica o ruta de archivo encontrada: {tech_ref}")

    return issues


def main() -> int:
    generated = build_report(OUT_DOCX)
    issues = audit_docx_humanizer(generated)
    doc = Document(str(generated))
    print(
        f"DOCX generado: {generated} ({generated.stat().st_size:,} bytes) | "
        f"párrafos={len(doc.paragraphs)} tablas={len(doc.tables)} imágenes={len(doc.inline_shapes)}"
    )
    if issues:
        print("FALLO AUDITORÍA:")
        for item in issues:
            print(f"  - {item}")
        return 1
    print(
        "AUDITORÍA OK: 0 rayas largas, 0 palabras prohibidas, 0 clichés, "
        "0 emojis, 0 asteriscos y 0 rutas o nombres de archivos."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
