"""Dashboard Streamlit para detección de fraude en transacciones.

Consume `models/best_model.pkl` y aplica el mismo feature engineering que la
API (`src.features.build_features`). Permite predicción individual y por lote.
"""

import os
import sys
from pathlib import Path

import joblib
import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.features.build_features import FEATURE_ORDER, build_features

MODEL_PATH = Path(os.getenv("MODEL_PATH", "models/best_model.pkl"))
if not MODEL_PATH.is_absolute():
    MODEL_PATH = ROOT / MODEL_PATH

V_COLS = [f"V{i}" for i in range(1, 29)]
RAW_FEATURES = ["Time"] + V_COLS + ["Amount"]

MAX_BATCH_ROWS = 500_000
PREVIEW_ROWS = 1_000


def read_batch_csv(uploaded) -> pd.DataFrame:
    """Lee un CSV subido detectando codificación y separador.

    Prueba UTF-8 (con BOM) y Latin-1, y separadores coma, punto y coma o
    autodetectado. Devuelve el primer resultado con más de una columna.

    Args:
        uploaded: Archivo subido por Streamlit.

    Returns:
        DataFrame con los datos crudos del CSV.

    Raises:
        ValueError: Si ninguna estrategia de lectura funciona.
    """
    attempts = [
        {"encoding": "utf-8-sig"},
        {"encoding": "utf-8-sig", "sep": ";", "engine": "python"},
        {"encoding": "utf-8-sig", "sep": None, "engine": "python"},
        {"encoding": "latin-1"},
        {"encoding": "latin-1", "sep": ";", "engine": "python"},
        {"encoding": "latin-1", "sep": None, "engine": "python"},
    ]
    fallback = None
    last_error = None
    for kwargs in attempts:
        uploaded.seek(0)
        try:
            df = pd.read_csv(uploaded, **kwargs)
        except Exception as exc:  # noqa: BLE001 - se reporta al usuario
            last_error = exc
            continue
        if df.shape[1] > 1:
            return df
        if fallback is None:
            fallback = df
    if fallback is not None:
        return fallback
    raise ValueError(f"No se pudo leer el CSV: {last_error}")


def normalize_batch(df: pd.DataFrame) -> pd.DataFrame:
    """Normaliza columnas y valida las 30 features crudas del modelo.

    Acepta nombres con espacios, BOM o distinta capitalización (por ejemplo
    `time`, `v1`, `amount`). Convierte los valores a numérico y falla con un
    mensaje claro si faltan columnas o hay datos no numéricos.

    Args:
        df: DataFrame leído desde el CSV.

    Returns:
        DataFrame con exactamente `RAW_FEATURES` en orden y tipo float.

    Raises:
        ValueError: Si faltan columnas o hay valores no numéricos.
    """
    available = {}
    for col in df.columns:
        clean = str(col).strip().lstrip("\ufeff")
        available[clean.lower()] = clean

    missing = [c for c in RAW_FEATURES if c.lower() not in available]
    if missing:
        shown = ", ".join(missing[:10])
        suffix = "…" if len(missing) > 10 else ""
        raise ValueError(f"Faltan columnas requeridas: {shown}{suffix}")

    ordered = df[[available[c.lower()] for c in RAW_FEATURES]].copy()
    ordered.columns = RAW_FEATURES
    converted = ordered.apply(pd.to_numeric, errors="coerce")
    invalid = converted.columns[converted.isna().any()].tolist()
    if invalid:
        shown = ", ".join(invalid[:10])
        suffix = "…" if len(invalid) > 10 else ""
        raise ValueError(f"Hay valores no numéricos o vacíos en: {shown}{suffix}")
    return converted.astype("float64")



@st.cache_resource(show_spinner=False)
def load_model(path: str):
    """Carga el modelo desde disco una sola vez por sesión."""
    try:
        return joblib.load(path)
    except Exception as exc:  # noqa: BLE001 - se muestra al usuario
        st.error(f"No se pudo cargar el modelo en `{path}`: {exc}")
        return None


def predict_transactions(model, df: pd.DataFrame, threshold: float) -> pd.DataFrame:
    """Predice fraude para un DataFrame con las 30 features crudas.

    Args:
        model: Pipeline/estimador entrenado.
        df: DataFrame con columnas Time, V1..V28, Amount.
        threshold: Umbral de decisión para la clase fraude.

    Returns:
        DataFrame con `fraud_probability` e `is_fraud`.
    """
    features = build_features(df)
    feature_names = getattr(model, "feature_names_in_", None)
    X = features[list(feature_names)] if feature_names is not None else features[FEATURE_ORDER]
    proba = model.predict_proba(X)[:, 1]
    out = df.copy()
    out["fraud_probability"] = proba
    out["is_fraud"] = proba >= threshold
    return out


st.set_page_config(page_title="Fraud Detection Dashboard", page_icon="🔍", layout="wide")

model = load_model(str(MODEL_PATH))

