"""
ml_service/app.py — Flask REST Microservice for XGBoost Fraud Detection
────────────────────────────────────────────────────────────────────────
Exposes a single endpoint:

    POST /predict
    Body (JSON): {
        "step"          : int,
        "type"          : str,
        "amount"        : float,
        "oldbalanceOrg" : float,
        "newbalanceOrig": float,
        "oldbalanceDest": float,
        "newbalanceDest": float
    }

    Response (JSON): {
        "prediction"  : 0 | 1,
        "label"       : "LEGITIMATE" | "FRAUD",
        "probability" : float,
        "risk_score"  : int          (0–100, for dashboard use)
    }

    GET /health → { "status": "ok" }

Start with:
    python app.py
    # or, for production:
    gunicorn -w 2 app:app
"""

from flask import Flask, request, jsonify
from flask_cors import CORS

from model_handler import predict_fraud, REQUIRED_INPUT_COLUMNS

app = Flask(__name__)
CORS(app)  # Allow cross-origin requests from the Node.js backend


# ── Health check ───────────────────────────────────────────────────────────────
@app.get("/health")
def health():
    return jsonify({"status": "ok", "service": "ml-fraud-detection"})


# ── Main prediction endpoint ───────────────────────────────────────────────────
@app.post("/predict")
def predict():
    body = request.get_json(silent=True)
    if not body:
        return jsonify({"error": "Request body must be JSON"}), 400

    # Validate required fields
    missing = [f for f in REQUIRED_INPUT_COLUMNS if f not in body]
    if missing:
        return jsonify({
            "error"  : "Missing required fields",
            "missing": missing,
            "required": REQUIRED_INPUT_COLUMNS,
        }), 422

    try:
        result = predict_fraud(body)
        return jsonify(result), 200
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 422
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 503
    except Exception as exc:          # noqa: BLE001
        app.logger.exception("Unexpected error during prediction")
        return jsonify({"error": "Internal server error"}), 500


# ── Batch prediction endpoint ──────────────────────────────────────────────────
@app.post("/predict/batch")
def predict_batch():
    """
    Body: { "transactions": [ {…}, {…}, … ] }
    Response: { "results": [ {…}, {…}, … ] }
    """
    body = request.get_json(silent=True)
    if not body or "transactions" not in body:
        return jsonify({"error": "Expected { \"transactions\": [...] }"}), 400

    records = body["transactions"]
    if not isinstance(records, list) or len(records) == 0:
        return jsonify({"error": "\"transactions\" must be a non-empty list"}), 422

    try:
        results = [predict_fraud(r) for r in records]
        return jsonify({"results": results}), 200
    except (ValueError, RuntimeError) as exc:
        return jsonify({"error": str(exc)}), 422
    except Exception:                 # noqa: BLE001
        app.logger.exception("Unexpected error during batch prediction")
        return jsonify({"error": "Internal server error"}), 500


# ── Entry point ────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    # Debug mode is fine for local development; disable in production.
    app.run(host="0.0.0.0", port=6000, debug=True)
