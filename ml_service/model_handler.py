"""
model_handler.py — XGBoost Fraud Prediction Utility
─────────────────────────────────────────────────────
Loads the pre-trained PaySim XGBoost model and LabelEncoder
from disk (once, at import time) and exposes a single public
function:

    predict_fraud(data) -> dict

Input fields expected (matching PaySim feature set):
    step            int    — simulation step (hour of the month)
    type            str    — transaction type: CASH_IN | CASH_OUT |
                             DEBIT | PAYMENT | TRANSFER
    amount          float  — transaction amount in USD
    oldbalanceOrg   float  — sender balance before the transaction
    newbalanceOrig  float  — sender balance after the transaction
    oldbalanceDest  float  — recipient balance before the transaction
    newbalanceDest  float  — recipient balance after the transaction
"""

import os
import pickle
import logging
from pathlib import Path

import numpy as np
import pandas as pd

# ── Logging ────────────────────────────────────────────────────────────────────
logging.basicConfig(level=logging.INFO, format="[ModelHandler] %(message)s")
log = logging.getLogger(__name__)

# ── Paths ──────────────────────────────────────────────────────────────────────
# model_handler.py lives in  risk-detection/ml_service/
# model files live in        risk-detection/x_model_result/
_BASE_DIR = Path(__file__).resolve().parent.parent  # risk-detection/
_MODEL_DIR = _BASE_DIR / "x_model_result"

MODEL_PATH   = _MODEL_DIR / "paysim_xgboost_model.pkl"
ENCODER_PATH = _MODEL_DIR / "label_encoder.pkl"

# ── Feature order MUST match what the model was trained on ────────────────────
# The 8th feature (isFlaggedFraud) is a PaySim-specific binary flag that is
# automatically computed from amount when not explicitly supplied.
FEATURE_COLUMNS = [
    "step",
    "type",            # will be label-encoded before inference
    "amount",
    "oldbalanceOrg",
    "newbalanceOrig",
    "oldbalanceDest",
    "newbalanceDest",
    "isFlaggedFraud",  # 1 if amount > 200_000, else 0  (PaySim rule)
]

# Input fields that callers must supply (isFlaggedFraud is optional / auto-computed)
REQUIRED_INPUT_COLUMNS = [
    "step", "type", "amount",
    "oldbalanceOrg", "newbalanceOrig",
    "oldbalanceDest", "newbalanceDest",
]

# ── Load artefacts once at import time ────────────────────────────────────────
def _load_pickle(path: Path):
    if not path.exists():
        raise FileNotFoundError(f"Required file not found: {path}")
    with open(path, "rb") as f:
        obj = pickle.load(f)
    log.info("Loaded  %s", path.name)
    return obj


try:
    _model   = _load_pickle(MODEL_PATH)
    _encoder = _load_pickle(ENCODER_PATH)
    log.info("Model and encoder ready ✓")
except FileNotFoundError as exc:
    _model   = None
    _encoder = None
    log.error("STARTUP ERROR — %s", exc)


# ── Public API ─────────────────────────────────────────────────────────────────

def predict_fraud(data: "dict | pd.DataFrame") -> dict:
    """
    Predict whether a transaction is fraudulent.

    Parameters
    ----------
    data : dict or pd.DataFrame
        Must contain all keys in FEATURE_COLUMNS.
        Accepts a single-row dict or a single-row DataFrame.

    Returns
    -------
    dict
        {
            "prediction"  : int,    # 1 = fraud, 0 = legitimate
            "label"       : str,    # "FRAUD" | "LEGITIMATE"
            "probability" : float,  # probability of fraud  (0.0 – 1.0)
            "confidence"  : float,  # same value, aliased for readability
            "risk_score"  : int,    # 0-100 integer for dashboard display
        }

    Raises
    ------
    RuntimeError
        If the model or encoder failed to load at startup.
    ValueError
        If required feature columns are missing from `data`.
    """
    if _model is None or _encoder is None:
        raise RuntimeError(
            "Model or encoder not loaded. Check that the .pkl files exist in "
            f"{_MODEL_DIR} and that they are readable."
        )

    # ── Normalise input to a DataFrame ────────────────────────────────────────
    if isinstance(data, dict):
        df = pd.DataFrame([data])
    elif isinstance(data, pd.DataFrame):
        df = data.copy()
    else:
        raise TypeError(f"data must be dict or DataFrame, got {type(data)}")

    # ── Validate required input columns ───────────────────────────────────────
    missing = [c for c in REQUIRED_INPUT_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"Missing required feature columns: {missing}")

    # ── Auto-compute isFlaggedFraud if not supplied ────────────────────────────
    # PaySim flags transactions where amount > 200,000 AND type is TRANSFER/CASH_OUT.
    # We replicate that heuristic so callers don't need to pass it explicitly.
    if "isFlaggedFraud" not in df.columns:
        df["isFlaggedFraud"] = (
            (df["amount"] > 200_000) &
            (df["type"].str.upper().isin(["TRANSFER", "CASH_OUT"]))
        ).astype(int)

    # ── Select & order features ────────────────────────────────────────────────
    df = df[FEATURE_COLUMNS].copy()

    # ── Encode the categorical 'type' column ──────────────────────────────────
    try:
        df["type"] = _encoder.transform(df["type"].astype(str))
    except ValueError as exc:
        known = list(_encoder.classes_)
        raise ValueError(
            f"Unknown transaction type encountered. "
            f"Known types: {known}. Error: {exc}"
        ) from exc

    # ── Cast to correct dtypes ─────────────────────────────────────────────────
    df = df.astype(float)

    # ── Run inference ──────────────────────────────────────────────────────────
    X = df.values  # shape (1, 7)

    prediction  = int(_model.predict(X)[0])           # 0 or 1
    prob_array  = _model.predict_proba(X)[0]           # [P(legit), P(fraud)]
    probability = float(prob_array[1])                 # P(fraud)

    risk_score = int(round(probability * 100))

    return {
        "prediction" : prediction,
        "label"      : "FRAUD" if prediction == 1 else "LEGITIMATE",
        "probability": round(probability, 6),
        "confidence" : round(probability, 6),
        "risk_score" : risk_score,
    }


# ── Convenience: batch prediction ─────────────────────────────────────────────

def predict_fraud_batch(records: list[dict]) -> list[dict]:
    """
    Run predict_fraud() over a list of transaction dicts.

    Returns a list of result dicts in the same order as the input.
    """
    return [predict_fraud(r) for r in records]


# ── Quick self-test when run directly ─────────────────────────────────────────

if __name__ == "__main__":
    sample_legit = {
        "step"          : 1,
        "type"          : "PAYMENT",
        "amount"        : 9839.64,
        "oldbalanceOrg" : 170136.0,
        "newbalanceOrig": 160296.36,
        "oldbalanceDest": 0.0,
        "newbalanceDest": 0.0,
    }

    sample_fraud = {
        "step"          : 1,
        "type"          : "TRANSFER",
        "amount"        : 181.0,
        "oldbalanceOrg" : 181.0,
        "newbalanceOrig": 0.0,
        "oldbalanceDest": 0.0,
        "newbalanceDest": 0.0,
    }

    print("\n-- Legitimate transaction --")
    print(predict_fraud(sample_legit))

    print("\n-- Suspicious transfer -----")
    print(predict_fraud(sample_fraud))