st.title("🔍 Dashboard de detección de fraude")
st.caption("Modelo de clasificación de transacciones bancarias (dataset creditcard).")

with st.sidebar:
    st.header("Configuración")
    threshold = st.slider(
        "Umbral de decisión",
        min_value=0.05,
        max_value=0.95,
        value=0.5,
        step=0.05,
        help="Probabilidad mínima para clasificar una transacción como fraude.",
    )
    st.write(f"**Modelo:** `{MODEL_PATH.name}`")
    st.write(f"**Ruta:** `{MODEL_PATH}`")
    if model is not None:
        st.success(f"Cargado: {type(model).__name__}")
    else:
        st.error("Modelo no disponible")

if model is None:
    st.warning(
        "No se encontró el modelo. Genera `models/best_model.pkl` ejecutando "
        "`notebooks/03_modeling.ipynb`."
    )
    st.stop()

tab_individual, tab_batch, tab_info = st.tabs(
    ["Transacción individual", "Lote (CSV)", "Información del modelo"]
)

with tab_individual:
    st.subheader("Datos de la transacción")
    with st.form("form_individual"):
        c1, c2 = st.columns(2)
        time_val = c1.number_input("Time (segundos)", value=0.0, step=1.0, format="%.6f")
        amount_val = c2.number_input("Amount", value=0.0, step=1.0, format="%.6f")

        st.markdown("**Componentes PCA (V1–V28)**")
        values = {}
        cols = st.columns(4)
        for i, col in enumerate(V_COLS):
            values[col] = cols[i % 4].number_input(
                col, value=0.0, step=0.1, format="%.6f", key=f"in_{col}"
            )

        submitted = st.form_submit_button("Predecir", type="primary")

    if submitted:
        row = {"Time": time_val, **values, "Amount": amount_val}
        result = predict_transactions(model, pd.DataFrame([row]), threshold).iloc[0]
        proba = float(result["fraud_probability"])
        st.metric("Probabilidad de fraude", f"{proba:.4%}")
        st.progress(min(max(proba, 0.0), 1.0))
        if bool(result["is_fraud"]):
            st.error(f"⚠️ Transacción clasificada como FRAUDE (umbral {threshold:.2f}).")
        else:
            st.success(f"✅ Transacción clasificada como NO fraude (umbral {threshold:.2f}).")
        st.json({"is_fraud": bool(result["is_fraud"]), "fraud_probability": proba})

with tab_batch:
    st.subheader("Predicción por lote")
    st.write(
        "Sube un CSV con las columnas `Time`, `V1`…`V28`, `Amount` "
        f"(hasta {MAX_BATCH_ROWS:,} filas). Se aceptan comas o punto y coma como separador, "
        "y nombres de columna con distinta capitalización."
    )
    uploaded = st.file_uploader("Archivo CSV", type=["csv"])

    if uploaded is not None:
        try:
            batch_df = normalize_batch(read_batch_csv(uploaded))
        except Exception as exc:  # noqa: BLE001 - se muestra al usuario
            st.error(str(exc))
        else:
            if len(batch_df) == 0:
                st.warning("El CSV no contiene filas.")
            elif len(batch_df) > MAX_BATCH_ROWS:
                st.error(
                    f"El lote tiene {len(batch_df):,} filas; el máximo es "
                    f"{MAX_BATCH_ROWS:,}. Divide el archivo en partes más pequeñas."
                )
            else:
                with st.spinner("Calculando predicciones…"):
                    results = predict_transactions(model, batch_df, threshold)
                fraud_count = int(results["is_fraud"].sum())
                m1, m2, m3 = st.columns(3)
                m1.metric("Transacciones", len(results))
                m2.metric("Fraudes detectados", fraud_count)
                m3.metric("Tasa de fraude", f"{fraud_count / len(results):.2%}")

                st.dataframe(results.head(PREVIEW_ROWS), use_container_width=True)
                if len(results) > PREVIEW_ROWS:
                    st.caption(
                        f"Mostrando las primeras {PREVIEW_ROWS:,} de {len(results):,} filas. "
                        "El CSV descargable incluye todas las predicciones."
                    )
                st.download_button(
                    "Descargar resultados (CSV)",
                    data=results.to_csv(index=False).encode("utf-8"),
                    file_name="predicciones_fraude.csv",
                    mime="text/csv",
                )

with tab_info:
    st.subheader("Información del modelo")
    st.write(f"**Tipo:** `{type(model).__name__}`")
    st.write(f"**Features esperadas:** {getattr(model, 'n_features_in_', 'desconocido')}")
    feature_names = getattr(model, "feature_names_in_", None)
    if feature_names is not None:
        st.code(", ".join(str(f) for f in feature_names), language="text")
    st.write("**Orden de features (fallback):**")
    st.code(", ".join(FEATURE_ORDER), language="text")
    st.info(
        "El dashboard recibe 30 features crudas, genera hour, log_amount y V_sum "
        "y reordena según el contrato del modelo."
    )
