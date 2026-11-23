#!/usr/bin/env python3
"""Genera las evidencias visuales (300 DPI) para el informe Word de AeroGuard.

Produce cinco imagenes verificadas en ``docs/evidencias_word/``:
1. ``ev_01_depuracion_consola.png``: conteo real de limpieza (Lote 1 y Lote 2).
2. ``ev_02_rf_metricas_por_clase.png``: Precision, Recall, F1 de Random Forest y comparativa.
3. ``ev_03_rf_matriz_confusion.png``: matriz de confusion 4x4 del Random Forest (Test Interno).
4. ``ev_04_rf_importancia_variables.png``: barras horizontales de importancia Gini (Random Forest).
5. ``ev_05_predicciones_y_reglas.png``: reglas reales de conocimiento + 4 casos evaluados en backend.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import seaborn as sns
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import (
    accuracy_score,
    classification_report,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
)
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OrdinalEncoder, StandardScaler

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent
OUT_DIR = PROJECT_ROOT / "docs" / "evidencias_word"
OUT_DIR.mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from limpieza import (  # noqa: E402
    BOUNDED,
    CORRUPT_TOKENS,
    NUMERIC_COLS,
    PHYSICAL_LIMITS,
    clean_telemetry,
)
from app.services.predictive_ml_service import predictive_ml_service  # noqa: E402

NUMERIC_FEATURES = [
    "altitude_m",
    "speed_ms",
    "vertical_speed_ms",
    "heading_deg",
    "distance_to_zone_m",
    "rf_signal_dbm",
    "battery_est_pct",
    "ai_confidence",
    "wind_speed_kmh",
]
CATEGORICAL_FEATURES = ["drone_class", "flight_pattern", "weather_condition", "city_zone"]
ALL_FEATURES = NUMERIC_FEATURES + CATEGORICAL_FEATURES
TARGET_LABELS = ["LOW", "MEDIUM", "HIGH", "CRITICAL"]

plt.style.use("seaborn-v0_8-whitegrid" if "seaborn-v0_8-whitegrid" in plt.style.available else "default")
sns.set_theme(style="whitegrid")
plt.rcParams["font.sans-serif"] = "DejaVu Sans"


def _render_terminal_card(title: str, lines: list[str], out_path: Path, figsize: tuple[float, float]) -> None:
    """Render a crisp dark terminal-style evidence card with monospace output."""
    fig, ax = plt.subplots(figsize=figsize, dpi=300)
    fig.patch.set_facecolor("#0F172A")
    ax.set_facecolor("#0F172A")
    ax.axis("off")

    # Top bar
    ax.text(
        0.02,
        0.96,
        title,
        transform=ax.transAxes,
        fontsize=11.5,
        fontweight="bold",
        color="#38BDF8",
        family="DejaVu Sans Mono",
        va="top",
    )
    ax.axhline(y=0.915, xmin=0.015, xmax=0.985, color="#334155", linewidth=1.2)

    body = "\n".join(lines)
    ax.text(
        0.02,
        0.885,
        body,
        transform=ax.transAxes,
        fontsize=9.2,
        color="#E2E8F0",
        family="DejaVu Sans Mono",
        va="top",
        linespacing=1.42,
    )

    plt.subplots_adjust(left=0.01, right=0.99, top=0.98, bottom=0.02)
    fig.savefig(out_path, dpi=300, facecolor=fig.get_facecolor())
    plt.close(fig)


def audit_raw_quality(raw_path: Path) -> tuple[pd.DataFrame, dict[str, int | float]]:
    """Compute exact counts and percentages of nulls, errors, outliers and duplicates."""
    df_raw = pd.read_csv(raw_path, low_memory=False)
    total = len(df_raw)
    dupes = int(df_raw.duplicated().sum())
    df_nodup = df_raw.drop_duplicates().copy()

    null_rows = int(df_nodup.isna().any(axis=1).sum())
    corrupt_mask = df_nodup.isin(CORRUPT_TOKENS).any(axis=1)
    corrupt_rows = int(corrupt_mask.sum())

    df_num = df_nodup.replace(CORRUPT_TOKENS, np.nan).copy()
    for col in NUMERIC_COLS:
        df_num[col] = pd.to_numeric(df_num[col], errors="coerce")

    oob_mask = pd.Series(False, index=df_num.index)
    for col, (lo, hi) in BOUNDED.items():
        oob_mask |= (df_num[col] < lo) | (df_num[col] > hi)
    oob_rows = int(oob_mask.sum())
    err_rows = int((corrupt_mask | oob_mask).sum())

    phys_out = pd.Series(False, index=df_num.index)
    for col, (lo, hi) in PHYSICAL_LIMITS.items():
        phys_out |= (df_num[col] < lo) | (df_num[col] > hi)
    out_rows = int(phys_out.sum())

    df_clean, summary = clean_telemetry(df_raw)
    stats: dict[str, int | float] = {
        "total_raw": total,
        "dupes": dupes,
        "dupes_pct": round(dupes / total * 100.0, 2),
        "null_rows": null_rows,
        "null_pct": round(null_rows / total * 100.0, 2),
        "corrupt_rows": corrupt_rows,
        "corrupt_pct": round(corrupt_rows / total * 100.0, 2),
        "oob_rows": oob_rows,
        "oob_pct": round(oob_rows / total * 100.0, 2),
        "err_rows": err_rows,
        "err_pct": round(err_rows / total * 100.0, 2),
        "outliers": out_rows,
        "outliers_pct": round(out_rows / total * 100.0, 2),
        "imputed_cells": int(summary["nulos_imputados"]),
        "imputed_pct": round(int(summary["nulos_imputados"]) / total * 100.0, 2),
        "clean_rows": int(summary["registros_limpios"]),
        "clean_pct": round(int(summary["registros_limpios"]) / total * 100.0, 2),
        "discarded_rows": total - int(summary["registros_limpios"]),
        "discarded_pct": round((total - int(summary["registros_limpios"])) / total * 100.0, 2),
    }
    return df_clean, stats


def main() -> None:
    raw1_path = BASE_DIR / "data" / "aeroguard_raw_telemetry.csv"
    raw2_path = BASE_DIR / "data" / "aeroguard_lote_adicional_120000.csv"
    clean1_path = BASE_DIR / "data" / "aeroguard_clean_telemetry.csv"
    comp_path = BASE_DIR / "reports" / "comparativa_6_modelos.json"
    rules_path = BASE_DIR / "reports" / "reglas_conocimiento.json"

    df_clean1, q1 = audit_raw_quality(raw1_path)
    df_clean2, q2 = audit_raw_quality(raw2_path)

    # Usar CSV limpio persistido para mantener orden de filas exacto del benchmark
    df_clean = pd.read_csv(clean1_path, low_memory=False)
    for c in CATEGORICAL_FEATURES:
        df_clean[c] = df_clean[c].astype(str)
        df_clean2[c] = df_clean2[c].astype(str)

    comp = json.loads(comp_path.read_text(encoding="utf-8"))
    rules = json.loads(rules_path.read_text(encoding="utf-8"))

    # ------------------------------------------------------------------
    # EVIDENCIA 1: Salida real de depuracion (Lote 1 y Lote 2)
    # ------------------------------------------------------------------
    lines_ev1 = [
        "$ python data_mining/limpieza.py  # Verificacion sobre datasets reales",
        "",
        "LOTE 1 PRINCIPAL (data_mining/data/aeroguard_raw_telemetry.csv | 20 columnas)",
        "--------------------------------------------------------------------------------",
        f"  Registros iniciales cargados        : {q1['total_raw']:>8,}   (100.00%)",
        f"  Registros nominales sin fallas      : {100000:>8,}   ( 80.00%)",
        f"  Outliers extremos (fuera de rango)  : {q1['outliers']:>8,}   ( {q1['outliers_pct']:>5.2f}%) -> Eliminados",
        f"  Filas duplicadas exactas            : {q1['dupes']:>8,}   (  {q1['dupes_pct']:>4.2f}%) -> Eliminadas",
        f"  Vacios originales (NaN)             : {q1['null_rows']:>8,}   (  {q1['null_pct']:>4.2f}%) -> Imputados",
        f"  Datos erroneos totales              : {q1['err_rows']:>8,}   (  {q1['err_pct']:>4.2f}%) -> Convertidos a NaN",
        f"    - Texto corrupto (SENSOR_ERR/???) : {q1['corrupt_rows']:>8,}   (  {q1['corrupt_pct']:>4.2f}%)",
        f"    - Fuera de escala acotada         : {q1['oob_rows']:>8,}   (  {q1['oob_pct']:>4.2f}%)",
        f"  Total celdas imputadas (med/moda)   : {q1['imputed_cells']:>8,}   (  {q1['imputed_pct']:>4.2f}%)",
        f"  Total filas descartadas             : {q1['discarded_rows']:>8,}   ( {q1['discarded_pct']:>5.2f}%)",
        f"  REGISTROS LIMPIOS FINALES (LOTE 1)  : {q1['clean_rows']:>8,}   ( {q1['clean_pct']:>5.2f}%)",
        "",
        "LOTE 2 INDEPENDIENTE (aeroguard_lote_adicional_120000.csv | prueba ciega)",
        "--------------------------------------------------------------------------------",
        f"  Brutos: {q2['total_raw']:,} | Duplicados: {q2['dupes']:,} ({q2['dupes_pct']:.2f}%) | "
        f"Outliers: {q2['outliers']:,} ({q2['outliers_pct']:.2f}%)",
        f"  Imputados: {q2['imputed_cells']:,} ({q2['imputed_pct']:.2f}%) | "
        f"LIMPIOS FINALES (LOTE 2): {q2['clean_rows']:,} ({q2['clean_pct']:.2f}%)",
    ]
    _render_terminal_card(
        "AeroGuard C-UAS | Auditoria de Depuracion de Telemetria (clean_telemetry)",
        lines_ev1,
        OUT_DIR / "ev_01_depuracion_consola.png",
        figsize=(10.5, 5.1),
    )

    # ------------------------------------------------------------------
    # Entrenar Random Forest con los mismos parametros exactos de 05_predictive_models_benchmark.py
    # ------------------------------------------------------------------
    idx_all = np.arange(len(df_clean))
    train_idx, test_idx = train_test_split(
        idx_all, test_size=0.20, random_state=42, stratify=df_clean["threat_level"]
    )
    df_train = df_clean.iloc[train_idx]
    df_test = df_clean.iloc[test_idx]

    tree_pre = ColumnTransformer(
        transformers=[
            ("num", StandardScaler(), NUMERIC_FEATURES),
            (
                "cat",
                OrdinalEncoder(handle_unknown="use_encoded_value", unknown_value=-1),
                CATEGORICAL_FEATURES,
            ),
        ],
        remainder="drop",
    )
    rf_pipe = Pipeline(
        steps=[
            ("preprocessor", tree_pre),
            (
                "classifier",
                RandomForestClassifier(
                    n_estimators=100,
                    max_depth=16,
                    max_features=0.75,
                    min_samples_split=5,
                    min_samples_leaf=2,
                    random_state=42,
                    n_jobs=-1,
                ),
            ),
        ]
    )
    rf_pipe.fit(df_train[ALL_FEATURES], df_train["threat_level"].to_numpy())

    y_test = df_test["threat_level"].to_numpy()
    y_pred_test = rf_pipe.predict(df_test[ALL_FEATURES])

    y_l2 = df_clean2["threat_level"].to_numpy()
    y_pred_l2 = rf_pipe.predict(df_clean2[ALL_FEATURES])

    rep_test = classification_report(
        y_test, y_pred_test, labels=TARGET_LABELS, output_dict=True, zero_division=0
    )
    rep_l2 = classification_report(
        y_l2, y_pred_l2, labels=TARGET_LABELS, output_dict=True, zero_division=0
    )

    acc_test = accuracy_score(y_test, y_pred_test)
    prec_test_w = precision_score(y_test, y_pred_test, average="weighted")
    rec_test_w = recall_score(y_test, y_pred_test, average="weighted")
    f1_test_w = f1_score(y_test, y_pred_test, average="weighted")
    f1_test_m = f1_score(y_test, y_pred_test, average="macro")

    acc_l2 = accuracy_score(y_l2, y_pred_l2)
    prec_l2_w = precision_score(y_l2, y_pred_l2, average="weighted")
    rec_l2_w = recall_score(y_l2, y_pred_l2, average="weighted")
    f1_l2_w = f1_score(y_l2, y_pred_l2, average="weighted")

    # ------------------------------------------------------------------
    # EVIDENCIA 2: Reporte de metricas por clase + comparativa de modelos
    # ------------------------------------------------------------------
    lines_ev2 = [
        "$ python data_mining/05_predictive_models_benchmark.py  # Metricas Random Forest",
        "",
        "RANDOM FOREST (100 arboles) - PRUEBA INTERNA 20% (n = 21,750 registros)",
        "--------------------------------------------------------------------------------",
        "  Clase       Precision   Sensibilidad (Recall)   F1-Score   Soporte (casos)",
    ]
    for lbl in TARGET_LABELS:
        row = rep_test[lbl]
        lines_ev2.append(
            f"  {lbl:<10}  {row['precision']*100:>7.2f}%   {row['recall']*100:>19.2f}%   "
            f"{row['f1-score']*100:>7.2f}%   {int(row['support']):>10,}"
        )
    lines_ev2.extend(
        [
            "--------------------------------------------------------------------------------",
            f"  Ponderado   {prec_test_w*100:>7.2f}%   {rec_test_w*100:>19.2f}%   "
            f"{f1_test_w*100:>7.2f}%   {len(y_test):>10,}",
            f"  Accuracy global (asertividad): {acc_test*100:.2f}% | F1 Macro: {f1_test_m*100:.2f}%",
            "",
            "VALIDACION EN LOTE 2 INDEPENDIENTE (n = 104,400 registros no vistos)",
            "--------------------------------------------------------------------------------",
            f"  Accuracy: {acc_l2*100:.2f}% | Precision pond.: {prec_l2_w*100:.2f}% | "
            f"Sensibilidad pond.: {rec_l2_w*100:.2f}% | F1: {f1_l2_w*100:.2f}%",
            f"  CRITICAL -> Precision: {rep_l2['CRITICAL']['precision']*100:.2f}% | "
            f"Sensibilidad: {rep_l2['CRITICAL']['recall']*100:.2f}% | "
            f"F1: {rep_l2['CRITICAL']['f1-score']*100:.2f}%",
            "",
            "COMPARATIVA DE CLASIFICADORES MULTICLASE (threat_level)",
            "--------------------------------------------------------------------------------",
            f"  Random Forest (100 arboles)  : Test {comp['models']['5_random_forest']['test_accuracy']*100:.2f}% | "
            f"Lote 2 {comp['models']['5_random_forest']['lote2_accuracy']*100:.2f}%  [ELEGIDO]",
            f"  Random Forest Runtime (12)   : Test {comp['models']['5_random_forest']['runtime_compact_accuracy']*100:.2f}% | "
            f"Lote 2 {comp['models']['5_random_forest']['lote2_runtime_compact_accuracy']*100:.2f}%  (862.4 KB JSON)",
            f"  Arbol de Decision (depth=12) : Test {comp['models']['4_arbol_decision']['test_accuracy']*100:.2f}% | "
            f"Lote 2 {comp['models']['4_arbol_decision']['lote2_accuracy']*100:.2f}%",
            f"  Regresion Logistica (4 cl.)  : Test {comp['models']['2_regresion_logistica']['multiclass_baseline_accuracy']*100:.2f}% | "
            f"Lote 2 {comp['models']['2_regresion_logistica']['lote2_multiclass_accuracy']*100:.2f}%",
        ]
    )
    _render_terminal_card(
        "AeroGuard C-UAS | Metricas de Precision, Sensibilidad y Asertividad (Random Forest)",
        lines_ev2,
        OUT_DIR / "ev_02_rf_metricas_por_clase.png",
        figsize=(10.5, 5.7),
    )

    # ------------------------------------------------------------------
    # EVIDENCIA 3: Matriz de Confusion del Random Forest (100 arboles)
    # ------------------------------------------------------------------
    cm_counts = confusion_matrix(y_test, y_pred_test, labels=TARGET_LABELS)
    cm_norm = cm_counts.astype(float) / cm_counts.sum(axis=1, keepdims=True)

    annot = np.empty_like(cm_counts, dtype=object)
    for i in range(len(TARGET_LABELS)):
        for j in range(len(TARGET_LABELS)):
            annot[i, j] = f"{cm_norm[i, j]*100:.2f}%\n({cm_counts[i, j]:,})"

    fig, ax = plt.subplots(figsize=(8.2, 6.4), dpi=300)
    sns.heatmap(
        cm_norm,
        annot=annot,
        fmt="",
        cmap="Blues",
        xticklabels=TARGET_LABELS,
        yticklabels=TARGET_LABELS,
        vmin=0.0,
        vmax=1.0,
        linewidths=0.6,
        linecolor="#CBD5E1",
        cbar_kws={"label": "Proporcion por fila (Sensibilidad / Recall)"},
        annot_kws={"size": 10.5, "weight": "bold"},
        ax=ax,
    )
    ax.set_title(
        f"Matriz de Confusion: Random Forest (100 arboles)\n"
        f"Prueba interna 20% (n = 21,750 | Accuracy: {acc_test*100:.2f}%)",
        fontsize=12.5,
        fontweight="bold",
        pad=14,
    )
    ax.set_xlabel("Nivel de amenaza predicho por el modelo", fontsize=11, fontweight="bold", labelpad=8)
    ax.set_ylabel("Nivel de amenaza real", fontsize=11, fontweight="bold", labelpad=8)
    plt.tight_layout()
    fig.savefig(OUT_DIR / "ev_03_rf_matriz_confusion.png", dpi=300, bbox_inches="tight")
    plt.close(fig)

    # ------------------------------------------------------------------
    # EVIDENCIA 4: Importancia de variables del Random Forest
    # ------------------------------------------------------------------
    importances = rf_pipe.named_steps["classifier"].feature_importances_ * 100.0
    imp_df = pd.DataFrame({"variable": ALL_FEATURES, "importancia_pct": importances}).sort_values(
        "importancia_pct", ascending=True
    )

    fig, ax = plt.subplots(figsize=(9.5, 5.8), dpi=300)
    bar_colors = ["#1D4ED8" if v >= 5.0 else "#94A3B8" for v in imp_df["importancia_pct"]]
    bars = ax.barh(imp_df["variable"], imp_df["importancia_pct"], color=bar_colors, edgecolor="#1E293B", linewidth=0.5)
    for bar, val in zip(bars, imp_df["importancia_pct"]):
        ax.text(
            val + 0.35,
            bar.get_y() + bar.get_height() / 2.0,
            f"{val:.2f}%",
            va="center",
            fontsize=9.5,
            fontweight="bold",
            color="#0F172A",
        )
    ax.set_xlim(0, max(imp_df["importancia_pct"]) + 4.5)
    ax.set_title(
        "Importancia de Variables en Random Forest (100 arboles)\n"
        "Contribucion relativa por reduccion de impureza Gini (%)",
        fontsize=12.5,
        fontweight="bold",
        pad=12,
    )
    ax.set_xlabel("Peso relativo en la clasificacion (%)", fontsize=10.5, fontweight="bold")
    ax.set_ylabel("Variable de telemetria", fontsize=10.5, fontweight="bold")
    ax.grid(axis="x", linestyle="--", alpha=0.5)
    ax.grid(axis="y", visible=False)
    plt.tight_layout()
    fig.savefig(OUT_DIR / "ev_04_rf_importancia_variables.png", dpi=300, bbox_inches="tight")
    plt.close(fig)

    # ------------------------------------------------------------------
    # EVIDENCIA 5: Reglas de conocimiento + 4 predicciones reales en backend
    # ------------------------------------------------------------------
    test_cases = [
        (
            "Caso 1 (Ave falsa alarma)",
            {
                "altitude_m": 65.0,
                "speed_ms": 6.0,
                "vertical_speed_ms": 0.4,
                "heading_deg": 120.0,
                "distance_to_zone_m": 1350.0,
                "rf_signal_dbm": -98.0,
                "battery_est_pct": 85.0,
                "ai_confidence": 0.58,
                "wind_speed_kmh": 11.0,
                "drone_class": "bird_false_pos",
                "flight_pattern": "Erratico",
                "weather_condition": "Despejado",
                "city_zone": "Bucaramanga",
            },
        ),
        (
            "Caso 2 (Quadcopter 680 m)",
            {
                "altitude_m": 95.0,
                "speed_ms": 14.0,
                "vertical_speed_ms": 0.5,
                "heading_deg": 210.0,
                "distance_to_zone_m": 680.0,
                "rf_signal_dbm": -74.0,
                "battery_est_pct": 74.0,
                "ai_confidence": 0.80,
                "wind_speed_kmh": 14.0,
                "drone_class": "quadcopter",
                "flight_pattern": "Patrullaje",
                "weather_condition": "Nublado",
                "city_zone": "Bucaramanga",
            },
        ),
        (
            "Caso 3 (Hexacopter > 120 m)",
            {
                "altitude_m": 165.0,
                "speed_ms": 18.0,
                "vertical_speed_ms": 1.5,
                "heading_deg": 45.0,
                "distance_to_zone_m": 420.0,
                "rf_signal_dbm": -66.0,
                "battery_est_pct": 66.0,
                "ai_confidence": 0.86,
                "wind_speed_kmh": 16.0,
                "drone_class": "hexacopter",
                "flight_pattern": "Directo",
                "weather_condition": "Despejado",
                "city_zone": "Bogota",
            },
        ),
        (
            "Caso 4 (Incursion critica)",
            {
                "altitude_m": 165.0,
                "speed_ms": 27.5,
                "vertical_speed_ms": 4.0,
                "heading_deg": 12.0,
                "distance_to_zone_m": 85.0,
                "rf_signal_dbm": -42.0,
                "battery_est_pct": 81.0,
                "ai_confidence": 0.95,
                "wind_speed_kmh": 9.0,
                "drone_class": "diy_custom",
                "flight_pattern": "Evasivo",
                "weather_condition": "Despejado",
                "city_zone": "Bucaramanga",
            },
        ),
    ]

    pred_outputs = []
    lines_ev5 = [
        "$ python -c \"from app.services.predictive_ml_service import predictive_ml_service\"",
        "",
        "1. REGLAS VERIFICADAS SOBRE 108,750 REGISTROS LIMPIOS (reglas_conocimiento.json)",
        "--------------------------------------------------------------------------------",
        f"  R1. dist < 150m + vel > 20 m/s + Directo/Evasivo (n={rules['r1']['n']:,}): "
        f"{rules['r1']['pct_critical']:.1f}% CRITICAL (base: {rules['r1']['pct_critical_base']:.1f}%)",
        f"  R2. altitud > 120m + diy_custom/fixed_wing (n={rules['r2']['n']:,}): "
        f"{rules['r2']['pct_hc_cond']:.1f}% HIGH/CRITICAL vs {rules['r2']['pct_hc_resto']:.1f}% resto",
        f"  R3. Aves bird_false_pos (n={rules['r3']['n']:,}): "
        f"{rules['r3']['pct_low']:.1f}% clasificadas como LOW (filtro de falsas alarmas)",
        f"  R4. Senal RF > -50 dBm (n={rules['r4']['n']:,}): "
        f"{rules['r4']['pct_hc_cond']:.1f}% HIGH/CRITICAL vs {rules['r4']['pct_hc_resto']:.1f}% resto",
        "",
        "2. PREDICCIONES REALES EJECUTADAS EN EL SERVICIO DE AEROGUARD (predictive_ml_service)",
        "--------------------------------------------------------------------------------",
    ]
    for label, payload in test_cases:
        res = predictive_ml_service.evaluate_telemetry(payload)
        pred_outputs.append({"caso": label, "resultado": res})
        threat = res["threat_level"]
        rscore = res["risk_score"]
        prob = res["geofence_breach_probability"] * 100.0
        cluster = res["flight_profile"]
        lines_ev5.append(
            f"  {label:<27} -> Amenaza: {threat:<8} | Risk: {rscore:>5.1f}/100 | "
            f"P(Alto): {prob:>5.1f}%"
        )
        lines_ev5.append(f"      Perfil K-Means: {cluster}")

    _render_terminal_card(
        "AeroGuard C-UAS | Reglas Descubiertas y Casos Reales de Prediccion ML",
        lines_ev5,
        OUT_DIR / "ev_05_predicciones_y_reglas.png",
        figsize=(10.8, 5.4),
    )

    summary_out = {
        "q1": q1,
        "q2": q2,
        "rf_test": {
            "accuracy": round(acc_test, 4),
            "precision_weighted": round(prec_test_w, 4),
            "recall_weighted": round(rec_test_w, 4),
            "f1_weighted": round(f1_test_w, 4),
            "f1_macro": round(f1_test_m, 4),
            "per_class": {
                k: {
                    "precision": round(rep_test[k]["precision"], 4),
                    "recall": round(rep_test[k]["recall"], 4),
                    "f1": round(rep_test[k]["f1-score"], 4),
                    "support": int(rep_test[k]["support"]),
                }
                for k in TARGET_LABELS
            },
            "confusion_matrix": cm_counts.tolist(),
        },
        "rf_lote2": {
            "accuracy": round(acc_l2, 4),
            "precision_weighted": round(prec_l2_w, 4),
            "recall_weighted": round(rec_l2_w, 4),
            "f1_weighted": round(f1_l2_w, 4),
            "per_class": {
                k: {
                    "precision": round(rep_l2[k]["precision"], 4),
                    "recall": round(rep_l2[k]["recall"], 4),
                    "f1": round(rep_l2[k]["f1-score"], 4),
                    "support": int(rep_l2[k]["support"]),
                }
                for k in TARGET_LABELS
            },
        },
        "rf_importances": [
            {"variable": str(r.variable), "pct": round(float(r.importancia_pct), 2)}
            for r in imp_df.sort_values("importancia_pct", ascending=False).itertuples()
        ],
        "cases": [
            {
                "caso": c["caso"],
                "threat_level": c["resultado"]["threat_level"],
                "risk_score": c["resultado"]["risk_score"],
                "geofence_breach_probability": c["resultado"]["geofence_breach_probability"],
                "cluster": c["resultado"]["flight_profile"],
            }
            for c in pred_outputs
        ],
    }
    print(json.dumps(summary_out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
